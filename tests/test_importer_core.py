# -*- coding: utf-8 -*-
# tests/test_importer_core.py
"""
Unit Tests for Core Transaction Importer Behavior (`StockMan.trade_from_file`).

This test suite verifies `StockMan.trade_from_file.import_transaction` on a minimal
SQLite schema (`contracts`, `transactions`, `exchange_orders`), testing foreign-key
pragma enforcement, input validation rollbacks, idempotent replay updates, and
exchange-order quantity checks.

Key Scenarios Tested:
    • Enabling `PRAGMA foreign_keys = ON` and inserting linked contract, transaction,
      and exchange-order rows.
    • Rejecting invalid calendar dates and mismatched exchange-order quantities with rollback.
    • Updating existing transaction and exchange-order rows on replay.
"""

import builtins
import importlib
import logging
import os
from pathlib import Path
import socket
import sqlite3
import sys
from urllib.parse import unquote

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_LIVE_LOG_DIR = (_REPO_ROOT / "log").resolve()
_LIVE_LOG_TARGET = os.path.normcase(str((_LIVE_LOG_DIR / "stock_portfolio.log").resolve()))
_PROTECTED_ROOTS = (
    (_REPO_ROOT / "data").resolve(),
    (_REPO_ROOT / "docs").resolve(),
    _LIVE_LOG_DIR,
)
_PROTECTED_FILES = ((_REPO_ROOT / "api_key.txt").resolve(),)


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


def _is_protected_path(resolved: Path) -> bool:
    return resolved in _PROTECTED_FILES or any(
        resolved.is_relative_to(root) for root in _PROTECTED_ROOTS
    )


_import_root_logger = logging.getLogger()
_orig_import_handlers = list(_import_root_logger.handlers)
_orig_import_level = _import_root_logger.level
_import_null_handler: logging.NullHandler | None = None
_import_stockman_logger = logging.getLogger("StockMan")
_orig_import_stockman_handlers = list(_import_stockman_logger.handlers)
_orig_import_basic_config = logging.basicConfig
_orig_import_makedirs = os.makedirs
_orig_import_open = builtins.open
_orig_import_connect = sqlite3.connect
_pre_import_getaddrinfo = socket.getaddrinfo
_existing_network_utils = sys.modules.get("Shared.network_utils")
_pre_import_had_ipv4_flag = (
    hasattr(_existing_network_utils, "_IPV4_PRIORITY_INSTALLED")
    if _existing_network_utils is not None
    else False
)
_pre_import_ipv4_flag = (
    getattr(_existing_network_utils, "_IPV4_PRIORITY_INSTALLED", None)
    if _existing_network_utils is not None
    else None
)


def _guarded_import_makedirs(name, mode=0o777, exist_ok=False):
    resolved = Path(os.fsdecode(os.fspath(name))).resolve()
    if resolved == _LIVE_LOG_DIR and exist_ok:
        return None
    if _is_protected_path(resolved):
        raise AssertionError(f"Refusing protected directory creation during import: {resolved}")
    return _orig_import_makedirs(name, mode=mode, exist_ok=exist_ok)


def _guarded_import_open(file, *args, **kwargs):
    if isinstance(file, (str, bytes, os.PathLike)):
        resolved = Path(os.fsdecode(os.fspath(file))).resolve()
        if _is_protected_path(resolved):
            raise AssertionError(f"Refusing protected file access during import: {resolved}")
    return _orig_import_open(file, *args, **kwargs)


def _guarded_import_connect(database, *args, **kwargs):
    raise AssertionError(f"Refusing SQLite connection during import: {database!r}")


def _guarded_import_basic_config(**kwargs):
    filename = kwargs.get("filename")
    if filename:
        resolved = Path(os.fsdecode(os.fspath(filename))).resolve()
        if _is_protected_path(resolved) or os.path.normcase(str(resolved)) == _LIVE_LOG_TARGET:
            safe_kwargs = {k: v for k, v in kwargs.items() if k not in ("filename", "filemode")}
            if (
                not _import_root_logger.handlers
                and "handlers" not in safe_kwargs
                and "stream" not in safe_kwargs
            ):
                safe_kwargs["handlers"] = [logging.NullHandler()]
            return _orig_import_basic_config(**safe_kwargs)
    return _orig_import_basic_config(**kwargs)


try:
    _import_root_logger.handlers[:] = [
        h for h in _import_root_logger.handlers if not _is_live_portfolio_log_handler(h)
    ]
    _import_stockman_logger.handlers[:] = [
        h for h in _import_stockman_logger.handlers if not _is_live_portfolio_log_handler(h)
    ]
    if not _import_root_logger.handlers:
        _import_null_handler = logging.NullHandler()
        _import_root_logger.addHandler(_import_null_handler)

    logging.basicConfig = _guarded_import_basic_config
    os.makedirs = _guarded_import_makedirs
    builtins.open = _guarded_import_open
    sqlite3.connect = _guarded_import_connect

    _trade_from_file = importlib.import_module("StockMan.trade_from_file")
finally:
    logging.basicConfig = _orig_import_basic_config
    os.makedirs = _orig_import_makedirs
    builtins.open = _orig_import_open
    sqlite3.connect = _orig_import_connect
    if _import_null_handler is not None:
        _import_root_logger.removeHandler(_import_null_handler)
    _import_root_logger.handlers[:] = _orig_import_handlers
    _import_root_logger.setLevel(_orig_import_level)
    _import_stockman_logger.handlers[:] = _orig_import_stockman_handlers
    socket.getaddrinfo = _pre_import_getaddrinfo
    _imported_network_utils = sys.modules.get("Shared.network_utils")
    if _existing_network_utils is not None:
        if _pre_import_had_ipv4_flag:
            _existing_network_utils._IPV4_PRIORITY_INSTALLED = _pre_import_ipv4_flag
        elif hasattr(_existing_network_utils, "_IPV4_PRIORITY_INSTALLED"):
            delattr(_existing_network_utils, "_IPV4_PRIORITY_INSTALLED")
    elif _imported_network_utils is not None and hasattr(
        _imported_network_utils, "_IPV4_PRIORITY_INSTALLED"
    ):
        # Match restored unpatched socket.getaddrinfo when network_utils was newly loaded.
        _imported_network_utils._IPV4_PRIORITY_INSTALLED = False

import_transaction = _trade_from_file.import_transaction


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


def _resolve_sqlite_target(database) -> Path:
    """Resolve a SQLite path or local `file:` URI into an absolute `Path`, rejecting memory DBs."""
    if isinstance(database, bytes):
        db_str = os.fsdecode(database)
    elif isinstance(database, os.PathLike):
        raw_path = os.fspath(database)
        db_str = os.fsdecode(raw_path) if isinstance(raw_path, bytes) else raw_path
    else:
        db_str = str(database)
    assert db_str != "" and db_str != ":memory:" and not db_str.startswith("file::memory:"), (
        f"Refusing non-tmp_path SQLite connection: {database!r}"
    )
    if db_str.startswith("file:"):
        raw_uri_path = unquote(db_str.removeprefix("file:").split("?", 1)[0])
        if raw_uri_path.startswith("/") and len(raw_uri_path) > 2 and raw_uri_path[2] == ":":
            raw_uri_path = raw_uri_path[1:]
        assert raw_uri_path and raw_uri_path != ":memory:", (
            f"Refusing non-tmp_path SQLite URI: {database!r}"
        )
        return Path(raw_uri_path).resolve()
    return Path(db_str).resolve()


@pytest.fixture(autouse=True)
def isolated_importer_core_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate DB paths, logging, protected files/dirs, and sockets per test."""
    tmp_root = tmp_path.resolve()
    temp_log_path = tmp_path / "test_importer_core.log"
    temp_db_path = tmp_path / "unused_mystocks_guard.db"
    temp_legacy_db_path = tmp_path / "unused_mystocks_old_guard.db"
    temp_backup_dir = tmp_path / "Backup"

    root_logger = logging.getLogger()
    orig_root_level = root_logger.level
    saved_logger_handlers: list[tuple[logging.Logger, list[logging.Handler]]] = []
    temp_file_handler: logging.FileHandler | None = None
    opened_conns: list[sqlite3.Connection] = []

    orig_open = builtins.open
    orig_connect = sqlite3.connect
    orig_makedirs = os.makedirs
    orig_getaddrinfo = socket.getaddrinfo
    shared_globals = sys.modules.get("Shared.globals")
    db_setup = sys.modules.get("StockMan.stock_database_setup")
    network_utils = sys.modules.get("Shared.network_utils")
    had_ipv4_flag = (
        hasattr(network_utils, "_IPV4_PRIORITY_INSTALLED")
        if network_utils is not None
        else False
    )
    orig_ipv4_flag = (
        getattr(network_utils, "_IPV4_PRIORITY_INSTALLED", None)
        if network_utils is not None
        else None
    )

    def _guarded_open(file, *args, **kwargs):
        if isinstance(file, (str, bytes, os.PathLike)):
            resolved = Path(os.fsdecode(os.fspath(file))).resolve()
            if not resolved.is_relative_to(tmp_root) and _is_protected_path(resolved):
                raise AssertionError(f"Refusing live project file access: {resolved}")
        return orig_open(file, *args, **kwargs)

    def _guarded_connect(database, *args, **kwargs):
        resolved = _resolve_sqlite_target(database)
        assert resolved.is_relative_to(tmp_root) and not _is_protected_path(resolved), (
            f"Refusing non-temporary SQLite connection: {resolved}"
        )
        conn = orig_connect(database, *args, **kwargs)
        opened_conns.append(conn)
        return conn

    def _guarded_makedirs(name, mode=0o777, exist_ok=False):
        resolved = Path(os.fsdecode(os.fspath(name))).resolve()
        if not resolved.is_relative_to(tmp_root) and _is_protected_path(resolved):
            raise AssertionError(f"Refusing live directory creation: {resolved}")
        return orig_makedirs(name, mode=mode, exist_ok=exist_ok)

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

        if shared_globals is not None:
            monkeypatch.setattr(shared_globals, "LOG_DIR", str(tmp_path))
            monkeypatch.setattr(shared_globals, "LOG_PATH", str(temp_log_path))
            monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", str(temp_db_path))
        if db_setup is not None and hasattr(db_setup, "DEFAULT_BACKUP_DIR"):
            monkeypatch.setattr(db_setup, "DEFAULT_BACKUP_DIR", str(temp_backup_dir))
        if hasattr(_trade_from_file, "SRC_LEGACY_DB"):
            monkeypatch.setattr(_trade_from_file, "SRC_LEGACY_DB", str(temp_legacy_db_path))
        for mod_name, mod in list(sys.modules.items()):
            if mod is not None and mod_name.startswith("StockMan.") and hasattr(mod, "STOCK_DB_PATH"):
                monkeypatch.setattr(mod, "STOCK_DB_PATH", str(temp_db_path))

        monkeypatch.setattr(builtins, "open", _guarded_open)
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        monkeypatch.setattr(os, "makedirs", _guarded_makedirs)
        monkeypatch.setattr(socket, "getaddrinfo", orig_getaddrinfo)
        if network_utils is not None:
            monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)

        yield
    except BaseException:
        test_failed = True
        raise
    finally:
        socket.getaddrinfo = orig_getaddrinfo
        if network_utils is not None:
            if had_ipv4_flag:
                network_utils._IPV4_PRIORITY_INSTALLED = orig_ipv4_flag
            elif hasattr(network_utils, "_IPV4_PRIORITY_INSTALLED"):
                delattr(network_utils, "_IPV4_PRIORITY_INSTALLED")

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


def _create_schema(cur: sqlite3.Cursor) -> None:
    """Create minimal `contracts`, `transactions`, and `exchange_orders` tables for unit tests."""
    # Minimal schema for contracts, transactions, exchange_orders
    cur.execute(
        """
        CREATE TABLE contracts (
            cont_no INTEGER PRIMARY KEY,
            trd_dt TEXT,
            settle_no INTEGER,
            settle_dt TEXT,
            no_of_trades INTEGER
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE transactions (
            id_trd INTEGER PRIMARY KEY AUTOINCREMENT,
            cont_no INTEGER,
            trd_dt TEXT,
            company_name TEXT,
            trade_type_trd TEXT,
            id_stk INTEGER,
            qty_trd INTEGER,
            wap_unit_trd REAL,
            brok_unit_trd REAL,
            net_amt_trd REAL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE exchange_orders (
            id_eo INTEGER PRIMARY KEY AUTOINCREMENT,
            id_trd INTEGER,
            ord_no INTEGER,
            ord_dt TEXT,
            trd_no INTEGER,
            qty_eo INTEGER,
            rate_eo REAL,
            brok_unit_eo REAL,
            net_rate_eo REAL,
            net_total_eo REAL
        )
        """
    )


def test_import_transaction_commits_and_fk_and_lastrowid(tmp_path):
    """Verify `import_transaction` enables foreign keys and links `exchange_orders.id_trd`."""
    db_file = tmp_path / "test.db"
    conn = sqlite3.connect(str(db_file))

    try:
        cur = conn.cursor()
        _create_schema(cur)

        # Prepare a transaction dict with a single exchange_order
        tx = {
            "cont_no": 123,
            "trd_dt": "2025-01-01",
            "company_name": "UNITTEST CO",
            "trade_type_trd": "BUY",
            "id_stk": 1,
            "qty_trd": 100,
            "wap_unit_trd": 50.0,
            "brok_unit_trd": 5.0,
            "net_amt_trd": 5000.0,
            "exchange_orders": [
                {
                    "ord_no": 1,
                    "ord_dt": "2025-01-01",
                    "trd_no": 1,
                    "qty_eo": 100,
                    "rate_eo": 50.0,
                    "brok_unit_eo": 5.0,
                    "net_rate_eo": 50.0,
                    "net_total_eo": 5000.0,
                }
            ],
        }

        # Ensure foreign_keys is off initially for the test; import_transaction
        # should set PRAGMA foreign_keys = ON on the provided connection
        cur.execute("PRAGMA foreign_keys = OFF")
        cur.execute("PRAGMA foreign_keys")
        before = cur.fetchone()[0]
        assert before == 0

        ok = import_transaction(conn, tx)
        assert ok is True

        # After import_transaction runs on this connection, PRAGMA should be ON
        cur.execute("PRAGMA foreign_keys")
        after = cur.fetchone()[0]
        assert after == 1

        # Check that a transaction was inserted
        cur.execute("SELECT id_trd, cont_no, company_name FROM transactions")
        tr = cur.fetchone()
        assert tr is not None
        id_trd = tr[0]
        assert tr[1] == 123
        assert tr[2] == "UNITTEST CO"

        # Check exchange_orders reference the inserted transaction
        cur.execute(
            "SELECT id_trd FROM exchange_orders WHERE id_trd = ?", (id_trd,)
        )
        eo = cur.fetchone()
        assert eo is not None
        assert eo[0] == id_trd

    finally:
        conn.close()


def test_import_transaction_rejects_invalid_payload_and_rolls_back(tmp_path):
    """Verify an invalid `trd_dt` fails validation and rolls back contract/transaction inserts."""
    db_file = tmp_path / "test_invalid.db"
    conn = sqlite3.connect(str(db_file))

    try:
        cur = conn.cursor()
        _create_schema(cur)

        ok = import_transaction(
            conn,
            {
                "cont_no": 123,
                "trd_dt": "2025-02-30",
                "company_name": "UNITTEST CO",
                "trade_type_trd": "BUY",
                "id_stk": 1,
                "qty_trd": 100,
                "exchange_orders": [],
            },
        )

        assert ok is False
        cur.execute("SELECT COUNT(*) FROM transactions")
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT COUNT(*) FROM contracts")
        assert cur.fetchone()[0] == 0
    finally:
        conn.close()


def test_import_transaction_replay_updates_existing_rows(tmp_path):
    """Verify replaying `import_transaction` updates existing transaction and order rows in place."""
    db_file = tmp_path / "test_replay.db"
    conn = sqlite3.connect(str(db_file))

    try:
        cur = conn.cursor()
        _create_schema(cur)

        original_tx = {
            "cont_no": 123,
            "trd_dt": "2025-01-01",
            "company_name": "UNITTEST CO",
            "trade_type_trd": "BUY",
            "id_stk": 1,
            "qty_trd": 100,
            "wap_unit_trd": 50.0,
            "brok_unit_trd": 5.0,
            "net_amt_trd": 5000.0,
            "exchange_orders": [
                {
                    "ord_no": 1,
                    "ord_dt": "2025-01-01",
                    "trd_no": 1,
                    "qty_eo": 100,
                    "rate_eo": 50.0,
                    "brok_unit_eo": 5.0,
                    "net_rate_eo": 50.0,
                    "net_total_eo": 5000.0,
                }
            ],
        }
        replay_tx = {
            **original_tx,
            "qty_trd": 120,
            "wap_unit_trd": 55.0,
            "net_amt_trd": 6600.0,
            "exchange_orders": [
                {
                    "ord_no": 1,
                    "ord_dt": "2025-01-01",
                    "trd_no": 2,
                    "qty_eo": 120,
                    "rate_eo": 55.0,
                    "brok_unit_eo": 6.0,
                    "net_rate_eo": 55.0,
                    "net_total_eo": 6600.0,
                }
            ],
        }

        assert import_transaction(conn, original_tx) is True
        assert import_transaction(conn, replay_tx) is True

        cur.execute("SELECT COUNT(*) FROM transactions")
        assert cur.fetchone()[0] == 1

        cur.execute(
            "SELECT qty_trd, wap_unit_trd, net_amt_trd FROM transactions"
        )
        transaction_row = cur.fetchone()
        assert transaction_row == (120, 55.0, 6600.0)

        cur.execute("SELECT COUNT(*) FROM exchange_orders")
        assert cur.fetchone()[0] == 1

        cur.execute(
            "SELECT trd_no, qty_eo, rate_eo, net_total_eo FROM exchange_orders"
        )
        order_row = cur.fetchone()
        assert order_row == (2, 120, 55.0, 6600.0)
    finally:
        conn.close()


def test_import_transaction_rejects_exchange_order_qty_mismatch(tmp_path):
    """Verify mismatched `exchange_orders` quantities abort import and leave tables empty."""
    db_file = tmp_path / "test_qty_mismatch.db"
    conn = sqlite3.connect(str(db_file))

    try:
        cur = conn.cursor()
        _create_schema(cur)

        ok = import_transaction(
            conn,
            {
                "cont_no": 123,
                "trd_dt": "2025-01-01",
                "company_name": "UNITTEST CO",
                "trade_type_trd": "BUY",
                "id_stk": 1,
                "qty_trd": 100,
                "exchange_orders": [
                    {
                        "ord_no": 1,
                        "ord_dt": "2025-01-01",
                        "trd_no": 1,
                        "qty_eo": 60,
                        "rate_eo": 50.0,
                    },
                    {
                        "ord_no": 2,
                        "ord_dt": "2025-01-01",
                        "trd_no": 2,
                        "qty_eo": 30,
                        "rate_eo": 50.0,
                    },
                ],
            },
        )

        assert ok is False
        cur.execute("SELECT COUNT(*) FROM contracts")
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT COUNT(*) FROM transactions")
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT COUNT(*) FROM exchange_orders")
        assert cur.fetchone()[0] == 0
    finally:
        conn.close()
