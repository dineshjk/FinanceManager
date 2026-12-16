# -*- coding: utf-8 -*-
# tests/test_mf_ins_transaction_persistence.py
"""
Persistence and Atomicity Tests for Standalone and Bank-Linked MF/INS Rows.

Every test builds the production BankMan schema in a pytest temporary directory;
none of these tests connect to the user's financial databases.

Key Scenarios Tested:
    • Standalone `db_add_mf_transaction` / `db_add_ins_transaction` persistence,
      FK rejection, and commit-failure rollback.
    • Linked `add_bank_transaction_v2` persistence and trigger-failure rollback across
      `bank_transactions` and MF/INS subledger tables.
"""

from contextlib import closing, contextmanager
import logging
import os
from pathlib import Path
import sqlite3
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
    import BankMan.bank_db_utils as bank_db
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
    monkeypatch.setattr(bank_db, "BANK_DB_PATH", bank_str)
    monkeypatch.setattr(bank_db, "STOCK_DB_PATH", stock_str)
    monkeypatch.setattr(bank_schema, "BANK_DB_PATH", bank_str)


@pytest.fixture(autouse=True)
def bank_db_path(tmp_path: Path, monkeypatch):
    """Initialize the complete production schema at an isolated temporary path."""
    db_path = tmp_path / "mybanks_test.db"
    unused_stock_db = tmp_path / "unused_stocks.db"
    temp_log_path = tmp_path / "test_mf_ins_transaction_persistence.log"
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
        _redirect_bank_paths(db_path, unused_stock_db, monkeypatch)

        assert not db_path.exists()
        created, message = bank_schema.create_bankman_database()
        assert created, message
        assert db_path.exists()

        # Seed valid rows through the production schema's foreign keys and checks.
        with closing(sqlite3.connect(db_path)) as conn, conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("INSERT INTO banks (name) VALUES (?)", ("Test Bank",))
            conn.execute(
                """INSERT INTO accounts (b_id, open_dt, ac_number, type)
                   VALUES (1, '2020-01-01', 'TEST-001', 'SAVINGS')"""
            )
            conn.execute(
                """INSERT INTO mf_master
                   (account_id, amc_name, folio_number, scheme_name)
                   VALUES (1, 'Test AMC', 'FOLIO-001', 'Test Scheme')"""
            )
            conn.execute(
                """INSERT INTO ins_master
                   (account_id, company_name, ins_category, policy_number,
                    plan_name, proposer_name, assured_item, premium_amount, start_dt)
                   VALUES (1, 'Test Insurer', 'LIFE_TERM', 'POLICY-001',
                           'Test Plan', 'Test Proposer', 'Test Assured',
                           1000.0, '2020-01-01')"""
            )

        yield db_path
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


def _standalone_data(kind, *, master_id=1, account_id=1):
    """Build a synthetic standalone MF or INS transaction payload dictionary."""
    if kind == "MF":
        return {
            "mf_master_id": master_id,
            "account_id": account_id,
            "mf_trans_dt": "2026-01-15",
            "mf_description": "Standalone MF purchase",
            "mf_purchase": 1250.0,
            "mf_redemption": 0.0,
            "units": 10.0,
            "nav": 125.0,
        }
    return {
        "ins_master_id": master_id,
        "account_id": account_id,
        "ins_trans_dt": "2026-01-15",
        "ins_description": "Standalone Insurance premium",
        "premium_paid": 1000.0,
        "payout_received": 0.0,
    }


@pytest.mark.parametrize("kind", ["MF", "INS"])
def test_standalone_transaction_id_is_persisted_after_reopen(bank_db_path, kind):
    """Verify standalone MF/INS transaction inserts persist across fresh DB connections."""
    data = _standalone_data(kind)
    add = (
        bank_db.db_add_mf_transaction
        if kind == "MF"
        else bank_db.db_add_ins_transaction
    )
    id_column = "mf_trans_id" if kind == "MF" else "ins_trans_id"
    table = "mf_transactions" if kind == "MF" else "ins_transactions"

    transaction_id = add(data)

    # A fresh connection proves the transaction survived the helper's close.
    with closing(sqlite3.connect(bank_db_path)) as conn:
        row = conn.execute(
            f"SELECT {id_column}, account_id FROM {table} WHERE {id_column} = ?",
            (transaction_id,),
        ).fetchone()
    assert row == (transaction_id, 1)


@pytest.mark.parametrize("kind", ["MF", "INS"])
def test_failed_standalone_insert_leaves_no_row(bank_db_path, kind):
    """Verify invalid FK master/account IDs raise IntegrityError and leave no partial rows."""
    add = (
        bank_db.db_add_mf_transaction
        if kind == "MF"
        else bank_db.db_add_ins_transaction
    )
    table = "mf_transactions" if kind == "MF" else "ins_transactions"

    # The actual production foreign keys reject this missing master and account.
    with pytest.raises(sqlite3.IntegrityError):
        add(_standalone_data(kind, master_id=9999, account_id=9999))

    with closing(sqlite3.connect(bank_db_path)) as conn:
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


@pytest.mark.parametrize("kind", ["MF", "INS"])
def test_standalone_commit_failure_rolls_back_and_propagates(
    bank_db_path, kind, monkeypatch
):
    """Verify commit failure triggers rollback, propagates the error, and leaves zero rows."""
    table = "mf_transactions" if kind == "MF" else "ins_transactions"
    add = (
        bank_db.db_add_mf_transaction
        if kind == "MF"
        else bank_db.db_add_ins_transaction
    )
    failure = RuntimeError("simulated commit failure")
    calls = {"commit": 0, "rollback": 0}

    class CommitFailingConnection:
        def __init__(self, connection):
            self._connection = connection

        def cursor(self):
            return self._connection.cursor()

        def commit(self):
            calls["commit"] += 1
            raise failure

        def rollback(self):
            calls["rollback"] += 1
            self._connection.rollback()

    @contextmanager
    def connection_with_failed_commit(db_path):
        assert str(db_path) == str(bank_db_path)
        connection = sqlite3.connect(db_path)
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield CommitFailingConnection(connection)
        finally:
            connection.close()

    monkeypatch.setattr(bank_db, "get_db_connection", connection_with_failed_commit)

    with pytest.raises(RuntimeError, match="simulated commit failure"):
        add(_standalone_data(kind))

    assert calls == {"commit": 1, "rollback": 1}
    with closing(sqlite3.connect(bank_db_path)) as conn:
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


@pytest.mark.parametrize(
    ("kind", "table", "id_column"),
    [
        ("MF", "mf_transactions", "mf_trans_id"),
        ("INS", "ins_transactions", "ins_trans_id"),
    ],
)
def test_linked_transaction_persists_subledger_and_bank_rows(
    bank_db_path, kind, table, id_column
):
    """Verify bank-linked MF/INS transactions persist both `bank_transactions` and subledger rows."""
    bank_id = bank_db.add_bank_transaction_v2(
        {
            "account_id": 1,
            "serial_no": 1,
            "value_date": "2026-01-15",
            "trans_date": "2026-01-15",
            "bank_desc": f"Linked {kind} transaction",
            "user_desc": f"Linked {kind} transaction",
            "withdrawal_amount": 100.0,
            "deposit_amount": 0.0,
            "balance_after": 900.0,
            "module_type": kind,
            "master_id": 1,
            "entry_type": "EXPENSE",
        }
    )

    with closing(sqlite3.connect(bank_db_path)) as conn:
        bank_row = conn.execute(
            "SELECT module_type, module_ref_id FROM bank_transactions "
            "WHERE trans_id = ?",
            (bank_id,),
        ).fetchone()
        subledger_row = conn.execute(
            f"SELECT {id_column}, account_id FROM {table} WHERE {id_column} = ?",
            (bank_row[1],),
        ).fetchone()

    assert bank_row[0] == kind
    assert bank_row[1] is not None
    assert subledger_row == (bank_row[1], 1)


@pytest.mark.parametrize(
    ("kind", "table"),
    [("MF", "mf_transactions"), ("INS", "ins_transactions")],
)
def test_linked_insert_failure_rolls_back_subledger_row(bank_db_path, kind, table):
    """Verify a trigger failure on `bank_transactions` rolls back the linked MF/INS row."""
    with closing(sqlite3.connect(bank_db_path)) as conn, conn:
        conn.execute(
            """CREATE TRIGGER reject_test_bank_transaction
               BEFORE INSERT ON bank_transactions
               BEGIN
                   SELECT RAISE(ABORT, 'forced test failure');
               END"""
        )

    with pytest.raises(sqlite3.IntegrityError, match="forced test failure"):
        bank_db.add_bank_transaction_v2(
            {
                "account_id": 1,
                "serial_no": 1,
                "value_date": "2026-01-15",
                "trans_date": "2026-01-15",
                "bank_desc": f"Linked {kind} transaction",
                "user_desc": f"Linked {kind} transaction",
                "withdrawal_amount": 100.0,
                "deposit_amount": 0.0,
                "balance_after": 900.0,
                "module_type": kind,
                "master_id": 1,
                "entry_type": "EXPENSE",
            }
        )

    # Reopen to verify the subledger insert did not escape the failed transaction.
    with closing(sqlite3.connect(bank_db_path)) as conn:
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM bank_transactions").fetchone()[0] == 0
