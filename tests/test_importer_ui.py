# -*- coding: utf-8 -*-
# tests/test_importer_ui.py
#!/usr/bin/env python3
"""
Integration Tests for `StockMan.trade_from_file.trade_entry_from_file` UI.

This test suite verifies the Bulk Importer Tkinter modal launched by
`StockMan.trade_from_file.trade_entry_from_file` against isolated temporary
source and target StockMan SQLite databases.

Key Scenarios Tested:
    • Launching the Bulk Importer modal and syncing `stocks` from the legacy DB.
    • Populating the importer `Treeview` and handling Cancel button teardown.
    • Ensuring all opened SQLite connections target `tmp_path` and close cleanly.
"""

import builtins
from contextlib import closing
import importlib
import inspect
import io
import logging
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import tkinter as tk
from tkinter import ttk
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
        if _is_protected_path(resolved):
            raise AssertionError(
                f"Refusing protected file access during {stage}: {resolved}"
            )
        if stage != "import" and not any(
            resolved.is_relative_to(root) for root in allowed_roots
        ):
            raise AssertionError(
                f"Refusing non-temporary file access during {stage}: {resolved}"
            )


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
_orig_import_mkdir = os.mkdir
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


def _guarded_import_mkdir(path, mode=0o777, *, dir_fd=None):
    resolved = Path(os.fsdecode(os.fspath(path))).resolve()
    if _is_protected_path(resolved):
        raise AssertionError(f"Refusing protected directory creation during import: {resolved}")
    return _orig_import_mkdir(path, mode=mode, dir_fd=dir_fd)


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

    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))

    logging.basicConfig = _guarded_import_basic_config
    os.makedirs = _guarded_import_makedirs
    os.mkdir = _guarded_import_mkdir
    builtins.open = _guarded_import_open
    io.open = _guarded_import_io_open
    sqlite3.connect = _guarded_import_connect

    # StockMan imports trigger StockMan/__init__.py eager package initialization
    # under these reversible collection-time guards.
    shared_globals = importlib.import_module("Shared.globals")
    db_setup = importlib.import_module("StockMan.stock_database_setup")
    trade_from_file = importlib.import_module("StockMan.trade_from_file")
    window_manager = importlib.import_module("Shared.window_manager")
finally:
    logging.basicConfig = _orig_import_basic_config
    os.makedirs = _orig_import_makedirs
    os.mkdir = _orig_import_mkdir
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

trade_entry_from_file = trade_from_file.trade_entry_from_file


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


def _patch_func_path_defaults(
    fn,
    overrides: dict[str, object],
    saved_defaults: list[tuple[object, tuple | None, dict | None]],
) -> None:
    """Safely replace captured default path arguments while preserving all other defaults."""
    sig = inspect.signature(fn)
    orig_defs = fn.__defaults__
    orig_kwdefs = dict(fn.__kwdefaults__) if fn.__kwdefaults__ is not None else None
    saved_defaults.append((fn, orig_defs, orig_kwdefs))

    if orig_defs is not None:
        pos_params = [
            p.name
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            and p.default is not inspect.Parameter.empty
        ]
        if len(pos_params) != len(orig_defs):
            raise AssertionError(f"Signature default mismatch on {fn.__name__}")
        fn.__defaults__ = tuple(
            overrides[name] if name in overrides else orig_val
            for name, orig_val in zip(pos_params, orig_defs)
        )

    if orig_kwdefs is not None:
        fn.__kwdefaults__ = {
            k: (overrides[k] if k in overrides else v)
            for k, v in orig_kwdefs.items()
        }


def _set_stockman_stock_db_path(stock_db_path: Path, monkeypatch) -> None:
    """Redirect STOCK_DB_PATH consistently across Shared.globals, db_setup, and loaded StockMan.*."""
    stock_str = str(stock_db_path)
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", stock_str)
    monkeypatch.setattr(db_setup, "STOCK_DB_PATH", stock_str)
    for mod_name, mod in list(sys.modules.items()):
        if mod is not None and (mod_name == "StockMan" or mod_name.startswith("StockMan.")):
            if hasattr(mod, "STOCK_DB_PATH"):
                monkeypatch.setattr(mod, "STOCK_DB_PATH", stock_str)


def _destroy_tk_children_recursive(parent: tk.Misc) -> None:
    """Release grabs and destroy descendant Toplevels from leaves upward before destroying parent."""
    try:
        children = list(parent.winfo_children())
    except (tk.TclError, RuntimeError):
        return
    for child in children:
        _destroy_tk_children_recursive(child)
        if isinstance(child, tk.Toplevel):
            try:
                child.grab_release()
            except (tk.TclError, RuntimeError):
                pass
            try:
                if child.winfo_exists():
                    child.destroy()
            except (tk.TclError, RuntimeError):
                pass


@pytest.fixture
def isolated_importer_dbs(tmp_path: Path, monkeypatch):
    """Create isolated source (legacy) and target StockMan SQLite databases with full runtime guards."""
    legacy_db = tmp_path / "mystocks_old_test.db"
    target_db = tmp_path / "mystocks_target_test.db"
    unused_bank_db = tmp_path / "unused_mybanks_test.db"
    backup_dir = tmp_path / "Backup"
    temp_log_path = tmp_path / "test_importer_ui.log"
    tmp_root = tmp_path.resolve()
    sys_temp_root = Path(tempfile.gettempdir()).resolve()
    allowed_roots = (tmp_root, sys_temp_root)

    root_logger = logging.getLogger()
    saved_logger_state: list[tuple[logging.Logger, list[logging.Handler], int, bool]] = []
    saved_logger_ids: set[int] = set()
    temp_file_handler: logging.FileHandler | None = None
    fixture_conns: list[sqlite3.Connection] = []
    saved_defaults: list[tuple[object, tuple | None, dict | None]] = []

    orig_open = builtins.open
    orig_io_open = io.open
    orig_makedirs = os.makedirs
    orig_mkdir = os.mkdir
    orig_connect = sqlite3.connect
    orig_getaddrinfo = socket.getaddrinfo
    orig_table_cols_cache = dict(trade_from_file._table_cols_cache)
    orig_window_stack = list(window_manager._window_stack)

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
        if _is_protected_path(resolved):
            raise AssertionError(f"Refusing protected directory creation: {resolved}")
        if not any(resolved.is_relative_to(root) for root in allowed_roots):
            raise AssertionError(
                f"Refusing non-temporary directory creation: {resolved}"
            )
        return orig_makedirs(name, mode=mode, exist_ok=exist_ok)

    def _guarded_mkdir(path, mode=0o777, *, dir_fd=None):
        if dir_fd is not None:
            raise AssertionError(
                f"Refusing directory creation with dir_fd={dir_fd!r}: {path!r}"
            )
        resolved = Path(os.fsdecode(os.fspath(path))).resolve()
        if _is_protected_path(resolved):
            raise AssertionError(f"Refusing protected directory creation: {resolved}")
        if not any(resolved.is_relative_to(root) for root in allowed_roots):
            raise AssertionError(
                f"Refusing non-temporary directory creation: {resolved}"
            )
        return orig_mkdir(path, mode=mode, dir_fd=dir_fd)

    def _guarded_connect(database, *args, **kwargs):
        resolved = _resolve_sqlite_target(database)
        allowed = (
            any(resolved.is_relative_to(root) for root in allowed_roots)
            and not _is_protected_path(resolved)
        )
        if not allowed:
            raise AssertionError(f"Refusing non-temporary SQLite connection: {resolved}")
        conn = orig_connect(database, *args, **kwargs)
        fixture_conns.append(conn)
        return conn

    try:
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
        monkeypatch.setattr(os, "mkdir", _guarded_mkdir)
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        monkeypatch.setattr(socket, "getaddrinfo", orig_getaddrinfo)
        if network_utils is not None:
            monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)
        if hasattr(shared_globals, "enable_ipv4_priority"):
            monkeypatch.setattr(shared_globals, "enable_ipv4_priority", lambda: True)

        backup_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(shared_globals, "BANK_DB_PATH", str(unused_bank_db))
        monkeypatch.setattr(db_setup, "DEFAULT_BACKUP_DIR", str(backup_dir))
        monkeypatch.setattr(trade_from_file, "PROJECT_ROOT", str(tmp_path))
        monkeypatch.setattr(trade_from_file, "SRC_LEGACY_DB", str(legacy_db))

        for mod_name, mod in list(sys.modules.items()):
            if mod is not None and (mod_name == "StockMan" or mod_name.startswith("StockMan.")):
                if hasattr(mod, "BANK_DB_PATH"):
                    monkeypatch.setattr(mod, "BANK_DB_PATH", str(unused_bank_db))
                if hasattr(mod, "DEFAULT_BACKUP_DIR"):
                    monkeypatch.setattr(mod, "DEFAULT_BACKUP_DIR", str(backup_dir))
                if hasattr(mod, "SRC_LEGACY_DB"):
                    monkeypatch.setattr(mod, "SRC_LEGACY_DB", str(legacy_db))

        _patch_func_path_defaults(
            trade_from_file.trade_entry_from_file,
            {"src_db_path": str(legacy_db)},
            saved_defaults,
        )
        _patch_func_path_defaults(
            trade_from_file.watchlist_entry_from_file,
            {"src_db_path": str(legacy_db)},
            saved_defaults,
        )

        # Build full schema on legacy DB and seed one stock, contract, and BUY trade.
        _set_stockman_stock_db_path(legacy_db, monkeypatch)
        ok, msg = db_setup.create_database(None)
        assert ok, msg

        with closing(sqlite3.connect(str(legacy_db))) as conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO stocks (stk_code, isin, company_name, short_name, ticker, sector)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("IMPTEST", "IN0000000099", "Importer Test Ltd", "IMPTEST", "IMPTEST.NS", "IT"),
            )
            id_stk = cur.lastrowid
            cur.execute(
                """
                INSERT INTO contracts (cont_no, trd_dt, settle_no, settle_dt, no_of_trades)
                VALUES (?, ?, ?, ?, ?)
                """,
                ("IMP/001", "2025-01-15", 101, "2025-01-17", 1),
            )
            cur.execute(
                """
                INSERT INTO transactions (
                    id_stk, cont_no, trd_dt, company_name, trade_type_trd,
                    exchange, qty_trd, wap_unit_trd, price_lot_trd, net_amt_trd,
                    net_amt_trd_applicable
                ) VALUES (?, ?, ?, ?, 'BUY', 'NSE', ?, ?, ?, ?, ?)
                """,
                (id_stk, "IMP/001", "2025-01-15", "Importer Test Ltd", 10, 100.0, 1000.0, 1000.0, 1000.0),
            )
            conn.commit()

        # Build full empty schema on target DB and point all bindings to it.
        _set_stockman_stock_db_path(target_db, monkeypatch)
        ok, msg = db_setup.create_database(None)
        assert ok, msg

        yield legacy_db, target_db
    finally:
        for fn, orig_defs, orig_kwdefs in reversed(saved_defaults):
            fn.__defaults__ = orig_defs
            if orig_kwdefs is not None:
                fn.__kwdefaults__ = orig_kwdefs

        trade_from_file._table_cols_cache.clear()
        trade_from_file._table_cols_cache.update(orig_table_cols_cache)

        for win, _parent in list(window_manager._window_stack):
            if hasattr(win, "grab_release"):
                try:
                    win.grab_release()
                except Exception:
                    pass
        window_manager._window_stack[:] = orig_window_stack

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
        os.mkdir = orig_mkdir
        sqlite3.connect = orig_connect

        for conn in fixture_conns:
            try:
                conn.close()
            except Exception:
                pass


def test_importer_ui(isolated_importer_dbs, tmp_path: Path, monkeypatch):
    """Verify `trade_entry_from_file` syncs stocks, populates the UI tree, and closes DBs on Cancel."""
    legacy_db, target_db = isolated_importer_dbs
    tmp_root = tmp_path.resolve()
    assert legacy_db.resolve().is_relative_to(tmp_root)
    assert target_db.resolve().is_relative_to(tmp_root)

    opened_conns: list[tuple[Path, sqlite3.Connection]] = []
    orig_connect = sqlite3.connect

    def _tracking_connect(database, *args, **kwargs):
        resolved = _resolve_sqlite_target(database)
        allowed = resolved.is_relative_to(tmp_root) and not _is_protected_path(resolved)
        if not allowed:
            raise AssertionError(f"Refusing non-temporary DB connection: {resolved}")
        assert resolved.is_relative_to(tmp_root), f"Refusing non-temporary DB connection: {resolved}"
        conn = orig_connect(database, *args, **kwargs)
        opened_conns.append((resolved, conn))
        return conn

    monkeypatch.setattr(sqlite3, "connect", _tracking_connect)

    dialog_calls = []
    monkeypatch.setattr(
        trade_from_file,
        "show_colorful_error",
        lambda parent, title, msg: dialog_calls.append(("error", title, msg)),
    )
    monkeypatch.setattr(
        trade_from_file,
        "show_colorful_info",
        lambda parent, title, msg: dialog_calls.append(("info", title, msg)),
    )
    orig_wait_window = tk.Misc.wait_window
    monkeypatch.setattr(
        tk.Misc,
        "wait_window",
        lambda self, window=None: pytest.fail("Unexpected blocking wait_window() in importer UI test"),
    )

    scheduled_callbacks: list[tuple[tk.Misc, str]] = []
    orig_after = tk.Misc.after
    orig_after_idle = tk.Misc.after_idle

    def _tracked_after(self, ms, func=None, *args):
        cb_id = orig_after(self, ms, func, *args)
        if func is not None and cb_id:
            scheduled_callbacks.append((self, cb_id))
        return cb_id

    def _tracked_after_idle(self, func, *args):
        cb_id = orig_after_idle(self, func, *args)
        if cb_id:
            scheduled_callbacks.append((self, cb_id))
        return cb_id

    monkeypatch.setattr(tk.Misc, "after", _tracked_after)
    monkeypatch.setattr(tk.Misc, "after_idle", _tracked_after_idle)

    root: tk.Tk | None = None
    try:
        try:
            root = tk.Tk()
        except tk.TclError:
            pytest.skip("Tkinter not available")

        root.withdraw()
        trade_entry_from_file(root, src_db_path=str(legacy_db))
        assert dialog_calls == [], f"Unexpected dialog during importer launch: {dialog_calls}"

        # Every DB connection opened so far must target only the temporary source or target DB.
        assert {p for p, _ in opened_conns} == {legacy_db.resolve(), target_db.resolve()}

        # Target DB connection opened via get_db_connection() should already be closed.
        target_conns = [c for p, c in opened_conns if p == target_db.resolve()]
        assert len(target_conns) >= 1
        for conn in target_conns:
            with pytest.raises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

        # sync_stocks() should have populated the temporary target DB, not live data.
        with closing(sqlite3.connect(str(target_db))) as conn:
            row = conn.execute(
                "SELECT company_name FROM stocks WHERE stk_code = ?", ("IMPTEST",)
            ).fetchone()
        assert row == ("Importer Test Ltd",)

        # trade_entry_from_file() returns while the modal remains open and old_conn stays open.
        importer_wins = [
            w
            for w in root.winfo_children()
            if isinstance(w, tk.Toplevel) and "Bulk Importer" in w.title()
        ]
        assert len(importer_wins) == 1
        win = importer_wins[0]
        assert win.winfo_exists()

        legacy_conns = [c for p, c in opened_conns if p == legacy_db.resolve()]
        assert len(legacy_conns) == 1
        assert legacy_conns[0].execute("SELECT COUNT(*) FROM stocks").fetchone()[0] == 1

        def _find_widgets(widget, cls):
            found = []
            if isinstance(widget, cls):
                found.append(widget)
            for child in widget.winfo_children():
                found.extend(_find_widgets(child, cls))
            return found

        trees = _find_widgets(win, ttk.Treeview)
        assert len(trees) == 1
        items = trees[0].get_children()
        assert len(items) == 1
        assert "Importer Test Ltd" in trees[0].item(items[0], "values")

        cancel_btns = [
            b for b in _find_widgets(win, tk.Button) if b.cget("text") == "Cancel"
        ]
        assert len(cancel_btns) == 1
        cancel_btns[0].invoke()

        assert not win.winfo_exists()

        assert {p for p, _ in opened_conns} == {legacy_db.resolve(), target_db.resolve()}
        for conn in legacy_conns:
            with pytest.raises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

        for _, conn in opened_conns:
            with pytest.raises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")
    finally:
        tk.Misc.after = orig_after
        tk.Misc.after_idle = orig_after_idle
        tk.Misc.wait_window = orig_wait_window

        for _, conn in opened_conns:
            try:
                conn.close()
            except Exception:
                pass

        if root is not None:
            for widget, cb_id in reversed(scheduled_callbacks):
                try:
                    if widget.winfo_exists():
                        widget.after_cancel(cb_id)
                except (tk.TclError, RuntimeError, AttributeError):
                    pass
            try:
                if root.winfo_exists():
                    for cb_id in root.tk.call("after", "info"):
                        try:
                            root.after_cancel(cb_id)
                        except (tk.TclError, RuntimeError):
                            pass
            except (tk.TclError, RuntimeError):
                pass

            _destroy_tk_children_recursive(root)

            # Cancel any after callbacks newly scheduled by <Destroy> hooks (e.g., restore_parent_escape).
            try:
                if root.winfo_exists():
                    for cb_id in root.tk.call("after", "info"):
                        try:
                            root.after_cancel(cb_id)
                        except (tk.TclError, RuntimeError):
                            pass
            except (tk.TclError, RuntimeError):
                pass

            try:
                if root.winfo_exists():
                    root.destroy()
            except (tk.TclError, RuntimeError):
                pass
