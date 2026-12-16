# -*- coding: utf-8 -*-
# tests/test_offers_validation.py
"""
Unit Tests for Primary Market Offers & OFS Input Validation.

This test suite verifies input and date validation logic for primary market offerings
(`StockMan.offers.add_ipo`, `StockMan.offers.add_rights_issue`) inside an isolated
temporary StockMan database with guarded SQLite connections and logging.

Key Scenarios Tested:
    • Rejection of impossible calendar dates (`2025-02-30`) on `add_ipo(..., open_dt=...)`.
    • Rejection of non-ISO date strings (`not-a-date`) on `add_rights_issue(..., allotment_dt=...)`.
"""

import importlib
import logging
import os
import socket
import sqlite3
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_LIVE_LOG_TARGET = os.path.normcase(str((_REPO_ROOT / "log" / "stock_portfolio.log").resolve()))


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


_project_root = str(_REPO_ROOT)
_added_project_root = False
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)
    _added_project_root = True

_import_root_logger = logging.getLogger()
_orig_import_handlers = list(_import_root_logger.handlers)
_orig_import_level = _import_root_logger.level
_import_null_handler: logging.NullHandler | None = None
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
try:
    _import_root_logger.handlers[:] = [
        h for h in _import_root_logger.handlers if not _is_live_portfolio_log_handler(h)
    ]
    if not _import_root_logger.handlers:
        _import_null_handler = logging.NullHandler()
        _import_root_logger.addHandler(_import_null_handler)

    shared_globals = importlib.import_module("Shared.globals")
    network_utils = importlib.import_module("Shared.network_utils")
    offers = importlib.import_module("StockMan.offers")
    db_setup = importlib.import_module("StockMan.stock_database_setup")
    valmod = importlib.import_module("StockMan.validation_utils")
finally:
    if _import_null_handler is not None:
        _import_root_logger.removeHandler(_import_null_handler)
    _import_root_logger.handlers[:] = _orig_import_handlers
    _import_root_logger.setLevel(_orig_import_level)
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
    if _added_project_root and _project_root in sys.path:
        sys.path.remove(_project_root)


def _resolve_sqlite_target(database) -> Path:
    """Resolve a SQLite path or local `file:` URI into an absolute `Path`."""
    db_str = (
        os.fsdecode(os.fspath(database))
        if isinstance(database, (os.PathLike, bytes))
        else str(database)
    )
    if db_str.startswith("file:"):
        uri_body = db_str[5:].split("?", 1)[0].split("#", 1)[0]
        if uri_body.startswith("//"):
            if uri_body.startswith("///"):
                raw_path = uri_body[2:]
            elif uri_body.lower().startswith("//localhost/"):
                raw_path = uri_body[len("//localhost") :]
            else:
                raise AssertionError(f"Refusing non-local SQLite URI: {db_str}")
        else:
            raw_path = uri_body
        raw_path = unquote(raw_path)
        if not raw_path:
            raise AssertionError(f"Refusing empty SQLite URI path: {db_str}")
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


def _redirect_stockman_paths(
    target_db: Path,
    backup_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Redirect every relevant StockMan DB and backup path alias into tmp_path."""
    db_str = str(target_db)
    backup_str = str(backup_dir)
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", db_str)
    monkeypatch.setattr(db_setup, "STOCK_DB_PATH", db_str)
    monkeypatch.setattr(db_setup, "DEFAULT_BACKUP_DIR", backup_str)

    for mod_name, mod in list(sys.modules.items()):
        if mod is not None and mod_name.startswith("StockMan.") and hasattr(mod, "STOCK_DB_PATH"):
            monkeypatch.setattr(mod, "STOCK_DB_PATH", db_str)


@pytest.fixture(autouse=True)
def isolated_offers_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Initialize an isolated StockMan DB in tmp_path with guarded connections and logging."""
    db_path = tmp_path / "test_offers_validation.sqlite"
    backup_dir = tmp_path / "Backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    temp_log_path = tmp_path / "test_offers_validation.log"
    tmp_root = tmp_path.resolve()

    root_logger = logging.getLogger()
    orig_root_level = root_logger.level
    saved_logger_handlers: list[tuple[logging.Logger, list[logging.Handler]]] = []
    temp_file_handler: logging.FileHandler | None = None
    opened_conns: list[sqlite3.Connection] = []
    orig_connect = sqlite3.connect
    orig_getaddrinfo = socket.getaddrinfo
    had_ipv4_flag = hasattr(network_utils, "_IPV4_PRIORITY_INSTALLED")
    orig_ipv4_flag = getattr(network_utils, "_IPV4_PRIORITY_INSTALLED", None)

    def _guarded_connect(database, *args, **kwargs):
        db_str = (
            os.fsdecode(os.fspath(database))
            if isinstance(database, (os.PathLike, bytes))
            else str(database)
        )
        query = db_str.split("?", 1)[1].lower() if "?" in db_str else ""
        assert (
            db_str.strip() != ""
            and db_str != ":memory:"
            and not db_str.lower().startswith("file::memory:")
            and not (db_str.startswith("file:") and "mode=memory" in query)
        ), f"Unexpected in-memory or empty DB connection: {db_str!r}"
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
        monkeypatch.setattr(socket, "getaddrinfo", orig_getaddrinfo)
        monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)
        _redirect_stockman_paths(db_path, backup_dir, monkeypatch)

        init_start_idx = len(opened_conns)
        ok, msg = db_setup.create_database(None)
        assert ok is True, msg
        for init_conn in opened_conns[init_start_idx:]:
            init_conn.close()

        yield str(db_path)
    except BaseException:
        test_failed = True
        raise
    finally:
        socket.getaddrinfo = orig_getaddrinfo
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


def test_add_ipo_invalid_date_raises(isolated_offers_db):
    """Verify add_ipo rejects impossible calendar dates with ValidationError."""
    with pytest.raises(valmod.ValidationError, match=r"'open_dt' must be YYYY-MM-DD"):
        offers.add_ipo(1, "IPO X", open_dt="2025-02-30")

    conn = sqlite3.connect(isolated_offers_db)
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        assert conn.execute("SELECT COUNT(*) FROM primary_offers").fetchone()[0] == 0
    finally:
        conn.close()


def test_add_rights_invalid_date_raises(isolated_offers_db):
    """Verify add_rights_issue rejects malformed date strings with ValidationError."""
    with pytest.raises(valmod.ValidationError, match=r"'allotment_dt' must be YYYY-MM-DD"):
        offers.add_rights_issue(1, "Rights Y", allotment_dt="not-a-date")

    conn = sqlite3.connect(isolated_offers_db)
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        assert conn.execute("SELECT COUNT(*) FROM primary_offers").fetchone()[0] == 0
    finally:
        conn.close()
