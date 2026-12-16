# -*- coding: utf-8 -*-
# tests/test_income_tax.py
"""
Unit Tests for BankMan Income Tax & TDS Ledger Integration.

This test suite verifies `BankMan.bank_db_utils` helpers and transaction flows for
Financial/Assessment Year mapping, tax section inference, TDS tracking, and direct
income tax entries in an isolated temporary BankMan database.

Key Scenarios Tested:
    • `calculate_fy_ay` across April 1 / March 31 Indian fiscal year boundaries.
    • `infer_tax_section` mapping for direct tax, refunds, interest, dividend, and pension.
    • Adding, updating, and clearing `income_tax` rows via `add_bank_transaction_v2`
      and `db_update_bank_transaction`, plus direct tax (`DIRECT_TAX`) entries.
"""

from contextlib import closing
import logging
import os
from pathlib import Path
import sqlite3
import sys
from urllib.parse import unquote

import pytest

_LIVE_LOG_TARGET = os.path.normcase(
    str((Path(__file__).resolve().parent.parent / "log" / "stock_portfolio.log").resolve())
)


def _is_live_portfolio_log_handler(handler: logging.Handler) -> bool:
    if isinstance(handler, logging.FileHandler):
        base_file = getattr(handler, "baseFilename", None)
        if not base_file:
            return False
        try:
            return os.path.normcase(str(Path(base_file).resolve())) == _LIVE_LOG_TARGET
        except Exception:
            return False
    return False


_import_root_logger = logging.getLogger()
_orig_import_handlers = list(_import_root_logger.handlers)
_orig_import_level = _import_root_logger.level
_import_null_handler: logging.NullHandler | None = None
try:
    _import_root_logger.handlers[:] = [
        h for h in _import_root_logger.handlers if not _is_live_portfolio_log_handler(h)
    ]
    if not _import_root_logger.handlers:
        _import_null_handler = logging.NullHandler()
        _import_root_logger.addHandler(_import_null_handler)

    import Shared.globals as shared_globals
    import BankMan.bank_database_setup as bank_schema
    import BankMan.bank_db_utils as bdu
    from BankMan.bank_db_utils import (
        calculate_fy_ay,
        infer_tax_section,
        add_bank_transaction_v2,
        db_update_bank_transaction,
        get_income_tax_for_trans,
    )
    from BankMan.bank_database_setup import setup_bankman_database
    from Shared.globals import BANK_DB_PATH
finally:
    if _import_null_handler is not None:
        _import_root_logger.removeHandler(_import_null_handler)
    _import_root_logger.handlers[:] = _orig_import_handlers
    _import_root_logger.setLevel(_orig_import_level)


def _resolve_sqlite_target(database) -> Path:
    db_str = os.fspath(database) if isinstance(database, os.PathLike) else str(database)
    if db_str.startswith("file:"):
        raw_path = unquote(db_str.removeprefix("file:").split("?", 1)[0])
        if raw_path.startswith("/") and len(raw_path) > 2 and raw_path[2] == ":":
            raw_path = raw_path[1:]
        return Path(raw_path).resolve()
    return Path(db_str).resolve()


def _is_external_file_handler(handler: logging.Handler, tmp_root: Path) -> bool:
    if isinstance(handler, logging.FileHandler):
        base_file = getattr(handler, "baseFilename", None)
        if base_file:
            try:
                return not Path(base_file).resolve().is_relative_to(tmp_root)
            except Exception:
                return True
        return True
    return False


def _redirect_bank_paths(
    target_bank_db: Path,
    unused_stock_db: Path,
    monkeypatch,
) -> None:
    """Redirect every relevant BankMan/StockMan DB path alias into tmp_path."""
    bank_str = str(target_bank_db)
    stock_str = str(unused_stock_db)
    monkeypatch.setattr(shared_globals, "BANK_DB_PATH", bank_str)
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", stock_str)
    monkeypatch.setattr(bdu, "BANK_DB_PATH", bank_str)
    monkeypatch.setattr(bdu, "STOCK_DB_PATH", stock_str)
    monkeypatch.setattr(bank_schema, "BANK_DB_PATH", bank_str)
    monkeypatch.setattr(sys.modules[__name__], "BANK_DB_PATH", bank_str)


@pytest.fixture(autouse=True)
def _isolate_income_tax_db(tmp_path: Path, monkeypatch):
    """Isolate BankMan DB paths, SQLite connections, and logging handlers into tmp_path."""
    temp_bank_db = tmp_path / "test_income_tax.db"
    unused_stock_db = tmp_path / "unused_stocks.db"
    temp_log_path = tmp_path / "test_income_tax.log"
    tmp_root = tmp_path.resolve()

    root_logger = logging.getLogger()
    orig_root_level = root_logger.level
    saved_logger_handlers: list[tuple[logging.Logger, list[logging.Handler]]] = []
    temp_file_handler: logging.FileHandler | None = None
    opened_conns: list[sqlite3.Connection] = []
    orig_connect = sqlite3.connect

    def _guarded_connect(database, *args, **kwargs):
        db_str = os.fspath(database) if isinstance(database, os.PathLike) else str(database)
        query = db_str.split("?", 1)[1].lower() if "?" in db_str else ""
        assert (
            db_str != ":memory:"
            and not db_str.startswith("file::memory:")
            and not (db_str.startswith("file:") and "mode=memory" in query)
        ), f"Unexpected in-memory DB connection: {db_str}"
        resolved = _resolve_sqlite_target(database)
        assert resolved.is_relative_to(tmp_root), (
            f"Refusing non-temporary DB connection: {resolved}"
        )
        conn = orig_connect(database, *args, **kwargs)
        opened_conns.append(conn)
        return conn

    test_failed = False
    try:
        orig_formatter = next(
            (
                h.formatter
                for h in root_logger.handlers
                if _is_external_file_handler(h, tmp_root) and h.formatter is not None
            ),
            logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"),
        )

        temp_file_handler = logging.FileHandler(temp_log_path, encoding="utf-8")
        temp_file_handler.setLevel(logging.DEBUG)
        temp_file_handler.setFormatter(orig_formatter)

        saved_logger_handlers.append((root_logger, list(root_logger.handlers)))
        root_logger.handlers[:] = [
            h for h in root_logger.handlers if not _is_external_file_handler(h, tmp_root)
        ]
        root_logger.addHandler(temp_file_handler)
        root_logger.setLevel(logging.DEBUG)

        for candidate in list(logging.Logger.manager.loggerDict.values()):
            if isinstance(candidate, logging.Logger) and candidate is not root_logger:
                if any(_is_external_file_handler(h, tmp_root) for h in candidate.handlers):
                    saved_logger_handlers.append((candidate, list(candidate.handlers)))
                    candidate.handlers[:] = [
                        h for h in candidate.handlers if not _is_external_file_handler(h, tmp_root)
                    ]

        monkeypatch.setattr(shared_globals, "LOG_DIR", str(tmp_path))
        monkeypatch.setattr(shared_globals, "LOG_PATH", str(temp_log_path))
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        _redirect_bank_paths(temp_bank_db, unused_stock_db, monkeypatch)

        assert not temp_bank_db.exists()
        created, message = bank_schema.create_bankman_database(None)
        assert created, message
        assert temp_bank_db.exists()

        with closing(sqlite3.connect(temp_bank_db)) as conn, conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute(
                "INSERT INTO banks (b_id, name, branch, IFSC) VALUES (?, ?, ?, ?)",
                (1, "Synthetic Bank Alpha", "Synthetic Branch", "SYNB0000001"),
            )
            conn.execute(
                """
                INSERT INTO accounts (
                    ac_id, b_id, open_dt, ac_number, type, curr_balance, curr_balance_dt
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (1, 1, "2020-01-01", "SYNTH-IT-001", "SAVINGS", 55000.0, "2020-01-01"),
            )

        yield temp_bank_db
    except BaseException:
        test_failed = True
        raise
    finally:
        close_errors: list[Exception] = []
        for conn in opened_conns:
            try:
                conn.close()
            except Exception as exc:
                close_errors.append(exc)

        for logger_obj, orig_handlers in saved_logger_handlers:
            logger_obj.handlers[:] = orig_handlers
        root_logger.setLevel(orig_root_level)
        if temp_file_handler is not None:
            try:
                temp_file_handler.flush()
            except Exception:
                pass
            try:
                temp_file_handler.close()
            except Exception:
                pass

        if not test_failed:
            assert not close_errors, f"Failed closing SQLite connections: {close_errors}"
            for conn in opened_conns:
                with pytest.raises(sqlite3.ProgrammingError):
                    conn.execute("SELECT 1")


def test_calculate_fy_ay():
    """Verify `calculate_fy_ay` maps dates around March 31 / April 1 to FY and AY strings."""
    # After March (e.g. June)
    fy, ay = calculate_fy_ay("2026-06-15")
    assert fy == "2026-27"
    assert ay == "2027-28"

    # Before April (e.g. February)
    fy, ay = calculate_fy_ay("2026-02-10")
    assert fy == "2025-26"
    assert ay == "2026-27"

    # Edge: April 1
    fy, ay = calculate_fy_ay("2026-04-01")
    assert fy == "2026-27"
    assert ay == "2027-28"

    # Edge: March 31
    fy, ay = calculate_fy_ay("2026-03-31")
    assert fy == "2025-26"
    assert ay == "2026-27"


def test_infer_tax_section():
    """Verify `infer_tax_section` classifies direct tax, refund, interest, dividend, and pension."""
    assert infer_tax_section(is_direct_it=True, is_deposit=False) == "DIRECT_TAX"
    assert infer_tax_section(is_direct_it=True, is_deposit=True) == "REFUND"
    assert infer_tax_section("Fixed Deposit Interest") == "194A"
    assert infer_tax_section("Savings Bank Interest") == "194A"
    assert infer_tax_section("Dividend from TCS") == "194"
    assert infer_tax_section("Pension") == "192"
    assert infer_tax_section("Miscellaneous Income") == "TDS"


def test_income_tax_transaction_flow():
    """Verify adding, updating, and clearing TDS on a bank income transaction updates `income_tax`."""
    # Fetch synthetic account_id from isolated database
    with closing(sqlite3.connect(BANK_DB_PATH)) as conn:
        cur = conn.cursor()
        cur.execute("SELECT ac_id FROM accounts WHERE ac_id = 1;")
        row = cur.fetchone()
        assert row is not None, "Synthetic test account must exist"
        ac_id = row[0]

    # 1. Add income with TDS (Net Deposit: 900, TDS: 100)
    data = {
        "account_id": ac_id,
        "serial_no": "TEST-IT-01",
        "value_date": "2026-06-15",
        "trans_date": "2026-06-15",
        "cheque_no": None,
        "bank_desc": "Dividend TCS Net Credit",
        "user_desc": "Dividend received net of TDS",
        "withdrawal_amount": 0.0,
        "deposit_amount": 900.0,
        "balance_after": 10900.0,
        "pair_id": None,
        "bh_id": None,
        "bh_name": "Dividend",
        "module_type": "NONE",
        "master_id": None,
        "entry_type": "INCOME",
        "is_direct_it": False,
        "tds_amount": 100.0,
        "tax_section": "194",
    }
    trans_id = None
    try:
        trans_id = add_bank_transaction_v2(data)
        assert trans_id is not None

        # Verify bank_transactions row
        with closing(sqlite3.connect(BANK_DB_PATH)) as conn:
            cur = conn.cursor()
            cur.execute("SELECT deposit_amount FROM bank_transactions WHERE trans_id = ?", (trans_id,))
            assert cur.fetchone()[0] == 900.0

        # Verify linked income_tax row
        tax_rec = get_income_tax_for_trans(trans_id)
        assert tax_rec is not None
        assert tax_rec["trans_id"] == trans_id
        assert tax_rec["tax_amount"] == 100.0
        assert tax_rec["refund_amount"] == 0.0
        assert tax_rec["financial_year"] == "2026-27"
        assert tax_rec["assessment_year"] == "2027-28"
        assert tax_rec["tax_section"] == "194"
        assert tax_rec["source_type"] == "BANK"

        # 2. Update transaction (change TDS from 100 to 150)
        cascades = db_update_bank_transaction(
            trans_id,
            serial_no="TEST-IT-01",
            value_date="2026-06-15",
            trans_date="2026-06-15",
            cheque_no=None,
            bank_desc="Dividend TCS Net Credit",
            user_desc="Dividend received net of TDS",
            withdrawal_amount=0.0,
            deposit_amount=900.0,
            balance_after=10900.0,
            pair_id=None,
            bh_id=None,
            module_type="NONE",
            module_ref_id=None,
            entry_type="INCOME",
            old_withdrawal=0.0,
            old_deposit=900.0,
            old_trans_date="2026-06-15",
            old_pair_id=None,
            old_module_type="NONE",
            old_module_ref_id=None,
            account_id=ac_id,
            is_direct_it=False,
            tds_amount=150.0,
            tax_section="194",
        )
        assert cascades.get("tax_updated") is True

        tax_rec = get_income_tax_for_trans(trans_id)
        assert tax_rec is not None
        assert tax_rec["tax_amount"] == 150.0

        # 3. Update transaction to clear TDS (set TDS to 0)
        cascades = db_update_bank_transaction(
            trans_id,
            serial_no="TEST-IT-01",
            value_date="2026-06-15",
            trans_date="2026-06-15",
            cheque_no=None,
            bank_desc="Dividend TCS Net Credit",
            user_desc="Dividend received net of TDS",
            withdrawal_amount=0.0,
            deposit_amount=900.0,
            balance_after=10900.0,
            pair_id=None,
            bh_id=None,
            module_type="NONE",
            module_ref_id=None,
            entry_type="INCOME",
            old_withdrawal=0.0,
            old_deposit=900.0,
            old_trans_date="2026-06-15",
            old_pair_id=None,
            old_module_type="NONE",
            old_module_ref_id=None,
            account_id=ac_id,
            is_direct_it=False,
            tds_amount=0.0,
            tax_section=None,
        )
        assert cascades.get("tax_removed") is True

        tax_rec = get_income_tax_for_trans(trans_id)
        assert tax_rec is None

    finally:
        if trans_id is not None:
            # Cleanup test transaction
            with closing(sqlite3.connect(BANK_DB_PATH)) as conn, conn:
                conn.execute("PRAGMA foreign_keys = ON;")
                conn.execute("DELETE FROM bank_transactions WHERE trans_id = ?", (trans_id,))


def test_direct_it_transactions():
    """Verify a direct tax payment creates and cleans up a `DIRECT_TAX` row in `income_tax`."""
    with closing(sqlite3.connect(BANK_DB_PATH)) as conn:
        cur = conn.cursor()
        cur.execute("SELECT ac_id FROM accounts WHERE ac_id = 1;")
        row = cur.fetchone()
        assert row is not None, "Synthetic test account must exist"
        ac_id = row[0]

    # Direct Tax Payment (Challan Paid: 5000 withdrawal)
    data = {
        "account_id": ac_id,
        "serial_no": "TEST-IT-02",
        "value_date": "2026-09-15",
        "trans_date": "2026-09-15",
        "cheque_no": None,
        "bank_desc": "Advance Tax Paid ITD",
        "user_desc": "Advance Tax Q2",
        "withdrawal_amount": 5000.0,
        "deposit_amount": 0.0,
        "balance_after": 50000.0,
        "pair_id": None,
        "bh_id": None,
        "module_type": "NONE",
        "master_id": None,
        "entry_type": "EXPENSE",
        "is_direct_it": True,
        "tds_amount": 0.0,
        "tax_section": "DIRECT_TAX",
    }
    trans_id = None
    try:
        trans_id = add_bank_transaction_v2(data)
        assert trans_id is not None

        tax_rec = get_income_tax_for_trans(trans_id)
        assert tax_rec is not None
        assert tax_rec["tax_amount"] == 5000.0
        assert tax_rec["refund_amount"] == 0.0
        assert tax_rec["tax_section"] == "DIRECT_TAX"
        assert tax_rec["financial_year"] == "2026-27"
    finally:
        if trans_id is not None:
            with closing(sqlite3.connect(BANK_DB_PATH)) as conn, conn:
                conn.execute("PRAGMA foreign_keys = ON;")
                conn.execute("DELETE FROM bank_transactions WHERE trans_id = ?", (trans_id,))

    assert get_income_tax_for_trans(trans_id) is None
