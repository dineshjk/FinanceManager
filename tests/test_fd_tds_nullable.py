# -*- coding: utf-8 -*-
# tests/test_fd_tds_nullable.py
"""
Unit Tests for Nullable Fixed Deposit Fields & FD Interest TDS Flow.

This test suite verifies `BankMan.bank_db_utils` handling of nullable `interest_rate`
and `maturity_dt` columns on `fd_master`, as well as FD interest payouts with TDS
recorded across `bank_transactions`, `fd_transactions`, and `income_tax`.

Key Scenarios Tested:
    • Creating, updating, and displaying `fd_master` rows with `NULL` rate and maturity date.
    • Recording an FD interest payout with TDS via `add_bank_transaction_v2` and
      verifying `fd_transactions`, `income_tax`, and unchanged FD principal.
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
        db_add_fd_master,
        get_fd_principal,
        add_bank_transaction_v2,
        get_income_tax_for_trans,
        get_all_fd_masters_for_display,
    )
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
def _isolate_fd_tds_db(tmp_path: Path, monkeypatch):
    """Isolate BankMan DB paths, SQLite connections, and logging handlers into tmp_path."""
    temp_bank_db = tmp_path / "test_fd_tds_nullable.db"
    unused_stock_db = tmp_path / "unused_stocks.db"
    temp_log_path = tmp_path / "test_fd_tds_nullable.log"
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
                (1, 1, "2018-01-01", "SYNTH-FD-001", "SAVINGS", 25000.0, "2018-01-01"),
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


def test_fd_master_nullable_fields():
    """Verify `fd_master` allows NULL `interest_rate` and `maturity_dt` across CRUD and display."""
    with closing(sqlite3.connect(BANK_DB_PATH)) as conn:
        cur = conn.cursor()
        cur.execute("SELECT ac_id FROM accounts WHERE ac_id = 1;")
        row = cur.fetchone()
        assert row is not None, "Synthetic test account must exist"
        ac_id = row[0]

    # 1. Add FD master with NULL interest_rate and NULL maturity_dt
    fd_data = {
        "account_id": ac_id,
        "fd_number": "TEST-FD-NULL-01",
        "principal_amount": 500000.0,
        "interest_rate": None,
        "open_dt": "2018-11-09",
        "maturity_dt": None,
        "is_active": 1,
    }
    fd_id = None
    try:
        fd_id = db_add_fd_master(fd_data)
        assert fd_id is not None

        # Verify stored values in db
        with closing(sqlite3.connect(BANK_DB_PATH)) as conn, conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT principal_amount, interest_rate, maturity_dt, is_active FROM fd_master WHERE fd_master_id = ?",
                (fd_id,),
            )
            rec = cur.fetchone()
            assert rec[0] == 500000.0
            assert rec[1] is None
            assert rec[2] is None
            assert rec[3] == 1

            # Update FD master keeping them NULL
            cur.execute(
                """
                UPDATE fd_master
                SET principal_amount = ?, interest_rate = ?, maturity_dt = ?
                WHERE fd_master_id = ?
                """,
                (550000.0, None, None, fd_id),
            )

            cur.execute(
                "SELECT principal_amount, interest_rate, maturity_dt FROM fd_master WHERE fd_master_id = ?",
                (fd_id,),
            )
            rec2 = cur.fetchone()
            assert rec2[0] == 550000.0
            assert rec2[1] is None
            assert rec2[2] is None

        # Verify get_all_fd_masters_for_display handles None gracefully
        display_fds = get_all_fd_masters_for_display()
        matching = [r for r in display_fds if r[0] == fd_id]
        assert len(matching) == 1
        # row[5] is interest_rate
        assert matching[0][5] is None

    finally:
        if fd_id is not None:
            with closing(sqlite3.connect(BANK_DB_PATH)) as conn, conn:
                conn.execute("PRAGMA foreign_keys = ON;")
                conn.execute("DELETE FROM fd_master WHERE fd_master_id = ?", (fd_id,))


def test_fd_interest_with_tds_transaction_flow():
    """Verify FD interest payout with TDS updates bank, FD subledger, and `income_tax` rows."""
    with closing(sqlite3.connect(BANK_DB_PATH)) as conn:
        cur = conn.cursor()
        cur.execute("SELECT ac_id FROM accounts WHERE ac_id = 1;")
        row = cur.fetchone()
        assert row is not None, "Synthetic test account must exist"
        ac_id = row[0]

    # Create an active FD of 500,000
    fd_data = {
        "account_id": ac_id,
        "fd_number": "TEST-FD-TDS-02",
        "principal_amount": 500000.0,
        "interest_rate": 7.0,
        "open_dt": "2018-11-09",
        "maturity_dt": None,
        "is_active": 1,
    }
    fd_id = None
    try:
        fd_id = db_add_fd_master(fd_data)
        assert fd_id is not None

        # Initial principal should be 500000.0
        initial_p = get_fd_principal(fd_id)
        assert initial_p == 500000.0

        # Now simulate bank interest credit:
        # Deposit: 5890.0, TDS: 1672.0, Gross Interest = 7562.0, Principal component = 0.0
        deposit_val = 5890.0
        tds_val = 1672.0
        gross_val = round(deposit_val + tds_val, 2)  # 7562.0
        p_comp = 0.0
        i_comp = gross_val

        tx_data = {
            "account_id": ac_id,
            "serial_no": "TEST-FD-TX-01",
            "value_date": "2019-02-09",
            "trans_date": "2019-02-11",
            "cheque_no": None,
            "bank_desc": "FD Interest Payout",
            "user_desc": "Quarterly interest with TDS",
            "withdrawal_amount": 0.0,
            "deposit_amount": deposit_val,
            "balance_after": 25000.0,
            "pair_id": None,
            "bh_id": None,
            "bh_name": "Fixed Deposit Interest",
            "module_type": "FD",
            "master_id": fd_id,
            "entry_type": "INCOME",
            "is_direct_it": False,
            "tds_amount": tds_val,
            "tax_section": "194A",
            # FD subledger kwargs:
            "fd_saving": 0.0,
            "fd_withdrawal": round(p_comp + i_comp, 2),
            "fd_principal": p_comp,
            "fd_int": i_comp,
        }
        trans_id = None
        try:
            trans_id = add_bank_transaction_v2(tx_data)
            assert trans_id is not None

            # 1. Check bank_transactions row
            with closing(sqlite3.connect(BANK_DB_PATH)) as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT deposit_amount, module_type, module_ref_id FROM bank_transactions WHERE trans_id = ?",
                    (trans_id,),
                )
                bt_row = cur.fetchone()
                assert bt_row[0] == 5890.0
                assert bt_row[1] == "FD"
                fd_trans_id = bt_row[2]
                assert fd_trans_id is not None

                # 2. Check fd_transactions row
                cur.execute(
                    "SELECT fd_saving, fd_withdrawal, fd_principal, fd_int FROM fd_transactions WHERE fd_trans_id = ?",
                    (fd_trans_id,),
                )
                ft_row = cur.fetchone()
                assert ft_row[0] == 0.0
                assert ft_row[1] == 7562.0  # Gross payout
                assert ft_row[2] == 0.0     # Principal untouched
                assert ft_row[3] == 7562.0  # Gross interest

            # 3. Check income_tax linked entry
            tax_rec = get_income_tax_for_trans(trans_id)
            assert tax_rec is not None
            assert tax_rec["tax_amount"] == 1672.0
            assert tax_rec["tax_section"] == "194A"
            assert tax_rec["financial_year"] == "2018-19"
            assert tax_rec["assessment_year"] == "2019-20"

            # 4. Check FD principal remains intact (500,000.0)
            remaining_p = get_fd_principal(fd_id)
            assert remaining_p == 500000.0

        finally:
            with closing(sqlite3.connect(BANK_DB_PATH)) as conn, conn:
                conn.execute("PRAGMA foreign_keys = ON;")
                if trans_id is not None:
                    conn.execute("DELETE FROM bank_transactions WHERE trans_id = ?", (trans_id,))
                    conn.execute("DELETE FROM income_tax WHERE trans_id = ?", (trans_id,))
                conn.execute("DELETE FROM fd_transactions WHERE fd_master_id = ?", (fd_id,))

    finally:
        if fd_id is not None:
            with closing(sqlite3.connect(BANK_DB_PATH)) as conn, conn:
                conn.execute("PRAGMA foreign_keys = ON;")
                conn.execute("DELETE FROM fd_master WHERE fd_master_id = ?", (fd_id,))
