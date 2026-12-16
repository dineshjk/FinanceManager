# -*- coding: utf-8 -*-
# tests/test_drive_sync.py

"""
Unit & Mock Tests for Google Drive Background Synchronization & Workbook Export.

This test suite verifies cloud synchronization, startup sequencing, and representation
workbook export in `StockMan.drive_sync` and `Shared.google_drive_sync`, testing
OAuth/upload/download mocks, startup state milestones, concurrency/CAS guards, notice
lifecycle handling, and representation sheet preservation.

Key Scenarios Tested:
    • Google Drive API mock uploads, downloads, and offline/fallback handling.
    • Startup workflow state machine, morning reset, CAS conflict re-prompt, and recovery.
    • Non-blocking startup notice lifecycle and destroyed-parent safety.
    • Portfolio & representation Excel workbook generation, verification, and failure isolation.
"""

import builtins
from contextlib import contextmanager
from datetime import datetime, timedelta
import hashlib
import importlib
import inspect
import io
import json
import logging
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import threading
from urllib.parse import unquote, urlsplit
from unittest.mock import MagicMock, patch
import tkinter as tk

import pytest
import openpyxl

_REPO_ROOT = Path(__file__).resolve().parent.parent
_REAL_DATA_DIR = os.path.normcase(os.path.realpath(str(_REPO_ROOT / "data")))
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

    shared_globals = importlib.import_module("Shared.globals")
    advice_tracker = importlib.import_module("StockMan.advice_tracker")
    drive_sync = importlib.import_module("StockMan.drive_sync")
    stock_database_setup = importlib.import_module("StockMan.stock_database_setup")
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


def _hash_file_binary(path: str) -> str:
    """Compute SHA-256 digest using raw binary read (never opening SQLite)."""
    digest = hashlib.sha256()
    with open(path, "rb") as f_bin:
        for chunk in iter(lambda: f_bin.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _snapshot_live_data_metadata() -> dict:
    """Capture stat metadata and binary SHA-256 hashes for live data files."""
    tracked = (
        "StockMan_Portfolio.xlsx",
        "StockMan_Portfolio_auto_updated.xlsx",
        "startup_sync_state.json",
        "mystocks.db",
    )
    snap = {}
    for name in tracked:
        full = os.path.join(_REAL_DATA_DIR, name)
        if os.path.exists(full):
            st = os.stat(full)
            snap[name] = (True, st.st_mtime_ns, st.st_size, _hash_file_binary(full))
        else:
            snap[name] = (False, None, None, None)
    return snap


def _assert_not_live_data_path(path: str) -> None:
    """Assert neither path nor its _auto_updated sibling resolves inside real data/."""
    resolved = os.path.normcase(os.path.realpath(path))
    assert not (
        resolved == _REAL_DATA_DIR or resolved.startswith(_REAL_DATA_DIR + os.sep)
    ), f"Unsafe test path resolves inside live data/: {path!r}"
    if resolved.endswith(".xlsx"):
        fb = os.path.splitext(resolved)[0] + "_auto_updated.xlsx"
        assert not (
            fb == _REAL_DATA_DIR or fb.startswith(_REAL_DATA_DIR + os.sep)
        ), f"Unsafe fallback path resolves inside live data/: {fb!r}"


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


def _resolve_sqlite_target(database) -> Path:
    if isinstance(database, bytes):
        db_str = os.fsdecode(database)
    elif isinstance(database, os.PathLike):
        raw_path = os.fspath(database)
        db_str = os.fsdecode(raw_path) if isinstance(raw_path, bytes) else raw_path
    else:
        db_str = str(database)
    if db_str == "" or db_str == ":memory:" or db_str.startswith("file::memory:"):
        raise AssertionError(f"Refusing empty or in-memory SQLite connection: {database!r}")
    if db_str.startswith("file:"):
        parsed = urlsplit(db_str)
        raw_path = unquote(parsed.path or "")
        if not raw_path or raw_path == ":memory:" or "mode=memory" in parsed.query.lower():
            raise AssertionError(f"Refusing empty or in-memory SQLite URI: {database!r}")
        if raw_path.startswith("/") and len(raw_path) > 2 and raw_path[2] == ":":
            raw_path = raw_path[1:]
        return Path(raw_path).resolve()
    return Path(db_str).resolve()


def _patch_func_path_defaults(
    fn,
    overrides: dict[str, object],
    saved_defaults: list[tuple[object, tuple | None, dict | None]],
) -> None:
    """Safely replace specified path-bound parameter defaults while preserving all others."""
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
        new_defs = tuple(
            overrides[name] if name in overrides else orig_val
            for name, orig_val in zip(pos_params, orig_defs)
        )
        fn.__defaults__ = new_defs

    if orig_kwdefs is not None:
        new_kwdefs = {
            k: (overrides[k] if k in overrides else v)
            for k, v in orig_kwdefs.items()
        }
        fn.__kwdefaults__ = new_kwdefs


def _offline_fetch_multiple_cmp(tickers, max_workers: int = 10) -> dict[str, float]:
    """Deterministic offline stub matching fetch_multiple_cmp return semantics."""
    cmp_map: dict[str, float] = {}
    for ticker in tickers:
        if ticker is None:
            continue
        key = str(ticker).strip()
        if key and key.lower() != "nan" and key not in cmp_map:
            cmp_map[key] = 0.0
    return cmp_map


def _init_valid_stockman_db(
    db_path: str,
    *,
    include_stocks: bool = True,
    include_advice_log: bool = True,
    include_representation_schema: bool = True,
) -> None:
    """Initialise valid StockMan stocks and advice_log tables in an isolated SQLite DB."""
    conn = sqlite3.connect(db_path)
    try:
        if include_stocks:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS stocks (
                    id_stk INTEGER PRIMARY KEY,
                    stk_code TEXT,
                    isin TEXT,
                    company_name TEXT,
                    curr_avg_price REAL,
                    buy_qty INTEGER,
                    sell_qty INTEGER
                )
            """)
        if include_advice_log:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS advice_log (
                    id_advice INTEGER PRIMARY KEY AUTOINCREMENT,
                    advice_date TEXT NOT NULL CHECK (
                        length(advice_date) = 10 AND
                        substr(advice_date, 5, 1) = '-' AND
                        substr(advice_date, 8, 1) = '-' AND
                        advice_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    advice_text TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Pending',
                    execution_date TEXT DEFAULT NULL CHECK (
                        execution_date IS NULL OR
                        execution_date = '' OR (
                            length(execution_date) = 10 AND
                            substr(execution_date, 5, 1) = '-' AND
                            substr(execution_date, 8, 1) = '-' AND
                            execution_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                        )
                    ),
                    notes TEXT DEFAULT ''
                )
            """)
        conn.commit()
    finally:
        conn.close()
    if include_representation_schema and include_stocks and include_advice_log:
        _add_representation_tables(db_path)


def _add_representation_tables(db_path: str, *, include_settings: bool = True) -> None:
    """Add the representation-only part of the synthetic export schema."""
    conn = sqlite3.connect(db_path)
    try:
        for table_name in drive_sync.representation_workbook.REPRESENTATION_TABLES:
            if table_name in {"stocks", "advice_log"}:
                continue
            if table_name in {"investment_settings", "investment_settings_history"}:
                continue
            else:
                conn.execute(
                    f'CREATE TABLE IF NOT EXISTS "{table_name}" (id INTEGER PRIMARY KEY, value TEXT)'
                )
        conn.commit()
    finally:
        conn.close()
    if include_settings:
        stock_database_setup.ensure_investment_settings_tables(db_path=db_path)


def _init_representation_export_db(db_path: str) -> None:
    """Build a complete synthetic export schema without touching application data."""
    _init_valid_stockman_db(db_path)
    _add_representation_tables(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO stocks VALUES (1, 'SYN', 'SYNISIN', 'Synthetic Co', 10.0, 2, 0)"
        )
        conn.execute(
            "INSERT INTO advice_log(advice_date, advice_text, status, execution_date, notes) "
            "VALUES ('2026-01-02', 'Synthetic advice', 'Pending', NULL, 'report row')"
        )
        conn.execute("INSERT INTO contracts VALUES (1, 'contract original')")
        conn.execute("INSERT INTO contracts VALUES (2, '')")
        conn.execute("INSERT INTO contracts VALUES (3, NULL)")
        conn.execute("CREATE VIEW buy_lots AS SELECT id_stk FROM stocks")
        conn.execute("CREATE VIEW view_gross_summary AS SELECT id_stk FROM stocks")
        conn.execute("CREATE TABLE advice_log_new (id INTEGER)")
        conn.commit()
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def isolate_drive_sync_data_paths(tmp_path, monkeypatch):
    """Isolate logging, DBs, defaults, CMP network, sockets, singletons, and FS into temp dirs."""
    before_live = _snapshot_live_data_metadata()
    tmp_root = tmp_path.resolve()
    sys_temp_root = Path(tempfile.gettempdir()).resolve()
    allowed_roots = (tmp_root, sys_temp_root)
    iso_data = tmp_path / "isolated_drive_sync"
    iso_db = str(iso_data / "isolated_mystocks.db")
    iso_bank_db = str(iso_data / "isolated_mybanks.db")
    iso_excel = str(iso_data / "StockMan_Portfolio.xlsx")
    iso_state = str(iso_data / "startup_sync_state.json")
    iso_backup = str(iso_data / "Backup")
    temp_log_path = tmp_path / "test_drive_sync.log"

    root_logger = logging.getLogger()
    saved_loggers: list[tuple[logging.Logger, list[logging.Handler], int, bool]] = []
    temp_file_handler: logging.FileHandler | None = None
    opened_conns: list[sqlite3.Connection] = []
    saved_defaults: list[tuple[object, tuple | None, dict | None]] = []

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
    has_sync_flag = hasattr(drive_sync, "_IS_SYNCING_ADVICE")
    orig_sync_flag = getattr(drive_sync, "_IS_SYNCING_ADVICE", False)
    has_startup_flag = hasattr(drive_sync, "_STARTUP_COMPLETED")
    orig_startup_flag = getattr(drive_sync, "_STARTUP_COMPLETED", False)

    def _guarded_open(file, *args, **kwargs):
        _assert_permitted_open_path(file, allowed_roots=allowed_roots, stage="runtime")
        return orig_open(file, *args, **kwargs)

    def _guarded_io_open(file, *args, **kwargs):
        _assert_permitted_open_path(file, allowed_roots=allowed_roots, stage="runtime")
        return orig_io_open(file, *args, **kwargs)

    def _guarded_makedirs(name, mode=0o777, exist_ok=False):
        resolved = Path(os.fsdecode(os.fspath(name))).resolve()
        if not any(resolved.is_relative_to(r) for r in allowed_roots) and _is_protected_path(resolved):
            raise AssertionError(f"Refusing live directory creation: {resolved}")
        return orig_makedirs(name, mode=mode, exist_ok=exist_ok)

    def _guarded_connect(database, *args, **kwargs):
        resolved = _resolve_sqlite_target(database)
        if not any(resolved.is_relative_to(r) for r in allowed_roots) or _is_protected_path(resolved):
            raise AssertionError(f"Refusing non-temporary SQLite connection: {resolved}")
        conn = orig_connect(database, *args, **kwargs)
        opened_conns.append(conn)
        return conn

    try:
        iso_data.mkdir()
        with orig_open(iso_state, "w", encoding="utf-8") as f_state:
            json.dump(
                {
                    "last_prompt_time": "2026-11-01T09:00:00",
                    "appetite": 1000000.0,
                    "cash": 50000.0,
                },
                f_state,
                indent=2,
            )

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

        saved_loggers.append(
            (root_logger, list(root_logger.handlers), root_logger.level, root_logger.propagate)
        )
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
                    saved_loggers.append(
                        (candidate, list(candidate.handlers), candidate.level, candidate.propagate)
                    )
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
        monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", iso_db)
        monkeypatch.setattr(shared_globals, "BANK_DB_PATH", iso_bank_db)
        monkeypatch.setattr(stock_database_setup, "STOCK_DB_PATH", iso_db)
        monkeypatch.setattr(stock_database_setup, "DEFAULT_BACKUP_DIR", iso_backup)
        monkeypatch.setattr(advice_tracker, "STOCK_DB_PATH", iso_db)
        monkeypatch.setattr(drive_sync, "PROJECT_ROOT", str(tmp_path))
        monkeypatch.setattr(drive_sync, "DATA_DIR", str(iso_data))
        monkeypatch.setattr(drive_sync, "PORTFOLIO_EXCEL_PATH", iso_excel)
        monkeypatch.setattr(drive_sync, "STOCK_DB_PATH", iso_db)
        monkeypatch.setattr(drive_sync, "STATE_FILE_PATH", iso_state)

        for mod_name, mod in list(sys.modules.items()):
            if mod is not None and (mod_name == "StockMan" or mod_name.startswith("StockMan.")):
                if hasattr(mod, "STOCK_DB_PATH"):
                    monkeypatch.setattr(mod, "STOCK_DB_PATH", iso_db)
                if hasattr(mod, "BANK_DB_PATH"):
                    monkeypatch.setattr(mod, "BANK_DB_PATH", iso_bank_db)
                if hasattr(mod, "DEFAULT_BACKUP_DIR"):
                    monkeypatch.setattr(mod, "DEFAULT_BACKUP_DIR", iso_backup)

        gds_mod = sys.modules.get("Shared.google_drive_sync")
        if gds_mod is not None:
            for attr, val in (
                ("PORTFOLIO_EXCEL_PATH", iso_excel),
                ("DATA_DIR", str(iso_data)),
                ("STATE_FILE_PATH", iso_state),
            ):
                if hasattr(gds_mod, attr):
                    monkeypatch.setattr(gds_mod, attr, val)

        # Isolate all 23 import-time captured path defaults across drive_sync (7 funcs) and advice_tracker (12 funcs)
        drive_sync_default_targets = (
            (drive_sync.should_prompt_user_today, {"state_file": iso_state, "excel_path": iso_excel}),
            (drive_sync.record_startup_prompt_completed, {"state_file": iso_state}),
            (drive_sync.reset_startup_cycle_to_first_run, {"state_file": iso_state, "excel_path": iso_excel}),
            (drive_sync.build_portfolio_dataframe, {"db_path": iso_db}),
            (drive_sync.export_and_upload_portfolio, {"excel_path": iso_excel, "db_path": iso_db}),
            (drive_sync.sync_two_way_pipeline, {"excel_path": iso_excel, "db_path": iso_db}),
            (drive_sync.get_local_pick_of_the_day, {"data_dir": str(iso_data)}),
        )
        for fn, overrides in drive_sync_default_targets:
            _patch_func_path_defaults(fn, overrides, saved_defaults)

        advice_tracker_default_fns = (
            advice_tracker.cleanup_placeholder_advices,
            advice_tracker.execute_advice_ledger_update,
            advice_tracker.get_all_advices,
            advice_tracker.get_advice_by_id,
            advice_tracker.add_advice,
            advice_tracker.update_advice,
            advice_tracker.update_advice_status,
            advice_tracker.delete_advice,
            advice_tracker.auto_update_advice_from_pick_of_the_day,
            advice_tracker.sync_all_pending_pick_of_the_day_advices,
            advice_tracker.auto_sync_trade_with_advice,
            advice_tracker.auto_sync_trades_batch_with_advice,
        )
        for fn in advice_tracker_default_fns:
            _patch_func_path_defaults(fn, {"db_path": iso_db}, saved_defaults)

        for p in (
            shared_globals.STOCK_DB_PATH,
            stock_database_setup.STOCK_DB_PATH,
            stock_database_setup.DEFAULT_BACKUP_DIR,
            advice_tracker.STOCK_DB_PATH,
            drive_sync.DATA_DIR,
            drive_sync.PORTFOLIO_EXCEL_PATH,
            drive_sync.STOCK_DB_PATH,
            drive_sync.STATE_FILE_PATH,
        ):
            _assert_not_live_data_path(p)

        if has_sync_flag:
            drive_sync._IS_SYNCING_ADVICE = False
        if has_startup_flag:
            drive_sync._STARTUP_COMPLETED = False

        monkeypatch.setattr(builtins, "open", _guarded_open)
        monkeypatch.setattr(io, "open", _guarded_io_open)
        monkeypatch.setattr(os, "makedirs", _guarded_makedirs)
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        monkeypatch.setattr(socket, "getaddrinfo", orig_getaddrinfo)
        if network_utils is not None:
            monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)
        if hasattr(shared_globals, "enable_ipv4_priority"):
            monkeypatch.setattr(shared_globals, "enable_ipv4_priority", lambda: True)

        monkeypatch.setattr(drive_sync, "fetch_multiple_cmp", _offline_fetch_multiple_cmp)

        yield {
            "data_dir": str(iso_data),
            "db_path": iso_db,
            "excel_path": iso_excel,
            "fallback_path": str(iso_data / "StockMan_Portfolio_auto_updated.xlsx"),
            "state_path": iso_state,
            "backup_dir": iso_backup,
        }
    finally:
        for fn, orig_defs, orig_kwdefs in reversed(saved_defaults):
            fn.__defaults__ = orig_defs
            if orig_kwdefs is not None:
                fn.__kwdefaults__ = orig_kwdefs

        socket.getaddrinfo = orig_getaddrinfo
        if network_utils is not None:
            if had_ipv4_flag:
                network_utils._IPV4_PRIORITY_INSTALLED = orig_ipv4_flag
            elif hasattr(network_utils, "_IPV4_PRIORITY_INSTALLED"):
                delattr(network_utils, "_IPV4_PRIORITY_INSTALLED")
        if has_sync_flag:
            drive_sync._IS_SYNCING_ADVICE = orig_sync_flag
        if has_startup_flag:
            drive_sync._STARTUP_COMPLETED = orig_startup_flag

        for logger_obj, orig_handlers, orig_level, orig_propagate in saved_loggers:
            logger_obj.handlers[:] = orig_handlers
            logger_obj.setLevel(orig_level)
            logger_obj.propagate = orig_propagate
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

        for conn in opened_conns:
            try:
                conn.close()
            except Exception:
                pass

        after_live = _snapshot_live_data_metadata()
        assert after_live == before_live, (
            f"Test touched live data/ files! before={before_live}, after={after_live}"
        )


def test_reset_startup_cycle_to_first_run(tmp_path):
    """Verify reset_startup_cycle_to_first_run resets state so should_prompt_user_today returns True."""
    state_path = str(tmp_path / "reset_state.json")
    xlsx_path = str(tmp_path / "reset_portfolio.xlsx")

    with open(state_path, "w", encoding="utf-8") as f:
        json.dump({"custom_user_flag": "preserve-me"}, f)

    # Simulate having completed startup today (legacy standalone call)
    ok, err = drive_sync.record_startup_prompt_completed(
        2000000.0, 50000.0, state_file=state_path
    )
    assert (ok, err) == (True, None)
    assert drive_sync.should_prompt_user_today(state_file=state_path, excel_path=xlsx_path) is False

    # Reset cycle to first run
    drive_sync.reset_startup_cycle_to_first_run(state_file=state_path, excel_path=xlsx_path)
    assert drive_sync.should_prompt_user_today(state_file=state_path, excel_path=xlsx_path) is True
    with open(state_path, "r", encoding="utf-8") as f:
        reset_data = json.load(f)
    assert reset_data.get("custom_user_flag") == "preserve-me"
    assert reset_data.get("workbook_state") == "none"
    assert reset_data.get("startup_completed_at") is None


def test_read_investment_parameters_nonexistent(tmp_path):
    """Verify default values are returned when Excel file does not exist."""
    missing_excel = str(tmp_path / "non_existent_file.xlsx")
    missing_state = str(tmp_path / "missing_state.json")
    _assert_not_live_data_path(missing_excel)
    _assert_not_live_data_path(missing_state)
    app, cash = drive_sync.read_investment_parameters(
        missing_excel,
        state_file=missing_state,
    )
    assert app == drive_sync.DEFAULT_APPETITE
    assert cash == drive_sync.DEFAULT_CASH


def test_read_investment_parameters_from_excel():
    """Verify parameters are read accurately from Row 1 & Row 2."""
    tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    tmp_path = tmp.name
    tmp.close()

    try:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.cell(1, 1, "Current Appetite")
        ws.cell(1, 2, 2500000.0)
        ws.cell(2, 1, "Cash Available for Investment")
        ws.cell(2, 2, 350000.0)
        wb.save(tmp_path)
        wb.close()

        app, cash = drive_sync.read_investment_parameters(tmp_path)
        assert app == 2500000.0
        assert cash == 350000.0
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def test_update_portfolio_excel_structure_and_sqlite_data():
    """Verify update_portfolio_excel writes Row 1, Row 2, Row 3 headers, and stock records."""
    db_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    db_path = db_tmp.name
    db_tmp.close()

    xlsx_tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    xlsx_path = xlsx_tmp.name
    xlsx_tmp.close()

    try:
        # Create a mock stocks table
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("""
                CREATE TABLE stocks (
                    id_stk INTEGER PRIMARY KEY,
                    stk_code TEXT,
                    isin TEXT,
                    company_name TEXT,
                    curr_avg_price REAL,
                    buy_qty INTEGER,
                    sell_qty INTEGER
                )
            """)
            conn.execute("""
                INSERT INTO stocks VALUES
                (1, 'HAL', 'INE066F01012', 'Hindustan Aeronautics Limited', 4850.50, 100, 20),
                (2, 'TCS', 'INE467B01029', 'Tata Consultancy Services', 3500.00, 50, 50)
            """)
            conn.commit()
        finally:
            conn.close()

        _init_valid_stockman_db(db_path, include_stocks=False, include_advice_log=True)
        _add_representation_tables(db_path)

        # Remove 0-byte NamedTemporaryFile placeholder so target represents a genuinely new workbook
        if os.path.exists(xlsx_path):
            os.remove(xlsx_path)

        # Write to Excel
        _, _, seq = drive_sync._read_investment_parameters_with_seq(xlsx_path)
        drive_sync.update_portfolio_excel(
            excel_path=xlsx_path,
            current_appetite=1800000.0,
            cash_available=150000.0,
            db_path=db_path,
            expected_seq=seq,
        )

        # Inspect generated workbook
        wb = openpyxl.load_workbook(xlsx_path, data_only=True)
        try:
            ws = wb.active

            # Check Row 1 and Row 2
            assert ws.cell(1, 1).value == "Current Appetite"
            assert ws.cell(1, 2).value == 1800000.0
            assert ws.cell(2, 1).value == "Cash Available for Investment"
            assert ws.cell(2, 2).value == 150000.0

            # Check Row 3 Headers
            expected_headers = [
                "id_stk",
                "stk_code",
                "isin",
                "company_name",
                "curr_avg_price",
                "current_qty",
                "curr_investment_amt",
            ]
            actual_headers = [ws.cell(3, c).value for c in range(1, 8)]
            assert actual_headers == expected_headers

            # Check Row 4 (HAL: qty = 100 - 20 = 80, amt = 80 * 4850.50 = 388040.0)
            assert ws.cell(4, 1).value == 1
            assert ws.cell(4, 2).value == "HAL"
            assert ws.cell(4, 3).value == "INE066F01012"
            assert ws.cell(4, 4).value == "Hindustan Aeronautics Limited"
            assert ws.cell(4, 5).value == 4850.50
            assert ws.cell(4, 6).value == 80
            assert ws.cell(4, 7).value == 388040.0

            # Check Row 5 (TCS: qty = 0, amt = 0)
            assert ws.cell(5, 1).value == 2
            assert ws.cell(5, 2).value == "TCS"
            assert ws.cell(5, 6).value == 0
            assert ws.cell(5, 7).value == 0.0

            # Verify Advice_Log sheet exists
            assert "Advice_Log" in wb.sheetnames
            ws_adv = wb["Advice_Log"]
            expected_adv_headers = [
                "Date of Advice",
                "The Advice Given",
                "Execution Status",
                "Execution Date",
                "Notes",
            ]
            assert [ws_adv.cell(1, c).value for c in range(1, 6)] == expected_adv_headers
        finally:
            wb.close()
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)
        if os.path.exists(xlsx_path):
            os.remove(xlsx_path)


def test_get_local_pick_of_the_day_with_temp_dir():
    """Verify get_local_pick_of_the_day prioritizes latest alias and glob files."""
    with tempfile.TemporaryDirectory() as temp_dir:
        test_file = os.path.join(temp_dir, "Pick_of_the_day_20261023.md")
        with open(test_file, "w", encoding="utf-8") as f:
            f.write("# 🏆 Pick of the Day Content")

        res = drive_sync.get_local_pick_of_the_day(data_dir=temp_dir)
        assert res is not None
        content, fname, mtime = res
        assert "# 🏆 Pick of the Day Content" in content
        assert fname == "Pick_of_the_day_20261023.md"


def test_upload_portfolio_to_drive_mock():
    """Verify upload_portfolio_to_drive handles folder lookup and file create/update."""
    mock_service = MagicMock()
    mock_files = mock_service.files.return_value

    # 1. Folder search returns Finance folder id 'folder_123'
    mock_files.list.return_value.execute.side_effect = [
        {"files": [{"id": "folder_123", "name": "Finance"}]},  # Folder list
        {"files": [{"id": "file_456", "name": "StockMan_Portfolio.xlsx"}]},  # File list
    ]
    mock_files.update.return_value.execute.return_value = {
        "id": "file_456",
        "name": "StockMan_Portfolio.xlsx",
        "modifiedTime": "2026-10-23T10:00:00Z",
    }

    tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    tmp_path = tmp.name
    tmp.close()

    try:
        res = drive_sync.upload_portfolio_to_drive(mock_service, tmp_path, folder_name="Finance")
        assert res["id"] == "file_456"
        assert res["status"] == "updated"
        assert mock_files.update.called
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def test_download_latest_pick_of_the_day_raw_markdown_native_media():
    """Verify download_latest_pick_of_the_day downloads raw text/markdown natively with alt=media."""
    mock_service = MagicMock()
    mock_files = mock_service.files.return_value

    # Folder list returns 'folder_123', files list returns Pick_of_the_day markdown file
    raw_markdown = (
        "# 🏆 Pick of the Day Report\n\n"
        "| Rank | Code | Score | Action |\n"
        "| :--- | :--- | :---- | :----- |\n"
        "| 1 | HDFC | 92 | ADD |\n"
    )

    mock_files.list.return_value.execute.side_effect = [
        {"files": [{"id": "folder_123", "name": "Finance"}]},
        {
            "files": [
                {
                    "id": "file_markdown_789",
                    "name": "Pick_of_the_day_20261023.md",
                    "mimeType": "text/markdown",
                    "createdTime": "2026-10-23T08:00:00Z",
                    "modifiedTime": "2026-10-23T08:30:00Z",
                }
            ]
        },
    ]

    with patch("StockMan.drive_sync.MediaIoBaseDownload") as mock_downloader_cls:
        mock_instance = MagicMock()
        # Simulate downloader writing content to stream
        def fake_next_chunk():
            return None, True

        mock_instance.next_chunk.side_effect = fake_next_chunk
        mock_downloader_cls.return_value = mock_instance

        with tempfile.TemporaryDirectory() as temp_dir:
            # Inject fake content into the buffer stream
            def mock_init(fh, req):
                fh.write(raw_markdown.encode("utf-8"))
                return mock_instance

            mock_downloader_cls.side_effect = mock_init

            res = drive_sync.download_latest_pick_of_the_day(
                mock_service, folder_name="Finance", dest_dir=temp_dir
            )
            assert res is not None
            saved_path, md_filename = res
            assert md_filename == "Pick_of_the_day_20261023.md"
            assert os.path.exists(saved_path)

            with open(saved_path, "r", encoding="utf-8") as f:
                content = f.read()

            # Verify markdown table pipes are intact
            assert "| Rank | Code | Score | Action |" in content
            assert "| 1 | HDFC | 92 | ADD |" in content

            # Check standard alias file was also saved as .md
            alias_path = os.path.join(temp_dir, "Pick_of_the_day_latest.md")
            assert os.path.exists(alias_path)
            with open(alias_path, "r", encoding="utf-8") as f_alias:
                assert "| 1 | HDFC | 92 | ADD |" in f_alias.read()


def test_download_google_doc_exports_as_markdown():
    """Verify that Google Docs (application/vnd.google-apps.document) are exported with mimeType=text/markdown."""
    mock_service = MagicMock()
    mock_files = mock_service.files.return_value

    mock_doc_content = (
        "# 🏆 Google Doc Pick of the Day\n\n"
        "| Sector | Weight % |\n"
        "| :----- | :------- |\n"
        "| Defense | 39.50% |\n"
    ).encode("utf-8")

    mock_files.list.return_value.execute.side_effect = [
        {"files": [{"id": "folder_123", "name": "Finance"}]},
        {
            "files": [
                {
                    "id": "doc_pick_999",
                    "name": "Pick_of_the_day_Doc.md",
                    "mimeType": "application/vnd.google-apps.document",
                }
            ]
        },
    ]

    mock_export = mock_files.export_media.return_value
    mock_export.execute.return_value = mock_doc_content

    with tempfile.TemporaryDirectory() as temp_dir:
        res = drive_sync.download_latest_pick_of_the_day(
            mock_service, folder_name="Finance", dest_dir=temp_dir
        )
        assert res is not None
        saved_path, md_name = res
        assert md_name == "Pick_of_the_day_Doc.md"
        assert os.path.exists(saved_path)

        with open(saved_path, "r", encoding="utf-8") as f:
            content = f.read()

        assert "| Sector | Weight % |" in content
        assert "| Defense | 39.50% |" in content
        mock_files.export_media.assert_called_with(
            fileId="doc_pick_999", mimeType="text/markdown"
        )


def test_get_current_day_cycle_start():
    """Verify 8:00 AM cycle boundary calculations."""
    from datetime import datetime

    # Scenario A: Exactly at 8:00 AM
    dt_8am = datetime(2026, 10, 24, 8, 0, 0)
    cycle = drive_sync.get_current_day_cycle_start(dt_8am)
    assert cycle == datetime(2026, 10, 24, 8, 0, 0)

    # Scenario B: Afternoon (2:30 PM)
    dt_afternoon = datetime(2026, 10, 24, 14, 30, 0)
    cycle = drive_sync.get_current_day_cycle_start(dt_afternoon)
    assert cycle == datetime(2026, 10, 24, 8, 0, 0)

    # Scenario C: Early Morning (7:59 AM) -> belongs to yesterday's 8:00 AM cycle
    dt_early = datetime(2026, 10, 24, 7, 59, 59)
    cycle = drive_sync.get_current_day_cycle_start(dt_early)
    assert cycle == datetime(2026, 10, 23, 8, 0, 0)


def test_should_prompt_user_today_logic():
    """Verify once-a-day (8:00 AM cycle) prompt check."""
    import json
    from datetime import datetime

    with tempfile.TemporaryDirectory() as temp_dir:
        state_file = os.path.join(temp_dir, "test_state.json")
        fake_excel = os.path.join(temp_dir, "fake.xlsx")

        # 1. No state file, no excel -> should prompt
        now_morning = datetime(2026, 10, 24, 9, 0, 0)
        assert drive_sync.should_prompt_user_today(state_file=state_file, excel_path=fake_excel, now=now_morning) is True

        # 2. Record completion at 9:05 AM on 2026-10-24
        completed_at = datetime(2026, 10, 24, 9, 5, 0)
        drive_sync.record_startup_prompt_completed(
            1800000.0, 150000.0, state_file=state_file, timestamp=completed_at
        )

        # 3. Same day at 2:00 PM -> should NOT prompt
        now_afternoon = datetime(2026, 10, 24, 14, 0, 0)
        assert drive_sync.should_prompt_user_today(state_file=state_file, excel_path=fake_excel, now=now_afternoon) is False

        # 4. Next day before 8:00 AM (e.g. 7:30 AM) -> same cycle -> should NOT prompt
        next_early = datetime(2026, 10, 25, 7, 30, 0)
        assert drive_sync.should_prompt_user_today(state_file=state_file, excel_path=fake_excel, now=next_early) is False

        # 5. Next day after 8:00 AM (e.g. 8:01 AM) -> new cycle -> SHOULD prompt
        next_cycle = datetime(2026, 10, 25, 8, 1, 0)
        assert drive_sync.should_prompt_user_today(state_file=state_file, excel_path=fake_excel, now=next_cycle) is True


def test_fetch_live_cmp_with_ns_suffix():
    """Verify fetch_live_cmp appends .NS for NSE equities and queries yfinance."""
    with patch("StockMan.drive_sync.yf") as mock_yf:
        mock_ticker_instance = MagicMock()
        mock_ticker_instance.fast_info = {"lastPrice": 1250.50}
        mock_yf.Ticker.return_value = mock_ticker_instance

        # Test ticker without suffix
        cmp1 = drive_sync.fetch_live_cmp("INFY")
        mock_yf.Ticker.assert_called_with("INFY.NS")
        assert cmp1 == 1250.50

        # Test ticker with existing .NS suffix
        cmp2 = drive_sync.fetch_live_cmp("TCS.NS")
        mock_yf.Ticker.assert_called_with("TCS.NS")
        assert cmp2 == 1250.50


def test_build_portfolio_dataframe_pnl_calculations():
    """Verify build_portfolio_dataframe computes Unrealized PnL Amount and Percentage accurately."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name

    try:
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("""
                CREATE TABLE stocks (
                    id_stk INTEGER PRIMARY KEY,
                    stk_code TEXT,
                    isin TEXT,
                    company_name TEXT,
                    curr_avg_price REAL,
                    buy_qty INTEGER,
                    sell_qty INTEGER
                )
            """)
            conn.execute("""
                INSERT INTO stocks VALUES
                (1, 'HAL', 'INE066F01012', 'Hindustan Aeronautics Limited', 4000.0, 50, 10),
                (2, 'TCS', 'INE467B01029', 'Tata Consultancy Services', 3000.0, 20, 0),
                (3, 'ZERO_AVG', 'INE000000000', 'Zero Average Scrip', 0.0, 10, 0)
            """)
            conn.commit()
        finally:
            conn.close()

        mock_prices = {
            "HAL": 5000.0,
            "TCS": 2700.0,
            "ZERO_AVG": 100.0,
        }
        with patch("StockMan.drive_sync.fetch_multiple_cmp", return_value=mock_prices):
            df = drive_sync.build_portfolio_dataframe(db_path=db_path)

        assert "CMP" in df.columns
        assert "Unrealized_PnL_Amount" in df.columns
        assert "Unrealized_PnL_Percentage" in df.columns

        row_hal = df[df["stk_code"] == "HAL"].iloc[0]
        assert row_hal["CMP"] == 5000.0
        assert row_hal["Unrealized_PnL_Amount"] == 40000.0
        assert row_hal["Unrealized_PnL_Percentage"] == 25.0

        row_tcs = df[df["stk_code"] == "TCS"].iloc[0]
        assert row_tcs["CMP"] == 2700.0
        assert row_tcs["Unrealized_PnL_Amount"] == -6000.0
        assert row_tcs["Unrealized_PnL_Percentage"] == -10.0

        row_zero = df[df["stk_code"] == "ZERO_AVG"].iloc[0]
        assert row_zero["CMP"] == 100.0
        assert row_zero["Unrealized_PnL_Amount"] == 1000.0
        assert row_zero["Unrealized_PnL_Percentage"] == 0.0

    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_update_portfolio_excel_exports_pnl_columns():
    """Verify update_portfolio_excel writes the three new columns to StockMan_Portfolio.xlsx."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f_db, \
         tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as f_xlsx:
        db_path = f_db.name
        xlsx_path = f_xlsx.name

    try:
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("""
                CREATE TABLE stocks (
                    id_stk INTEGER PRIMARY KEY,
                    stk_code TEXT,
                    isin TEXT,
                    company_name TEXT,
                    curr_avg_price REAL,
                    buy_qty INTEGER,
                    sell_qty INTEGER
                )
            """)
            conn.execute("""
                INSERT INTO stocks VALUES
                (1, 'INFY', 'INE009A01021', 'Infosys Ltd', 1500.0, 100, 0)
            """)
            conn.commit()
        finally:
            conn.close()

        _init_valid_stockman_db(db_path, include_stocks=False, include_advice_log=True)
        _add_representation_tables(db_path)

        # Remove 0-byte NamedTemporaryFile placeholder so target represents a genuinely new workbook
        if os.path.exists(xlsx_path):
            os.remove(xlsx_path)

        _, _, seq = drive_sync._read_investment_parameters_with_seq(xlsx_path)
        with patch("StockMan.drive_sync.fetch_multiple_cmp", return_value={"INFY": 1800.0}):
            out_file = drive_sync.update_portfolio_excel(
                excel_path=xlsx_path,
                current_appetite=1000000.0,
                cash_available=50000.0,
                db_path=db_path,
                expected_seq=seq,
            )

        assert out_file == xlsx_path
        wb = openpyxl.load_workbook(xlsx_path, data_only=True)
        try:
            ws = wb["Portfolio"]

            # Row 3 headers must include CMP, Unrealized_PnL_Amount, Unrealized_PnL_Percentage
            headers = [ws.cell(3, c).value for c in range(1, 11)]
            assert headers == [
                "id_stk",
                "stk_code",
                "isin",
                "company_name",
                "curr_avg_price",
                "current_qty",
                "curr_investment_amt",
                "CMP",
                "Unrealized_PnL_Amount",
                "Unrealized_PnL_Percentage",
            ]

            # Row 4 values
            assert ws.cell(4, 2).value == "INFY"
            assert ws.cell(4, 5).value == 1500.0
            assert ws.cell(4, 6).value == 100
            assert ws.cell(4, 7).value == 150000.0
            assert ws.cell(4, 8).value == 1800.0   # CMP
            assert ws.cell(4, 9).value == 30000.0  # (1800 - 1500) * 100
            assert ws.cell(4, 10).value == 20.0    # ((1800 - 1500) / 1500) * 100
        finally:
            wb.close()
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)
        if os.path.exists(xlsx_path):
            os.remove(xlsx_path)


def test_upload_portfolio_to_drive_auto_authenticate():
    """Verify upload_portfolio_to_drive calls get_drive_service when service is None."""
    mock_service = MagicMock()
    mock_files = mock_service.files.return_value
    mock_files.list.return_value.execute.side_effect = [
        {"files": [{"id": "folder_123", "name": "Finance"}]},
        {"files": [{"id": "file_auto_789", "name": "StockMan_Portfolio.xlsx"}]},
    ]
    mock_files.update.return_value.execute.return_value = {
        "id": "file_auto_789",
        "name": "StockMan_Portfolio.xlsx",
        "modifiedTime": "2026-11-01T10:00:00Z",
    }

    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        tmp_path = tmp.name

    try:
        with patch("StockMan.drive_sync.get_drive_service", return_value=mock_service) as mock_get_svc:
            res = drive_sync.upload_portfolio_to_drive(service=None, file_path=tmp_path, folder_name="Finance")
            assert mock_get_svc.called
            assert res["id"] == "file_auto_789"
            assert res["status"] == "updated"
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def test_upload_portfolio_to_drive_creates_new_when_no_existing():
    """Verify upload_portfolio_to_drive creates a new file dynamically if not existing."""
    mock_service = MagicMock()
    mock_files = mock_service.files.return_value
    # 1. Folder exists
    # 2. File not found in folder
    # 3. File not found globally
    mock_files.list.return_value.execute.side_effect = [
        {"files": [{"id": "folder_123", "name": "Finance"}]},
        {"files": []},
        {"files": []},
    ]
    mock_files.create.return_value.execute.return_value = {
        "id": "new_created_file_999",
        "name": "StockMan_Portfolio.xlsx",
        "modifiedTime": "2026-11-01T11:00:00Z",
    }

    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        tmp_path = tmp.name

    try:
        res = drive_sync.upload_portfolio_to_drive(mock_service, file_path=tmp_path, folder_name="Finance")
        assert res["id"] == "new_created_file_999"
        assert res["status"] == "created"
        assert mock_files.create.called
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def test_download_latest_pick_of_the_day_ranks_by_date_and_time():
    """Verify download_latest_pick_of_the_day dynamically selects the newest dated file."""
    mock_service = MagicMock()
    mock_files = mock_service.files.return_value

    files_list = [
        {
            "id": "file_oct28",
            "name": "Pick_of_the_day_2026-10-28.md",
            "mimeType": "application/vnd.google-apps.document",
            "modifiedTime": "2026-10-28T10:00:00Z",
        },
        {
            "id": "file_nov01_latest",
            "name": "Pick_of_the_day_2026-11-01.md",
            "mimeType": "application/vnd.google-apps.document",
            "modifiedTime": "2026-11-01T07:20:00Z",
        },
        {
            "id": "file_oct30",
            "name": "Pick_of_the_day_2026-10-30.md",
            "mimeType": "application/vnd.google-apps.document",
            "modifiedTime": "2026-10-30T10:00:00Z",
        },
    ]

    # No files in Finance folder, search global returns files_list
    mock_files.list.return_value.execute.side_effect = [
        {"files": [{"id": "folder_123", "name": "Finance"}]},
        {"files": []},         # folder search empty
        {"files": files_list}, # global search
    ]

    mock_export = mock_files.export_media.return_value
    mock_export.execute.return_value = b"# Latest 2026-11-01 Advice Report\n| Stock | Score |\n| HAL | 95 |"

    with tempfile.TemporaryDirectory() as temp_dir:
        res = drive_sync.download_latest_pick_of_the_day(
            service=mock_service,
            folder_name="Finance",
            dest_dir=temp_dir,
            sync_to_workspace_root=False,
        )
        assert res is not None
        saved_alias, md_filename = res
        assert md_filename == "Pick_of_the_day_2026-11-01.md"
        assert os.path.exists(saved_alias)

        # Check export media called for the latest file ID
        mock_files.export_media.assert_called_with(
            fileId="file_nov01_latest", mimeType="text/markdown"
        )

        with open(saved_alias, "r", encoding="utf-8") as f:
            content = f.read()
        assert "Latest 2026-11-01 Advice Report" in content
        assert "| HAL | 95 |" in content


def test_sync_two_way_pipeline_orchestration():
    """Verify sync_two_way_pipeline executes both upload and download seamlessly."""
    mock_service = MagicMock()
    mock_files = mock_service.files.return_value

    # Upload mocks: folder list, file list (found in folder)
    # Download mocks: folder list, file list (found)
    mock_files.list.return_value.execute.side_effect = [
        {"files": [{"id": "folder_fin", "name": "Finance"}]},
        {"files": [{"id": "file_portfolio_111", "name": "StockMan_Portfolio.xlsx"}]},
        {"files": [{"id": "folder_fin", "name": "Finance"}]},
        {
            "files": [
                {
                    "id": "file_pod_222",
                    "name": "Pick_of_the_day_2026-11-01.md",
                    "mimeType": "application/vnd.google-apps.document",
                    "modifiedTime": "2026-11-01T08:00:00Z",
                }
            ]
        },
    ]

    mock_files.update.return_value.execute.return_value = {
        "id": "file_portfolio_111",
        "name": "StockMan_Portfolio.xlsx",
        "modifiedTime": "2026-11-01T12:00:00Z",
    }
    mock_export = mock_files.export_media.return_value
    mock_export.execute.return_value = b"# Pipeline Pick of the Day Report"

    with tempfile.TemporaryDirectory() as temp_dir:
        temp_excel = os.path.join(temp_dir, "StockMan_Portfolio.xlsx")
        temp_db = os.path.join(temp_dir, "pipeline_test.db")
        _assert_not_live_data_path(temp_excel)
        _assert_not_live_data_path(temp_db)
        _init_valid_stockman_db(temp_db)
        # Initialize excel against an isolated temporary DB
        drive_sync.update_portfolio_excel(excel_path=temp_excel, db_path=temp_db)

        res = drive_sync.sync_two_way_pipeline(
            service=mock_service,
            excel_path=temp_excel,
            db_path=temp_db,
            folder_name="Finance",
            dest_dir=temp_dir,
            sync_to_workspace_root=False,
        )

        assert res["success"] is True
        assert res["upload_result"]["id"] == "file_portfolio_111"
        assert res["upload_result"]["status"] == "updated"
        assert res["download_result"][1] == "Pick_of_the_day_2026-11-01.md"
        assert os.path.exists(res["downloaded_file"])


def test_download_latest_pick_of_the_day_prioritizes_higher_version_number():
    """Verify Pick_of_the_day_2026-11-01_v3 is ranked higher than Pick_of_the_day_2026-11-01 even if v1 was touched later."""
    mock_service = MagicMock()
    mock_files = mock_service.files.return_value

    files_list = [
        {
            "id": "file_v1",
            "name": "Pick_of_the_day_2026-11-01.md",
            "mimeType": "application/vnd.google-apps.document",
            "createdTime": "2026-11-01T06:44:41.743Z",
            "modifiedTime": "2026-11-01T07:20:30.635Z",  # touched later
        },
        {
            "id": "file_v3",
            "name": "Pick_of_the_day_2026-11-01_v3.md",
            "mimeType": "application/vnd.google-apps.document",
            "createdTime": "2026-11-01T07:18:09.636Z",  # created later
            "modifiedTime": "2026-11-01T07:18:11.461Z",
        },
    ]

    mock_files.list.return_value.execute.side_effect = [
        {"files": [{"id": "folder_123", "name": "Finance"}]},
        {"files": []},         # folder search empty
        {"files": files_list}, # global search
    ]

    mock_export = mock_files.export_media.return_value
    mock_export.execute.return_value = b"# Version 3 Intelligence Report"

    with tempfile.TemporaryDirectory() as temp_dir:
        res = drive_sync.download_latest_pick_of_the_day(
            service=mock_service,
            folder_name="Finance",
            dest_dir=temp_dir,
            sync_to_workspace_root=False,
        )
        assert res is not None
        saved_alias, md_filename = res
        assert md_filename == "Pick_of_the_day_2026-11-01_v3.md"
        mock_files.export_media.assert_called_with(
            fileId="file_v3", mimeType="text/markdown"
        )


def test_adjust_cash_for_trade_buy():
    """Verify that a BUY trade decreases available cash in the Excel file."""
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp_xlsx, \
         tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp_db:
        xlsx_path = tmp_xlsx.name
        db_path = tmp_db.name

    try:
        # 1. Initialize excel with Appetite=1500000, Cash=100000
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Portfolio"
        ws.cell(1, 1, "Current Appetite")
        ws.cell(1, 2, 1500000.0)
        ws.cell(2, 1, "Cash Available for Investment")
        ws.cell(2, 2, 100000.0)
        wb.save(xlsx_path)
        wb.close()
        _init_valid_stockman_db(db_path)

        # 2. Execute BUY trade for net 25,000
        new_cash, app, out_path = drive_sync.adjust_cash_for_trade(
            trade_type="BUY",
            net_amount=25000.0,
            excel_path=xlsx_path,
            db_path=db_path,
            trigger_drive_upload=False,
        )

        assert new_cash == 75000.0
        assert app == 1500000.0

        # 3. Read directly from Excel file on disk to confirm persistence
        read_app, read_cash = drive_sync.read_investment_parameters(xlsx_path)
        assert read_app == 1500000.0
        assert read_cash == 75000.0
    finally:
        for p in (xlsx_path, db_path):
            if os.path.exists(p):
                os.remove(p)


def test_adjust_cash_for_trade_sell():
    """Verify that a SELL trade increases available cash in the Excel file."""
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp_xlsx, \
         tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp_db:
        xlsx_path = tmp_xlsx.name
        db_path = tmp_db.name

    try:
        # Initialize with Cash=50,000
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Portfolio"
        ws.cell(1, 1, "Current Appetite")
        ws.cell(1, 2, 1000000.0)
        ws.cell(2, 1, "Cash Available for Investment")
        ws.cell(2, 2, 50000.0)
        wb.save(xlsx_path)
        wb.close()
        _init_valid_stockman_db(db_path)

        # Execute SELL trade for net 40,000
        new_cash, app, out_path = drive_sync.adjust_cash_for_trade(
            trade_type="SELL",
            net_amount=40000.0,
            excel_path=xlsx_path,
            db_path=db_path,
            trigger_drive_upload=False,
        )

        assert new_cash == 90000.0
        assert app == 1000000.0

        read_app, read_cash = drive_sync.read_investment_parameters(xlsx_path)
        assert read_cash == 90000.0
    finally:
        for p in (xlsx_path, db_path):
            if os.path.exists(p):
                os.remove(p)


def test_adjust_cash_for_trades_batch():
    """Verify multiple trades in a batch (e.g. Zerodha) compute correct net cash delta."""
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp_xlsx, \
         tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp_db:
        xlsx_path = tmp_xlsx.name
        db_path = tmp_db.name

    try:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Portfolio"
        ws.cell(1, 1, "Current Appetite")
        ws.cell(1, 2, 2000000.0)
        ws.cell(2, 1, "Cash Available for Investment")
        ws.cell(2, 2, 100000.0)
        wb.save(xlsx_path)
        wb.close()
        _init_valid_stockman_db(db_path)

        # Trades: BUY 30,000, BUY 15,000, SELL 60,000 -> net delta: -30k - 15k + 60k = +15,000
        batch = [
            {"trade_type_trd": "BUY", "net_amt_trd": 30000.0},
            {"trade_type_trd": "BUY", "net_amt_trd": 15000.0},
            {"trade_type_trd": "SELL", "net_amt_trd": 60000.0},
        ]
        new_cash, app, _ = drive_sync.adjust_cash_for_trades(
            trades=batch,
            excel_path=xlsx_path,
            db_path=db_path,
            trigger_drive_upload=False,
        )
        assert new_cash == 115000.0
        assert app == 2000000.0

        read_app, read_cash = drive_sync.read_investment_parameters(xlsx_path)
        assert read_cash == 115000.0
    finally:
        for p in (xlsx_path, db_path):
            if os.path.exists(p):
                os.remove(p)


def test_update_available_cash_in_excel_direct(isolate_drive_sync_data_paths):
    """Verify fast in-place cash update function modifies cell (2, 2)."""
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp_xlsx:
        xlsx_path = tmp_xlsx.name

    _assert_not_live_data_path(xlsx_path)
    _assert_not_live_data_path(drive_sync.STATE_FILE_PATH)
    _assert_not_live_data_path(shared_globals.STOCK_DB_PATH)

    try:
        _init_valid_stockman_db(isolate_drive_sync_data_paths["db_path"])
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Portfolio"
        ws.cell(1, 1, "Current Appetite")
        ws.cell(1, 2, 1800000.0)
        ws.cell(2, 1, "Cash Available for Investment")
        ws.cell(2, 2, 50000.0)
        wb.save(xlsx_path)
        wb.close()

        _, _, seq = drive_sync._read_investment_parameters_with_seq(xlsx_path)
        ok = drive_sync.update_available_cash_in_excel(
            new_cash=62500.50,
            excel_path=xlsx_path,
            expected_seq=seq,
        )
        assert ok is True

        read_app, read_cash = drive_sync.read_investment_parameters(xlsx_path)
        assert read_app == 1800000.0
        assert read_cash == 62500.50
    finally:
        if os.path.exists(xlsx_path):
            os.remove(xlsx_path)


def test_update_portfolio_excel_preserves_existing_values():
    """Verify update_portfolio_excel without arguments preserves existing appetite and cash."""
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp_xlsx, \
         tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp_db:
        xlsx_path = tmp_xlsx.name
        db_path = tmp_db.name

    try:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Portfolio"
        ws.cell(1, 1, "Current Appetite")
        ws.cell(1, 2, 2200000.0)
        ws.cell(2, 1, "Cash Available for Investment")
        ws.cell(2, 2, 175000.0)
        wb.save(xlsx_path)
        wb.close()
        _init_valid_stockman_db(db_path)

        # Call with no appetite and cash specified
        drive_sync.update_portfolio_excel(excel_path=xlsx_path, db_path=db_path)

        # Confirm they were NOT overwritten by 1000000 and 50000
        read_app, read_cash = drive_sync.read_investment_parameters(xlsx_path)
        assert read_app == 2200000.0
        assert read_cash == 175000.0
    finally:
        for p in (xlsx_path, db_path):
            if os.path.exists(p):
                os.remove(p)


def test_parse_investment_parameter():
    """Verify parsing of investment parameters: allow_negative=True vs False."""
    # Positive numbers
    assert drive_sync.parse_investment_parameter("50000") == 50000.0
    assert drive_sync.parse_investment_parameter("1,25,000.50") == 125000.50
    assert drive_sync.parse_investment_parameter("₹ 50,000.00") == 50000.0
    assert drive_sync.parse_investment_parameter("0") == 0.0

    # Negative numbers with allow_negative=False (Appetite)
    assert drive_sync.parse_investment_parameter("-50000", allow_negative=False) is None
    assert drive_sync.parse_investment_parameter("-₹ 50,000", allow_negative=False) is None
    assert drive_sync.parse_investment_parameter("(50,000)", allow_negative=False) is None

    # Negative numbers with allow_negative=True (Cash Available)
    assert drive_sync.parse_investment_parameter("-50000", allow_negative=True) == -50000.0
    assert drive_sync.parse_investment_parameter("-50,000.75", allow_negative=True) == -50000.75
    assert drive_sync.parse_investment_parameter("-₹ 50,000.00", allow_negative=True) == -50000.0
    assert drive_sync.parse_investment_parameter("(50,000)", allow_negative=True) == -50000.0
    assert drive_sync.parse_investment_parameter("(₹ 1,20,500.50)", allow_negative=True) == -120500.50

    # Invalid values
    assert drive_sync.parse_investment_parameter("", allow_negative=True) is None
    assert drive_sync.parse_investment_parameter("   ", allow_negative=True) is None
    assert drive_sync.parse_investment_parameter("abc", allow_negative=True) is None
    assert drive_sync.parse_investment_parameter("--100", allow_negative=True) is None


def test_read_and_write_negative_cash_in_excel():
    """Verify writing and reading negative cash available in Portfolio Excel."""
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp_xlsx, \
         tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp_db:
        xlsx_path = tmp_xlsx.name
        db_path = tmp_db.name

    try:
        _init_valid_stockman_db(db_path)
        # Remove 0-byte NamedTemporaryFile placeholder so target represents a genuinely new workbook
        if os.path.exists(xlsx_path):
            os.remove(xlsx_path)
        _, _, seq = drive_sync._read_investment_parameters_with_seq(xlsx_path)
        drive_sync.update_portfolio_excel(
            excel_path=xlsx_path,
            current_appetite=2000000.0,
            cash_available=-35000.50,
            db_path=db_path,
            expected_seq=seq,
        )

        read_app, read_cash = drive_sync.read_investment_parameters(xlsx_path)
        assert read_app == 2000000.0
        assert read_cash == -35000.50
    finally:
        for p in (xlsx_path, db_path):
            if os.path.exists(p):
                os.remove(p)


@contextmanager
def _isolated_tk_root(monkeypatch):
    """Provide a withdrawn Tk root with deterministic Toplevel, grab, and after cleanup."""
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tkinter not available")

    owned_toplevels: list[tk.Toplevel] = []
    scheduled_after_ids: list[str] = []
    initial_after_ids: set[str] = set()
    orig_toplevel_init = tk.Toplevel.__init__
    orig_misc_after = tk.Misc.after
    orig_misc_after_idle = tk.Misc.after_idle

    def _belongs_to_root(widget) -> bool:
        try:
            return widget.tk is root.tk
        except Exception:
            return False

    def _tracked_toplevel_init(self, master=None, *args, **kwargs):
        orig_toplevel_init(self, master, *args, **kwargs)
        if _belongs_to_root(self) and self not in owned_toplevels:
            owned_toplevels.append(self)

    def _tracked_after(self, ms, func=None, *args):
        cb_id = orig_misc_after(self, ms, func, *args)
        if func is not None and cb_id and _belongs_to_root(self):
            scheduled_after_ids.append(cb_id)
        return cb_id

    def _tracked_after_idle(self, func, *args):
        cb_id = orig_misc_after_idle(self, func, *args)
        if cb_id and _belongs_to_root(self):
            scheduled_after_ids.append(cb_id)
        return cb_id

    try:
        try:
            root.withdraw()
        except tk.TclError:
            pytest.skip("Tkinter not available")
        initial_after_ids = set(root.tk.splitlist(root.tk.call("after", "info")))
        monkeypatch.setattr(tk.Toplevel, "__init__", _tracked_toplevel_init)
        monkeypatch.setattr(tk.Misc, "after", _tracked_after)
        monkeypatch.setattr(tk.Misc, "after_idle", _tracked_after_idle)
        yield root
    finally:
        # 1. Cancel Tcl after()/after_idle() callbacks owned by this root interpreter
        try:
            current_after_ids = (
                set(root.tk.splitlist(root.tk.call("after", "info"))) - initial_after_ids
            )
        except tk.TclError:
            current_after_ids = set()
        for cb_id in list(dict.fromkeys([*scheduled_after_ids, *current_after_ids])):
            try:
                root.after_cancel(cb_id)
            except tk.TclError:
                pass

        # 2. Release active grab from actual owning widget, then tracked/child windows
        try:
            grab_win = root.grab_current()
        except tk.TclError:
            grab_win = None
        if grab_win is not None and (
            grab_win is root
            or grab_win in owned_toplevels
            or str(grab_win).startswith(str(root))
        ):
            try:
                grab_win.grab_release()
            except tk.TclError:
                pass

        child_toplevels: list[tk.Toplevel] = []
        try:
            child_toplevels = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
        except tk.TclError:
            pass
        all_toplevels = list(dict.fromkeys([*reversed(owned_toplevels), *reversed(child_toplevels)]))
        for win in [*all_toplevels, root]:
            try:
                if win.winfo_exists():
                    win.grab_release()
            except tk.TclError:
                pass

        # 3. Destroy tracked and child Toplevels before destroying root
        for top in all_toplevels:
            try:
                if top.winfo_exists():
                    top.destroy()
            except tk.TclError:
                pass

        # 4. Destroy root safely
        try:
            if root.winfo_exists():
                root.destroy()
        except tk.TclError:
            pass


def test_prompt_startup_parameters_dialog_allows_negative_cash(monkeypatch):
    """Verify the modal allows confirming negative Cash Available for Investment."""
    with _isolated_tk_root(monkeypatch) as root:
        def fake_wait(self):
            for child in self.winfo_children():
                if isinstance(child, tk.Frame):
                    for sub in child.winfo_children():
                        if isinstance(sub, tk.Button) and "Confirm" in sub.cget("text"):
                            sub.invoke()
                            return
            self.destroy()

        monkeypatch.setattr(tk.Toplevel, "wait_window", fake_wait)

        res = drive_sync.prompt_startup_parameters_dialog(
            parent=root,
            default_appetite=1500000.0,
            default_cash=-45000.0,
        )
        assert res is not None
        app, cash = res
        assert app == 1500000.0
        assert cash == -45000.0


def test_prompt_startup_parameters_dialog_edit_negative_cash(monkeypatch):
    """Verify user can type a negative cash amount and submit successfully."""
    with _isolated_tk_root(monkeypatch) as root:
        def fake_wait(self):
            entries = []
            for child in self.winfo_children():
                if isinstance(child, tk.Frame):
                    for sub in child.winfo_children():
                        if isinstance(sub, tk.Entry):
                            entries.append(sub)
            assert len(entries) >= 2
            app_entry, cash_entry = entries[0], entries[1]
            cash_entry.delete(0, tk.END)
            cash_entry.insert(0, "-1,25,000.50")

            for child in self.winfo_children():
                if isinstance(child, tk.Frame):
                    for sub in child.winfo_children():
                        if isinstance(sub, tk.Button) and "Confirm" in sub.cget("text"):
                            sub.invoke()
                            return

        monkeypatch.setattr(tk.Toplevel, "wait_window", fake_wait)

        res = drive_sync.prompt_startup_parameters_dialog(
            parent=root,
            default_appetite=1000000.0,
            default_cash=50000.0,
        )
        assert res is not None
        app, cash = res
        assert app == 1000000.0
        assert cash == -125000.50


def test_prompt_startup_parameters_dialog_rejects_negative_appetite(monkeypatch):
    """Verify Current Appetite must still be a positive number."""
    with _isolated_tk_root(monkeypatch) as root:
        error_text = []

        def fake_wait(self):
            entries = []
            err_lbl = None
            for child in self.winfo_children():
                if isinstance(child, tk.Frame):
                    for sub in child.winfo_children():
                        if isinstance(sub, tk.Entry):
                            entries.append(sub)
                        elif isinstance(sub, tk.Label) and sub.cget("fg") == "#f87171":
                            err_lbl = sub
            app_entry = entries[0]
            app_entry.delete(0, tk.END)
            app_entry.insert(0, "-500000")

            for child in self.winfo_children():
                if isinstance(child, tk.Frame):
                    for sub in child.winfo_children():
                        if isinstance(sub, tk.Button) and "Confirm" in sub.cget("text"):
                            sub.invoke()
                            if err_lbl:
                                error_text.append(err_lbl.cget("text"))
                            self.destroy()
                            return

        monkeypatch.setattr(tk.Toplevel, "wait_window", fake_wait)

        res = drive_sync.prompt_startup_parameters_dialog(
            parent=root,
            default_appetite=1000000.0,
            default_cash=50000.0,
        )
        assert res is None
        assert "Please enter a valid positive number for Current Appetite." in error_text


# =============================================================================
# WP-03 (STK-024A) Cash Workbook Update Reliability Verification Matrix
# =============================================================================


def _sha256_bytes(path: Path | str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _create_standard_portfolio_xlsx(
    path: Path | str,
    *,
    appetite: float = 1000000.0,
    cash: float = 100000.0,
) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Portfolio"
    ws.cell(1, 1, "Current Appetite")
    ws.cell(1, 2, appetite)
    ws.cell(2, 1, "Cash Available for Investment")
    ws.cell(2, 2, cash)
    for idx, col_name in enumerate(drive_sync._PORTFOLIO_COLUMNS, 1):
        ws.cell(3, idx, col_name)
    wb.create_sheet("Advice_Log")
    wb.save(path)
    wb.close()
    return Path(path)


def test_t24a_01_existing_canonical_update_preserves_custom_objects(isolate_drive_sync_data_paths, tmp_path):
    """T-24A-01: Canonical update with >0, <0, 0.0 appetite preserves custom sheets, formulas, styles, comments, charts."""
    from openpyxl.chart import BarChart, Reference
    from openpyxl.comments import Comment
    from openpyxl.styles import Font, PatternFill

    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path, include_representation_schema=False)
    _add_representation_tables(db_path, include_settings=False)
    # Configure 0.0 appetite in SQLite investment_settings
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS investment_settings (
                id INTEGER PRIMARY KEY,
                source_history_id INTEGER,
                appetite_amt REAL NOT NULL,
                overinvestment_capacity_amt REAL NOT NULL DEFAULT 0.0,
                effective_date TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        conn.execute(
            "INSERT OR REPLACE INTO investment_settings (id, appetite_amt, overinvestment_capacity_amt) VALUES (1, 0.0, 0.0)"
        )
        conn.commit()
    finally:
        conn.close()

    xlsx_path = Path(isolate_drive_sync_data_paths["excel_path"])
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Portfolio"
    ws.cell(1, 1, "Current Appetite")
    ws.cell(1, 2, 500000.0)
    ws.cell(2, 1, "Cash Available for Investment")
    ws.cell(2, 2, 75000.0)
    for idx, col_name in enumerate(drive_sync._PORTFOLIO_COLUMNS, 1):
        ws.cell(3, idx, col_name)

    ws_notes = wb.create_sheet("Custom_Notes")
    ws_notes["A1"] = "Buffer"
    ws_notes["B1"] = "=Portfolio!B2*0.1"
    ws_notes["A1"].font = Font(bold=True, color="112233")
    ws_notes["A1"].fill = PatternFill(start_color="EEEEEE", end_color="EEEEEE", fill_type="solid")
    ws_notes["A1"].comment = Comment("Keep note", "tester")

    ws_div = wb.create_sheet("Dividends")
    ws_div["A1"] = "Quarter"
    ws_div["B1"] = "Amount"
    ws_div["A2"] = "Q1"
    ws_div["B2"] = 1200
    ws_div["A3"] = "Q2"
    ws_div["B3"] = 1800
    chart = BarChart()
    chart.add_data(Reference(ws_div, min_col=2, min_row=1, max_row=3), titles_from_data=True)
    ws_div.add_chart(chart, "D2")

    wb.save(xlsx_path)
    wb.close()

    # Positive cash update with 0.0 configured appetite
    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(xlsx_path))
    res1 = drive_sync.update_cash_workbook(
        new_cash=125000.256,
        current_appetite=999999.0,
        excel_path=str(xlsx_path),
        db_path=db_path,
        expected_seq=seq0,
    )
    assert res1.outcome == drive_sync.ExportOutcome.CANONICAL_REPLACED
    assert res1.canonical_replaced is True
    assert res1.state_sync_attempted is True
    assert res1.state_sync_succeeded is True
    assert drive_sync.read_investment_parameters(str(xlsx_path)) == (0.0, 125000.26)

    # Negative cash update
    _, _, seq1 = drive_sync._read_investment_parameters_with_seq(str(xlsx_path))
    assert drive_sync.update_available_cash_in_excel(
        new_cash=-42000.5,
        excel_path=str(xlsx_path),
        db_path=db_path,
        expected_seq=seq1,
    ) is True
    assert drive_sync.read_investment_parameters(str(xlsx_path)) == (0.0, -42000.5)

    wb_after = openpyxl.load_workbook(xlsx_path, data_only=False)
    try:
        assert "Custom_Notes" in wb_after.sheetnames
        assert "Dividends" in wb_after.sheetnames
        assert wb_after["Custom_Notes"]["B1"].value == "=Portfolio!B2*0.1"
        assert wb_after["Custom_Notes"]["A1"].font.bold is True
        assert wb_after["Custom_Notes"]["A1"].comment.text == "Keep note"
        assert len(wb_after["Dividends"]._charts) == 1
    finally:
        wb_after.close()

    assert list(xlsx_path.parent.glob(".stockman_cash_*.tmp.xlsx")) == []


@pytest.mark.parametrize("bad_val", [None, True, False, "abc", float("nan"), float("inf"), float("-inf")])
def test_t24a_02_invalid_money_rejected_before_db_or_file_access(
    isolate_drive_sync_data_paths, monkeypatch, bad_val
):
    """T-24A-02: Non-numeric, bool, None, NaN, inf rejected before DB/workbook/JSON access (including D-05)."""
    xlsx_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"])
    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    xlsx_hash_before = _sha256_bytes(xlsx_path)
    state_hash_before = _sha256_bytes(state_path)
    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(xlsx_path))

    monkeypatch.setattr(
        drive_sync,
        "_validate_db_file_available",
        lambda *a, **kw: pytest.fail("DB must not be touched on invalid money input"),
    )
    monkeypatch.setattr(
        drive_sync,
        "_configured_appetite",
        lambda *a, **kw: pytest.fail("_configured_appetite must not be touched on invalid money input"),
    )

    with pytest.raises(drive_sync.WorkbookConstructionError):
        drive_sync.update_cash_workbook(bad_val, excel_path=str(xlsx_path), expected_seq=seq0)

    assert drive_sync.update_available_cash_in_excel(bad_val, excel_path=str(xlsx_path), expected_seq=seq0) is False

    if bad_val is not None:
        with pytest.raises(drive_sync.WorkbookConstructionError):
            drive_sync.export_portfolio_workbook(
                excel_path=str(xlsx_path),
                cash_available=bad_val,
                expected_seq=seq0,
            )
        with pytest.raises(drive_sync.WorkbookConstructionError):
            drive_sync.export_portfolio_workbook(
                excel_path=str(xlsx_path),
                current_appetite=bad_val,
            )

    assert _sha256_bytes(xlsx_path) == xlsx_hash_before
    assert _sha256_bytes(state_path) == state_hash_before


def test_t24a_03_canonical_lock_retry_succeeds_and_cleans_obsolete_fallback(
    isolate_drive_sync_data_paths, monkeypatch
):
    """T-24A-03: Canonical replacement PermissionError retried via retry_decider succeeds and removes fallback."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    xlsx_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=50000.0)
    fb_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["fallback_path"], cash=50000.0)

    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(xlsx_path))
    orig_replace = os.replace
    attempts = {"count": 0}
    decider_calls = []

    def _flaky_replace(src, dst):
        if os.path.normcase(os.path.abspath(dst)) == os.path.normcase(os.path.abspath(str(xlsx_path))):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise PermissionError("locked by Excel")
        return orig_replace(src, dst)

    def _retry_once(target, desc, exc):
        decider_calls.append((target, desc))
        return True

    monkeypatch.setattr(os, "replace", _flaky_replace)
    res = drive_sync.update_cash_workbook(
        new_cash=88000.0,
        excel_path=str(xlsx_path),
        db_path=db_path,
        expected_seq=seq0,
        retry_decider=_retry_once,
    )

    assert attempts["count"] == 2
    assert len(decider_calls) == 1
    assert res.outcome == drive_sync.ExportOutcome.CANONICAL_REPLACED
    assert res.cleanup_attempted is True
    assert res.cleanup_succeeded is True
    assert not fb_path.exists()
    assert drive_sync.read_investment_parameters(str(xlsx_path)) == (1000000.0, 88000.0)


def test_t24a_04_canonical_lock_cancel_or_none_saves_verified_fallback_and_json(
    isolate_drive_sync_data_paths, monkeypatch
):
    """T-24A-04: Canonical replacement lock cancelled (or retry_decider=None) saves atomic fallback and updates JSON."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    xlsx_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=50000.0)
    fb_path = Path(isolate_drive_sync_data_paths["fallback_path"])
    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    canon_hash_before = _sha256_bytes(xlsx_path)

    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(xlsx_path))
    orig_replace = os.replace

    def _lock_canon(src, dst):
        if os.path.normcase(os.path.abspath(dst)) == os.path.normcase(os.path.abspath(str(xlsx_path))):
            raise PermissionError("canonical locked")
        return orig_replace(src, dst)

    monkeypatch.setattr(os, "replace", _lock_canon)
    res = drive_sync.update_cash_workbook(
        new_cash=71250.0,
        excel_path=str(xlsx_path),
        db_path=db_path,
        expected_seq=seq0,
        retry_decider=lambda t, d, e: False,
    )

    assert res.outcome == drive_sync.ExportOutcome.FALLBACK_SAVED
    assert res.fallback_saved is True
    assert fb_path.exists()
    assert _sha256_bytes(xlsx_path) == canon_hash_before
    assert json.loads(state_path.read_text(encoding="utf-8"))["cash"] == 71250.0
    assert json.loads(state_path.read_text(encoding="utf-8"))["last_prompt_time"] == "2026-11-01T09:00:00"
    assert list(xlsx_path.parent.glob(".stockman_cash_*.tmp.xlsx")) == []


def test_t24a_05_read_lock_retry_and_cancel_with_lock_unheld_during_decider(
    isolate_drive_sync_data_paths, monkeypatch
):
    """T-24A-05: Read-lock retry/cancel releases _WORKBOOK_IO_LOCK before retry_decider and fixes O-08 dialog text."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    xlsx_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=50000.0)
    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    canon_hash_before = _sha256_bytes(xlsx_path)
    state_hash_before = _sha256_bytes(state_path)

    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(xlsx_path))
    orig_load = openpyxl.load_workbook
    lock_free_observed = []

    def _probe_lock_free():
        # Verify another thread cannot be blocked by _WORKBOOK_IO_LOCK during retry_decider
        acquired_in_thread = []
        def _worker():
            got = drive_sync._WORKBOOK_IO_LOCK.acquire(blocking=False)
            acquired_in_thread.append(got)
            if got:
                drive_sync._WORKBOOK_IO_LOCK.release()
        th = __import__("threading").Thread(target=_worker)
        th.start()
        th.join(timeout=2.0)
        lock_free_observed.append(acquired_in_thread == [True])

    # 1. Cancel on read lock -> aborts cleanly without touching canonical, fallback, or JSON
    def _always_lock_read(*args, **kwargs):
        raise PermissionError("read locked")

    def _cancel_decider(target, desc, exc):
        _probe_lock_free()
        return False

    monkeypatch.setattr(openpyxl, "load_workbook", _always_lock_read)
    assert drive_sync.update_available_cash_in_excel(
        60000.0, excel_path=str(xlsx_path), db_path=db_path, expected_seq=seq0, retry_decider=_cancel_decider
    ) is False
    assert lock_free_observed == [True]
    assert _sha256_bytes(xlsx_path) == canon_hash_before
    assert _sha256_bytes(state_path) == state_hash_before
    assert not Path(isolate_drive_sync_data_paths["fallback_path"]).exists()

    # 2. Retry on read lock -> succeeds on second attempt
    read_attempts = {"n": 0}
    def _flaky_read(*args, **kwargs):
        read_attempts["n"] += 1
        if read_attempts["n"] == 1:
            raise PermissionError("transient read lock")
        return orig_load(*args, **kwargs)

    monkeypatch.setattr(openpyxl, "load_workbook", _flaky_read)
    res = drive_sync.update_cash_workbook(
        61000.0,
        excel_path=str(xlsx_path),
        db_path=db_path,
        expected_seq=seq0,
        retry_decider=lambda t, d, e: (_probe_lock_free(), True)[1],
    )
    assert res.outcome == drive_sync.ExportOutcome.CANONICAL_REPLACED
    assert lock_free_observed == [True, True]

    # 3. O-08: Verify _make_tk_retry_decider uses distinct abort text for read locks vs fallback copy for canonical replace
    captured_msgs = []
    with _isolated_tk_root(monkeypatch) as root:
        from tkinter import messagebox
        monkeypatch.setattr(messagebox, "askretrycancel", lambda title, msg, **kw: captured_msgs.append(msg) or False)
        decider = drive_sync._make_tk_retry_decider(root)
        assert decider is not None
        decider(str(xlsx_path), "read portfolio workbook", PermissionError("locked"))
        decider(str(xlsx_path), "replace canonical portfolio workbook", PermissionError("locked"))
        decider(str(xlsx_path), "save fallback portfolio workbook", PermissionError("locked"))
    assert "choose Cancel to abort." in captured_msgs[0]
    assert "choose Cancel to save a fallback copy instead." in captured_msgs[1]
    assert "choose Cancel to abort." in captured_msgs[2]


def test_t24a_06_newer_fallback_selected_when_canonical_older_and_locked(
    isolate_drive_sync_data_paths, monkeypatch
):
    """T-24A-06: Newer *_auto_updated.xlsx is loaded instead of stale canonical when canonical remains locked."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=40000.0)
    fb_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["fallback_path"], cash=55000.0)

    # Marker sheet present only in newer fallback
    wb_fb = openpyxl.load_workbook(fb_path)
    ws_marker = wb_fb.create_sheet("Recent_Fallback_Marker")
    ws_marker["A1"] = "from_fallback"
    wb_fb.save(fb_path)
    wb_fb.close()

    base_ts = canon_path.stat().st_mtime
    os.utime(canon_path, (base_ts - 120, base_ts - 120))
    os.utime(fb_path, (base_ts + 10, base_ts + 10))

    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(canon_path))
    orig_replace = os.replace
    monkeypatch.setattr(
        os,
        "replace",
        lambda s, d: (_ for _ in ()).throw(PermissionError("canon locked"))
        if os.path.normcase(os.path.abspath(d)) == os.path.normcase(os.path.abspath(str(canon_path)))
        else orig_replace(s, d),
    )

    res = drive_sync.update_cash_workbook(
        new_cash=66000.0,
        excel_path=str(canon_path),
        db_path=db_path,
        expected_seq=seq0,
    )
    assert res.outcome == drive_sync.ExportOutcome.FALLBACK_SAVED
    wb_check = openpyxl.load_workbook(fb_path, data_only=False)
    try:
        assert "Recent_Fallback_Marker" in wb_check.sheetnames
        assert wb_check["Portfolio"].cell(2, 2).value == 66000.0
    finally:
        wb_check.close()


def test_t24a_07_newer_fallback_promoted_to_canonical_and_cleaned_when_unlocked(isolate_drive_sync_data_paths):
    """T-24A-07: Newer fallback is loaded, promoted atomically to canonical, and obsolete fallback removed."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=40000.0)
    fb_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["fallback_path"], cash=55000.0)

    wb_fb = openpyxl.load_workbook(fb_path)
    wb_fb.create_sheet("Fallback_Holdings")["A1"] = "preserved"
    wb_fb.save(fb_path)
    wb_fb.close()

    base_ts = canon_path.stat().st_mtime
    os.utime(canon_path, (base_ts - 120, base_ts - 120))
    os.utime(fb_path, (base_ts + 10, base_ts + 10))

    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(canon_path))
    res = drive_sync.update_cash_workbook(
        new_cash=72000.0,
        excel_path=str(canon_path),
        db_path=db_path,
        expected_seq=seq0,
    )
    assert res.outcome == drive_sync.ExportOutcome.CANONICAL_REPLACED
    assert res.cleanup_attempted is True
    assert res.cleanup_succeeded is True
    assert not fb_path.exists()
    wb_canon = openpyxl.load_workbook(canon_path, data_only=False)
    try:
        assert "Fallback_Holdings" in wb_canon.sheetnames
        assert wb_canon["Portfolio"].cell(2, 2).value == 72000.0
    finally:
        wb_canon.close()


def test_t24a_08_mid_save_or_verify_failure_cleans_temp_and_preserves_files(
    isolate_drive_sync_data_paths, monkeypatch
):
    """T-24A-08: Mid-save wb.save or _verify_cash_temp_workbook failure cleans .tmp.xlsx and keeps files byte-identical."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=50000.0)
    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    canon_hash_before = _sha256_bytes(canon_path)
    state_hash_before = _sha256_bytes(state_path)
    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(canon_path))

    # 1. Save failure
    with monkeypatch.context() as m:
        m.setattr(openpyxl.Workbook, "save", lambda self, p: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(drive_sync.TemporaryWorkbookError):
            drive_sync.update_cash_workbook(77000.0, excel_path=str(canon_path), db_path=db_path, expected_seq=seq0)
        assert list(canon_path.parent.glob(".stockman_cash_*.tmp.xlsx")) == []
        assert _sha256_bytes(canon_path) == canon_hash_before
        assert _sha256_bytes(state_path) == state_hash_before

    # 2. Verification failure
    with monkeypatch.context() as m:
        m.setattr(
            drive_sync,
            "_verify_cash_temp_workbook",
            lambda *a, **kw: (_ for _ in ()).throw(ValueError("verify failed")),
        )
        assert drive_sync.update_available_cash_in_excel(
            77000.0, excel_path=str(canon_path), db_path=db_path, expected_seq=seq0
        ) is False
        assert list(canon_path.parent.glob(".stockman_cash_*.tmp.xlsx")) == []
        assert _sha256_bytes(canon_path) == canon_hash_before
        assert _sha256_bytes(state_path) == state_hash_before


def test_t24a_09_double_lock_failure_retains_verified_temp_and_reports_path(
    isolate_drive_sync_data_paths, monkeypatch
):
    """T-24A-09: Canonical and fallback both locked retains verified .stockman_cash_*.tmp.xlsx and sets retained_temp_path."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=50000.0)
    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    canon_hash_before = _sha256_bytes(canon_path)
    state_hash_before = _sha256_bytes(state_path)
    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(canon_path))

    monkeypatch.setattr(os, "replace", lambda s, d: (_ for _ in ()).throw(PermissionError("both locked")))

    with pytest.raises(drive_sync.FallbackSaveFailedError) as exc_info:
        drive_sync.update_cash_workbook(91000.0, excel_path=str(canon_path), db_path=db_path, expected_seq=seq0)

    retained = exc_info.value.retained_temp_path
    assert retained is not None and os.path.exists(retained)
    assert ".stockman_cash_" in os.path.basename(retained)
    assert _sha256_bytes(canon_path) == canon_hash_before
    assert _sha256_bytes(state_path) == state_hash_before
    # Wrapper catches and returns False
    assert drive_sync.update_available_cash_in_excel(
        91000.0, excel_path=str(canon_path), db_path=db_path, expected_seq=seq0
    ) is False


def test_t24a_10_structural_refusal_missing_sheet_corrupt_formula_merged_or_stock_collision(
    isolate_drive_sync_data_paths, tmp_path
):
    """T-24A-10: Refuses missing Portfolio sheet, corrupt xlsx, formula in B2, merged B2, or stock-row Cash Ltd."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)

    # 1. Missing 'Portfolio' sheet (only 'Summary') -> must NOT fall back to wb.active
    p_missing_sheet = tmp_path / "no_portfolio.xlsx"
    wb1 = openpyxl.Workbook()
    ws1 = wb1.active
    ws1.title = "Summary"
    ws1["A1"] = "Current Appetite"
    ws1["B1"] = 100000.0
    ws1["A2"] = "Cash Available for Investment"
    ws1["B2"] = 50000.0
    wb1.save(p_missing_sheet)
    wb1.close()
    h1 = _sha256_bytes(p_missing_sheet)
    _, _, s1 = drive_sync._read_investment_parameters_with_seq(str(p_missing_sheet))
    with pytest.raises(drive_sync.WorkbookConstructionError):
        drive_sync.update_cash_workbook(60000.0, excel_path=str(p_missing_sheet), db_path=db_path, expected_seq=s1)
    assert _sha256_bytes(p_missing_sheet) == h1

    # 2. Corrupt xlsx (F-01: snapshot reader aborts cleanly; update also refuses without mutating file)
    p_corrupt = tmp_path / "corrupt.xlsx"
    p_corrupt.write_bytes(b"not-a-zip-xlsx")
    hc = _sha256_bytes(p_corrupt)
    with pytest.raises(drive_sync.WorkbookSaveError) as corrupt_exc:
        drive_sync._read_investment_parameters_with_seq(str(p_corrupt))
    assert corrupt_exc.value.__cause__ is not None
    sc = drive_sync._WORKBOOK_MUTATION_SEQ
    assert drive_sync.update_available_cash_in_excel(
        60000.0, excel_path=str(p_corrupt), db_path=db_path, expected_seq=sc
    ) is False
    with pytest.raises(drive_sync.WorkbookSaveError):
        drive_sync.update_cash_workbook(
            60000.0, excel_path=str(p_corrupt), db_path=db_path, expected_seq=sc
        )
    assert _sha256_bytes(p_corrupt) == hc

    # 3. Formula in B2
    p_formula = _create_standard_portfolio_xlsx(tmp_path / "formula.xlsx")
    wb_f = openpyxl.load_workbook(p_formula)
    wb_f["Portfolio"]["B2"] = "=B1*0.1"
    wb_f.save(p_formula)
    wb_f.close()
    hf = _sha256_bytes(p_formula)
    _, _, sf = drive_sync._read_investment_parameters_with_seq(str(p_formula))
    with pytest.raises(drive_sync.WorkbookConstructionError):
        drive_sync.update_cash_workbook(60000.0, excel_path=str(p_formula), db_path=db_path, expected_seq=sf)
    assert _sha256_bytes(p_formula) == hf

    # 4. Merged B2:C2
    p_merged = _create_standard_portfolio_xlsx(tmp_path / "merged.xlsx")
    wb_m = openpyxl.load_workbook(p_merged)
    wb_m["Portfolio"].merge_cells("B2:C2")
    wb_m.save(p_merged)
    wb_m.close()
    hm = _sha256_bytes(p_merged)
    _, _, sm = drive_sync._read_investment_parameters_with_seq(str(p_merged))
    with pytest.raises(drive_sync.WorkbookConstructionError):
        drive_sync.update_cash_workbook(60000.0, excel_path=str(p_merged), db_path=db_path, expected_seq=sm)
    assert _sha256_bytes(p_merged) == hm

    # 5. Stock named "Cash Ltd" in Row 5 with no parameter row above
    p_stock = tmp_path / "stock_collision.xlsx"
    wb_s = openpyxl.Workbook()
    ws_s = wb_s.active
    ws_s.title = "Portfolio"
    ws_s.cell(1, 1, "Banner")
    for idx, col_name in enumerate(drive_sync._PORTFOLIO_COLUMNS, 1):
        ws_s.cell(3, idx, col_name)
    ws_s.cell(5, 4, "Cash Ltd")
    ws_s.cell(5, 5, 123.45)
    wb_s.save(p_stock)
    wb_s.close()
    hs = _sha256_bytes(p_stock)
    _, _, ss = drive_sync._read_investment_parameters_with_seq(str(p_stock))
    with pytest.raises(drive_sync.WorkbookConstructionError):
        drive_sync.update_cash_workbook(60000.0, excel_path=str(p_stock), db_path=db_path, expected_seq=ss)
    assert _sha256_bytes(p_stock) == hs


def test_t24a_11_non_standard_vs_standard_json_sync_and_failure_safety(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch, caplog
):
    """T-24A-11: Non-standard paths never mutate STATE_FILE_PATH; standard JSON sync failure warns & preserves Excel success."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    state_before = _sha256_bytes(state_path)

    # 1. Non-standard target does NOT mutate STATE_FILE_PATH
    custom_xlsx = _create_standard_portfolio_xlsx(tmp_path / "custom.xlsx", cash=10000.0)
    _, _, seq_c = drive_sync._read_investment_parameters_with_seq(str(custom_xlsx))
    res_c = drive_sync.update_cash_workbook(
        20000.0, excel_path=str(custom_xlsx), db_path=db_path, expected_seq=seq_c
    )
    assert res_c.state_sync_attempted is False
    assert res_c.state_sync_succeeded is None
    assert _sha256_bytes(state_path) == state_before

    # 2. Standard target with corrupt JSON -> warns, preserves Excel success, wrapper returns True (O-02), file not truncated
    canon_xlsx = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=10000.0)
    corrupt_payload = "{corrupt-json"
    state_path.write_text(corrupt_payload, encoding="utf-8")
    _, _, seq_s = drive_sync._read_investment_parameters_with_seq(str(canon_xlsx))
    with caplog.at_level(logging.WARNING, logger="StockMan.DriveSync"):
        res_s = drive_sync.update_cash_workbook(
            35000.0, excel_path=str(canon_xlsx), db_path=db_path, expected_seq=seq_s
        )
    assert res_s.outcome == drive_sync.ExportOutcome.CANONICAL_REPLACED
    assert res_s.state_sync_attempted is True
    assert res_s.state_sync_succeeded is False
    assert res_s.state_sync_error is not None
    assert state_path.read_text(encoding="utf-8") == corrupt_payload
    assert any("state file" in r.message.lower() for r in caplog.records if r.levelno >= logging.WARNING)

    # Wrapper returns True on Excel success even when JSON sync fails (O-02)
    _, _, seq_s2 = drive_sync._read_investment_parameters_with_seq(str(canon_xlsx))
    assert drive_sync.update_available_cash_in_excel(
        36000.0, excel_path=str(canon_xlsx), db_path=db_path, expected_seq=seq_s2
    ) is True
    assert drive_sync.read_investment_parameters(str(canon_xlsx)) == (1000000.0, 36000.0)

    # 3. Passive repair on next valid JSON sync preserves last_prompt_time
    state_path.write_text(
        json.dumps({"last_prompt_time": "2026-12-08T08:30:00", "cash": 1000.0, "wp04_marker": "keep"}),
        encoding="utf-8",
    )
    _, _, seq_s3 = drive_sync._read_investment_parameters_with_seq(str(canon_xlsx))
    res_repaired = drive_sync.update_cash_workbook(
        42000.0, excel_path=str(canon_xlsx), db_path=db_path, expected_seq=seq_s3
    )
    assert res_repaired.state_sync_succeeded is True
    repaired_json = json.loads(state_path.read_text(encoding="utf-8"))
    assert repaired_json["cash"] == 42000.0
    assert repaired_json["last_prompt_time"] == "2026-12-08T08:30:00"
    assert repaired_json["wp04_marker"] == "keep"


def test_t24a_12_column_c_empty_bc_shifted_rows_and_idempotency(isolate_drive_sync_data_paths, tmp_path):
    """T-24A-12: Column C (B=None), empty B=C=None, shifted rows, and repeated-call idempotency."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)

    # 1. Column C layout (B=None, C=numeric) + empty B=C=None for cash
    p_col_c = tmp_path / "col_c.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Portfolio"
    ws.cell(1, 1, "Current Appetite")
    ws.cell(1, 3, 250000.0)
    ws.cell(2, 1, "Cash Available for Investment")
    ws.cell(2, 2, None)
    ws.cell(2, 3, None)
    wb.save(p_col_c)
    wb.close()

    _, _, s1 = drive_sync._read_investment_parameters_with_seq(str(p_col_c))
    drive_sync.update_cash_workbook(
        88500.0, current_appetite=300000.0, excel_path=str(p_col_c), db_path=db_path, expected_seq=s1
    )
    wb_check = openpyxl.load_workbook(p_col_c, data_only=False)
    try:
        ws_c = wb_check["Portfolio"]
        assert ws_c.cell(1, 2).value is None
        assert ws_c.cell(1, 3).value == 300000.0
        assert ws_c.cell(2, 2).value == 88500.0
        assert ws_c.cell(2, 3).value is None
    finally:
        wb_check.close()

    # 2. Shifted parameter rows above _PORTFOLIO_COLUMNS + stock "Cash Management Ltd" + repeated calls idempotent
    p_shifted = tmp_path / "shifted.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "Portfolio"
    ws2.cell(1, 1, "Portfolio Summary")
    ws2.cell(3, 1, "Current Appetite")
    ws2.cell(3, 2, 500000.0)
    ws2.cell(4, 1, "Cash Available for Investment")
    ws2.cell(4, 2, None)
    ws2.cell(4, 3, 20000.0)
    for idx, col_name in enumerate(drive_sync._PORTFOLIO_COLUMNS, 1):
        ws2.cell(6, idx, col_name)
    ws2.cell(7, 4, "Cash Management Ltd")
    ws2.cell(7, 5, 999.0)
    wb2.save(p_shifted)
    wb2.close()

    for _ in range(2):
        _, _, seq_sh = drive_sync._read_investment_parameters_with_seq(str(p_shifted))
        drive_sync.update_cash_workbook(
            45678.9, current_appetite=600000.0, excel_path=str(p_shifted), db_path=db_path, expected_seq=seq_sh
        )

    wb2_after = openpyxl.load_workbook(p_shifted, data_only=False)
    try:
        ws2_a = wb2_after["Portfolio"]
        assert wb2_after.sheetnames == ["Portfolio"]
        assert ws2_a.cell(1, 1).value == "Portfolio Summary"
        assert ws2_a.cell(3, 2).value == 600000.0
        assert ws2_a.cell(4, 2).value is None
        assert ws2_a.cell(4, 3).value == 45678.9
        assert ws2_a.cell(4, 3).number_format == "#,##0.00"
        assert ws2_a.cell(7, 4).value == "Cash Management Ltd"
        assert ws2_a.cell(7, 5).value == 999.0
    finally:
        wb2_after.close()


def test_t24a_13_adjust_cash_for_trades_d6_buy_sell_batch_fallback_and_failure(
    isolate_drive_sync_data_paths, monkeypatch
):
    """T-24A-13: adjust_cash_for_trades D6 BUY/SELL/batch/fallback and failure leaves zero partial mutation."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=100000.0)
    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    state_path.write_text(json.dumps({"cash": 100000.0, "appetite": 1000000.0}), encoding="utf-8")

    # 1. Batch BUY + SELL
    new_cash, app, saved = drive_sync.adjust_cash_for_trades(
        [
            {"trade_type_trd": "BUY", "net_amt_trd": 20000.0},
            {"trade_type_trd": "SELL", "net_amt_trd": 5000.0},
        ],
        excel_path=str(canon_path),
        db_path=db_path,
        trigger_drive_upload=False,
    )
    assert new_cash == 85000.0
    assert saved == str(canon_path)
    assert drive_sync.read_investment_parameters(str(canon_path)) == (1000000.0, 85000.0)

    # 2. Fallback when canonical is locked
    orig_replace = os.replace
    with monkeypatch.context() as m:
        m.setattr(
            os,
            "replace",
            lambda s, d: (_ for _ in ()).throw(PermissionError("locked"))
            if os.path.normcase(os.path.abspath(d)) == os.path.normcase(os.path.abspath(str(canon_path)))
            else orig_replace(s, d),
        )
        c_fb, _, saved_fb = drive_sync.adjust_cash_for_trades(
            [{"trade_type_trd": "BUY", "net_amt_trd": 5000.0}],
            excel_path=str(canon_path),
            db_path=db_path,
            trigger_drive_upload=False,
        )
        assert c_fb == 80000.0
        assert saved_fb == isolate_drive_sync_data_paths["fallback_path"]

    # 3. Export failure leaves zero partial cash-only mutation on disk
    fb_path = Path(isolate_drive_sync_data_paths["fallback_path"])
    fb_hash_before = _sha256_bytes(fb_path)
    state_hash_before = _sha256_bytes(state_path)
    with monkeypatch.context() as m:
        m.setattr(
            drive_sync,
            "export_portfolio_workbook",
            lambda *a, **kw: (_ for _ in ()).throw(drive_sync.WorkbookSaveError("boom")),
        )
        with pytest.raises(drive_sync.WorkbookSaveError, match="boom"):
            drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "BUY", "net_amt_trd": 10000.0}],
                excel_path=str(canon_path),
                db_path=db_path,
                trigger_drive_upload=False,
            )
    assert _sha256_bytes(fb_path) == fb_hash_before
    assert _sha256_bytes(state_path) == state_hash_before


def test_t24a_14_concurrent_drive_upload_snapshot_and_cash_update(isolate_drive_sync_data_paths, monkeypatch):
    """T-24A-14: upload_portfolio_to_drive uses isolated snapshot copy & _DRIVE_UPLOAD_LOCK without sharing conflicts."""
    import threading

    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=100000.0)

    upload_started = threading.Event()
    allow_upload_finish = threading.Event()
    uploaded_media_paths = []
    upload_errors = []

    mock_service = MagicMock()
    mock_files = mock_service.files.return_value
    mock_files.list.return_value.execute.side_effect = [
        {"files": [{"id": "folder_1", "name": "Finance"}]},
        {"files": [{"id": "file_1", "name": "StockMan_Portfolio.xlsx"}]},
    ]

    def _slow_drive_update(**kwargs):
        media = kwargs["media_body"]
        uploaded_media_paths.append(media._filename)
        upload_started.set()
        allow_upload_finish.wait(timeout=3.0)
        m_exec = MagicMock()
        m_exec.execute.return_value = {"id": "file_1", "name": "StockMan_Portfolio.xlsx", "modifiedTime": "now"}
        return m_exec

    mock_files.update.side_effect = _slow_drive_update

    def _run_upload():
        try:
            drive_sync.upload_portfolio_to_drive(mock_service, file_path=str(canon_path), folder_name="Finance")
        except Exception as exc:
            upload_errors.append(exc)

    th = threading.Thread(target=_run_upload)
    th.start()
    assert upload_started.wait(timeout=3.0)

    # While Drive upload is in flight, update canonical workbook concurrently
    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(canon_path))
    res = drive_sync.update_cash_workbook(
        140000.0, excel_path=str(canon_path), db_path=db_path, expected_seq=seq0
    )
    assert res.outcome == drive_sync.ExportOutcome.CANONICAL_REPLACED
    allow_upload_finish.set()
    th.join(timeout=3.0)

    assert upload_errors == []
    assert len(uploaded_media_paths) == 1
    snap_path = uploaded_media_paths[0]
    assert os.path.normcase(os.path.abspath(snap_path)) != os.path.normcase(os.path.abspath(str(canon_path)))
    assert ".stockman_upload_" in os.path.basename(snap_path)
    assert not os.path.exists(snap_path)
    assert drive_sync.read_investment_parameters(str(canon_path)) == (1000000.0, 140000.0)


def test_t24a_15_type1_trade_delta_cas_conflict_retry_cancel_and_exhaustion(
    isolate_drive_sync_data_paths, monkeypatch
):
    """T-24A-15 (Test F): Type 1 CAS conflict recalculates delta, pauses safely in retry_decider, and exhausts cleanly."""
    import threading

    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=100000.0)

    # (a) Concurrent BUY 10k vs SELL 25k starting from 100,000 -> final cash MUST be 115,000
    orig_enrich = drive_sync._enrich_portfolio_dataframe
    t1_in_cmp = threading.Event()
    t2_committed = threading.Event()

    def _coord_enrich(df):
        if not t1_in_cmp.is_set():
            t1_in_cmp.set()
            t2_committed.wait(timeout=3.0)
        return orig_enrich(df)

    results = {}
    errors = []

    def _run_t1():
        try:
            results["t1"] = drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "BUY", "net_amt_trd": 10000.0}],
                excel_path=str(canon_path),
                db_path=db_path,
                trigger_drive_upload=False,
            )
        except Exception as exc:
            errors.append(exc)

    def _run_t2():
        try:
            assert t1_in_cmp.wait(timeout=3.0)
            results["t2"] = drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "SELL", "net_amt_trd": 25000.0}],
                excel_path=str(canon_path),
                db_path=db_path,
                trigger_drive_upload=False,
            )
            t2_committed.set()
        except Exception as exc:
            errors.append(exc)

    with monkeypatch.context() as m:
        m.setattr(drive_sync, "_enrich_portfolio_dataframe", _coord_enrich)
        th1 = threading.Thread(target=_run_t1)
        th2 = threading.Thread(target=_run_t2)
        th1.start()
        th2.start()
        th1.join(timeout=5.0)
        th2.join(timeout=5.0)

    assert errors == []
    assert results["t2"][0] == 125000.0
    assert results["t1"][0] == 115000.0
    assert drive_sync.read_investment_parameters(str(canon_path)) == (1000000.0, 115000.0)
    assert list(canon_path.parent.glob(".stockman_export_*.tmp.xlsx")) == []

    # (b) Concurrent trade commits while Thread 1 pauses inside retry_decider (both Retry & Cancel-to-fallback)
    for should_retry in (True, False):
        canon_b = _create_standard_portfolio_xlsx(
            canon_path.parent / f"retry_wait_{should_retry}.xlsx", cash=100000.0
        )
        orig_replace = os.replace
        lock_first_once = {"done": False}
        lock_free_in_decider = []

        def _flaky_replace_b(src, dst):
            if (
                not lock_first_once["done"]
                and os.path.normcase(os.path.abspath(dst)) == os.path.normcase(os.path.abspath(str(canon_b)))
            ):
                lock_first_once["done"] = True
                raise PermissionError("locked on first replace")
            return orig_replace(src, dst)

        def _decider_commits_concurrent_trade(target, desc, exc):
            got = drive_sync._WORKBOOK_IO_LOCK.acquire(blocking=False)
            if got:
                drive_sync._WORKBOOK_IO_LOCK.release()
            lock_free_in_decider.append(got)
            # Commit concurrent SELL 5,000 while retry_decider is open -> cash becomes 105,000, seq advances
            drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "SELL", "net_amt_trd": 5000.0}],
                excel_path=str(canon_b),
                db_path=db_path,
                trigger_drive_upload=False,
            )
            return should_retry

        with monkeypatch.context() as m:
            m.setattr(os, "replace", _flaky_replace_b)
            # Type 1 BUY 10,000: on Retry or Cancel, CAS mismatch triggers Type 1 re-read (105,000) -> 95,000
            c_out, _, _ = drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "BUY", "net_amt_trd": 10000.0}],
                excel_path=str(canon_b),
                db_path=db_path,
                trigger_drive_upload=False,
                retry_decider=_decider_commits_concurrent_trade,
            )
        assert lock_free_in_decider == [True]
        assert c_out == 95000.0
        assert drive_sync.read_investment_parameters(str(canon_b)) == (1000000.0, 95000.0)
        assert list(canon_b.parent.glob(".stockman_*.tmp.xlsx")) == []

    # (c) Continuous CAS contention > _MAX_CONCURRENT_RETRIES = 5 raises ConcurrencyConflictError cleanly
    canon_c = _create_standard_portfolio_xlsx(canon_path.parent / "exhaust.xlsx", cash=100000.0)
    hash_before = _sha256_bytes(canon_c)
    with monkeypatch.context() as m:
        def _bump_seq_before_replace(src_path, dst_path, *, expected_seq, **kwargs):
            with drive_sync._WORKBOOK_IO_LOCK:
                drive_sync._WORKBOOK_MUTATION_SEQ += 1
            return (
                drive_sync.FileOperationResult(
                    succeeded=False,
                    recoverable=False,
                    error=drive_sync._WorkbookCasConflictError(
                        expected_seq=expected_seq,
                        actual_seq=drive_sync._WORKBOOK_MUTATION_SEQ,
                    ),
                ),
                (False, None, None),
            )

        m.setattr(drive_sync, "_replace_workbook_with_cas", _bump_seq_before_replace)
        with pytest.raises(drive_sync.ConcurrencyConflictError):
            drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "BUY", "net_amt_trd": 1000.0}],
                excel_path=str(canon_c),
                db_path=db_path,
                trigger_drive_upload=False,
            )
    assert _sha256_bytes(canon_c) == hash_before
    assert list(canon_c.parent.glob(".stockman_export_*.tmp.xlsx")) == []


def test_t24a_16_concurrent_json_state_updates_preserve_stockman_and_wp04_keys(isolate_drive_sync_data_paths):
    """T-24A-16: Concurrent _update_json_state_atomic updates preserve both StockMan and simulated STK-024B keys."""
    import threading

    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    state_path.write_text(json.dumps({"cash": 50000.0, "appetite": 1000000.0}), encoding="utf-8")
    errors = []

    def _cash_updater():
        try:
            for i in range(25):
                att, ok, err = drive_sync._sync_standard_state_file(1000000.0, 50000.0 + i)
                assert att is True and ok is True, err
        except Exception as exc:
            errors.append(exc)

    def _wp04_updater():
        try:
            for i in range(25):
                att, ok, err = drive_sync._update_json_state_atomic(
                    str(state_path),
                    lambda d, idx=i: {**d, "last_prompt_time": f"2026-12-08T08:00:{idx:02d}", "generation": idx},
                    create_if_missing=False,
                )
                assert att is True and ok is True, err
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=_cash_updater)
    t2 = threading.Thread(target=_wp04_updater)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert errors == []
    final_data = json.loads(state_path.read_text(encoding="utf-8"))
    assert final_data["cash"] == 50024.0
    assert final_data["appetite"] == 1000000.0
    assert final_data["last_prompt_time"] == "2026-12-08T08:00:24"
    assert final_data["generation"] == 24
    assert list(state_path.parent.glob(".stockman_state_*.tmp.json")) == []


def test_t24a_17_strict_normalized_label_matching_and_duplicate_scan(isolate_drive_sync_data_paths, tmp_path):
    """T-24A-17: Rejects suffix/prefix labels and duplicate labels even when A2 matches; accepts normalized colon/case."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)

    # 1. Suffix/prefix labels rejected
    p_suffix = tmp_path / "suffix_labels.xlsx"
    wb1 = openpyxl.Workbook()
    ws1 = wb1.active
    ws1.title = "Portfolio"
    ws1.cell(1, 1, "Current Appetite Notes")
    ws1.cell(1, 2, 100000.0)
    ws1.cell(2, 1, "Petty Cash")
    ws1.cell(2, 2, 50000.0)
    wb1.save(p_suffix)
    wb1.close()
    _, _, s1 = drive_sync._read_investment_parameters_with_seq(str(p_suffix))
    with pytest.raises(drive_sync.WorkbookConstructionError):
        drive_sync.update_cash_workbook(60000.0, excel_path=str(p_suffix), db_path=db_path, expected_seq=s1)

    # 2. Duplicate label above stock table even though A2 matches
    p_dup = tmp_path / "dup_label.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "Portfolio"
    ws2.cell(1, 1, "Current Appetite")
    ws2.cell(1, 2, 1000000.0)
    ws2.cell(2, 1, "Cash Available for Investment")
    ws2.cell(2, 2, 100000.0)
    ws2.cell(4, 1, "Cash Available")
    ws2.cell(4, 2, 10000.0)
    for idx, col_name in enumerate(drive_sync._PORTFOLIO_COLUMNS, 1):
        ws2.cell(5, idx, col_name)
    wb2.save(p_dup)
    wb2.close()
    _, _, s2 = drive_sync._read_investment_parameters_with_seq(str(p_dup))
    with pytest.raises(drive_sync.WorkbookConstructionError):
        drive_sync.update_cash_workbook(60000.0, excel_path=str(p_dup), db_path=db_path, expected_seq=s2)

    # 3. Whitespace/case/trailing colon normalization accepted
    p_norm = tmp_path / "norm_label.xlsx"
    wb3 = openpyxl.Workbook()
    ws3 = wb3.active
    ws3.title = "Portfolio"
    ws3.cell(1, 1, "  current   appetite : ")
    ws3.cell(1, 2, 100000.0)
    ws3.cell(2, 1, "  CASH AVAILABLE : ")
    ws3.cell(2, 2, 25000.0)
    wb3.save(p_norm)
    wb3.close()
    _, _, s3 = drive_sync._read_investment_parameters_with_seq(str(p_norm))
    res3 = drive_sync.update_cash_workbook(33000.0, excel_path=str(p_norm), db_path=db_path, expected_seq=s3)
    assert res3.outcome == drive_sync.ExportOutcome.CANONICAL_REPLACED


def test_t24a_18_missing_workbook_race_type1_retries_and_type2_aborts(isolate_drive_sync_data_paths, monkeypatch):
    """T-24A-18: Missing-workbook race when concurrent trade creates workbook mid-export."""
    import threading

    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    _add_representation_tables(db_path)

    # Type 2: missing workbook initially -> seq0 captured before creation -> concurrent trade creates workbook -> Type 2 aborts
    xlsx_t2 = Path(isolate_drive_sync_data_paths["data_dir"]) / "missing_race_t2.xlsx"
    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(xlsx_t2))
    orig_enrich = drive_sync._enrich_portfolio_dataframe
    created_during_cmp = {"done": False}

    def _create_concurrent_workbook(df):
        if not created_during_cmp["done"]:
            created_during_cmp["done"] = True
            # Concurrent trade creates workbook from DEFAULT_CASH (50,000) + SELL 20,000 -> 70,000
            drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "SELL", "net_amt_trd": 20000.0}],
                excel_path=str(xlsx_t2),
                db_path=db_path,
                trigger_drive_upload=False,
            )
        return orig_enrich(df)

    with monkeypatch.context() as m:
        m.setattr(drive_sync, "_enrich_portfolio_dataframe", _create_concurrent_workbook)
        with pytest.raises(drive_sync.ConcurrencyConflictError):
            drive_sync.update_cash_workbook(
                100000.0, excel_path=str(xlsx_t2), db_path=db_path, expected_seq=seq0
            )
    assert drive_sync.read_investment_parameters(str(xlsx_t2)) == (1000000.0, 70000.0)
    assert list(xlsx_t2.parent.glob(".stockman_export_*.tmp.xlsx")) == []

    # Type 1: missing workbook initially -> concurrent trade creates workbook with 70,000 -> Type 1 re-reads 70,000 and applies BUY 10,000 -> 60,000
    xlsx_t1 = Path(isolate_drive_sync_data_paths["data_dir"]) / "missing_race_t1.xlsx"
    t1_cmp = {"done": False}

    def _create_during_t1_cmp(df):
        if not t1_cmp["done"]:
            t1_cmp["done"] = True
            drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "SELL", "net_amt_trd": 20000.0}],
                excel_path=str(xlsx_t1),
                db_path=db_path,
                trigger_drive_upload=False,
            )
        return orig_enrich(df)

    with monkeypatch.context() as m:
        m.setattr(drive_sync, "_enrich_portfolio_dataframe", _create_during_t1_cmp)
        new_cash, _, _ = drive_sync.adjust_cash_for_trades(
            [{"trade_type_trd": "BUY", "net_amt_trd": 10000.0}],
            excel_path=str(xlsx_t1),
            db_path=db_path,
            trigger_drive_upload=False,
        )
    assert new_cash == 60000.0
    assert drive_sync.read_investment_parameters(str(xlsx_t1)) == (1000000.0, 60000.0)
    assert list(xlsx_t1.parent.glob(".stockman_export_*.tmp.xlsx")) == []


def test_t24a_19_ambiguous_bc_layouts_and_pii_free_diagnostics(
    isolate_drive_sync_data_paths, tmp_path, caplog
):
    """T-24A-19: Refuses dual-numeric, dual-currency, numeric+formula, numeric+text, merged overlaps with PII-free logs."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    state_before = _sha256_bytes(state_path)

    cases = [
        ("dual_numeric", lambda ws: (ws.cell(2, 2, 54321.0), ws.cell(2, 3, 76543.0)), False),
        ("dual_currency", lambda ws: (ws.cell(2, 2, "54,321.00"), ws.cell(2, 3, "76,543.00")), False),
        ("dual_appetite", lambda ws: (ws.cell(1, 2, 987654.0), ws.cell(1, 3, 876543.0)), True),
        ("numeric_formula", lambda ws: (ws.cell(2, 2, 54321.0), ws.cell(2, 3, "=B2*1.1")), False),
        ("numeric_text", lambda ws: (ws.cell(2, 2, "INR"), ws.cell(2, 3, 54321.0)), False),
        ("merged_ab_c_num", lambda ws: (ws.merge_cells("A2:B2"), ws.cell(2, 3, 54321.0)), False),
        ("merged_bc", lambda ws: ws.merge_cells("B2:C2"), False),
        ("num_b_merged_c", lambda ws: (ws.cell(2, 2, 54321.0), ws.merge_cells("C2:D2")), False),
    ]

    for name, setup_fn, pass_appetite in cases:
        p = _create_standard_portfolio_xlsx(tmp_path / f"ambig_{name}.xlsx")
        wb = openpyxl.load_workbook(p)
        setup_fn(wb["Portfolio"])
        wb.save(p)
        wb.close()
        h_before = _sha256_bytes(p)
        _, _, seq = drive_sync._read_investment_parameters_with_seq(str(p))

        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="StockMan.DriveSync"):
            with pytest.raises(drive_sync.WorkbookConstructionError) as exc_info:
                drive_sync.update_cash_workbook(
                    99999.0,
                    current_appetite=(123456.0 if pass_appetite else None),
                    excel_path=str(p),
                    db_path=db_path,
                    expected_seq=seq,
                )

        assert _sha256_bytes(p) == h_before
        assert list(p.parent.glob(".stockman_cash_*.tmp.xlsx")) == []
        err_and_logs = str(exc_info.value) + "\n" + "\n".join(r.message for r in caplog.records)
        assert "Portfolio" in err_and_logs
        # Must not leak financial numbers or raw text values
        for forbidden in ("54321", "76543", "54,321", "76,543", "987654", "876543", "99999", "INR", "=B2*1.1"):
            assert forbidden not in err_and_logs

    assert _sha256_bytes(state_path) == state_before


def test_t24a_20_type2_stale_explicit_cash_before_update_entry_rejected(isolate_drive_sync_data_paths):
    """T-24A-20 (Test A Type 2): Concurrent trade advancing seq before update_cash_workbook entry rejects stale cash."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=100000.0)
    state_path = Path(isolate_drive_sync_data_paths["state_path"])

    _, cash0, seq0 = drive_sync._read_investment_parameters_with_seq(str(canon_path))
    assert cash0 == 100000.0

    # Concurrent trade commits BUY 10,000 -> 90,000, advancing seq0 -> seq1
    new_cash, _, _ = drive_sync.adjust_cash_for_trades(
        [{"trade_type_trd": "BUY", "net_amt_trd": 10000.0}],
        excel_path=str(canon_path),
        db_path=db_path,
        trigger_drive_upload=False,
    )
    assert new_cash == 90000.0
    canon_hash_after_trade = _sha256_bytes(canon_path)
    state_hash_after_trade = _sha256_bytes(state_path)

    with pytest.raises(drive_sync.ConcurrencyConflictError):
        drive_sync.update_cash_workbook(
            100000.0, excel_path=str(canon_path), db_path=db_path, expected_seq=seq0
        )

    assert drive_sync.update_available_cash_in_excel(
        100000.0, excel_path=str(canon_path), db_path=db_path, expected_seq=seq0
    ) is False

    assert _sha256_bytes(canon_path) == canon_hash_after_trade
    assert _sha256_bytes(state_path) == state_hash_after_trade
    assert drive_sync.read_investment_parameters(str(canon_path)) == (1000000.0, 90000.0)
    assert list(canon_path.parent.glob(".stockman_cash_*.tmp.xlsx")) == []


def test_t24a_21_type3a_stale_explicit_cash_before_entry_and_mid_cmp_rejected(
    isolate_drive_sync_data_paths, monkeypatch
):
    """T-24A-21 (Test A Type 3a): Stale explicit cash before export_portfolio_workbook entry and mid-CMP rejected."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=100000.0)

    # 1. Pre-entry conflict
    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(canon_path))
    drive_sync.adjust_cash_for_trades(
        [{"trade_type_trd": "BUY", "net_amt_trd": 10000.0}],
        excel_path=str(canon_path),
        db_path=db_path,
        trigger_drive_upload=False,
    )
    with pytest.raises(drive_sync.ConcurrencyConflictError):
        drive_sync.export_portfolio_workbook(
            excel_path=str(canon_path),
            current_appetite=1000000.0,
            cash_available=100000.0,
            db_path=db_path,
            expected_seq=seq0,
        )
    assert drive_sync.read_investment_parameters(str(canon_path)) == (1000000.0, 90000.0)

    # 2. Mid-CMP conflict (seq was valid at entry, mutated during CMP enrichment)
    _, _, seq1 = drive_sync._read_investment_parameters_with_seq(str(canon_path))
    orig_enrich = drive_sync._enrich_portfolio_dataframe
    mid_done = {"flag": False}

    def _mutate_during_cmp(df):
        if not mid_done["flag"]:
            mid_done["flag"] = True
            drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "BUY", "net_amt_trd": 5000.0}],
                excel_path=str(canon_path),
                db_path=db_path,
                trigger_drive_upload=False,
            )
        return orig_enrich(df)

    with monkeypatch.context() as m:
        m.setattr(drive_sync, "_enrich_portfolio_dataframe", _mutate_during_cmp)
        with pytest.raises(drive_sync.ConcurrencyConflictError):
            drive_sync.export_portfolio_workbook(
                excel_path=str(canon_path),
                current_appetite=1000000.0,
                cash_available=90000.0,
                db_path=db_path,
                expected_seq=seq1,
            )

    assert drive_sync.read_investment_parameters(str(canon_path)) == (1000000.0, 85000.0)
    assert list(canon_path.parent.glob(".stockman_export_*.tmp.xlsx")) == []


def test_t24a_22_type3b_internal_coherent_snapshot_clean_and_mid_cmp_retry(
    isolate_drive_sync_data_paths, monkeypatch
):
    """T-24A-22 (Test E Type 3b): Internal coherent snapshot succeeds cleanly and retries with fresh cash after mid-CMP trade."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=100000.0)

    # (a) Clean Type 3b export preserves existing 100,000
    res_clean = drive_sync.export_portfolio_workbook(
        excel_path=str(canon_path),
        current_appetite=None,
        cash_available=None,
        db_path=db_path,
    )
    assert res_clean.outcome == drive_sync.ExportOutcome.CANONICAL_REPLACED
    assert drive_sync.read_investment_parameters(str(canon_path)) == (1000000.0, 100000.0)

    # (b) Concurrent trade during CMP causes CAS conflict on attempt 0; Type 3b re-reads 90,000 and commits 90,000
    orig_enrich = drive_sync._enrich_portfolio_dataframe
    mid_trade = {"done": False}

    def _trade_during_first_cmp(df):
        if not mid_trade["done"]:
            mid_trade["done"] = True
            drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "BUY", "net_amt_trd": 10000.0}],
                excel_path=str(canon_path),
                db_path=db_path,
                trigger_drive_upload=False,
            )
        return orig_enrich(df)

    with monkeypatch.context() as m:
        m.setattr(drive_sync, "_enrich_portfolio_dataframe", _trade_during_first_cmp)
        res_retry = drive_sync.export_portfolio_workbook(
            excel_path=str(canon_path),
            current_appetite=None,
            cash_available=None,
            db_path=db_path,
        )

    assert res_retry.outcome == drive_sync.ExportOutcome.CANONICAL_REPLACED
    assert drive_sync.read_investment_parameters(str(canon_path)) == (1000000.0, 90000.0)
    assert list(canon_path.parent.glob(".stockman_export_*.tmp.xlsx")) == []


@pytest.mark.parametrize("bad_seq", [None, True, False, -1, "1", 1.5])
def test_t24a_23_missing_or_invalid_source_token_rejected_across_all_explicit_apis(
    isolate_drive_sync_data_paths, monkeypatch, bad_seq
):
    """T-24A-23 (Test B): Explicit cash without valid source expected_seq rejected immediately across all 4 APIs."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=100000.0)
    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    hash_before = _sha256_bytes(canon_path)
    state_before = _sha256_bytes(state_path)
    seq_before = drive_sync._WORKBOOK_MUTATION_SEQ

    monkeypatch.setattr(
        drive_sync,
        "_validate_db_file_available",
        lambda *a, **kw: pytest.fail("DB must not be touched when expected_seq is missing/invalid"),
    )

    with pytest.raises(drive_sync.MissingSequenceTokenError):
        drive_sync.export_portfolio_workbook(
            excel_path=str(canon_path),
            cash_available=100000.0,
            db_path=db_path,
            expected_seq=bad_seq,
        )

    with pytest.raises(drive_sync.MissingSequenceTokenError):
        drive_sync.update_portfolio_excel(
            excel_path=str(canon_path),
            cash_available=100000.0,
            db_path=db_path,
            expected_seq=bad_seq,
        )

    with pytest.raises(drive_sync.MissingSequenceTokenError):
        drive_sync.update_cash_workbook(
            100000.0,
            excel_path=str(canon_path),
            db_path=db_path,
            expected_seq=bad_seq,
        )

    assert (
        drive_sync.update_available_cash_in_excel(
            100000.0,
            excel_path=str(canon_path),
            db_path=db_path,
            expected_seq=bad_seq,
        )
        is False
    )

    if bad_seq is not None:
        with pytest.raises(drive_sync.MissingSequenceTokenError):
            drive_sync.export_portfolio_workbook(
                excel_path=str(canon_path),
                cash_available=None,
                db_path=db_path,
                expected_seq=bad_seq,
            )

    assert _sha256_bytes(canon_path) == hash_before
    assert _sha256_bytes(state_path) == state_before
    assert drive_sync._WORKBOOK_MUTATION_SEQ == seq_before


def test_t24a_24_valid_explicit_cash_with_matching_source_token_succeeds(isolate_drive_sync_data_paths):
    """T-24A-24 (Test C): Matching source_seq allows explicit-cash updates, increments seq, and updates JSON."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=100000.0)
    state_path = Path(isolate_drive_sync_data_paths["state_path"])

    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(canon_path))
    res1 = drive_sync.update_cash_workbook(
        105000.0, excel_path=str(canon_path), db_path=db_path, expected_seq=seq0
    )
    assert res1.outcome == drive_sync.ExportOutcome.CANONICAL_REPLACED
    assert drive_sync._WORKBOOK_MUTATION_SEQ == seq0 + 1
    assert json.loads(state_path.read_text(encoding="utf-8"))["cash"] == 105000.0

    _, _, seq1 = drive_sync._read_investment_parameters_with_seq(str(canon_path))
    assert seq1 == seq0 + 1
    res2 = drive_sync.export_portfolio_workbook(
        excel_path=str(canon_path),
        current_appetite=1000000.0,
        cash_available=110000.0,
        db_path=db_path,
        expected_seq=seq1,
    )
    assert res2.outcome == drive_sync.ExportOutcome.CANONICAL_REPLACED
    assert drive_sync._WORKBOOK_MUTATION_SEQ == seq1 + 1
    assert json.loads(state_path.read_text(encoding="utf-8"))["cash"] == 110000.0
    assert list(canon_path.parent.glob(".stockman_*.tmp.xlsx")) == []


def test_t24a_26_single_trade_wrapper_recalculates_delta_after_cas_conflict(
    isolate_drive_sync_data_paths, monkeypatch
):
    """T-24A-26 (Test F Single-Trade Wrapper): adjust_cash_for_trade('BUY', 10k) recalculates 125k - 10k = 115k."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=100000.0)

    orig_enrich = drive_sync._enrich_portfolio_dataframe
    injected = {"done": False}

    def _inject_sell_before_buy_replace(df):
        if not injected["done"]:
            injected["done"] = True
            drive_sync.adjust_cash_for_trade(
                "SELL",
                25000.0,
                excel_path=str(canon_path),
                db_path=db_path,
                trigger_drive_upload=False,
            )
        return orig_enrich(df)

    with monkeypatch.context() as m:
        m.setattr(drive_sync, "_enrich_portfolio_dataframe", _inject_sell_before_buy_replace)
        new_cash, _, _ = drive_sync.adjust_cash_for_trade(
            "BUY",
            10000.0,
            excel_path=str(canon_path),
            db_path=db_path,
            trigger_drive_upload=False,
        )

    assert new_cash == 115000.0
    assert drive_sync.read_investment_parameters(str(canon_path)) == (1000000.0, 115000.0)
    assert list(canon_path.parent.glob(".stockman_export_*.tmp.xlsx")) == []


def test_t24a_27_caller_anchored_internal_cash_with_stale_expected_seq_rejected(
    isolate_drive_sync_data_paths, monkeypatch
):
    """T-24A-27: Caller-anchored internal cash (cash_available=None, expected_seq=seq0) rejects on concurrent conflict."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(isolate_drive_sync_data_paths["excel_path"], cash=100000.0)

    # 1. Stale before entry
    _, _, seq0 = drive_sync._read_investment_parameters_with_seq(str(canon_path))
    drive_sync.adjust_cash_for_trade(
        "BUY", 10000.0, excel_path=str(canon_path), db_path=db_path, trigger_drive_upload=False
    )
    with pytest.raises(drive_sync.ConcurrencyConflictError):
        drive_sync.export_portfolio_workbook(
            excel_path=str(canon_path),
            cash_available=None,
            db_path=db_path,
            expected_seq=seq0,
        )

    # 2. Stale mid-CMP
    _, _, seq1 = drive_sync._read_investment_parameters_with_seq(str(canon_path))
    orig_enrich = drive_sync._enrich_portfolio_dataframe
    mid = {"done": False}

    def _bump_mid(df):
        if not mid["done"]:
            mid["done"] = True
            drive_sync.adjust_cash_for_trade(
                "SELL", 5000.0, excel_path=str(canon_path), db_path=db_path, trigger_drive_upload=False
            )
        return orig_enrich(df)

    with monkeypatch.context() as m:
        m.setattr(drive_sync, "_enrich_portfolio_dataframe", _bump_mid)
        with pytest.raises(drive_sync.ConcurrencyConflictError):
            drive_sync.export_portfolio_workbook(
                excel_path=str(canon_path),
                cash_available=None,
                db_path=db_path,
                expected_seq=seq1,
            )

    assert drive_sync.read_investment_parameters(str(canon_path)) == (1000000.0, 95000.0)
    assert list(canon_path.parent.glob(".stockman_export_*.tmp.xlsx")) == []


# =============================================================================
# WP-03 F-01 Remediation Verification Tests (T-F01-01 through T-F01-08)
# =============================================================================


def test_f01_01_direct_snapshot_read_cancellation(isolate_drive_sync_data_paths, monkeypatch):
    """T-F01-01: Recoverable read-lock cancellation aborts without JSON/default substitution or lock hold."""
    import threading

    canon_path = _create_standard_portfolio_xlsx(
        isolate_drive_sync_data_paths["excel_path"], appetite=1500000.0, cash=100000.0
    )
    fb_path = _create_standard_portfolio_xlsx(
        isolate_drive_sync_data_paths["fallback_path"], appetite=1200000.0, cash=80000.0
    )
    base_ts = canon_path.stat().st_mtime
    os.utime(fb_path, (base_ts - 60, base_ts - 60))

    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    state_path.write_text(
        json.dumps({"appetite": 999000.0, "cash": 50000.0}), encoding="utf-8"
    )

    canon_hash_before = _sha256_bytes(canon_path)
    fb_hash_before = _sha256_bytes(fb_path)
    state_hash_before = _sha256_bytes(state_path)
    seq_before = drive_sync._WORKBOOK_MUTATION_SEQ

    lock_free_observed = []
    decider_calls = []

    def _always_lock_read(*args, **kwargs):
        raise PermissionError("read locked")

    def _cancel_decider(target, desc, exc):
        decider_calls.append((target, desc, type(exc).__name__))
        acquired = []

        def _probe():
            got = drive_sync._WORKBOOK_IO_LOCK.acquire(blocking=False)
            acquired.append(got)
            if got:
                drive_sync._WORKBOOK_IO_LOCK.release()

        th = threading.Thread(target=_probe)
        th.start()
        th.join(timeout=2.0)
        lock_free_observed.append(acquired == [True])
        return False

    monkeypatch.setattr(openpyxl, "load_workbook", _always_lock_read)

    with pytest.raises(drive_sync.WorkbookSaveError) as exc_info:
        drive_sync._read_investment_parameters_with_seq(
            str(canon_path),
            state_file=str(state_path),
            retry_decider=_cancel_decider,
        )
    assert isinstance(exc_info.value.__cause__, PermissionError)
    assert lock_free_observed == [True]
    assert len(decider_calls) == 1

    # Non-interactive cancellation (retry_decider=None) via public wrapper also aborts
    with pytest.raises(drive_sync.WorkbookSaveError) as pub_exc:
        drive_sync.read_investment_parameters(
            str(canon_path),
            state_file=str(state_path),
            retry_decider=None,
        )
    assert isinstance(pub_exc.value.__cause__, PermissionError)

    assert drive_sync._WORKBOOK_MUTATION_SEQ == seq_before
    assert _sha256_bytes(canon_path) == canon_hash_before
    assert _sha256_bytes(fb_path) == fb_hash_before
    assert _sha256_bytes(state_path) == state_hash_before
    assert list(canon_path.parent.glob("*.tmp.*")) == []


def test_f01_02_non_recoverable_read_failure(isolate_drive_sync_data_paths, tmp_path):
    """T-F01-02: Non-recoverable corrupt workbook aborts, preserves cause, and leaves files intact."""
    corrupt_path = tmp_path / "corrupt_snapshot.xlsx"
    corrupt_path.write_bytes(b"corrupt-non-zip-payload")
    fb_path = _create_standard_portfolio_xlsx(
        drive_sync._fallback_path_for(str(corrupt_path)), appetite=1100000.0, cash=70000.0
    )
    # Make canonical newer so canonical (corrupt) is the selected target
    base_ts = corrupt_path.stat().st_mtime
    os.utime(fb_path, (base_ts - 60, base_ts - 60))

    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    state_path.write_text(
        json.dumps({"appetite": 777000.0, "cash": 12345.0}), encoding="utf-8"
    )

    corrupt_hash_before = _sha256_bytes(corrupt_path)
    fb_hash_before = _sha256_bytes(fb_path)
    state_hash_before = _sha256_bytes(state_path)
    seq_before = drive_sync._WORKBOOK_MUTATION_SEQ

    def _must_not_retry(*args, **kwargs):
        pytest.fail("retry_decider must not be invoked on non-recoverable read failure")

    with pytest.raises(drive_sync.WorkbookSaveError) as exc_info:
        drive_sync._read_investment_parameters_with_seq(
            str(corrupt_path),
            state_file=str(state_path),
            retry_decider=_must_not_retry,
        )
    assert exc_info.value.__cause__ is not None
    assert str(exc_info.value.__cause__) in str(exc_info.value)

    with pytest.raises(drive_sync.WorkbookSaveError) as pub_exc:
        drive_sync.read_investment_parameters(
            str(corrupt_path),
            state_file=str(state_path),
            retry_decider=_must_not_retry,
        )
    assert pub_exc.value.__cause__ is not None

    assert drive_sync._WORKBOOK_MUTATION_SEQ == seq_before
    assert _sha256_bytes(corrupt_path) == corrupt_hash_before
    assert _sha256_bytes(fb_path) == fb_hash_before
    assert _sha256_bytes(state_path) == state_hash_before
    assert list(tmp_path.glob("*.tmp.*")) == []


def test_f01_situation_b_disappeared_workbook_aborts_without_fallback(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """F-01 Situation B: Workbook existing initially that disappears before read aborts with WorkbookSaveError."""
    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    state_path.write_text(
        json.dumps({"appetite": 888000.0, "cash": 50000.0}), encoding="utf-8"
    )
    state_hash_before = _sha256_bytes(state_path)

    # 1. Canonical exists at initial check, then disappears before/during read attempt
    canon_path = _create_standard_portfolio_xlsx(
        tmp_path / "vanish_canon.xlsx", appetite=1500000.0, cash=100000.0
    )
    orig_load = openpyxl.load_workbook
    vanished = {"done": False}

    def _vanish_on_first_load(path, *args, **kwargs):
        if not vanished["done"] and os.path.normcase(os.path.abspath(str(path))) == os.path.normcase(
            os.path.abspath(str(canon_path))
        ):
            vanished["done"] = True
            os.remove(path)
            raise PermissionError("transient lock before vanish")
        return orig_load(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(openpyxl, "load_workbook", _vanish_on_first_load)
        with pytest.raises(drive_sync.WorkbookSaveError) as exc_canon:
            drive_sync._read_investment_parameters_with_seq(
                str(canon_path),
                state_file=str(state_path),
                retry_decider=lambda t, d, e: True,
            )
    assert isinstance(exc_canon.value.__cause__, FileNotFoundError)
    assert _sha256_bytes(state_path) == state_hash_before

    # 2. Newer fallback exists initially alongside older canonical, then fallback disappears during retry
    canon2 = _create_standard_portfolio_xlsx(
        tmp_path / "older_canon.xlsx", appetite=1000000.0, cash=40000.0
    )
    fb2 = _create_standard_portfolio_xlsx(
        drive_sync._fallback_path_for(str(canon2)), appetite=1000000.0, cash=90000.0
    )
    base_ts = canon2.stat().st_mtime
    os.utime(canon2, (base_ts - 120, base_ts - 120))
    os.utime(fb2, (base_ts + 10, base_ts + 10))
    canon2_hash_before = _sha256_bytes(canon2)

    fb_vanished = {"done": False}

    def _vanish_fb_on_first_load(path, *args, **kwargs):
        if not fb_vanished["done"] and os.path.normcase(os.path.abspath(str(path))) == os.path.normcase(
            os.path.abspath(str(fb2))
        ):
            fb_vanished["done"] = True
            os.remove(path)
            raise PermissionError("transient lock on fallback before vanish")
        return orig_load(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(openpyxl, "load_workbook", _vanish_fb_on_first_load)
        with pytest.raises(drive_sync.WorkbookSaveError) as exc_fb:
            drive_sync._read_investment_parameters_with_seq(
                str(canon2),
                promote_fallback=False,
                state_file=str(state_path),
                retry_decider=lambda t, d, e: True,
            )
    assert isinstance(exc_fb.value.__cause__, FileNotFoundError)
    assert _sha256_bytes(canon2) == canon2_hash_before
    assert _sha256_bytes(state_path) == state_hash_before


def test_f01_03_type1_trade_delta_cancellation(isolate_drive_sync_data_paths, monkeypatch):
    """T-F01-03: Type 1 adjust_cash_for_trades aborts cleanly on snapshot-read cancellation."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(
        isolate_drive_sync_data_paths["excel_path"], cash=100000.0
    )
    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    state_path.write_text(
        json.dumps({"appetite": 1000000.0, "cash": 50000.0}), encoding="utf-8"
    )

    canon_hash_before = _sha256_bytes(canon_path)
    state_hash_before = _sha256_bytes(state_path)

    monkeypatch.setattr(
        openpyxl,
        "load_workbook",
        lambda *a, **kw: (_ for _ in ()).throw(PermissionError("trade snapshot locked")),
    )
    monkeypatch.setattr(
        drive_sync,
        "export_portfolio_workbook",
        lambda *a, **kw: pytest.fail("export_portfolio_workbook must not execute after failed snapshot"),
    )

    with pytest.raises(drive_sync.WorkbookSaveError) as exc_info:
        drive_sync.adjust_cash_for_trades(
            [{"trade_type_trd": "BUY", "net_amt_trd": 10000.0}],
            excel_path=str(canon_path),
            db_path=db_path,
            trigger_drive_upload=False,
            retry_decider=lambda t, d, e: False,
        )
    assert isinstance(exc_info.value.__cause__, PermissionError)
    assert _sha256_bytes(canon_path) == canon_hash_before
    assert _sha256_bytes(state_path) == state_hash_before
    assert not Path(isolate_drive_sync_data_paths["fallback_path"]).exists()
    assert list(canon_path.parent.glob("*.tmp.*")) == []


def test_f01_04_type3b_internal_snapshot_cancellation(isolate_drive_sync_data_paths, monkeypatch):
    """T-F01-04: Type 3b export_portfolio_workbook aborts on internal snapshot cancellation before CMP/build/temp."""
    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(
        isolate_drive_sync_data_paths["excel_path"], cash=100000.0
    )
    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    state_path.write_text(
        json.dumps({"appetite": 1000000.0, "cash": 50000.0}), encoding="utf-8"
    )

    canon_hash_before = _sha256_bytes(canon_path)
    state_hash_before = _sha256_bytes(state_path)

    monkeypatch.setattr(
        openpyxl,
        "load_workbook",
        lambda *a, **kw: (_ for _ in ()).throw(PermissionError("type3b snapshot locked")),
    )
    monkeypatch.setattr(
        drive_sync,
        "_enrich_portfolio_dataframe",
        lambda *a, **kw: pytest.fail("CMP enrichment must not run after snapshot failure"),
    )
    monkeypatch.setattr(
        drive_sync,
        "_build_portfolio_workbook",
        lambda *a, **kw: pytest.fail("Workbook build must not run after snapshot failure"),
    )
    monkeypatch.setattr(
        tempfile,
        "mkstemp",
        lambda *a, **kw: pytest.fail("Temporary workbook must not be created after snapshot failure"),
    )

    with pytest.raises(drive_sync.WorkbookSaveError) as exc_info:
        drive_sync.export_portfolio_workbook(
            excel_path=str(canon_path),
            current_appetite=None,
            cash_available=None,
            db_path=db_path,
            retry_decider=lambda t, d, e: False,
        )
    assert isinstance(exc_info.value.__cause__, PermissionError)
    assert _sha256_bytes(canon_path) == canon_hash_before
    assert _sha256_bytes(state_path) == state_hash_before
    assert not Path(isolate_drive_sync_data_paths["fallback_path"]).exists()
    assert list(canon_path.parent.glob("*.tmp.*")) == []


def test_f01_05_startup_snapshot_failure(isolate_drive_sync_data_paths, monkeypatch):
    """T-F01-05: Startup Step A snapshot failure aborts cleanly without prompt, record, or Step C write."""
    from StockMan import investment_settings

    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    stock_database_setup.ensure_investment_settings_tables(db_path=db_path)
    investment_settings.save_investment_settings(1000000.0, 50.0, db_path=db_path)

    canon_path = _create_standard_portfolio_xlsx(
        isolate_drive_sync_data_paths["excel_path"], cash=100000.0
    )
    # Non-stale fallback workbook so preliminary stale-fallback cleanup retains it untouched
    fb_path = _create_standard_portfolio_xlsx(
        isolate_drive_sync_data_paths["fallback_path"], cash=110000.0
    )
    now_ts = os.stat(canon_path).st_mtime
    os.utime(canon_path, (now_ts - 60, now_ts - 60))
    os.utime(fb_path, (now_ts, now_ts))

    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    state_path.write_text(
        json.dumps(
            {
                "last_prompt_time": "2026-11-01T09:00:00",
                "appetite": 1000000.0,
                "cash": 50000.0,
            }
        ),
        encoding="utf-8",
    )

    canon_hash_before = _sha256_bytes(canon_path)
    fb_hash_before = _sha256_bytes(fb_path)
    state_hash_before = _sha256_bytes(state_path)

    monkeypatch.setattr(drive_sync, "_STARTUP_COMPLETED", False)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", False)
    monkeypatch.setattr(
        drive_sync,
        "_make_tk_retry_decider",
        lambda parent: (lambda target, desc, exc: False),
    )
    monkeypatch.setattr(
        openpyxl,
        "load_workbook",
        lambda *a, **kw: (_ for _ in ()).throw(PermissionError("startup snapshot locked")),
    )
    monkeypatch.setattr(
        drive_sync,
        "prompt_startup_cash_dialog",
        lambda **kw: pytest.fail("Step B prompt must not be displayed after Step A failure"),
    )
    monkeypatch.setattr(
        drive_sync,
        "record_startup_prompt_completed",
        lambda *a, **kw: pytest.fail("Prompt completion must not be recorded when prompt was never reached"),
    )
    monkeypatch.setattr(
        drive_sync,
        "export_portfolio_workbook",
        lambda *a, **kw: pytest.fail("Step C export must not execute after Step A failure"),
    )

    result = drive_sync.run_startup_sequence(
        parent=object(),
        interactive=True,
        force=True,
        db_path=db_path,
        excel_path=str(canon_path),
        state_file=str(state_path),
    )

    assert result["success"] is False
    assert result["error"] is not None
    assert "startup snapshot locked" in result["error"]
    assert result["excel_path"] is None
    assert result["uploaded"] is False
    assert drive_sync._STARTUP_COMPLETED is False
    assert _sha256_bytes(canon_path) == canon_hash_before
    assert _sha256_bytes(fb_path) == fb_hash_before
    assert _sha256_bytes(state_path) == state_hash_before
    assert list(canon_path.parent.glob("*.tmp.*")) == []


def test_f01_06_retry_succeeds(isolate_drive_sync_data_paths, monkeypatch):
    """T-F01-06: Transient read lock retried successfully returns workbook snapshot and coherent seq."""
    import threading

    db_path = isolate_drive_sync_data_paths["db_path"]
    _init_valid_stockman_db(db_path)
    canon_path = _create_standard_portfolio_xlsx(
        isolate_drive_sync_data_paths["excel_path"], appetite=1500000.0, cash=275000.0
    )
    state_path = Path(isolate_drive_sync_data_paths["state_path"])
    state_path.write_text(
        json.dumps({"appetite": 999000.0, "cash": 12345.0}), encoding="utf-8"
    )

    orig_load = openpyxl.load_workbook
    attempts = {"n": 0}
    lock_free_during_retry = []

    def _flaky_load(*args, **kwargs):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise PermissionError("transient lock")
        return orig_load(*args, **kwargs)

    def _retry_once(target, desc, exc):
        acquired = []

        def _probe():
            got = drive_sync._WORKBOOK_IO_LOCK.acquire(blocking=False)
            acquired.append(got)
            if got:
                drive_sync._WORKBOOK_IO_LOCK.release()

        th = threading.Thread(target=_probe)
        th.start()
        th.join(timeout=2.0)
        lock_free_during_retry.append(acquired == [True])
        return True

    with monkeypatch.context() as m:
        m.setattr(openpyxl, "load_workbook", _flaky_load)
        appetite, cash, seq = drive_sync._read_investment_parameters_with_seq(
            str(canon_path),
            state_file=str(state_path),
            retry_decider=_retry_once,
        )

    assert attempts["n"] == 2
    assert lock_free_during_retry == [True]
    assert appetite == 1500000.0
    assert cash == 275000.0
    assert seq == drive_sync._WORKBOOK_MUTATION_SEQ

    # Downstream CAS-protected write succeeds using the coherently captured token and workbook cash
    res = drive_sync.update_cash_workbook(
        280000.0,
        excel_path=str(canon_path),
        db_path=db_path,
        expected_seq=seq,
    )
    assert res.outcome == drive_sync.ExportOutcome.CANONICAL_REPLACED
    assert drive_sync.read_investment_parameters(str(canon_path), state_file=str(state_path)) == (
        1500000.0,
        280000.0,
    )


def test_f01_07_genuine_missing_workbook_fallback_regression(isolate_drive_sync_data_paths, tmp_path):
    """T-F01-07: Genuinely missing workbook retains JSON/default fallback and stays distinct from failed reads."""
    missing_xlsx = tmp_path / "genuinely_missing.xlsx"
    state_json = tmp_path / "missing_wb_state.json"
    state_json.write_text(
        json.dumps({"appetite": 444000.0, "cash": 88888.0}), encoding="utf-8"
    )
    state_hash_before = _sha256_bytes(state_json)

    app_json, cash_json, seq1 = drive_sync._read_investment_parameters_with_seq(
        str(missing_xlsx), state_file=str(state_json)
    )
    assert (app_json, cash_json) == (444000.0, 88888.0)
    assert seq1 == drive_sync._WORKBOOK_MUTATION_SEQ
    assert not missing_xlsx.exists()
    assert _sha256_bytes(state_json) == state_hash_before

    app_def, cash_def, seq2 = drive_sync._read_investment_parameters_with_seq(
        str(missing_xlsx), state_file=str(tmp_path / "absent_state.json")
    )
    assert (app_def, cash_def) == (drive_sync.DEFAULT_APPETITE, drive_sync.DEFAULT_CASH)
    assert seq2 == drive_sync._WORKBOOK_MUTATION_SEQ

    # Contrast: an existing unreadable workbook at a sibling path must abort rather than use JSON/defaults
    corrupt_xlsx = tmp_path / "existing_unreadable.xlsx"
    corrupt_xlsx.write_bytes(b"broken")
    with pytest.raises(drive_sync.WorkbookSaveError):
        drive_sync._read_investment_parameters_with_seq(
            str(corrupt_xlsx), state_file=str(state_json)
        )
    assert _sha256_bytes(state_json) == state_hash_before


def test_f01_08_successfully_read_workbook_missing_parameter_regression(
    isolate_drive_sync_data_paths, tmp_path
):
    """T-F01-08: Successfully opened workbook with missing individual parameter retains JSON/default resolution."""
    state_json = tmp_path / "partial_state.json"
    state_json.write_text(
        json.dumps({"appetite": 111000.0, "cash": 42000.0}), encoding="utf-8"
    )
    state_hash_before = _sha256_bytes(state_json)

    # 1. Appetite present in workbook, Cash missing -> cash resolved from JSON
    partial_cash_xlsx = tmp_path / "missing_cash_param.xlsx"
    wb1 = openpyxl.Workbook()
    ws1 = wb1.active
    ws1.title = "Portfolio"
    ws1.cell(1, 1, "Current Appetite")
    ws1.cell(1, 2, 650000.0)
    ws1.cell(2, 1, "Cash Available for Investment")
    ws1.cell(2, 2, None)
    wb1.save(partial_cash_xlsx)
    wb1.close()
    hash1 = _sha256_bytes(partial_cash_xlsx)

    app1, cash1, seq1 = drive_sync._read_investment_parameters_with_seq(
        str(partial_cash_xlsx), state_file=str(state_json)
    )
    assert (app1, cash1) == (650000.0, 42000.0)
    assert seq1 == drive_sync._WORKBOOK_MUTATION_SEQ
    assert _sha256_bytes(partial_cash_xlsx) == hash1

    # 2. Same workbook with absent JSON -> missing cash falls back to DEFAULT_CASH
    app2, cash2, seq2 = drive_sync._read_investment_parameters_with_seq(
        str(partial_cash_xlsx), state_file=str(tmp_path / "no_state.json")
    )
    assert (app2, cash2) == (650000.0, drive_sync.DEFAULT_CASH)
    assert seq2 == drive_sync._WORKBOOK_MUTATION_SEQ

    # 3. Cash present in workbook, Appetite missing, absent JSON -> appetite falls back to DEFAULT_APPETITE
    partial_app_xlsx = tmp_path / "missing_app_param.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "Portfolio"
    ws2.cell(1, 1, "Current Appetite")
    ws2.cell(1, 2, None)
    ws2.cell(2, 1, "Cash Available for Investment")
    ws2.cell(2, 2, 73000.0)
    wb2.save(partial_app_xlsx)
    wb2.close()

    app3, cash3, seq3 = drive_sync._read_investment_parameters_with_seq(
        str(partial_app_xlsx), state_file=str(tmp_path / "no_state.json")
    )
    assert (app3, cash3) == (drive_sync.DEFAULT_APPETITE, 73000.0)
    assert seq3 == drive_sync._WORKBOOK_MUTATION_SEQ
    assert _sha256_bytes(state_json) == state_hash_before


# =============================================================================
# WP-04 (STK-024B v1.1) — Startup-State & Completion Reliability Tests
# =============================================================================

def _create_valid_portfolio_workbook(excel_path, *, appetite=1000000.0, cash=100000.0):
    """Create a valid synthetic StockMan portfolio workbook on disk."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Portfolio"
    ws.cell(1, 1, "Current Appetite")
    ws.cell(1, 2, appetite)
    ws.cell(2, 1, "Cash Available for Investment")
    ws.cell(2, 2, cash)
    wb.save(excel_path)
    wb.close()


def _setup_t24b_startup_env(tmp_path, *, cash=100000.0, appetite=1000000.0):
    """Create isolated SQLite DB, investment settings, and canonical workbook for T-24B tests."""
    from StockMan import investment_settings
    from StockMan.stock_database_setup import ensure_investment_settings_tables

    db_path = str(tmp_path / "t24b_stocks.db")
    _init_valid_stockman_db(db_path)
    ensure_investment_settings_tables(db_path=db_path)
    investment_settings.save_investment_settings(appetite, 50.0, db_path=db_path)

    excel_path = tmp_path / "StockMan_Portfolio.xlsx"
    state_path = tmp_path / "startup_sync_state.json"
    _create_valid_portfolio_workbook(excel_path, appetite=appetite, cash=cash)
    return db_path, excel_path, state_path


def test_t24b_01_stale_seq_before_confirmation_and_ob03_bounded_retry(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """T-24B-01 & O-B03: Concurrent trade during Step B triggers one bounded re-prompt; 2nd conflict aborts."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    prior_cycle = (datetime.now() - timedelta(days=1)).isoformat()
    state_path.write_text(
        json.dumps({"last_prompt_time": prior_cycle, "appetite": 1000000.0, "cash": 100000.0}),
        encoding="utf-8",
    )
    prior_state_bytes = state_path.read_bytes()

    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(tmp_path / "creds.json"))
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda: object())
    monkeypatch.setattr(drive_sync, "upload_portfolio_to_drive", lambda *a, **kw: {"id": "d1", "status": "updated"})
    monkeypatch.setattr(drive_sync, "download_latest_pick_of_the_day", lambda *a, **kw: None)

    # Subcase A: Concurrent trade during Prompt 1 + second conflict on Attempt 2 -> conflict_aborted
    prompt_defaults = []
    orig_export = drive_sync.export_portfolio_workbook
    export_calls = []
    in_step_c = {"active": False}

    def _dialog_subcase_a(*, parent=None, default_cash=None):
        prompt_defaults.append(default_cash)
        if len(prompt_defaults) == 1:
            drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "BUY", "net_amt_trd": 10000.0}],
                excel_path=str(excel_path),
                db_path=db_path,
                trigger_drive_upload=False,
            )
            in_step_c["active"] = True
            return 100000.0
        in_step_c["active"] = True
        return default_cash

    def _export_with_second_conflict(**kwargs):
        if in_step_c["active"]:
            export_calls.append(kwargs)
            if len(export_calls) == 2:
                raise drive_sync.ConcurrencyConflictError("Simulated second conflict")
        return orig_export(**kwargs)

    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", _dialog_subcase_a)
    monkeypatch.setattr(drive_sync, "export_portfolio_workbook", _export_with_second_conflict)

    res_a = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert prompt_defaults == [100000.0, 90000.0]
    assert len(export_calls) == 2
    assert res_a["success"] is False
    assert res_a["completion_status"] == "conflict_aborted"
    assert res_a["step"] == "Step C (Concurrency Conflict)"
    assert res_a["state_persisted"] is False
    assert drive_sync._STARTUP_COMPLETED is False
    assert state_path.read_bytes() == prior_state_bytes
    assert drive_sync.read_investment_parameters(str(excel_path), promote_fallback=False) == (1000000.0, 90000.0)

    # Subcase B: O-B03 recovery prompt cancelled -> clean cancel without modifying state
    monkeypatch.setattr(drive_sync, "export_portfolio_workbook", orig_export)
    cancel_prompts = []

    def _dialog_cancel_retry(*, parent=None, default_cash=None):
        cancel_prompts.append(default_cash)
        if len(cancel_prompts) == 1:
            drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "BUY", "net_amt_trd": 5000.0}],
                excel_path=str(excel_path),
                db_path=db_path,
                trigger_drive_upload=False,
            )
            return 90000.0
        return None

    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", _dialog_cancel_retry)
    res_b = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert cancel_prompts == [90000.0, 85000.0]
    assert res_b["completion_status"] == "cancelled_prompt"
    assert drive_sync._STARTUP_COMPLETED is False
    assert state_path.read_bytes() == prior_state_bytes

    # Subcase C: O-B03 single retry succeeds when user confirms freshly read cash
    ok_prompts = []

    def _dialog_retry_succeeds(*, parent=None, default_cash=None):
        ok_prompts.append(default_cash)
        if len(ok_prompts) == 1:
            drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "BUY", "net_amt_trd": 5000.0}],
                excel_path=str(excel_path),
                db_path=db_path,
                trigger_drive_upload=False,
            )
            return 85000.0
        return default_cash

    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", _dialog_retry_succeeds)
    res_c = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert ok_prompts == [85000.0, 80000.0]
    assert res_c["success"] is True
    assert res_c["completion_status"] == "complete_synced"
    assert res_c["cash"] == 80000.0
    assert drive_sync._STARTUP_COMPLETED is True


def test_t24b_02_stale_seq_after_confirmation(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """T-24B-02: Concurrent trade between Step B return and Step C os.replace is rejected via source_seq."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)

    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", False)
    prompt_calls = []

    def _dialog(*, parent=None, default_cash=None):
        prompt_calls.append(default_cash)
        if len(prompt_calls) == 1:
            return 105000.0
        return None  # Cancel on O-B03 recovery prompt after conflict

    orig_cmp = drive_sync.fetch_multiple_cmp
    cmp_triggered = []

    def _cmp_with_concurrent_trade(tickers):
        if not cmp_triggered:
            cmp_triggered.append(True)
            drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "BUY", "net_amt_trd": 10000.0}],
                excel_path=str(excel_path),
                db_path=db_path,
                trigger_drive_upload=False,
            )
        return orig_cmp(tickers)

    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", _dialog)
    monkeypatch.setattr(drive_sync, "fetch_multiple_cmp", _cmp_with_concurrent_trade)

    # Seed one stock so fetch_multiple_cmp is invoked during export
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO stocks (stk_code, isin, company_name, curr_avg_price, buy_qty, sell_qty) "
            "VALUES ('INFY', 'INE009A01021', 'Infosys', 1000.0, 1, 0)"
        )
        conn.commit()

    res = drive_sync.run_startup_sequence(
        interactive=True,
        force=True,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert prompt_calls == [100000.0, 90000.0]
    assert res["completion_status"] == "cancelled_prompt"
    assert not state_path.exists()
    assert drive_sync._STARTUP_COMPLETED is False
    assert drive_sync.read_investment_parameters(str(excel_path), promote_fallback=False) == (1000000.0, 90000.0)
    assert list(tmp_path.glob(".stockman_export_*.tmp.xlsx")) == []


def test_t24b_03_workbook_failure_prevents_false_completion(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """T-24B-03: Step C WorkbookSaveError preserves prior-cycle JSON and leaves should_prompt_user_today True."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    yesterday = datetime.now() - timedelta(days=1)
    yesterday_cycle = drive_sync.get_current_day_cycle_start(yesterday).isoformat()
    state_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "cycle_start": yesterday_cycle,
                "last_prompt_time": yesterday.isoformat(),
                "appetite": 1000000.0,
                "cash": 100000.0,
                "workbook_state": "canonical_replaced",
                "drive_state": "uploaded",
            }
        ),
        encoding="utf-8",
    )
    state_hash_before = _sha256_bytes(state_path)
    excel_hash_before = _sha256_bytes(excel_path)

    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 120000.0)
    monkeypatch.setattr(
        drive_sync,
        "export_portfolio_workbook",
        lambda **kw: (_ for _ in ()).throw(drive_sync.WorkbookSaveError("Disk full")),
    )

    res = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res["success"] is False
    assert res["completion_status"] == "failed"
    assert res["state_persisted"] is False
    assert drive_sync._STARTUP_COMPLETED is False
    assert _sha256_bytes(state_path) == state_hash_before
    assert _sha256_bytes(excel_path) == excel_hash_before
    assert drive_sync.should_prompt_user_today(state_file=str(state_path), excel_path=str(excel_path)) is True


def test_t24b_04_fallback_saved_incomplete_and_relaunch_promotes(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """T-24B-04 & O-B02: FALLBACK_SAVED is incomplete; relaunch re-reads fallback, re-prompts, and promotes."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    fb_path = Path(drive_sync._fallback_path_for(str(excel_path)))
    yesterday = datetime.now() - timedelta(days=1)
    yesterday_cycle = drive_sync.get_current_day_cycle_start(yesterday).isoformat()
    state_path.write_text(
        json.dumps(
            {
                "cycle_start": yesterday_cycle,
                "last_prompt_time": yesterday.isoformat(),
                "appetite": 1000000.0,
                "cash": 100000.0,
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(tmp_path / "creds.json"))
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda: object())
    drive_calls = []
    monkeypatch.setattr(
        drive_sync,
        "upload_portfolio_to_drive",
        lambda *a, **kw: drive_calls.append("upload") or {"id": "d1", "status": "updated"},
    )
    monkeypatch.setattr(
        drive_sync,
        "download_latest_pick_of_the_day",
        lambda *a, **kw: drive_calls.append("download") or None,
    )

    # Launch 1: lock canonical replace via os.replace so Step C saves fallback
    orig_os_replace = os.replace
    lock_state = {"locked": True}

    def _locked_os_replace(src, dst):
        if lock_state["locked"] and os.path.normcase(os.path.abspath(dst)) == os.path.normcase(os.path.abspath(str(excel_path))):
            raise PermissionError("Locked in Excel")
        return orig_os_replace(src, dst)

    monkeypatch.setattr(os, "replace", _locked_os_replace)
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 120000.0)

    res1 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res1["success"] is False
    assert res1["is_fallback"] is True
    assert res1["uploaded"] is False
    assert res1["completion_status"] == "fallback_only_incomplete"
    assert drive_sync._STARTUP_COMPLETED is False
    assert drive_calls == []
    assert fb_path.exists()
    state1 = json.loads(state_path.read_text(encoding="utf-8"))
    assert state1["workbook_state"] == "fallback_saved"
    assert state1["drive_state"] == "pending"
    assert state1["last_prompt_time"] == yesterday.isoformat()

    # Ensure fallback mtime is newer than canonical (in case both writes occurred in same filesystem tick)
    canon_mtime = os.path.getmtime(excel_path)
    os.utime(fb_path, (canon_mtime + 2.0, canon_mtime + 2.0))

    # Launch 2: unlock canonical and relaunch with force=False -> fallback_recovery
    lock_state["locked"] = False
    relaunch_defaults = []

    def _relaunch_prompt(*, parent=None, default_cash=None):
        relaunch_defaults.append(default_cash)
        return default_cash

    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", _relaunch_prompt)
    res2 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert relaunch_defaults == [120000.0]
    assert res2["success"] is True
    assert res2["is_fallback"] is False
    assert res2["uploaded"] is True
    assert res2["completion_status"] == "complete_synced"
    assert drive_sync._STARTUP_COMPLETED is True
    assert not fb_path.exists()
    assert drive_sync.read_investment_parameters(str(excel_path), promote_fallback=False) == (1000000.0, 120000.0)
    state2 = json.loads(state_path.read_text(encoding="utf-8"))
    assert state2["workbook_state"] == "canonical_replaced"
    assert state2["drive_state"] == "uploaded"
    assert state2["startup_completed_at"] is not None


def test_t24b_05_json_persistence_failure_after_canonical_replace(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """T-24B-05: Post-Step-C JSON persistence failure leaves Excel updated and prior valid JSON intact."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    yesterday = datetime.now() - timedelta(days=1)
    state_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "cycle_start": drive_sync.get_current_day_cycle_start(yesterday).isoformat(),
                "last_prompt_time": yesterday.isoformat(),
                "appetite": 1000000.0,
                "cash": 100000.0,
                "workbook_state": "canonical_replaced",
                "drive_state": "uploaded",
            }
        ),
        encoding="utf-8",
    )
    state_hash_before = _sha256_bytes(state_path)

    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 150000.0)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(tmp_path / "creds.json"))
    drive_called = []
    monkeypatch.setattr(drive_sync, "upload_portfolio_to_drive", lambda *a, **kw: drive_called.append(True))

    def _fail_state_replace(src, dst, **kw):
        return drive_sync.FileOperationResult(
            succeeded=False, attempts=1, cancelled=False, error=PermissionError("JSON locked")
        )

    monkeypatch.setattr(drive_sync, "replace_file_with_retry", _fail_state_replace)

    res = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res["success"] is False
    assert res["state_persisted"] is False
    assert res["state_error"]
    assert res["completion_status"] == "local_saved_state_unpersisted"
    assert drive_sync._STARTUP_COMPLETED is False
    assert drive_called == []
    assert drive_sync.read_investment_parameters(str(excel_path), promote_fallback=False) == (1000000.0, 150000.0)
    assert _sha256_bytes(state_path) == state_hash_before
    assert list(tmp_path.glob(".stockman_state_*.tmp.json")) == []


def test_t24b_06_step_d_failure_and_same_cycle_drive_only_retry(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """T-24B-06: Drive upload failure enables same-cycle drive_only_retry without re-prompting cash."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)

    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(tmp_path / "creds.json"))
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda: object())
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 150000.0)
    monkeypatch.setattr(drive_sync, "download_latest_pick_of_the_day", lambda *a, **kw: None)
    monkeypatch.setattr(
        drive_sync,
        "upload_portfolio_to_drive",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Network timeout")),
    )

    res1 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res1["success"] is False
    assert res1["completion_status"] == "local_complete_drive_pending"
    assert res1["step_e_state"] == "not_run"
    assert drive_sync._STARTUP_COMPLETED is False
    s1 = json.loads(state_path.read_text(encoding="utf-8"))
    assert s1["workbook_state"] == "canonical_replaced"
    assert s1["drive_state"] == "failed"
    assert s1["startup_completed_at"] is None
    op1 = s1["operation_id"]

    # Launch 2: same cycle, Drive recovers -> drive_only_retry (skips Step A/B/C)
    monkeypatch.setattr(
        drive_sync,
        "_read_investment_parameters_with_seq",
        lambda *a, **kw: pytest.fail("Step A must not run during drive_only_retry"),
    )
    monkeypatch.setattr(
        drive_sync,
        "prompt_startup_cash_dialog",
        lambda **kw: pytest.fail("Step B must not run during drive_only_retry"),
    )
    monkeypatch.setattr(
        drive_sync,
        "export_portfolio_workbook",
        lambda **kw: pytest.fail("Step C must not run during drive_only_retry"),
    )
    monkeypatch.setattr(
        drive_sync,
        "upload_portfolio_to_drive",
        lambda *a, **kw: {"id": "d1", "status": "updated"},
    )

    res2 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res2["success"] is True
    assert res2["uploaded"] is True
    assert res2["completion_status"] == "complete_synced"
    assert drive_sync._STARTUP_COMPLETED is True
    s2 = json.loads(state_path.read_text(encoding="utf-8"))
    assert s2["operation_id"] == op1
    assert s2["drive_state"] == "uploaded"
    assert s2["drive_uploaded_at"] is not None
    assert s2["startup_completed_at"] is not None

    # Also verify Step D missing-workbook guard during drive_only_retry (no upload / auto-generate)
    drive_sync._STARTUP_COMPLETED = False
    s2["drive_state"] = "failed"
    s2["startup_completed_at"] = None
    state_path.write_text(json.dumps(s2), encoding="utf-8")
    excel_path.unlink()
    upload_calls_missing = []
    monkeypatch.setattr(
        drive_sync,
        "upload_portfolio_to_drive",
        lambda *a, **kw: upload_calls_missing.append(True),
    )
    res_missing = drive_sync.run_startup_sequence(
        interactive=False,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert upload_calls_missing == []
    assert res_missing["success"] is False
    assert res_missing["completion_status"] == "local_complete_drive_pending"
    assert drive_sync._STARTUP_COMPLETED is False


def test_t24b_07_step_e_failure_isolated_and_custom_excel_forwarded(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """T-24B-07: Step E warning never revokes local/Drive completion; excel_path forwards through Step E."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    custom_excel = tmp_path / "custom_startup_portfolio.xlsx"
    _create_valid_portfolio_workbook(custom_excel, appetite=1000000.0, cash=100000.0)

    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(tmp_path / "creds.json"))
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda: object())
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 125000.0)
    monkeypatch.setattr(drive_sync, "upload_portfolio_to_drive", lambda *a, **kw: {"id": "d1", "status": "updated"})

    seen_excel_paths = []

    def _failing_step_e(*args, **kwargs):
        seen_excel_paths.append(kwargs.get("excel_path"))
        raise ConnectionError("Pick of the day download failed")

    with monkeypatch.context() as m:
        m.setattr(drive_sync, "download_latest_pick_of_the_day", _failing_step_e)
        res = drive_sync.run_startup_sequence(
            interactive=True,
            force=False,
            db_path=db_path,
            excel_path=str(custom_excel),
            state_file=str(state_path),
        )
    assert seen_excel_paths == [str(custom_excel)]
    assert res["success"] is True
    assert res["uploaded"] is True
    assert res["completion_status"] == "complete_with_step_e_warning"
    assert res["step"] == "Complete (With Step E Warning)"
    assert res["step_e_state"] == "failed"
    assert "Pick of the day download failed" in (res["step_e_error"] or "")
    assert drive_sync._STARTUP_COMPLETED is True

    persisted = json.loads(state_path.read_text(encoding="utf-8"))
    assert persisted["workbook_state"] == "canonical_replaced"
    assert persisted["drive_state"] == "uploaded"
    assert persisted["startup_completed_at"] is not None
    assert persisted["step_e_state"] == "failed"

    # Also verify download_latest_pick_of_the_day forwards excel_path to auto_update_advice_from_pick_of_the_day
    import StockMan.advice_tracker as advice_tracker_mod
    forwarded = []
    monkeypatch.setattr(
        advice_tracker_mod,
        "auto_update_advice_from_pick_of_the_day",
        lambda **kw: forwarded.append(kw.get("excel_path")) or {"advice_date": "2026-12-08", "excel_path": kw.get("excel_path")},
    )

    class _FakeService:
        def files(self):
            return self

        def list(self, **kw):
            return self

        def export_media(self, **kw):
            return self

        def execute(self):
            if hasattr(self, "_called"):
                return b"# Pick of the day"
            self._called = True
            return {"files": [{"id": "f1", "name": "Pick_of_the_day_2026-12-08.md", "mimeType": "application/vnd.google-apps.document", "modifiedTime": "2026-12-08T09:00:00Z"}]}

    monkeypatch.setattr(drive_sync, "get_or_create_drive_folder", lambda *a, **kw: "fld1")
    drive_sync.download_latest_pick_of_the_day(
        service=_FakeService(),
        folder_name="Finance",
        dest_dir=str(tmp_path),
        sync_to_workspace_root=False,
        excel_path=str(custom_excel),
    )
    assert forwarded == [str(custom_excel)]

    # Also verify follow-up re-upload warning after successful download isolates into step_e_state
    drive_sync._STARTUP_COMPLETED = False
    monkeypatch.setattr(
        drive_sync,
        "download_latest_pick_of_the_day",
        lambda *a, **kw: (str(tmp_path / "Pick_of_the_day_latest.md"), "Pick_of_the_day_2026-12-08.md"),
    )
    upload_seq = {"n": 0}

    def _upload_succeeds_then_reupload_fails(*a, **kw):
        upload_seq["n"] += 1
        if upload_seq["n"] == 1:
            return {"id": "d1", "status": "updated"}
        raise RuntimeError("Re-upload quota error")

    monkeypatch.setattr(drive_sync, "upload_portfolio_to_drive", _upload_succeeds_then_reupload_fails)
    res_reup = drive_sync.run_startup_sequence(
        interactive=True,
        force=True,
        db_path=db_path,
        excel_path=str(custom_excel),
        state_file=str(state_path),
    )
    assert res_reup["success"] is True
    assert res_reup["completion_status"] == "complete_with_step_e_warning"
    assert res_reup["step_e_state"] == "completed_with_reupload_warning"
    assert "Re-upload quota error" in (res_reup["step_e_error"] or "")
    assert drive_sync._STARTUP_COMPLETED is True


def test_t24b_08_step_b_cancel_allows_same_session_reopen(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """T-24B-08: Cancelling Step B leaves _STARTUP_COMPLETED False and allows same-session re-prompt."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    excel_hash_before = _sha256_bytes(excel_path)

    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", False)
    answers = iter([None, 110000.0])
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: next(answers))

    res1 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res1["success"] is True
    assert res1["completion_status"] == "cancelled_prompt"
    assert res1["step"] == "Skipped Cash Prompt"
    assert res1["state_persisted"] is False
    assert drive_sync._STARTUP_COMPLETED is False
    assert not state_path.exists()
    assert _sha256_bytes(excel_path) == excel_hash_before

    res2 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res2["success"] is True
    assert res2["completion_status"] == "complete_offline"
    assert res2["cash"] == 110000.0
    assert drive_sync._STARTUP_COMPLETED is True


def test_t24b_09_morning_trade_recent_mtime_does_not_suppress_prompt(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """T-24B-09 & O-B01: Morning trade updating excel_path mtime >= cycle_start does not suppress Step B."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    yesterday = datetime.now() - timedelta(days=1)
    yesterday_cycle = drive_sync.get_current_day_cycle_start(yesterday).isoformat()
    state_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "cycle_start": yesterday_cycle,
                "last_prompt_time": yesterday.isoformat(),
                "appetite": 1000000.0,
                "cash": 100000.0,
                "workbook_state": "canonical_replaced",
                "drive_state": "uploaded",
            }
        ),
        encoding="utf-8",
    )

    # Morning trade updates excel_path today (mtime >= today's 8:00 AM cycle)
    drive_sync.adjust_cash_for_trades(
        [{"trade_type_trd": "BUY", "net_amt_trd": 10000.0}],
        excel_path=str(excel_path),
        db_path=db_path,
        trigger_drive_upload=False,
    )
    assert drive_sync.should_prompt_user_today(state_file=str(state_path), excel_path=str(excel_path)) is True

    prompted_defaults = []
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", False)
    monkeypatch.setattr(
        drive_sync,
        "prompt_startup_cash_dialog",
        lambda **kw: prompted_defaults.append(kw.get("default_cash")) or kw.get("default_cash"),
    )

    res = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert prompted_defaults == [90000.0]
    assert res["success"] is True
    assert res["cash"] == 90000.0
    assert drive_sync._STARTUP_COMPLETED is True


def test_t24b_10_corrupt_json_recovery_and_concurrent_key_preservation(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """T-24B-10 & Clarification A: Preserves .corrupt (collision-safe), aborts on preserve fail, preserves keys."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    corrupt_bytes = b"{bad json"
    state_path.write_bytes(corrupt_bytes)
    corrupt_primary = Path(f"{state_path}.corrupt")
    corrupt_primary.write_bytes(b"existing-earlier-evidence")

    # Failed preservation must abort without modifying corrupt state_file
    with monkeypatch.context() as m:
        m.setattr(
            drive_sync,
            "_preserve_corrupt_state_bytes",
            lambda *a, **kw: (False, None, "Simulated disk error"),
        )
        ok_fail, err_fail = drive_sync.record_startup_prompt_completed(
            1000000.0, 100000.0, state_file=str(state_path)
        )
        assert ok_fail is False
        assert "Simulated disk error" in (err_fail or "")
        assert state_path.read_bytes() == corrupt_bytes
        assert corrupt_primary.read_bytes() == b"existing-earlier-evidence"

    # Real startup reads corrupt state (without deleting during read), then preserves collision-safe .corrupt.1
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", False)
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 115000.0)
    res = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res["success"] is True
    assert res["state_persisted"] is True
    assert drive_sync._STARTUP_COMPLETED is True
    assert corrupt_primary.read_bytes() == b"existing-earlier-evidence"
    corrupt_sibling = Path(f"{state_path}.corrupt.1")
    assert corrupt_sibling.read_bytes() == corrupt_bytes

    # Part (b): Concurrent _sync_standard_state_file() + record_startup_prompt_completed() preserve all keys
    standard_state = Path(drive_sync.STATE_FILE_PATH)
    standard_state.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "operation_id": "op-keep",
                "generation": 3,
                "canonical_workbook_sha256": "a" * 64,
                "workbook_state": "canonical_replaced",
                "drive_state": "uploaded",
                "custom_unknown_key": "must-survive",
            }
        ),
        encoding="utf-8",
    )

    errors = []

    def _run_trade_sync():
        try:
            for i in range(10):
                drive_sync._sync_standard_state_file(1000000.0, 90000.0 + i)
        except Exception as exc:
            errors.append(exc)

    def _run_startup_sync():
        try:
            for i in range(10):
                ok, err = drive_sync.record_startup_prompt_completed(
                    1000000.0,
                    95000.0 + i,
                    state_file=str(standard_state),
                    operation_id="op-keep",
                    generation=3,
                )
                assert ok is True and err is None
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=_run_trade_sync)
    t2 = threading.Thread(target=_run_startup_sync)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert errors == []

    merged = json.loads(standard_state.read_text(encoding="utf-8"))
    assert merged["operation_id"] == "op-keep"
    assert merged["generation"] == 3
    assert merged["canonical_workbook_sha256"] == "a" * 64
    assert merged["workbook_state"] == "canonical_replaced"
    assert merged["drive_state"] == "uploaded"
    assert merged["custom_unknown_key"] == "must-survive"


def test_t24b_11_offline_gate_and_noninteractive_guard(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """T-24B-11 & O-B04: Offline makes zero Drive calls & skips Step E; interactive=False aborts safely."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    excel_hash_before = _sha256_bytes(excel_path)

    # Part (b): interactive=False when prompt needed -> interactive_required, zero mutations
    res_nonint = drive_sync.run_startup_sequence(
        interactive=False,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res_nonint["success"] is False
    assert res_nonint["completion_status"] == "interactive_required"
    assert res_nonint["step"] == "Interactive Confirmation Required"
    assert drive_sync._STARTUP_COMPLETED is False
    assert not state_path.exists()
    assert _sha256_bytes(excel_path) == excel_hash_before

    # Part (a): Offline (missing credentials) -> zero Drive calls, Step E skipped, complete_offline
    drive_calls = []
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: None)
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda: drive_calls.append("auth"))
    monkeypatch.setattr(drive_sync, "upload_portfolio_to_drive", lambda *a, **kw: drive_calls.append("upload"))
    monkeypatch.setattr(drive_sync, "download_latest_pick_of_the_day", lambda *a, **kw: drive_calls.append("download"))
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 140000.0)

    res_off1 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert drive_calls == []
    assert res_off1["success"] is True
    assert res_off1["completion_status"] == "complete_offline"
    assert res_off1["step"] == "Complete (Offline)"
    assert res_off1["drive_state"] == "not_applicable"
    assert res_off1["step_e_state"] == "skipped_offline"
    assert res_off1["uploaded"] is False
    assert res_off1["downloaded_file"] is None
    assert drive_sync._STARTUP_COMPLETED is True

    # Second offline launch in fresh session -> already_complete -> complete_offline without prompting
    drive_sync._STARTUP_COMPLETED = False
    monkeypatch.setattr(
        drive_sync,
        "prompt_startup_cash_dialog",
        lambda **kw: pytest.fail("Should not re-prompt offline in already_complete cycle"),
    )
    res_off2 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert drive_calls == []
    assert res_off2["success"] is True
    assert res_off2["completion_status"] == "complete_offline"
    assert res_off2["drive_state"] == "not_applicable"
    assert res_off2["step_e_state"] == "skipped_offline"


def test_t24b_12_forced_startup_json_failure_detected_via_digest(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """T-24B-12: force=True replaces canonical .xlsx then JSON fails -> next launch detects H2 != H1."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(tmp_path / "creds.json"))
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda: object())
    monkeypatch.setattr(drive_sync, "upload_portfolio_to_drive", lambda *a, **kw: {"id": "d1", "status": "updated"})
    monkeypatch.setattr(drive_sync, "download_latest_pick_of_the_day", lambda *a, **kw: None)
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 100000.0)

    # Initial completed op-1
    res0 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res0["completion_status"] == "complete_synced"
    s0 = json.loads(state_path.read_text(encoding="utf-8"))
    op1_id = s0["operation_id"]
    h1 = s0["canonical_workbook_sha256"]

    # Run 1 (force=True): confirm 150,000, Step C replaces .xlsx (H2), then JSON replace fails
    drive_sync._STARTUP_COMPLETED = False
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 150000.0)
    orig_replace_retry = drive_sync.replace_file_with_retry
    with monkeypatch.context() as m:
        m.setattr(
            drive_sync,
            "replace_file_with_retry",
            lambda *a, **kw: drive_sync.FileOperationResult(
                succeeded=False, attempts=1, cancelled=False, error=PermissionError("State locked")
            ),
        )
        res1 = drive_sync.run_startup_sequence(
            interactive=True,
            force=True,
            db_path=db_path,
            excel_path=str(excel_path),
            state_file=str(state_path),
        )
    assert res1["success"] is False
    assert res1["state_persisted"] is False
    assert res1["completion_status"] == "local_saved_state_unpersisted"
    assert drive_sync._STARTUP_COMPLETED is False
    assert drive_sync.read_investment_parameters(str(excel_path), promote_fallback=False) == (1000000.0, 150000.0)
    assert json.loads(state_path.read_text(encoding="utf-8"))["operation_id"] == op1_id
    assert _sha256_bytes(excel_path) != h1

    # Run 2 (force=False): next launch detects H2 != H1 -> unreconciled_recovery -> re-confirms & uploads
    monkeypatch.setattr(drive_sync, "replace_file_with_retry", orig_replace_retry)
    prompts_run2 = []
    uploads_run2 = []
    monkeypatch.setattr(
        drive_sync,
        "prompt_startup_cash_dialog",
        lambda **kw: prompts_run2.append(kw.get("default_cash")) or kw.get("default_cash"),
    )
    monkeypatch.setattr(
        drive_sync,
        "upload_portfolio_to_drive",
        lambda *a, **kw: uploads_run2.append(True) or {"id": "d1", "status": "updated"},
    )

    res2 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert prompts_run2 == [150000.0]
    assert uploads_run2 == [True]
    assert res2["success"] is True
    assert res2["uploaded"] is True
    assert res2["completion_status"] == "complete_synced"
    assert drive_sync._STARTUP_COMPLETED is True
    s2 = json.loads(state_path.read_text(encoding="utf-8"))
    assert s2["operation_id"] != op1_id
    assert s2["generation"] >= 2
    assert s2["confirmed_cash"] == 150000.0
    assert s2["drive_state"] == "uploaded"


def test_t24b_13_drive_only_retry_skips_step_a_when_workbook_locked(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """T-24B-13: Plan-first evaluation selects drive_only_retry before Step A even when workbook is locked."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=150000.0)
    h1 = _sha256_bytes(excel_path)
    today_cycle = drive_sync.get_current_day_cycle_start().isoformat()
    state_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "operation_id": "op-1",
                "generation": 1,
                "cycle_start": today_cycle,
                "last_prompt_time": datetime.now().isoformat(),
                "prompt_confirmed_at": datetime.now().isoformat(),
                "appetite": 1000000.0,
                "cash": 150000.0,
                "confirmed_cash": 150000.0,
                "canonical_workbook_sha256": h1,
                "workbook_state": "canonical_replaced",
                "drive_state": "failed",
                "drive_uploaded_at": None,
                "step_e_state": "not_run",
                "step_e_error": None,
                "startup_completed_at": None,
            }
        ),
        encoding="utf-8",
    )

    step_a_calls = []
    step_b_calls = []
    step_c_calls = []
    monkeypatch.setattr(
        drive_sync,
        "_read_investment_parameters_with_seq",
        lambda *a, **kw: step_a_calls.append(True) or (_ for _ in ()).throw(PermissionError("Workbook locked")),
    )
    monkeypatch.setattr(
        openpyxl,
        "load_workbook",
        lambda *a, **kw: (_ for _ in ()).throw(PermissionError("Workbook locked")),
    )
    monkeypatch.setattr(
        drive_sync,
        "_compute_file_sha256",
        lambda *a, **kw: None,  # Simulate raw file lock PermissionError during plan eval
    )
    monkeypatch.setattr(
        drive_sync,
        "prompt_startup_cash_dialog",
        lambda **kw: step_b_calls.append(True),
    )
    monkeypatch.setattr(
        drive_sync,
        "export_portfolio_workbook",
        lambda **kw: step_c_calls.append(True),
    )
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(tmp_path / "creds.json"))
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda: object())
    monkeypatch.setattr(drive_sync, "upload_portfolio_to_drive", lambda *a, **kw: {"id": "d1", "status": "updated"})
    monkeypatch.setattr(drive_sync, "download_latest_pick_of_the_day", lambda *a, **kw: None)

    import StockMan.advice_tracker as advice_tracker_mod
    advice_sync_calls = []
    monkeypatch.setattr(
        advice_tracker_mod,
        "sync_all_pending_pick_of_the_day_advices",
        lambda **kw: advice_sync_calls.append(kw),
    )

    res = drive_sync.run_startup_sequence(
        interactive=False,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert step_a_calls == []
    assert step_b_calls == []
    assert step_c_calls == []
    assert advice_sync_calls == []
    assert res["success"] is True
    assert res["uploaded"] is True
    assert res["cash"] == 150000.0
    assert res["workbook_state"] == "canonical_replaced"
    assert res["drive_state"] == "uploaded"
    assert res["completion_status"] == "complete_synced"
    assert drive_sync._STARTUP_COMPLETED is True

    persisted = json.loads(state_path.read_text(encoding="utf-8"))
    assert persisted["operation_id"] == "op-1"
    assert persisted["generation"] == 1
    assert persisted["canonical_workbook_sha256"] == h1
    assert persisted["drive_state"] == "uploaded"
    assert persisted["startup_completed_at"] is not None


def test_ob06_intraday_trade_digest_mismatch_triggers_safe_reconfirm(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """O-B06 Option 1: Intraday trade changing excel_path digest triggers safe re-confirmation without STK-024A coupling."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", False)
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 100000.0)

    res1 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res1["completion_status"] == "complete_offline"
    assert drive_sync.should_prompt_user_today(state_file=str(state_path), excel_path=str(excel_path)) is False

    # Intraday trade modifies canonical workbook (SHA-256 changes; STK-024A does NOT touch canonical_workbook_sha256)
    drive_sync.adjust_cash_for_trades(
        [{"trade_type_trd": "BUY", "net_amt_trd": 10000.0}],
        excel_path=str(excel_path),
        db_path=db_path,
        trigger_drive_upload=False,
    )
    assert drive_sync.should_prompt_user_today(state_file=str(state_path), excel_path=str(excel_path)) is True

    drive_sync._STARTUP_COMPLETED = False
    reconfirm_defaults = []
    monkeypatch.setattr(
        drive_sync,
        "prompt_startup_cash_dialog",
        lambda **kw: reconfirm_defaults.append(kw.get("default_cash")) or kw.get("default_cash"),
    )
    res2 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert reconfirm_defaults == [90000.0]
    assert res2["completion_status"] == "complete_offline"


def test_clarification_b_schema_v2_strict_vs_legacy_standalone_no_mutation(
    isolate_drive_sync_data_paths, tmp_path
):
    """Clarification B: Schema-v2 requires digest proof; legacy standalone works without workbook and does not mutate."""
    today_cycle = drive_sync.get_current_day_cycle_start().isoformat()
    missing_xlsx = str(tmp_path / "absent.xlsx")

    # Legacy v1 state: missing workbook still returns False without mutating state
    legacy_state = tmp_path / "legacy_state.json"
    legacy_state.write_text(
        json.dumps(
            {
                "last_prompt_time": datetime.now().isoformat(),
                "appetite": 1000000.0,
                "cash": 50000.0,
            }
        ),
        encoding="utf-8",
    )
    legacy_hash = _sha256_bytes(legacy_state)
    assert drive_sync.should_prompt_user_today(state_file=str(legacy_state), excel_path=missing_xlsx) is False
    assert _sha256_bytes(legacy_state) == legacy_hash

    # Schema-v2 state claiming completion with missing workbook or invalid digest -> True (refuses completion)
    v2_state = tmp_path / "v2_state.json"
    v2_state.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "operation_id": "op-1",
                "generation": 1,
                "cycle_start": today_cycle,
                "last_prompt_time": datetime.now().isoformat(),
                "workbook_state": "canonical_replaced",
                "drive_state": "uploaded",
                "canonical_workbook_sha256": "invalid-digest",
            }
        ),
        encoding="utf-8",
    )
    v2_hash = _sha256_bytes(v2_state)
    assert drive_sync.should_prompt_user_today(state_file=str(v2_state), excel_path=missing_xlsx) is True
    assert _sha256_bytes(v2_state) == v2_hash


def test_ob05_stocks_gui_nonblocking_notices_and_destroyed_parent(monkeypatch):
    """O-B05: stocks.py formats notices cleanly without tracebacks, deduplicates, and handles destroyed parents."""
    import tkinter as tk
    from StockMan import stocks

    statuses = [
        ("conflict_aborted", "warning"),
        ("failed", "warning"),
        ("fallback_only_incomplete", "warning"),
        ("local_saved_state_unpersisted", "warning"),
        ("local_complete_drive_pending", "warning"),
        ("complete_with_step_e_warning", "info"),
        ("complete_offline", "info"),
    ]
    for comp, expected_level in statuses:
        formatted = stocks._format_startup_status_notice(
            {"completion_status": comp, "error": "Traceback (most recent call last): internal"}
        )
        assert formatted is not None
        assert formatted[0] == expected_level
        assert "Traceback" not in formatted[2]

    assert stocks._format_startup_status_notice({"completion_status": "complete_synced"}) is None

    # Destroyed/None parent must never crash
    assert stocks._show_nonblocking_startup_notice(None, {"completion_status": "failed"}) is False

    try:
        root = tk.Tk()
    except tk.TclError:
        root = None

    if root is not None:
        try:
            root.deiconify()
            root.update_idletasks()
            assert (
                stocks._show_nonblocking_startup_notice(
                    root,
                    {"completion_status": "local_complete_drive_pending", "operation_id": "op-dup"},
                )
                is True
            )
            # Non-blocking: grab_current must be None
            assert root.grab_current() is None
            # Duplicate notice for same operation_id + completion_status is suppressed
            assert (
                stocks._show_nonblocking_startup_notice(
                    root,
                    {"completion_status": "local_complete_drive_pending", "operation_id": "op-dup"},
                )
                is False
            )
            root.destroy()
            # Destroyed parent returns False cleanly
            assert (
                stocks._show_nonblocking_startup_notice(
                    root,
                    {"completion_status": "failed", "operation_id": "op-after-destroy"},
                )
                is False
            )
        finally:
            stocks._cleanup_startup_notice_event(root)
            try:
                root.destroy()
            except Exception:
                pass
    else:
        class _FakeWidget:
            def __init__(self, exists=True, state_val="normal"):
                self._exists = exists
                self._state_val = state_val
            def winfo_exists(self):
                return self._exists
            def state(self):
                return self._state_val

        assert (
            stocks._show_nonblocking_startup_notice(
                _FakeWidget(exists=False),
                {"completion_status": "failed", "operation_id": "op-fake-dead"},
            )
            is False
        )
        assert (
            stocks._show_nonblocking_startup_notice(
                _FakeWidget(exists=True, state_val="withdrawn"),
                {"completion_status": "failed", "operation_id": "op-fake-withdrawn"},
            )
            is False
        )






# =============================================================================
# WP-04 Focused Remediation Regression Tests (Proposal v1.6: F-01, F-02, F-03)
# =============================================================================


def test_f01_offline_completion_followed_by_online_relaunch_preserves_not_applicable_state(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """F-01: Offline completion followed by online relaunch preserves drive_state='not_applicable' & complete_offline."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 120000.0)

    # Run 1 (offline)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: None)
    res1 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res1["success"] is True
    assert res1["completion_status"] == "complete_offline"
    assert res1["step"] == "Complete (Offline)"
    assert res1["drive_state"] == "not_applicable"
    assert res1["uploaded"] is False
    assert drive_sync._STARTUP_COMPLETED is True

    # Immediate same-process session guard (force=False)
    res_guard = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res_guard["success"] is True
    assert res_guard["completion_status"] == "already_completed"
    assert res_guard["drive_state"] == "not_applicable"
    assert res_guard["uploaded"] is False

    # Run 2 (new process/session online, force=False, Step E no report found)
    drive_sync._STARTUP_COMPLETED = False
    prompt_calls = []
    export_calls = []
    upload_calls = []

    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(tmp_path / "creds.json"))
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda: object())
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: prompt_calls.append(True) or 999.0)
    monkeypatch.setattr(drive_sync, "export_portfolio_workbook", lambda **kw: export_calls.append(True))
    monkeypatch.setattr(drive_sync, "upload_portfolio_to_drive", lambda *a, **kw: upload_calls.append(True))
    monkeypatch.setattr(drive_sync, "download_latest_pick_of_the_day", lambda *a, **kw: None)

    res2 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert prompt_calls == []
    assert export_calls == []
    assert upload_calls == []
    assert res2["success"] is True
    assert res2["drive_state"] == "not_applicable"
    assert res2["uploaded"] is False
    assert res2["completion_status"] == "complete_offline"
    assert res2["step"] == "Complete (Offline)"
    assert res2["step_e_state"] == "no_report_found"
    assert res2["downloaded_file"] is None

    persisted2 = json.loads(state_path.read_text(encoding="utf-8"))
    assert persisted2["drive_state"] == "not_applicable"
    assert persisted2["drive_uploaded_at"] is None
    assert persisted2["step_e_state"] == "no_report_found"

    # Run 2 subcase: Step E downloads a report cleanly online while Step D remains skipped
    drive_sync._STARTUP_COMPLETED = False
    report_path = str(tmp_path / "Pick_of_the_day_latest.md")
    monkeypatch.setattr(
        drive_sync,
        "download_latest_pick_of_the_day",
        lambda *a, **kw: (report_path, "Pick_of_the_day_2026-12-08.md"),
    )
    step_e_reupload_calls = []
    monkeypatch.setattr(
        drive_sync,
        "upload_portfolio_to_drive",
        lambda *a, **kw: step_e_reupload_calls.append(True) or {"id": "d1", "status": "updated"},
    )
    res2_report = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert prompt_calls == []
    assert export_calls == []
    assert len(step_e_reupload_calls) == 1  # Step E follow-up only; Step D was skipped
    assert res2_report["success"] is True
    assert res2_report["drive_state"] == "not_applicable"
    assert res2_report["uploaded"] is False
    assert res2_report["completion_status"] == "complete_offline"
    assert res2_report["step"] == "Complete (Offline)"
    assert res2_report["step_e_state"] == "completed"
    assert res2_report["downloaded_file"] == report_path

    persisted2_report = json.loads(state_path.read_text(encoding="utf-8"))
    assert persisted2_report["drive_state"] == "not_applicable"
    assert persisted2_report["drive_uploaded_at"] is None


def test_f01_offline_then_online_step_e_warning_message_does_not_claim_drive_sync(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """F-01: Offline completion followed by online Step E warning never claims Drive sync completed."""
    from StockMan import stocks

    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 120000.0)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: None)

    res1 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res1["completion_status"] == "complete_offline"
    assert res1["drive_state"] == "not_applicable"

    drive_sync._STARTUP_COMPLETED = False
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(tmp_path / "creds.json"))
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda: object())
    monkeypatch.setattr(
        drive_sync,
        "download_latest_pick_of_the_day",
        lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("Step E offline")),
    )

    res = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res["success"] is True
    assert res["drive_state"] == "not_applicable"
    assert res["uploaded"] is False
    assert res["completion_status"] == "complete_with_step_e_warning"
    notice = stocks._format_startup_status_notice(res)
    assert notice is not None
    assert "Drive sync completed" not in notice[2]
    assert "Local portfolio workbook is up to date" in notice[2]


def test_f02_step_e_success_with_persistence_failure_preserves_mandatory_completion_and_reports_state_error(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """F-02: Step E success with milestone JSON failure reports state_persisted=False without revoking success."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(tmp_path / "creds.json"))
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda: object())
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 145000.0)
    monkeypatch.setattr(drive_sync, "upload_portfolio_to_drive", lambda *a, **kw: {"id": "d1", "status": "updated"})
    monkeypatch.setattr(drive_sync, "download_latest_pick_of_the_day", lambda *a, **kw: None)

    orig_update = drive_sync._update_startup_milestones

    def _fail_step_e_persist(target_state_file, **kwargs):
        if kwargs.get("step_e_state") in ("completed", "no_report_found", "failed", "completed_with_reupload_warning"):
            return False, "Step E JSON locked"
        return orig_update(target_state_file, **kwargs)

    monkeypatch.setattr(drive_sync, "_update_startup_milestones", _fail_step_e_persist)

    res = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res["success"] is True
    assert drive_sync._STARTUP_COMPLETED is True
    assert res["workbook_state"] == "canonical_replaced"
    assert res["drive_state"] == "uploaded"
    assert res["state_persisted"] is False
    assert res["state_error"] == "Step E JSON locked"
    assert res["completion_status"] == "complete_with_step_e_warning"
    assert res["step"] == "Complete (With Step E Warning)"
    assert res["step_e_state"] == "no_report_found"
    assert "Step E state persistence failed: Step E JSON locked" in (res["step_e_error"] or "")
    assert drive_sync.read_investment_parameters(str(excel_path), promote_fallback=False) == (1000000.0, 145000.0)


def test_f02_step_e_warning_with_persistence_failure_preserves_both_diagnostics(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """F-02: Step E failure combined with Step E persistence failure preserves both diagnostics."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(tmp_path / "creds.json"))
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda: object())
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 145000.0)
    monkeypatch.setattr(drive_sync, "upload_portfolio_to_drive", lambda *a, **kw: {"id": "d1", "status": "updated"})
    monkeypatch.setattr(
        drive_sync,
        "download_latest_pick_of_the_day",
        lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("Step E network down")),
    )

    orig_update = drive_sync._update_startup_milestones

    def _fail_step_e_persist(target_state_file, **kwargs):
        if kwargs.get("step_e_state") in ("completed", "no_report_found", "failed", "completed_with_reupload_warning"):
            return False, "State JSON locked"
        return orig_update(target_state_file, **kwargs)

    monkeypatch.setattr(drive_sync, "_update_startup_milestones", _fail_step_e_persist)

    res = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res["success"] is True
    assert drive_sync._STARTUP_COMPLETED is True
    assert res["completion_status"] == "complete_with_step_e_warning"
    assert res["step_e_state"] == "failed"
    assert res["state_persisted"] is False
    assert res["state_error"] == "State JSON locked"
    assert "Step E network down" in (res["step_e_error"] or "")
    assert "State JSON locked" in (res["step_e_error"] or "")

    persisted = json.loads(state_path.read_text(encoding="utf-8"))
    assert persisted["workbook_state"] == "canonical_replaced"
    assert persisted["drive_state"] == "uploaded"
    assert persisted["startup_completed_at"] is not None


def test_f02_step_d_missing_workbook_persistence_failure_updates_status_fields(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """F-02 Scenario 2A: Step D missing workbook captures _update_startup_milestones() persistence failure."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    state_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "operation_id": "op-2a",
                "generation": 1,
                "cycle_start": drive_sync.get_current_day_cycle_start().isoformat(),
                "last_prompt_time": datetime.now().isoformat(),
                "prompt_confirmed_at": datetime.now().isoformat(),
                "appetite": 1000000.0,
                "cash": 100000.0,
                "confirmed_cash": 100000.0,
                "canonical_workbook_sha256": drive_sync._compute_file_sha256(str(excel_path)),
                "workbook_state": "canonical_replaced",
                "drive_state": "failed",
                "drive_uploaded_at": None,
                "step_e_state": "not_run",
                "step_e_error": None,
                "startup_completed_at": None,
            }
        ),
        encoding="utf-8",
    )
    excel_path.unlink()

    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(tmp_path / "creds.json"))
    monkeypatch.setattr(
        drive_sync,
        "_update_startup_milestones",
        lambda *a, **kw: (False, "Disk full during Step D miss"),
    )

    res = drive_sync.run_startup_sequence(
        interactive=False,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert res["success"] is False
    assert res["completion_status"] == "local_complete_drive_pending"
    assert res["drive_state"] == "failed"
    assert res["state_persisted"] is False
    assert res["state_error"] == "Disk full during Step D miss"
    assert drive_sync._STARTUP_COMPLETED is False


def test_f02_step_e_digest_persistence_failure_followed_by_unreconciled_recovery_relaunch(
    isolate_drive_sync_data_paths, tmp_path, monkeypatch
):
    """F-02 Scenario 2B: Step E modifies workbook (H1->H2) + H2 persistence fails -> next launch enters unreconciled_recovery."""
    db_path, excel_path, state_path = _setup_t24b_startup_env(tmp_path, cash=100000.0)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(tmp_path / "creds.json"))
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda: object())
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 130000.0)
    monkeypatch.setattr(drive_sync, "upload_portfolio_to_drive", lambda *a, **kw: {"id": "d1", "status": "updated"})

    def _step_e_modifies_workbook(*args, **kwargs):
        # Modify workbook on disk (H1 -> H2)
        import openpyxl
        wb = openpyxl.load_workbook(excel_path)
        ws = wb.create_sheet("Advice_Log") if "Advice_Log" not in wb.sheetnames else wb["Advice_Log"]
        ws["A1"] = "H2-AdviceLog"
        wb.save(excel_path)
        wb.close()
        return (str(tmp_path / "Pick_of_the_day_latest.md"), "Pick_of_the_day_2026-12-08.md")

    monkeypatch.setattr(drive_sync, "download_latest_pick_of_the_day", _step_e_modifies_workbook)

    orig_update = drive_sync._update_startup_milestones

    def _fail_step_e_persist(target_state_file, **kwargs):
        if kwargs.get("step_e_state") in ("completed", "no_report_found", "failed", "completed_with_reupload_warning"):
            return False, "H2 JSON write error"
        return orig_update(target_state_file, **kwargs)

    monkeypatch.setattr(drive_sync, "_update_startup_milestones", _fail_step_e_persist)

    res1 = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    h2_sha = drive_sync._compute_file_sha256(str(excel_path))
    persisted_after_1 = json.loads(state_path.read_text(encoding="utf-8"))
    h1_sha = persisted_after_1["canonical_workbook_sha256"]
    assert h1_sha != h2_sha
    assert res1["success"] is True
    assert drive_sync._STARTUP_COMPLETED is True
    assert res1["state_persisted"] is False
    assert res1["state_error"] == "H2 JSON write error"
    assert res1["completion_status"] == "complete_with_step_e_warning"

    # Next launch (force=False): detects H2 != H1 -> unreconciled_recovery
    drive_sync._STARTUP_COMPLETED = False
    plan = drive_sync._evaluate_startup_cycle_plan(
        state_file=str(state_path),
        excel_path=str(excel_path),
        cycle_start=drive_sync.get_current_day_cycle_start().isoformat(),
    )
    assert plan.mode == "unreconciled_recovery"
    assert plan.needs_prompt is True


def _make_fake_tk_classes():
    """Create headless-safe fake widget & Tk classes for logic-only F-03 tests."""

    class _FakeWidget:
        def __init__(self, master=None, exists=True, state_val="normal"):
            self.master = master
            self._exists = exists
            self._state_val = state_val
            self._bindings = {}
            self._after_callbacks = []

        def winfo_exists(self):
            return self._exists

        def state(self):
            return self._state_val

        def withdraw(self):
            self._state_val = "withdrawn"

        def deiconify(self):
            self._state_val = "normal"

        def bind(self, seq, func, add=None):
            if add == "+":
                self._bindings.setdefault(seq, []).append(func)
            else:
                self._bindings[seq] = [func]

        def after(self, _ms, func):
            self._after_callbacks.append(func)

        def protocol(self, *_a, **_kw):
            pass

        def wait_window(self, *_a, **_kw):
            pass

        def grab_set(self):
            pass

        def title(self, *_a, **_kw):
            pass

        def configure(self, *_a, **_kw):
            pass

        def resizable(self, *_a, **_kw):
            pass

        def transient(self, *_a, **_kw):
            pass

        def pack(self, *_a, **_kw):
            pass

        def pack_propagate(self, *_a, **_kw):
            pass

        def destroy(self):
            self._exists = False
            event = type("_Evt", (), {"widget": self})()
            for fn in list(self._bindings.get("<Destroy>", [])):
                fn(event)

    return _FakeWidget


def _patch_headless_tk_widgets(monkeypatch, stocks, _FakeWidget):
    """Monkeypatch stocks.tk notice widget classes for headless logic tests."""
    monkeypatch.setattr(stocks.tk, "Toplevel", lambda parent=None, **_kw: _FakeWidget(master=parent))
    monkeypatch.setattr(stocks.tk, "Frame", lambda parent=None, **_kw: _FakeWidget(master=parent))
    monkeypatch.setattr(stocks.tk, "Label", lambda parent=None, **_kw: _FakeWidget(master=parent))
    monkeypatch.setattr(stocks.tk, "Button", lambda parent=None, **_kw: _FakeWidget(master=parent))


def test_f03_event_scoped_dedup_cleanup_and_reopen_logic(monkeypatch):
    """F-03 (Logic / Headless-Safe): Verifies all 9 lifecycle-owned _StartupEventContext properties."""
    from StockMan import stocks

    _FakeWidget = _make_fake_tk_classes()
    _patch_headless_tk_widgets(monkeypatch, stocks, _FakeWidget)

    # 9. Zero module-level startup event registry
    assert not hasattr(stocks, "_ACTIVE_STARTUP_EVENTS")
    assert not hasattr(stocks, "_MAX_ACTIVE_STARTUP_EVENTS")
    assert not hasattr(stocks, "_LAST_STARTUP_NOTICE_KEY")
    for k, v in stocks.__dict__.items():
        if "STARTUP" in k.upper() and ("EVENT" in k.upper() or "NOTICE" in k.upper()):
            assert not isinstance(v, (dict, set, list)), f"Unexpected module-level registry {k}"

    status_err1 = {"completion_status": "failed", "step": "Init", "error": "DB locked", "operation_id": None}
    status_err2 = {"completion_status": "failed", "step": "Init", "error": "DB corrupted", "operation_id": None}
    status_op = {"completion_status": "local_complete_drive_pending", "operation_id": "op-1"}

    # 1. Shared context across callbacks & child windows
    win1 = _FakeWidget()
    ctx1 = stocks._init_startup_event_context(win1)
    assert isinstance(ctx1, stocks._StartupEventContext)
    assert ctx1.owner_window is win1
    child1 = _FakeWidget(master=win1)
    assert stocks._resolve_startup_event_context(child1) is ctx1
    assert child1._startup_event_context is ctx1
    assert ctx1.owner_window is win1

    # 2. Cross-entry duplicate suppression (op_id=None and op_id!=None)
    assert stocks._show_nonblocking_startup_notice(win1, status_err1) is True
    assert stocks._show_nonblocking_startup_notice(win1, status_err1) is False
    assert stocks._show_nonblocking_startup_notice(child1, status_err1) is False
    assert stocks._show_nonblocking_startup_notice(win1, status_op) is True
    assert stocks._show_nonblocking_startup_notice(child1, status_op) is False

    # 3. Distinct warnings displayed and replace prior notice
    prior_notice = win1._active_startup_notice
    assert stocks._show_nonblocking_startup_notice(win1, status_err2) is True
    assert prior_notice.winfo_exists() is False

    # 4. Child-window closure preserves parent context
    stocks._cleanup_startup_notice_event(child1)
    assert child1._startup_event_context is None
    assert ctx1.closed is False
    assert win1._startup_event_context is ctx1
    assert ctx1.owner_window is win1
    assert stocks._show_nonblocking_startup_notice(win1, status_err1) is False

    # 5. >16 other startup events never evict an active event
    extras = []
    for idx in range(20):
        w = _FakeWidget()
        c = stocks._init_startup_event_context(w)
        assert c is not None
        assert stocks._show_nonblocking_startup_notice(
            w, {"completion_status": "failed", "step": "Init", "error": f"Extra {idx}"}
        ) is True
        extras.append((w, c))
    assert ctx1.closed is False
    assert stocks._show_nonblocking_startup_notice(win1, status_err1) is False
    for w, c in extras:
        stocks._cleanup_startup_notice_event(w)
        assert c.closed is True

    # 8. Destroyed / withdrawn parents cannot poison state
    withdrawn_win = _FakeWidget(state_val="withdrawn")
    w_ctx = stocks._init_startup_event_context(withdrawn_win)
    assert stocks._show_nonblocking_startup_notice(withdrawn_win, status_err1) is False
    assert len(w_ctx.notice_keys) == 0
    withdrawn_win.deiconify()
    assert stocks._show_nonblocking_startup_notice(withdrawn_win, status_err1) is True
    stocks._cleanup_startup_notice_event(withdrawn_win)

    dead_win = _FakeWidget(exists=False)
    assert stocks._show_nonblocking_startup_notice(dead_win, status_err1) is False

    # 6. Owner closure, exceptions/early exits & closed-context None-return contract
    stocks._cleanup_startup_notice_event(win1)
    assert ctx1.closed is True
    assert len(ctx1.notice_keys) == 0
    assert ctx1.owner_window is None
    assert win1._startup_event_context is None

    other_win = _FakeWidget()
    assert stocks._init_startup_event_context(other_win, event_context=ctx1) is None
    assert stocks._resolve_startup_event_context(other_win, event_context=ctx1) is None
    assert ctx1.closed is True
    assert len(ctx1.notice_keys) == 0
    assert ctx1.owner_window is None
    assert getattr(other_win, "_startup_event_context", None) is None

    # Test show_stock_portfolio_menu try...finally cleanup on simulated exception
    dashboard_root = _FakeWidget()
    created_menus = []

    def _fake_create_menu_window(_cfg):
        mw = _FakeWidget(master=dashboard_root)
        created_menus.append(mw)
        return mw, []

    monkeypatch.setattr(stocks, "create_menu_window", _fake_create_menu_window)
    monkeypatch.setattr(stocks, "disable_parent", lambda _p: "m1")
    monkeypatch.setattr(stocks, "enable_parent", lambda _id: None)
    monkeypatch.setattr(stocks, "push_window", lambda *_a, **_kw: None)
    monkeypatch.setattr(stocks, "pop_window", lambda *_a, **_kw: None)
    monkeypatch.setattr(dashboard_root, "wait_window", lambda _w: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="boom"):
        stocks.show_stock_portfolio_menu(dashboard_root)
    assert created_menus[-1]._startup_event_context is None

    # 7. Reopen creates fresh context & re-displays persistent warning
    win2 = _FakeWidget()
    ctx2 = stocks._init_startup_event_context(win2)
    assert ctx2 is not None
    assert ctx2 is not ctx1
    assert ctx2.event_id != ctx1.event_id
    assert stocks._show_nonblocking_startup_notice(win2, status_err1) is True
    assert stocks._show_nonblocking_startup_notice(win2, status_err1) is False
    stocks._cleanup_startup_notice_event(win2)
    assert ctx2.closed is True


def test_f03_live_tk_notice_lifecycle_dedup_reopen_withdrawn_and_destroyed():
    """F-03 (Genuine Live-Tk GUI Proof): Lifecycle, deduplication, >16 active windows, reopen & owner-closes-while-child-alive."""
    import tkinter as tk
    from StockMan import stocks

    try:
        dashboard = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Live Tkinter display unavailable for GUI lifecycle test: {exc}")

    status_err1 = {"completion_status": "failed", "step": "Init", "error": "DB locked", "operation_id": None}
    status_err2 = {"completion_status": "failed", "step": "Init", "error": "DB corrupted", "operation_id": None}

    try:
        dashboard.withdraw()
        dashboard.update_idletasks()

        root1 = tk.Toplevel(dashboard)
        root1.deiconify()
        root1.update_idletasks()
        ctx1 = stocks._init_startup_event_context(root1)
        assert isinstance(ctx1, stocks._StartupEventContext)

        child1 = tk.Toplevel(root1)
        child1.deiconify()
        child1.update_idletasks()
        assert stocks._resolve_startup_event_context(child1) is ctx1

        # First persistent error displays non-blockingly; child suppresses duplicate
        assert stocks._show_nonblocking_startup_notice(root1, status_err1) is True
        assert root1.grab_current() is None
        assert stocks._show_nonblocking_startup_notice(child1, status_err1) is False

        # Destroy child1 -> ctx1 stays alive and continues suppressing duplicate on root1
        child1.destroy()
        root1.update_idletasks()
        assert ctx1.closed is False
        assert root1._startup_event_context is ctx1
        assert stocks._show_nonblocking_startup_notice(root1, status_err1) is False

        # Distinct error displays and destroys prior notice
        prior_notice = root1._active_startup_notice
        assert stocks._show_nonblocking_startup_notice(root1, status_err2) is True
        root1.update_idletasks()
        assert not stocks._is_window_valid(prior_notice)

        # >16 independent live Toplevel launch windows never evict ctx1
        extras = []
        for idx in range(18):
            w = tk.Toplevel(dashboard)
            w.update_idletasks()
            c = stocks._init_startup_event_context(w)
            assert c is not None
            assert stocks._show_nonblocking_startup_notice(
                w, {"completion_status": "failed", "step": "Init", "error": f"LiveExtra {idx}"}
            ) is True
            extras.append((w, c))
        assert stocks._show_nonblocking_startup_notice(root1, status_err1) is False
        for w, c in extras:
            w.destroy()
            dashboard.update_idletasks()
            assert c.closed is True

        # Withdrawn root1 does not poison ctx1.notice_keys
        status_err3 = {"completion_status": "failed", "step": "Init", "error": "Disk full", "operation_id": None}
        root1.withdraw()
        root1.update_idletasks()
        assert stocks._show_nonblocking_startup_notice(root1, status_err3) is False
        root1.deiconify()
        root1.update_idletasks()
        assert stocks._show_nonblocking_startup_notice(root1, status_err3) is True

        # Destroy root1 -> <Destroy> cleans up ctx1
        root1.destroy()
        dashboard.update_idletasks()
        assert ctx1.closed is True
        assert len(ctx1.notice_keys) == 0
        assert getattr(root1, "_startup_event_context", None) is None
        assert stocks._show_nonblocking_startup_notice(root1, status_err1) is False

        # Reopen creates fresh context and re-displays persistent warning
        root2 = tk.Toplevel(dashboard)
        root2.deiconify()
        root2.update_idletasks()
        ctx2 = stocks._init_startup_event_context(root2)
        assert ctx2 is not None and ctx2 is not ctx1
        assert ctx2.event_id != ctx1.event_id
        assert stocks._show_nonblocking_startup_notice(root2, status_err1) is True
        assert stocks._show_nonblocking_startup_notice(root2, status_err1) is False
        root2.destroy()
        dashboard.update_idletasks()
        assert ctx2.closed is True
        assert len(ctx2.notice_keys) == 0

        # Live-Tk Owner-Closes-While-Child-Remains-Alive Sub-Scenario
        owner_live = tk.Toplevel(dashboard)
        owner_live.deiconify()
        owner_live.update_idletasks()
        ctx_live = stocks._init_startup_event_context(owner_live)
        assert ctx_live is not None
        child_live = tk.Toplevel(dashboard)
        child_live.deiconify()
        child_live.update_idletasks()
        assert stocks._init_startup_event_context(child_live, event_context=ctx_live) is ctx_live

        assert stocks._show_nonblocking_startup_notice(owner_live, status_err1) is True
        owner_live.destroy()
        dashboard.update_idletasks()
        assert child_live.winfo_exists() == 1
        assert ctx_live.closed is True
        assert len(ctx_live.notice_keys) == 0
        assert ctx_live.owner_window is None
        assert stocks._resolve_startup_event_context(child_live) is None
        assert stocks._init_startup_event_context(child_live, event_context=ctx_live) is None
        assert stocks._show_nonblocking_startup_notice(child_live, status_err1) is False
        assert stocks._show_nonblocking_startup_notice(child_live, status_err2, event_context=ctx_live) is False

        child_live.destroy()
        dashboard.update_idletasks()
        assert getattr(child_live, "_startup_event_context", None) is None

        owner_next = tk.Toplevel(dashboard)
        owner_next.deiconify()
        owner_next.update_idletasks()
        ctx_next = stocks._init_startup_event_context(owner_next)
        assert ctx_next is not None and ctx_next is not ctx_live
        assert ctx_next.event_id != ctx_live.event_id
        assert stocks._show_nonblocking_startup_notice(owner_next, status_err1) is True
        owner_next.destroy()
        dashboard.update_idletasks()
        assert ctx_next.closed is True
    finally:
        try:
            dashboard.destroy()
        except Exception:
            pass


def test_f03_owner_closes_while_child_remains_alive(monkeypatch):
    """F-03: Explicit owner-closes-while-child-remains-alive lifecycle & closed-valid-context None-return contract."""
    from StockMan import stocks

    _FakeWidget = _make_fake_tk_classes()
    _patch_headless_tk_widgets(monkeypatch, stocks, _FakeWidget)

    persistent_status = {"completion_status": "failed", "step": "Init", "error": "DB locked", "operation_id": None}
    distinct_status = {"completion_status": "failed", "step": "Init", "error": "DB corrupted", "operation_id": None}

    # 1. Create owner & child sharing the same _StartupEventContext
    owner = _FakeWidget()
    ctx = stocks._init_startup_event_context(owner)
    assert isinstance(ctx, stocks._StartupEventContext)
    child = _FakeWidget()
    assert stocks._init_startup_event_context(child, event_context=ctx) is ctx
    assert child._startup_event_context is ctx
    assert ctx.owner_window is owner
    stale_ctx = ctx
    assert stocks._show_nonblocking_startup_notice(owner, persistent_status) is True
    assert len(ctx.notice_keys) == 1

    # 2. Close/destroy owner while keeping child alive
    owner.destroy()
    assert stocks._is_window_valid(child) is True

    # 3. Verify closed valid context, None-return contract & blocked child/callback notices
    assert ctx.closed is True
    assert len(ctx.notice_keys) == 0
    assert ctx.owner_window is None
    assert owner._startup_event_context is None
    assert stocks._resolve_startup_event_context(child) is None
    assert stocks._init_startup_event_context(child) is None
    assert stocks._show_nonblocking_startup_notice(child, persistent_status) is False
    assert stocks._show_nonblocking_startup_notice(child, distinct_status) is False
    assert ctx.closed is True
    assert len(ctx.notice_keys) == 0
    assert ctx.owner_window is None

    # Closed valid context non-attachment & None-return on fresh receiving window
    receiving_win = _FakeWidget()
    assert stocks._init_startup_event_context(receiving_win, event_context=stale_ctx) is None
    assert stocks._resolve_startup_event_context(receiving_win, event_context=stale_ctx) is None
    assert stale_ctx.closed is True
    assert len(stale_ctx.notice_keys) == 0
    assert stale_ctx.owner_window is None
    assert getattr(receiving_win, "_startup_event_context", None) is None
    assert getattr(receiving_win, "_is_stockman_launch_window", False) is False
    assert stocks._show_nonblocking_startup_notice(child, distinct_status, event_context=stale_ctx) is False
    assert stocks._show_nonblocking_startup_notice(receiving_win, distinct_status, event_context=stale_ctx) is False

    # Verify show_stock_portfolio_menu(..., event_context=stale_ctx) handles None safely
    dashboard_root = _FakeWidget()
    menu_windows = []

    def _fake_create_menu(_cfg):
        mw = _FakeWidget(master=dashboard_root)
        menu_windows.append(mw)
        return mw, []

    notice_calls = []

    def _run_scheduled_and_exit(w):
        for fn in list(w._after_callbacks):
            fn()

    with monkeypatch.context() as m:
        m.setattr(stocks, "create_menu_window", _fake_create_menu)
        m.setattr(stocks, "disable_parent", lambda _p: "m1")
        m.setattr(stocks, "enable_parent", lambda _id: None)
        m.setattr(stocks, "push_window", lambda *_a, **_kw: None)
        m.setattr(stocks, "pop_window", lambda *_a, **_kw: None)
        m.setattr(stocks, "_show_nonblocking_startup_notice", lambda *a, **kw: notice_calls.append((a, kw)) or True)
        m.setattr(dashboard_root, "wait_window", _run_scheduled_and_exit)
        stocks.show_stock_portfolio_menu(dashboard_root, event_context=stale_ctx)
    assert notice_calls == []
    assert getattr(menu_windows[0], "_startup_event_context", None) is None
    assert stale_ctx.closed is True

    # 4. Destroy child & verify detachment
    child.destroy()
    assert child._startup_event_context is None
    assert ctx.closed is True
    assert len(ctx.notice_keys) == 0
    assert ctx.owner_window is None

    # 5. Open new StockMan lifecycle
    new_owner = _FakeWidget()
    new_ctx = stocks._init_startup_event_context(new_owner)
    assert new_ctx is not None
    assert new_ctx is not ctx
    assert new_ctx.event_id != ctx.event_id
    assert new_ctx.closed is False
    assert len(new_ctx.notice_keys) == 0
    assert new_ctx.owner_window is new_owner

    # 6. Re-display persistent pre-Step-A warning in new lifecycle
    assert stocks._show_nonblocking_startup_notice(new_owner, persistent_status) is True
    assert stocks._show_nonblocking_startup_notice(new_owner, persistent_status) is False
    new_owner.destroy()
    assert new_ctx.closed is True


def test_f03_invalid_context_object_rejected_without_mutation_or_attachment(monkeypatch):
    """F-03: Deliberately invalid context objects return None/False without assuming attributes or mutating/attaching."""
    from StockMan import stocks

    _FakeWidget = _make_fake_tk_classes()
    _patch_headless_tk_widgets(monkeypatch, stocks, _FakeWidget)

    class _PlainInvalidObj:
        pass

    plain_obj = _PlainInvalidObj()
    status = {"completion_status": "failed", "step": "Init", "error": "DB locked", "operation_id": None}

    for bad_obj in (plain_obj, "invalid-ctx", 123):
        win = _FakeWidget()
        assert stocks._init_startup_event_context(win, event_context=bad_obj) is None
        assert stocks._resolve_startup_event_context(win, event_context=bad_obj) is None
        assert stocks._show_nonblocking_startup_notice(win, status, event_context=bad_obj) is False
        assert getattr(win, "_startup_event_context", None) is None
        assert getattr(win, "_is_stockman_launch_window", False) is False

    assert vars(plain_obj) == {}
    assert not hasattr(plain_obj, "closed")
    assert not hasattr(plain_obj, "notice_keys")
    assert not hasattr(plain_obj, "owner_window")


def test_f03_existing_window_context_conflicts_rejected_without_mutation(monkeypatch):
    """F-03: Supplying an active context to a window with a different closed or active context returns None safely."""
    from StockMan import stocks

    _FakeWidget = _make_fake_tk_classes()
    _patch_headless_tk_widgets(monkeypatch, stocks, _FakeWidget)

    status_a = {"completion_status": "failed", "step": "Init", "error": "Err A", "operation_id": None}
    status_b = {"completion_status": "failed", "step": "Init", "error": "Err B", "operation_id": None}

    # Subcase A: Active supplied context + receiving window with a different closed context
    active_owner = _FakeWidget()
    active_ctx = stocks._init_startup_event_context(active_owner)
    assert stocks._show_nonblocking_startup_notice(active_owner, status_a) is True
    active_keys_snapshot = set(active_ctx.notice_keys)

    old_owner = _FakeWidget()
    old_closed_ctx = stocks._init_startup_event_context(old_owner)
    stale_child = _FakeWidget()
    assert stocks._init_startup_event_context(stale_child, event_context=old_closed_ctx) is old_closed_ctx
    stocks._cleanup_startup_notice_event(old_owner)
    assert old_closed_ctx.closed is True

    assert stocks._init_startup_event_context(stale_child, event_context=active_ctx) is None
    assert stocks._resolve_startup_event_context(stale_child, event_context=active_ctx) is None
    assert stocks._show_nonblocking_startup_notice(stale_child, status_b, event_context=active_ctx) is False
    assert stale_child._startup_event_context is old_closed_ctx
    assert old_closed_ctx.closed is True
    assert len(old_closed_ctx.notice_keys) == 0
    assert old_closed_ctx.owner_window is None
    assert active_ctx.closed is False
    assert active_ctx.owner_window is active_owner
    assert active_ctx.notice_keys == active_keys_snapshot

    # Subcase B: Active supplied context + receiving window with a different active context
    owner_a = _FakeWidget()
    ctx_a = stocks._init_startup_event_context(owner_a)
    assert stocks._show_nonblocking_startup_notice(owner_a, status_a) is True
    ctx_a_keys = set(ctx_a.notice_keys)

    owner_b = _FakeWidget()
    ctx_b = stocks._init_startup_event_context(owner_b)
    child_b = _FakeWidget()
    assert stocks._init_startup_event_context(child_b, event_context=ctx_b) is ctx_b
    assert stocks._show_nonblocking_startup_notice(owner_b, status_b) is True
    ctx_b_keys = set(ctx_b.notice_keys)

    for target_win in (child_b, owner_b):
        assert stocks._init_startup_event_context(target_win, event_context=ctx_a) is None
        assert stocks._resolve_startup_event_context(target_win, event_context=ctx_a) is None
        assert stocks._show_nonblocking_startup_notice(target_win, status_a, event_context=ctx_a) is False

    assert child_b._startup_event_context is ctx_b
    assert owner_b._startup_event_context is ctx_b
    assert ctx_a.closed is False and ctx_a.owner_window is owner_a and ctx_a.notice_keys == ctx_a_keys
    assert ctx_b.closed is False and ctx_b.owner_window is owner_b and ctx_b.notice_keys == ctx_b_keys

    # Subcase C: Same-context idempotency preserved
    assert stocks._init_startup_event_context(child_b, event_context=ctx_b) is ctx_b
    assert stocks._resolve_startup_event_context(child_b, event_context=ctx_b) is ctx_b
    assert ctx_b.owner_window is owner_b

    stocks._cleanup_startup_notice_event(active_owner)
    stocks._cleanup_startup_notice_event(owner_a)
    stocks._cleanup_startup_notice_event(owner_b)
    stocks._cleanup_startup_notice_event(child_b)
    stocks._cleanup_startup_notice_event(stale_child)


def test_startup_export_succeeds_with_pending_uppercase_and_blank_header_pick_files(
    isolate_drive_sync_data_paths, monkeypatch
):
    """Startup sequence and strict export succeed on standard targets with PENDING & Google Docs blank-row tables."""
    from pathlib import Path
    from StockMan import investment_settings
    from StockMan.stock_database_setup import ensure_investment_settings_tables
    import StockMan.advice_tracker as advice_tracker_mod

    db_path = isolate_drive_sync_data_paths["db_path"]
    excel_path = isolate_drive_sync_data_paths["excel_path"]
    state_path = isolate_drive_sync_data_paths["state_path"]
    data_dir = Path(isolate_drive_sync_data_paths["data_dir"])

    _init_valid_stockman_db(db_path, include_stocks=True, include_advice_log=True)
    ensure_investment_settings_tables(db_path=db_path)
    _add_representation_tables(db_path)
    investment_settings.save_investment_settings(1700000.0, 50.0, db_path=db_path)
    _create_valid_portfolio_workbook(excel_path, appetite=1700000.0, cash=50000.0)

    (data_dir / "Pick_of_the_day_2026-10-30_Sorted.md").write_text(
        """# Daily Pick of the Day — 2026-10-30

### ADVICE\\_LOG\\_EXPORT

|  |  |  |  |  |  |
| :---- | :---- | :---- | :---- | :---- | :---- |
| **Date** | **Ticker** | **Action** | **Quantity** | **Target\\_Price** | **Status** |
| 2026-10-30 | HDFC | BUY | 5 | CMP | PENDING |
""",
        encoding="utf-8",
    )
    (data_dir / "Pick_of_the_day_2026-11-01.md").write_text(
        """# Daily Pick of the Day — 2026-11-01

### ADVICE\\_LOG\\_EXPORT

| Date | Ticker | Action | Quantity | Target\\_Price | Status |
| :---: | :---: | :---: | :---: | :---: | :---: |
| 2026-11-01 | JIOFIN | BUY | 20 | 204.50 | PENDING |
""",
        encoding="utf-8",
    )

    sync_calls = []
    orig_sync = advice_tracker_mod.sync_all_pending_pick_of_the_day_advices

    def _counting_sync(*args, **kwargs):
        sync_calls.append(kwargs.get("strict"))
        return orig_sync(*args, **kwargs)

    monkeypatch.setattr(
        advice_tracker_mod, "sync_all_pending_pick_of_the_day_advices", _counting_sync
    )
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", False)
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: -33679.76)

    res = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db_path,
        excel_path=excel_path,
        state_file=state_path,
    )

    assert res["success"] is True
    assert res["completion_status"] == "complete_offline"
    assert res["workbook_state"] == "canonical_replaced"
    # Standard target performs strict advice sync exactly once inside export_portfolio_workbook()
    assert sync_calls == [True]

    rows = advice_tracker_mod.get_all_advices(db_path=db_path)
    assert len(rows) == 2
    assert all(r["status"] == "Pending" for r in rows)


def _representation_test_workbook(path):
    """Create a synthetic workbook with Portfolio, Advice_Log, Reference, and stale sheets."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Portfolio"
    ws["A1"], ws["B1"] = "Current Appetite", 1000.0
    ws["A2"], ws["B2"] = "Cash Available for Investment", 500.0
    for col, header in enumerate(drive_sync._PORTFOLIO_COLUMNS, 1):
        ws.cell(3, col, header)
    advice = wb.create_sheet("Advice_Log")
    advice.append(list(drive_sync._ADVICE_LOG_HEADERS))
    reference = wb.create_sheet("Reference")
    reference["A1"] = "preserve me"
    reference["A1"].comment = openpyxl.comments.Comment("synthetic", "test")
    contracts = wb.create_sheet("contracts")
    contracts.append(["stale header"])
    contracts.append(["stale row"])
    mapped_advice = wb.create_sheet("advice_log_data")
    mapped_advice.append(["stale header"])
    mapped_advice.append(["stale row"])
    wb.save(path)
    wb.close()


def _run_representation_export(excel_path, db_path):
    _, _, seq = drive_sync._read_investment_parameters_with_seq(str(excel_path))
    return drive_sync.export_portfolio_workbook(
        excel_path=str(excel_path), current_appetite=1000.0, cash_available=500.0,
        db_path=str(db_path), expected_seq=seq, sync_advice=False,
    )


def test_representation_export_generates_maps_refreshes_and_preserves(isolate_drive_sync_data_paths, monkeypatch):
    """Verify `export_portfolio_workbook` generates representation sheets, refreshes edits, and preserves Reference."""
    from StockMan import representation_workbook as rw

    db_path = isolate_drive_sync_data_paths["db_path"]
    excel_path = Path(isolate_drive_sync_data_paths["data_dir"]) / "representation.xlsx"
    _init_representation_export_db(db_path)
    _representation_test_workbook(excel_path)
    monkeypatch.setattr(drive_sync, "fetch_multiple_cmp", lambda *_args, **_kwargs: {"SYN": 12.0})

    before_conn = sqlite3.connect(db_path)
    try:
        schema_before = before_conn.execute(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
    finally:
        before_conn.close()

    _run_representation_export(excel_path, db_path)
    wb = openpyxl.load_workbook(excel_path, data_only=False)
    try:
        assert set(rw.REPRESENTATION_SHEET_NAMES).issubset(wb.sheetnames)
        assert wb.sheetnames.count("Advice_Log") == 1
        assert "advice_log_data" in wb.sheetnames
        assert len({title.casefold() for title in wb.sheetnames}) == len(wb.sheetnames)
        assert not {"buy_lots", "view_gross_summary", "advice_log_new"} & set(wb.sheetnames)
        assert len(wb.sheetnames) == 24
        assert rw.TRADE_SUMMARY_SHEET_NAME in wb.sheetnames
        assert wb[rw.TRADE_SUMMARY_SHEET_NAME].protection.sheet is True
        assert len(wb["contracts"].tables) == 1
        assert "tbl_contracts" in wb["contracts"].tables
        assert wb["contracts"].tables["tbl_contracts"].ref == "A1:B5"
        assert wb["contracts"].tables["tbl_contracts"].totalsRowCount == 1
        assert wb["contracts"].protection.sheet is True
        assert wb["contracts"].freeze_panes == "A2"
        assert wb["contracts"].cell(1, 1).value == "id"
        assert wb["contracts"].cell(2, 2).value == "contract original"
        assert wb["contracts"].cell(3, 2).value == ""
        assert wb["contracts"].cell(4, 2).value is None
        assert wb["contracts"].cell(5, 1).value == "Total"
        assert wb["advice_log_data"].cell(2, 2).value == "2026-01-02"
        assert wb["Advice_Log"].cell(1, 1).value == "Date of Advice"
        assert wb["Advice_Log"].cell(2, 2).value == "Synthetic advice"
        assert wb["Portfolio"].cell(4, 2).value == "SYN"
        assert wb["Portfolio"].cell(4, 8).value == 12.0
        assert wb["Reference"]["A1"].value == "preserve me"
        assert wb["Reference"]["A1"].comment.text == "synthetic"
    finally:
        wb.close()

    # Simulate stale/manual Excel edits, then update and delete records in SQLite.
    wb = openpyxl.load_workbook(excel_path)
    wb["contracts"].append([999, "manual stale row"])
    wb["contracts"]["B2"] = "manual edit"
    wb.save(excel_path)
    wb.close()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("UPDATE contracts SET value='contract refreshed' WHERE id=1")
        conn.execute("UPDATE advice_log SET advice_text='Updated advice' WHERE id_advice=1")
        conn.execute("DELETE FROM stocks WHERE id_stk=1")
        conn.commit()
    finally:
        conn.close()
    _run_representation_export(excel_path, db_path)

    wb = openpyxl.load_workbook(excel_path, data_only=True)
    try:
        assert wb["contracts"].max_row == 5
        assert wb["contracts"]["B2"].value == "contract refreshed"
        assert wb["contracts"]["B3"].value == ""
        assert wb["contracts"]["B4"].value is None
        assert wb["contracts"]["A5"].value == "Total"
        assert wb["stocks"].max_row == 3
        assert wb["stocks"]["A2"].value is None
        assert wb["stocks"]["A3"].value == "Total"
        assert wb["advice_log_data"]["C2"].value == "Updated advice"
        assert wb["Portfolio"].max_row == 3
        assert wb["Advice_Log"]["B2"].value == "Updated advice"
        assert wb["Reference"]["A1"].value == "preserve me"
    finally:
        wb.close()

    wb_meta = openpyxl.load_workbook(excel_path, data_only=False)
    try:
        assert wb_meta.sheetnames.count("trade_summary") == 1
        assert list(wb_meta["contracts"].tables.keys()) == ["tbl_contracts"]
        assert wb_meta["contracts"].tables["tbl_contracts"].ref == "A1:B5"
        assert list(wb_meta["stocks"].tables.keys()) == ["tbl_stocks"]
        assert wb_meta["stocks"].tables["tbl_stocks"].ref == "A1:G3"
        assert wb_meta["stocks"].protection.sheet is True
    finally:
        wb_meta.close()

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall() == schema_before
        assert conn.execute("SELECT advice_text FROM advice_log").fetchone()[0] == "Updated advice"
    finally:
        conn.close()


@pytest.mark.parametrize("failure_stage", ["query", "construction", "save", "reopen", "verification", "replace"])
def test_representation_export_failures_keep_previous_workbook(
    isolate_drive_sync_data_paths, monkeypatch, failure_stage
):
    """Verify failures at any export stage preserve the existing workbook and clean temp files."""
    from StockMan import representation_workbook as rw

    db_path = isolate_drive_sync_data_paths["db_path"]
    excel_path = Path(isolate_drive_sync_data_paths["data_dir"]) / f"failure-{failure_stage}.xlsx"
    _init_representation_export_db(db_path)
    _representation_test_workbook(excel_path)
    original_hash = _sha256_bytes(excel_path)

    if failure_stage == "query":
        monkeypatch.setattr(rw, "retrieve_table_data", lambda *_args: (_ for _ in ()).throw(RuntimeError("query failure")))
    elif failure_stage == "construction":
        monkeypatch.setattr(drive_sync, "_build_portfolio_workbook", lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("construction failure")))
    elif failure_stage == "save":
        monkeypatch.setattr(openpyxl.workbook.workbook.Workbook, "save", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("save failure")))
    elif failure_stage == "reopen":
        original_loader = openpyxl.load_workbook
        calls = {"count": 0}
        def fail_verification_reopen(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 2:
                raise OSError("reopen failure")
            return original_loader(*args, **kwargs)
        monkeypatch.setattr(openpyxl, "load_workbook", fail_verification_reopen)
    elif failure_stage == "verification":
        monkeypatch.setattr(drive_sync, "_verify_temp_workbook", lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("verification failure")))
    else:
        from Shared.file_access_utils import FileOperationResult
        monkeypatch.setattr(
            drive_sync, "_replace_workbook_with_cas",
            lambda *_args, **_kwargs: (
                FileOperationResult(succeeded=False, error=OSError("replacement failure")),
                (False, None, None),
            ),
        )

    with pytest.raises(Exception):
        _run_representation_export(excel_path, db_path)
    assert _sha256_bytes(excel_path) == original_hash
    assert not list(excel_path.parent.glob(".stockman_export_*.tmp.xlsx"))


def test_drive_credentials_and_token_prefer_external_config_dir(tmp_path, monkeypatch):
    """Verify Drive OAuth credentials and token lookup prefer external %APPDATA% config dir."""
    ext_cfg = tmp_path / "appdata" / "FinanceManager"
    ext_cfg.mkdir(parents=True)
    proj_root = tmp_path / "repo"
    data_dir = proj_root / "data"
    data_dir.mkdir(parents=True)

    ext_creds = ext_cfg / "credentials.json"
    ext_creds.write_text("{}", encoding="utf-8")
    (proj_root / "credentials.json").write_text("{}", encoding="utf-8")
    (data_dir / "credentials.json").write_text("{}", encoding="utf-8")

    ext_token = ext_cfg / "token.json"
    ext_token.write_text("{}", encoding="utf-8")
    (proj_root / "token.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(drive_sync, "get_local_config_dir", lambda: ext_cfg)
    monkeypatch.setattr(drive_sync, "PROJECT_ROOT", str(proj_root))
    monkeypatch.setattr(drive_sync, "DATA_DIR", str(data_dir))

    assert drive_sync.get_credentials_file() == str(ext_creds)
    assert drive_sync.get_token_file() == str(ext_token)


def test_drive_token_defaults_to_external_dir_and_supports_legacy_fallback(tmp_path, monkeypatch):
    """Verify legacy root fallback works if needed while new tokens default to external config dir."""
    ext_cfg = tmp_path / "appdata" / "FinanceManager"
    proj_root = tmp_path / "repo"
    data_dir = proj_root / "data"
    data_dir.mkdir(parents=True)

    monkeypatch.setattr(drive_sync, "get_local_config_dir", lambda: ext_cfg)
    monkeypatch.setattr(drive_sync, "PROJECT_ROOT", str(proj_root))
    monkeypatch.setattr(drive_sync, "DATA_DIR", str(data_dir))

    # Neither exists: new token path must point outside the repo
    assert drive_sync.get_credentials_file() is None
    assert drive_sync.get_token_file() == str(ext_cfg / "token.json")

    # Legacy fallback when only repo root files exist
    legacy_creds = proj_root / "credentials.json"
    legacy_token = proj_root / "token.json"
    legacy_creds.write_text("{}", encoding="utf-8")
    legacy_token.write_text("{}", encoding="utf-8")
    assert drive_sync.get_credentials_file() == str(legacy_creds)
    assert drive_sync.get_token_file() == str(legacy_token)


