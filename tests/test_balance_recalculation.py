# -*- coding: utf-8 -*-
# tests/test_balance_recalculation.py
"""
Unit Tests for Bank Account Running Balance Recalculation.

This test suite verifies running balance lookups, downstream balance adjustments, and
full account balance recalculation in `BankMan.bank_db_utils`.

Key Scenarios Tested:
    • `get_balance_before_date` returning opening balance or the latest prior balance.
    • `add_bank_transaction_v2` adjusting downstream `balance_after` on intermediate inserts.
    • Account isolation ensuring downstream adjustments affect only the target `account_id`.
    • `recalculate_account_balances` repairing corrupted running `balance_after` values.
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
    from BankMan.bank_db_utils import (
        add_bank_transaction_v2,
        get_balance_before_date,
        recalculate_account_balances,
        recalculate_all_accounts_balances,
        BANK_DB_PATH,
    )
    import BankMan.bank_db_utils as bdu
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
def test_db_setup(tmp_path: Path, monkeypatch):
    """Initialize the full production BankMan schema in tmp_path with isolated connections and logs."""
    temp_bank_db = tmp_path / "test_finance.db"
    unused_stock_db = tmp_path / "unused_stocks.db"
    temp_log_path = tmp_path / "test_balance_recalculation.log"
    tmp_root = tmp_path.resolve()
    test_db = str(temp_bank_db)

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
        # Redirect logging away from any pre-existing external FileHandler (e.g. live
        # log/stock_portfolio.log attached at Shared.globals import time) without
        # closing or mutating shared application handler instances.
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

        with closing(sqlite3.connect(test_db)) as conn, conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute(
                "INSERT INTO banks (b_id, name, branch, IFSC) VALUES (?, ?, ?, ?)",
                (1, "Synthetic Bank 1", "Synthetic Branch 1", "SYNB0000001"),
            )
            conn.execute(
                "INSERT INTO banks (b_id, name, branch, IFSC) VALUES (?, ?, ?, ?)",
                (4, "Synthetic Cash Bank", "Synthetic Branch 4", "SYNB0000004"),
            )
            # Account 1: Bank Account, opening balance 10000.0 on 2008-04-01
            conn.execute(
                "INSERT INTO accounts (ac_id, b_id, open_dt, ac_number, type, curr_balance, curr_balance_dt) "
                "VALUES (1, 1, '2008-04-01', 'ICICI001', 'SAVINGS', 10000.0, '2008-04-01')"
            )
            # Account 2: Petty Cash, opening balance 1000.0 on 2008-04-01
            conn.execute(
                "INSERT INTO accounts (ac_id, b_id, open_dt, ac_number, type, curr_balance, curr_balance_dt) "
                "VALUES (2, 4, '2008-04-01', 'CASH001', 'CURRENT', 1000.0, '2008-04-01')"
            )

        yield test_db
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

        # Restore original logger handler lists and levels before closing our temporary
        # handler so no pre-existing shared FileHandler is ever closed or altered.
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


def test_get_balance_before_date_opening_balance(test_db_setup):
    """When no transactions exist, balance before date is the account's opening balance."""
    bal = get_balance_before_date(account_id=2, trans_date="2008-04-15")
    assert bal == 1000.0


def test_get_balance_before_date_with_prior_transactions(test_db_setup):
    """When prior transactions exist, get_balance_before_date returns the most recent balance."""
    with closing(sqlite3.connect(test_db_setup)) as conn, conn:
        conn.execute(
            """
            INSERT INTO bank_transactions (trans_id, account_id, value_date, trans_date, withdrawal_amount, deposit_amount, balance_after, entry_type)
            VALUES (1, 2, '2008-04-05', '2008-04-05', 0.0, 500.0, 1500.0, 'INCOME')
            """
        )
        conn.execute(
            """
            INSERT INTO bank_transactions (trans_id, account_id, value_date, trans_date, withdrawal_amount, deposit_amount, balance_after, entry_type)
            VALUES (2, 2, '2008-04-20', '2008-04-20', 200.0, 0.0, 1300.0, 'EXPENSE')
            """
        )

    # Before 2008-04-01 -> opening balance
    assert get_balance_before_date(2, "2008-04-01") == 1000.0

    # On 2008-04-10 (intermediate between 05 and 20) -> 1500.0
    assert get_balance_before_date(2, "2008-04-10") == 1500.0

    # On 2008-04-25 (after 20) -> 1300.0
    assert get_balance_before_date(2, "2008-04-25") == 1300.0


def test_add_transaction_intermediate_date_adjusts_downstream(test_db_setup):
    """Adding a transaction on an intermediate date adjusts all following balances for that account."""
    # Existing transactions on 2008-04-05 and 2008-06-10
    with closing(sqlite3.connect(test_db_setup)) as conn, conn:
        conn.execute(
            """
            INSERT INTO bank_transactions (trans_id, account_id, value_date, trans_date, withdrawal_amount, deposit_amount, balance_after, entry_type)
            VALUES (1, 2, '2008-04-05', '2008-04-05', 0.0, 2000.0, 3000.0, 'INCOME')
            """
        )
        conn.execute(
            """
            INSERT INTO bank_transactions (trans_id, account_id, value_date, trans_date, withdrawal_amount, deposit_amount, balance_after, entry_type)
            VALUES (2, 2, '2008-06-10', '2008-06-10', 500.0, 0.0, 2500.0, 'EXPENSE')
            """
        )

    # Now an intermediate transaction is entered on 2008-05-15 (deposit 1000 into Petty Cash)
    tx_data = {
        "account_id": 2,
        "serial_no": 3,
        "value_date": "2008-05-15",
        "trans_date": "2008-05-15",
        "withdrawal_amount": 0.0,
        "deposit_amount": 1000.0,
        "balance_after": 4000.0,  # 3000 + 1000
        "bank_desc": "Cash from Bank of Baroda",
        "entry_type": "TRANSFER",
    }
    new_id = add_bank_transaction_v2(tx_data)
    assert tx_data.get("downstream_adjusted") == 1

    # Verify balances in DB:
    with closing(sqlite3.connect(test_db_setup)) as conn:
        cur = conn.cursor()
        # Row 1 (2008-04-05) should be unchanged at 3000.0
        cur.execute("SELECT balance_after FROM bank_transactions WHERE trans_id = 1")
        assert cur.fetchone()[0] == 3000.0

        # Row new_id (2008-05-15) should be 4000.0
        cur.execute("SELECT balance_after FROM bank_transactions WHERE trans_id = ?", (new_id,))
        assert cur.fetchone()[0] == 4000.0

        # Row 2 (2008-06-10) should have been adjusted by +1000.0 -> 2500 + 1000 = 3500.0
        cur.execute("SELECT balance_after FROM bank_transactions WHERE trans_id = 2")
        assert cur.fetchone()[0] == 3500.0


def test_intermediate_transaction_does_not_affect_other_accounts(test_db_setup):
    """Downstream adjustment is strictly scoped to the same account_id."""
    with closing(sqlite3.connect(test_db_setup)) as conn, conn:
        # Account 1 has transaction on 2008-06-01
        conn.execute(
            """
            INSERT INTO bank_transactions (trans_id, account_id, value_date, trans_date, withdrawal_amount, deposit_amount, balance_after, entry_type)
            VALUES (10, 1, '2008-06-01', '2008-06-01', 0.0, 5000.0, 15000.0, 'INCOME')
            """
        )
        # Account 2 has transaction on 2008-06-01
        conn.execute(
            """
            INSERT INTO bank_transactions (trans_id, account_id, value_date, trans_date, withdrawal_amount, deposit_amount, balance_after, entry_type)
            VALUES (20, 2, '2008-06-01', '2008-06-01', 0.0, 500.0, 1500.0, 'INCOME')
            """
        )

    # Enter intermediate transaction on 2008-05-01 for Account 2
    tx_data = {
        "account_id": 2,
        "value_date": "2008-05-01",
        "trans_date": "2008-05-01",
        "withdrawal_amount": 200.0,
        "deposit_amount": 0.0,
        "balance_after": 800.0,
        "entry_type": "EXPENSE",
    }
    add_bank_transaction_v2(tx_data)

    with closing(sqlite3.connect(test_db_setup)) as conn:
        cur = conn.cursor()
        # Account 1 row should be completely untouched!
        cur.execute("SELECT balance_after FROM bank_transactions WHERE trans_id = 10")
        assert cur.fetchone()[0] == 15000.0

        # Account 2 row on 2008-06-01 should be adjusted by -200 -> 1500 - 200 = 1300.0
        cur.execute("SELECT balance_after FROM bank_transactions WHERE trans_id = 20")
        assert cur.fetchone()[0] == 1300.0


def test_recalculate_account_balances(test_db_setup):
    """recalculate_account_balances fixes out-of-order or broken running balances."""
    # Opening balance of Account 2 is 1000.0
    with closing(sqlite3.connect(test_db_setup)) as conn, conn:
        # Row 1: +500 -> expected 1500.0, but stored as 9999.0 (corrupted)
        conn.execute(
            """
            INSERT INTO bank_transactions (trans_id, account_id, value_date, trans_date, withdrawal_amount, deposit_amount, balance_after, entry_type)
            VALUES (1, 2, '2008-04-10', '2008-04-10', 0.0, 500.0, 9999.0, 'INCOME')
            """
        )
        # Row 2: -200 -> expected 1300.0, stored as 8888.0
        conn.execute(
            """
            INSERT INTO bank_transactions (trans_id, account_id, value_date, trans_date, withdrawal_amount, deposit_amount, balance_after, entry_type)
            VALUES (2, 2, '2008-05-10', '2008-05-10', 200.0, 0.0, 8888.0, 'EXPENSE')
            """
        )

    res = recalculate_account_balances(2)
    assert res["account_id"] == 2
    assert res["total_rows"] == 2
    assert res["rows_updated"] == 2
    assert res["opening_balance"] == 1000.0
    assert res["final_balance"] == 1300.0

    with closing(sqlite3.connect(test_db_setup)) as conn:
        cur = conn.cursor()
        cur.execute("SELECT trans_id, balance_after FROM bank_transactions WHERE account_id = 2 ORDER BY trans_id")
        rows = cur.fetchall()
        assert rows == [(1, 1500.0), (2, 1300.0)]
