# -*- coding: utf-8 -*-
# tests/test_import_transaction.py
"""
Integration Tests for `StockMan.trade_from_file.import_transaction`.

This test suite verifies transaction commit persistence and foreign-key enforcement
in `StockMan.trade_from_file.import_transaction` against an isolated temporary
StockMan SQLite database.

Key Scenarios Tested:
    • Importing a valid contract, transaction, and exchange order commits cleanly.
    • Importing a transaction with a nonexistent `id_stk` fails FK validation and
      rolls back without leaving orphan contract rows.
"""

import builtins
from contextlib import closing
import importlib
import io
import logging
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from urllib.parse import unquote, urlsplit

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
    return (
        resolved in _PROTECTED_FILES
        or any(resolved.is_relative_to(root) for root in _PROTECTED_ROOTS)
        or (
            resolved.parent == _REPO_ROOT.resolve()
            and resolved.name.startswith("Pick_of_the_day_")
        )
    )


def _assert_permitted_open_path(
    file, *, allowed_roots: tuple[Path, ...] = (), stage: str = "import"
) -> None:
    if isinstance(file, (str, bytes, os.PathLike)):
        resolved = Path(os.fsdecode(os.fspath(file))).resolve()
        if (
            not any(resolved.is_relative_to(root) for root in allowed_roots)
        ) and _is_protected_path(resolved):
            raise AssertionError(f"Refusing protected file access during {stage}: {resolved}")


_import_root_logger = logging.getLogger()
_orig_import_sys_path = list(sys.path)
_import_logger_names = (
    "StockMan",
    "StockMan.Network",
    "StockMan.DriveSync",
    "StockMan.AI",
    "FinanceManagerUI",
    "Shared.modal_utils",
    "Shared.window_manager",
)
_import_saved_loggers: list[tuple[logging.Logger, list[logging.Handler], int, bool]] = []
_seen_import_loggers: set[int] = set()
for _lobj in (
    [_import_root_logger]
    + [
        _cand
        for _cand in logging.Logger.manager.loggerDict.values()
        if isinstance(_cand, logging.Logger)
    ]
    + [logging.getLogger(_lname) for _lname in _import_logger_names]
):
    if id(_lobj) not in _seen_import_loggers:
        _seen_import_loggers.add(id(_lobj))
        _import_saved_loggers.append(
            (_lobj, list(_lobj.handlers), _lobj.level, _lobj.propagate)
        )
_import_saved_logger_ids = set(_seen_import_loggers)

_import_null_handler: logging.NullHandler | None = None
_orig_import_basic_config = logging.basicConfig
_orig_import_makedirs = os.makedirs
_orig_import_open = builtins.open
_orig_import_io_open = io.open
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
    _assert_permitted_open_path(file, stage="import")
    return _orig_import_open(file, *args, **kwargs)


def _guarded_import_io_open(file, *args, **kwargs):
    _assert_permitted_open_path(file, stage="import")
    return _orig_import_io_open(file, *args, **kwargs)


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
    for _lobj, _, _, _ in _import_saved_loggers:
        _lobj.handlers[:] = [
            h for h in _lobj.handlers if not _is_live_portfolio_log_handler(h)
        ]
    if not _import_root_logger.handlers:
        _import_null_handler = logging.NullHandler()
        _import_root_logger.addHandler(_import_null_handler)

    logging.basicConfig = _guarded_import_basic_config
    os.makedirs = _guarded_import_makedirs
    builtins.open = _guarded_import_open
    io.open = _guarded_import_io_open
    sqlite3.connect = _guarded_import_connect

    # StockMan.stock_database_setup and StockMan.trade_from_file also trigger
    # StockMan/__init__.py eager imports under these collection-time guards.
    shared_globals = importlib.import_module("Shared.globals")
    db_setup = importlib.import_module("StockMan.stock_database_setup")
    trade_from_file = importlib.import_module("StockMan.trade_from_file")
finally:
    logging.basicConfig = _orig_import_basic_config
    os.makedirs = _orig_import_makedirs
    builtins.open = _orig_import_open
    io.open = _orig_import_io_open
    sqlite3.connect = _orig_import_connect
    if _import_null_handler is not None:
        _import_root_logger.removeHandler(_import_null_handler)
    for _lobj, _orig_h, _orig_lvl, _orig_prop in _import_saved_loggers:
        _lobj.handlers[:] = _orig_h
        _lobj.setLevel(_orig_lvl)
        _lobj.propagate = _orig_prop
    for _cand in list(logging.Logger.manager.loggerDict.values()):
        if isinstance(_cand, logging.Logger) and id(_cand) not in _import_saved_logger_ids:
            _cand.handlers.clear()
    sys.path[:] = _orig_import_sys_path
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
        _imported_network_utils._IPV4_PRIORITY_INSTALLED = False

STOCK_DB_PATH = shared_globals.STOCK_DB_PATH
import_transaction = trade_from_file.import_transaction


def _resolve_sqlite_target(database) -> Path:
    """Resolve a SQLite path or local `file:` URI into an absolute `Path`, rejecting memory DBs."""
    if isinstance(database, bytes):
        db_str = os.fsdecode(database)
    elif isinstance(database, os.PathLike):
        raw_path = os.fspath(database)
        db_str = os.fsdecode(raw_path) if isinstance(raw_path, bytes) else raw_path
    else:
        db_str = str(database)
    if db_str == "" or db_str == ":memory:" or db_str.startswith("file::memory:"):
        raise AssertionError(f"Unexpected in-memory or empty DB connection: {database!r}")
    if db_str.startswith("file:"):
        parsed = urlsplit(db_str)
        raw_path = unquote(parsed.path or "")
        query_lower = parsed.query.lower()
        if not raw_path or raw_path == ":memory:" or "mode=memory" in query_lower:
            raise AssertionError(f"Unexpected in-memory or empty SQLite URI: {database!r}")
        if raw_path.startswith("/") and len(raw_path) > 2 and raw_path[2] == ":":
            raw_path = raw_path[1:]
        return Path(raw_path).resolve()
    return Path(db_str).resolve()


def _is_external_file_handler(
    handler: logging.Handler, allowed_roots: tuple[Path, ...]
) -> bool:
    if isinstance(handler, logging.FileHandler):
        base_file = getattr(handler, "baseFilename", None)
        if base_file:
            try:
                resolved = Path(base_file).resolve()
                return not any(resolved.is_relative_to(root) for root in allowed_roots)
            except Exception:
                return True
        return True
    return False


def _redirect_import_transaction_paths(
    temp_db: Path,
    unused_bank_db: Path,
    temp_backup_dir: Path,
    unused_legacy_db: Path,
    monkeypatch,
) -> None:
    """Redirect all relevant StockMan, BankMan, and module-local path bindings into tmp_path."""
    stock_str = str(temp_db)
    bank_str = str(unused_bank_db)
    backup_str = str(temp_backup_dir)
    legacy_str = str(unused_legacy_db)

    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", stock_str)
    monkeypatch.setattr(shared_globals, "BANK_DB_PATH", bank_str)
    monkeypatch.setattr(db_setup, "STOCK_DB_PATH", stock_str)
    monkeypatch.setattr(db_setup, "DEFAULT_BACKUP_DIR", backup_str)
    monkeypatch.setattr(trade_from_file, "SRC_LEGACY_DB", legacy_str)

    for mod_name, mod in list(sys.modules.items()):
        if mod is not None and (mod_name == "StockMan" or mod_name.startswith("StockMan.")):
            if hasattr(mod, "STOCK_DB_PATH"):
                monkeypatch.setattr(mod, "STOCK_DB_PATH", stock_str)
            if hasattr(mod, "BANK_DB_PATH"):
                monkeypatch.setattr(mod, "BANK_DB_PATH", bank_str)
            if hasattr(mod, "DEFAULT_BACKUP_DIR"):
                monkeypatch.setattr(mod, "DEFAULT_BACKUP_DIR", backup_str)
            if hasattr(mod, "SRC_LEGACY_DB"):
                monkeypatch.setattr(mod, "SRC_LEGACY_DB", legacy_str)

    monkeypatch.setattr(sys.modules[__name__], "STOCK_DB_PATH", stock_str)


@pytest.fixture(autouse=True)
def _isolated_import_transaction_db(tmp_path: Path, monkeypatch):
    """Redirect StockMan DB, backup, logging, filesystem, and socket state into tmp_path."""
    temp_db = tmp_path / "mystocks.db"
    unused_bank_db = tmp_path / "unused_mybanks.db"
    temp_backup_dir = tmp_path / "Backup"
    unused_legacy_db = tmp_path / "unused_mystocks_old.db"
    temp_log_path = tmp_path / "test_import_transaction.log"
    tmp_root = tmp_path.resolve()
    sys_temp_root = Path(tempfile.gettempdir()).resolve()
    allowed_roots = (tmp_root, sys_temp_root)

    root_logger = logging.getLogger()
    saved_logger_state: list[tuple[logging.Logger, list[logging.Handler], int, bool]] = []
    saved_logger_ids: set[int] = set()
    temp_file_handler: logging.FileHandler | None = None
    opened_conns: list[sqlite3.Connection] = []

    orig_open = builtins.open
    orig_io_open = io.open
    orig_makedirs = os.makedirs
    orig_connect = sqlite3.connect
    orig_getaddrinfo = socket.getaddrinfo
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
        _assert_permitted_open_path(file, allowed_roots=allowed_roots, stage="runtime")
        return orig_open(file, *args, **kwargs)

    def _guarded_io_open(file, *args, **kwargs):
        _assert_permitted_open_path(file, allowed_roots=allowed_roots, stage="runtime")
        return orig_io_open(file, *args, **kwargs)

    def _guarded_makedirs(name, mode=0o777, exist_ok=False):
        resolved = Path(os.fsdecode(os.fspath(name))).resolve()
        if (
            not any(resolved.is_relative_to(root) for root in allowed_roots)
            and _is_protected_path(resolved)
        ):
            raise AssertionError(f"Refusing live directory creation: {resolved}")
        return orig_makedirs(name, mode=mode, exist_ok=exist_ok)

    def _guarded_connect(database, *args, **kwargs):
        if isinstance(database, bytes):
            db_str = os.fsdecode(database)
        elif isinstance(database, os.PathLike):
            raw_path = os.fspath(database)
            db_str = os.fsdecode(raw_path) if isinstance(raw_path, bytes) else raw_path
        else:
            db_str = str(database)
        assert db_str != ":memory:" and not db_str.startswith("file::memory:"), (
            f"Unexpected in-memory DB connection: {db_str}"
        )
        resolved = _resolve_sqlite_target(database)
        allowed = (
            any(resolved.is_relative_to(root) for root in allowed_roots)
            and not _is_protected_path(resolved)
        )
        if not allowed:
            raise AssertionError(
                f"Refusing non-temporary DB connection: {resolved}"
            )
        # Retain the existing assertion as a secondary diagnostic.
        # The explicit conditional above is the authoritative safety check.
        assert allowed, (
            f"Refusing non-temporary DB connection: {resolved}"
        )
        conn = orig_connect(database, *args, **kwargs)
        opened_conns.append(conn)
        return conn

    test_failed = False
    try:
        temp_backup_dir.mkdir(parents=True, exist_ok=True)

        orig_formatter = next(
            (
                h.formatter
                for h in root_logger.handlers
                if _is_external_file_handler(h, allowed_roots) and h.formatter is not None
            ),
            logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"),
        )
        temp_file_handler = logging.FileHandler(temp_log_path, encoding="utf-8")
        temp_file_handler.setLevel(logging.DEBUG)
        temp_file_handler.setFormatter(orig_formatter)

        saved_logger_state.append(
            (root_logger, list(root_logger.handlers), root_logger.level, root_logger.propagate)
        )
        saved_logger_ids.add(id(root_logger))
        root_logger.handlers[:] = [
            h for h in root_logger.handlers if not _is_external_file_handler(h, allowed_roots)
        ]
        root_logger.addHandler(temp_file_handler)
        root_logger.setLevel(logging.DEBUG)

        for candidate in list(logging.Logger.manager.loggerDict.values()):
            if isinstance(candidate, logging.Logger) and candidate is not root_logger:
                has_ext = any(
                    _is_external_file_handler(h, allowed_roots) for h in candidate.handlers
                )
                if has_ext or candidate.name in _import_logger_names:
                    saved_logger_state.append(
                        (candidate, list(candidate.handlers), candidate.level, candidate.propagate)
                    )
                    saved_logger_ids.add(id(candidate))
                    if has_ext:
                        candidate.handlers[:] = [
                            h
                            for h in candidate.handlers
                            if not _is_external_file_handler(h, allowed_roots)
                        ]
                    if candidate.name in _import_logger_names:
                        candidate.setLevel(logging.DEBUG)
                        candidate.propagate = True

        monkeypatch.setattr(shared_globals, "LOG_DIR", str(tmp_path))
        monkeypatch.setattr(shared_globals, "LOG_PATH", str(temp_log_path))
        monkeypatch.setattr(builtins, "open", _guarded_open)
        monkeypatch.setattr(io, "open", _guarded_io_open)
        monkeypatch.setattr(os, "makedirs", _guarded_makedirs)
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        monkeypatch.setattr(socket, "getaddrinfo", orig_getaddrinfo)
        if network_utils is not None:
            monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)
        if hasattr(shared_globals, "enable_ipv4_priority"):
            monkeypatch.setattr(shared_globals, "enable_ipv4_priority", lambda: True)

        _redirect_import_transaction_paths(
            temp_db,
            unused_bank_db,
            temp_backup_dir,
            unused_legacy_db,
            monkeypatch,
        )

        ok, msg = db_setup.create_database(None)
        assert ok, msg

        yield temp_db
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

        for logger_obj, orig_handlers, orig_level, orig_propagate in saved_logger_state:
            logger_obj.handlers[:] = orig_handlers
            logger_obj.setLevel(orig_level)
            logger_obj.propagate = orig_propagate
        for candidate in list(logging.Logger.manager.loggerDict.values()):
            if isinstance(candidate, logging.Logger) and id(candidate) not in saved_logger_ids:
                candidate.handlers.clear()
        if temp_file_handler is not None:
            try:
                temp_file_handler.flush()
            except Exception:
                pass
            try:
                temp_file_handler.close()
            except Exception:
                pass

        builtins.open = orig_open
        io.open = orig_io_open
        os.makedirs = orig_makedirs
        sqlite3.connect = orig_connect

        close_errors: list[Exception] = []
        for conn in opened_conns:
            try:
                conn.close()
            except Exception as exc:
                close_errors.append(exc)
        if not test_failed:
            if close_errors:
                raise AssertionError(f"Failed closing SQLite connections: {close_errors}")
            for conn in opened_conns:
                with pytest.raises(sqlite3.ProgrammingError):
                    conn.execute("SELECT 1")


def test_import_transaction_commits_and_enforces_fk(tmp_path: Path):
    """Verify `import_transaction` persists valid rows and rolls back FK failures."""
    # quick smoke test: connect to isolated temp DB and run import_transaction
    # to verify commit persistence and foreign-key enforcement.
    assert Path(STOCK_DB_PATH).resolve().is_relative_to(tmp_path.resolve())

    with closing(sqlite3.connect(STOCK_DB_PATH)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        with closing(conn.cursor()) as cur:
            # Seed a synthetic stock row in the isolated temp DB to satisfy FK constraints.
            stock_id = 9999
            stock_name = "Test Co"
            cur.execute(
                (
                    "INSERT OR IGNORE INTO stocks (id_stk, stk_code, isin, company_name, short_name)"
                    " VALUES (?, ?, ?, ?, ?)"
                ),
                (stock_id, "TEST-9999", "IN0000000000", stock_name, "TEST"),
            )
            conn.commit()

        # Build a minimal fake transaction and one exchange_order
        tx = {
            "cont_no": "TEST-000",
            "trd_dt": "2025-10-18",
            "company_name": stock_name,
            "trade_type_trd": "BUY",
            "id_stk": stock_id,
            "qty_trd": 1,
            "exchange_orders": [
                {
                    "ord_no": 1,
                    "ord_dt": "2025-10-18",
                    "trd_no": 1,
                    "qty_eo": 1,
                    "rate_eo": 1.0,
                    "brok_unit_eo": 0.0,
                    "net_rate_eo": 1.0,
                    "net_total_eo": 1.0,
                }
            ],
        }
        # Run the import; this will commit inside import_transaction.
        # We avoid starting an outer transaction to prevent 'nested' errors.
        ok = import_transaction(conn, tx)
        assert ok is True

        # Verify foreign-key enforcement rejects a nonexistent id_stk and rolls back.
        invalid_fk_tx = {
            **tx,
            "cont_no": "TEST-BAD-FK",
            "id_stk": 88888,
        }
        bad_ok = import_transaction(conn, invalid_fk_tx)
        assert bad_ok is False

    # Verify committed state from a fresh connection.
    with closing(sqlite3.connect(STOCK_DB_PATH)) as verify_conn:
        trd_row = verify_conn.execute(
            "SELECT id_stk, qty_trd FROM transactions WHERE cont_no = ?",
            ("TEST-000",),
        ).fetchone()
        assert trd_row == (9999, 1)

        bad_cont = verify_conn.execute(
            "SELECT 1 FROM contracts WHERE cont_no = ?",
            ("TEST-BAD-FK",),
        ).fetchone()
        assert bad_cont is None
