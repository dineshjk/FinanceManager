# -*- coding: utf-8 -*-
# tests/test_advice_tracker.py

"""
Unit & Integration Tests for StockMan AI Advice Tracking & Excel Sync.

This test suite thoroughly verifies the Advice Tracker system (`StockMan.advice_tracker`),
testing database CRUD operations, Pick of the Day AI report parsing, execution status
tracking ('Fully Followed', 'Partially Followed', 'Not Followed'), automatic trade
matching, multi-sheet Excel generation, and Google Drive background synchronization.

Key Scenarios Tested:
    • Database schema creation, foreign keys, and indexes for `advice_log`.
    • CRUD operations for advice entries and status updates.
    • Automated trade matching with buy/sell orders and execution date recording.
    • Pick of the Day regex parsing and structured field extraction.
    • Dual-sheet Excel workbook export ('Portfolio' and 'Advice_Log').
    • Google Drive upload triggers and error handling.
"""

import builtins
from contextlib import closing
import hashlib
import importlib
import io
import json
import logging
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from urllib.parse import unquote
from unittest.mock import patch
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


_import_root_logger = logging.getLogger()
_orig_import_sys_path = list(sys.path)
_import_logger_names = (
    "StockMan",
    "StockMan.Network",
    "StockMan.DriveSync",
    "FinanceManagerUI",
    "Shared.modal_utils",
)
_import_saved_loggers: list[tuple[logging.Logger, list[logging.Handler], int, bool]] = [
    (
        _import_root_logger,
        list(_import_root_logger.handlers),
        _import_root_logger.level,
        _import_root_logger.propagate,
    )
]
for _lname in _import_logger_names:
    _lobj = logging.getLogger(_lname)
    _import_saved_loggers.append(
        (_lobj, list(_lobj.handlers), _lobj.level, _lobj.propagate)
    )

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


def _assert_permitted_open_path(
    file, *, allowed_root: Path | None = None, stage: str = "import"
) -> None:
    if isinstance(file, (str, bytes, os.PathLike)):
        resolved = Path(os.fsdecode(os.fspath(file))).resolve()
        if (
            allowed_root is None or not resolved.is_relative_to(allowed_root)
        ) and _is_protected_path(resolved):
            raise AssertionError(f"Refusing protected file access during {stage}: {resolved}")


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


def _create_temp_portfolio_workbook(
    xlsx_path: str,
    appetite: float = 1000000.0,
    cash: float = 50000.0,
) -> str:
    """Initialize a temporary StockMan portfolio workbook with Portfolio & Advice_Log sheets."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Portfolio"
    ws.cell(1, 1, "Current Appetite")
    ws.cell(1, 2, float(appetite))
    ws.cell(2, 1, "Cash Available for Investment")
    ws.cell(2, 2, float(cash))
    headers = [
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
    for col_idx, heading in enumerate(headers, 1):
        ws.cell(3, col_idx, heading)
    ws_adv = wb.create_sheet("Advice_Log")
    for col_idx, heading in enumerate(
        ["Date of Advice", "The Advice Given", "Execution Status", "Execution Date", "Notes"],
        1,
    ):
        ws_adv.cell(1, col_idx, heading)
    wb.save(xlsx_path)
    wb.close()
    return xlsx_path


def _hash_file_binary(path: str) -> str:
    """Compute SHA-256 digest using raw binary read (never opening SQLite)."""
    digest = hashlib.sha256()
    with open(path, "rb") as f_bin:
        for chunk in iter(lambda: f_bin.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _snapshot_live_data_metadata():
    """Capture filesystem stat metadata + binary SHA-256 for live data guard."""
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


def _resolve_sqlite_target(database) -> tuple[bool, Path | None]:
    """Resolve a SQLite path/URI into `(is_memory, resolved_path)`, rejecting invalid URIs."""
    if isinstance(database, bytes):
        db_str = os.fsdecode(database)
    elif isinstance(database, os.PathLike):
        raw_path = os.fspath(database)
        db_str = os.fsdecode(raw_path) if isinstance(raw_path, bytes) else raw_path
    else:
        db_str = str(database)
    if db_str == ":memory:":
        return True, None
    assert db_str != "" and not db_str.startswith("file::memory:"), (
        f"Refusing non-tmp_path SQLite connection: {database!r}"
    )
    if db_str.startswith("file:"):
        raw_uri_path = unquote(db_str.removeprefix("file:").split("?", 1)[0])
        if raw_uri_path.startswith("/") and len(raw_uri_path) > 2 and raw_uri_path[2] == ":":
            raw_uri_path = raw_uri_path[1:]
        if raw_uri_path == ":memory:":
            return True, None
        assert raw_uri_path, f"Refusing non-tmp_path SQLite URI: {database!r}"
        return False, Path(raw_uri_path).resolve()
    return False, Path(db_str).resolve()


def _offline_fetch_multiple_cmp(tickers, max_workers: int = 10):
    """Deterministic offline CMP lookup matching fetch_multiple_cmp return shape."""
    cmp_map: dict[str, float] = {}
    for ticker in tickers:
        if ticker is None:
            continue
        key = str(ticker).strip()
        if key and key.lower() != "nan" and key not in cmp_map:
            cmp_map[key] = 0.0
    return cmp_map


@pytest.fixture(autouse=True)
def isolate_advice_data_paths(tmp_path, monkeypatch):
    """Isolate logging, DBs, files, paths, sockets, and CMP lookups per test."""
    before_live = _snapshot_live_data_metadata()
    tmp_root = tmp_path.resolve()
    iso_data = tmp_path / "isolated_data"
    iso_data.mkdir()
    iso_db = str(iso_data / "isolated_mystocks.db")
    iso_bank_db = str(iso_data / "isolated_mybanks.db")
    iso_backup = str(iso_data / "Backup")
    iso_excel = str(iso_data / "StockMan_Portfolio.xlsx")
    iso_state = str(iso_data / "startup_sync_state.json")
    temp_log_path = tmp_path / "test_advice_tracker.log"

    with open(iso_state, "w", encoding="utf-8") as f_state:
        json.dump(
            {
                "last_prompt_time": "2026-11-01T09:00:00",
                "appetite": 1000000.0,
                "cash": 50000.0,
            },
            f_state,
            indent=2,
        )

    root_logger = logging.getLogger()
    saved_loggers: list[tuple[logging.Logger, list[logging.Handler], int, bool]] = []
    temp_file_handler: logging.FileHandler | None = None
    opened_conns: list[sqlite3.Connection] = []

    orig_open = builtins.open
    orig_io_open = io.open
    orig_connect = sqlite3.connect
    orig_makedirs = os.makedirs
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
        _assert_permitted_open_path(file, allowed_root=tmp_root, stage="runtime")
        return orig_open(file, *args, **kwargs)

    def _guarded_io_open(file, *args, **kwargs):
        _assert_permitted_open_path(file, allowed_root=tmp_root, stage="runtime")
        return orig_io_open(file, *args, **kwargs)

    def _guarded_connect(database, *args, **kwargs):
        is_mem, resolved = _resolve_sqlite_target(database)
        if not is_mem:
            assert (
                resolved is not None
                and resolved.is_relative_to(tmp_root)
                and not _is_protected_path(resolved)
            ), f"Refusing non-temporary SQLite connection: {resolved}"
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

        saved_loggers.append(
            (root_logger, list(root_logger.handlers), root_logger.level, root_logger.propagate)
        )
        root_logger.handlers[:] = [
            h for h in root_logger.handlers if not _is_external_file_handler(h, tmp_root)
        ]
        root_logger.addHandler(temp_file_handler)
        root_logger.setLevel(logging.DEBUG)

        for candidate in list(logging.Logger.manager.loggerDict.values()):
            if isinstance(candidate, logging.Logger) and candidate is not root_logger:
                if any(_is_external_file_handler(h, tmp_root) for h in candidate.handlers):
                    saved_loggers.append(
                        (candidate, list(candidate.handlers), candidate.level, candidate.propagate)
                    )
                    candidate.handlers[:] = [
                        h for h in candidate.handlers if not _is_external_file_handler(h, tmp_root)
                    ]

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

        for p in (
            shared_globals.STOCK_DB_PATH,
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
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        monkeypatch.setattr(os, "makedirs", _guarded_makedirs)
        monkeypatch.setattr(socket, "getaddrinfo", orig_getaddrinfo)
        if network_utils is not None:
            monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)
        if hasattr(shared_globals, "enable_ipv4_priority"):
            monkeypatch.setattr(shared_globals, "enable_ipv4_priority", lambda: True)

        monkeypatch.setattr(drive_sync, "fetch_multiple_cmp", _offline_fetch_multiple_cmp)
        monkeypatch.setattr(drive_sync, "fetch_live_cmp", lambda ticker: 0.0)

        yield {
            "data_dir": str(iso_data),
            "db_path": iso_db,
            "excel_path": iso_excel,
            "fallback_path": str(iso_data / "StockMan_Portfolio_auto_updated.xlsx"),
            "state_path": iso_state,
        }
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
        if has_sync_flag:
            drive_sync._IS_SYNCING_ADVICE = orig_sync_flag
        if has_startup_flag:
            drive_sync._STARTUP_COMPLETED = orig_startup_flag

        close_errors: list[Exception] = []
        for conn in opened_conns:
            try:
                conn.close()
            except Exception as exc:
                close_errors.append(exc)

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
        sqlite3.connect = orig_connect
        os.makedirs = orig_makedirs

        if not test_failed:
            assert not close_errors, f"Failed closing SQLite connections: {close_errors}"
            for conn in opened_conns:
                with pytest.raises(sqlite3.ProgrammingError):
                    conn.execute("SELECT 1")

        after_live = _snapshot_live_data_metadata()
        assert after_live == before_live, (
            f"Test touched live data/ files! before={before_live}, after={after_live}"
        )


@pytest.fixture
def temp_db(tmp_path):
    """Provides a clean temporary SQLite database with advice_log table."""
    db_path = str(tmp_path / "advice_tracker_test.db")
    _assert_not_live_data_path(db_path)
    with closing(sqlite3.connect(db_path)):
        pass
    advice_tracker.ensure_advice_log_table(db_path=db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        table_row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'advice_log'"
        ).fetchone()
    assert table_row is not None, "temp_db failed to initialize advice_log table"
    try:
        yield db_path
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def _ensure_test_stocks_table(db_path: str) -> None:
    """Create a minimal export-valid stocks table in an isolated advice-tracker test DB."""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS stocks (
                id_stk INTEGER PRIMARY KEY,
                stk_code TEXT,
                isin TEXT,
                short_name TEXT,
                company_name TEXT,
                ticker TEXT,
                curr_avg_price REAL,
                buy_qty INTEGER,
                sell_qty INTEGER
            )
        """)
        conn.commit()


@pytest.fixture
def temp_excel(tmp_path):
    """Provides an initialized temporary StockMan_Portfolio.xlsx file."""
    xlsx_path = str(tmp_path / "StockMan_Portfolio_test.xlsx")
    _assert_not_live_data_path(xlsx_path)
    _create_temp_portfolio_workbook(xlsx_path)
    try:
        yield xlsx_path
    finally:
        for candidate in (
            xlsx_path,
            os.path.splitext(xlsx_path)[0] + "_auto_updated.xlsx",
        ):
            if os.path.exists(candidate):
                os.remove(candidate)


def test_schema_creates_advice_log_table(temp_db):
    """Verify advice_log table is created with correct columns."""
    conn = sqlite3.connect(temp_db)
    try:
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(advice_log)")
        cols = {row[1]: row[2] for row in cursor.fetchall()}
    finally:
        conn.close()

    assert "id_advice" in cols
    assert "advice_date" in cols
    assert "advice_text" in cols
    assert "status" in cols
    assert "execution_date" in cols
    assert "notes" in cols


def test_add_and_get_advice(temp_db):
    """Verify adding advice and retrieving from SQLite."""
    adv_id = advice_tracker.add_advice(
        advice_date="2026-10-27",
        advice_text="Buy 30 HDFCBANK",
        status="Fully Followed",
        execution_date="2026-10-27",
        notes="Allotted at CMP ₹1,720",
        db_path=temp_db,
    )
    assert adv_id > 0

    record = advice_tracker.get_advice_by_id(adv_id, db_path=temp_db)
    assert record is not None
    assert record["advice_date"] == "2026-10-27"
    assert record["advice_text"] == "Buy 30 HDFCBANK"
    assert record["status"] == "Fully Followed"
    assert record["execution_date"] == "2026-10-27"
    assert record["notes"] == "Allotted at CMP ₹1,720"


def test_update_advice_and_quick_status(temp_db):
    """Verify updating advice fields and quick status change."""
    adv_id = advice_tracker.add_advice(
        advice_date="2026-10-25",
        advice_text="Trim 50% IOC",
        status="Not Followed",
        execution_date=None,
        notes="",
        db_path=temp_db,
    )

    # 1. Quick status mark to Partially Followed
    ok = advice_tracker.update_advice_status(
        adv_id,
        status="Partially Followed",
        execution_date="2026-10-26",
        db_path=temp_db,
    )
    assert ok is True

    record = advice_tracker.get_advice_by_id(adv_id, db_path=temp_db)
    assert record["status"] == "Partially Followed"
    assert record["execution_date"] == "2026-10-26"

    # 2. Full update
    ok2 = advice_tracker.update_advice(
        id_advice=adv_id,
        advice_date="2026-10-25",
        advice_text="Trim 50% IOC (Sold 25 shares)",
        status="Fully Followed",
        execution_date="2026-10-27",
        notes="Order ID: 12345",
        db_path=temp_db,
    )
    assert ok2 is True

    record2 = advice_tracker.get_advice_by_id(adv_id, db_path=temp_db)
    assert record2["status"] == "Fully Followed"
    assert record2["execution_date"] == "2026-10-27"
    assert "Sold 25 shares" in record2["advice_text"]


def test_delete_advice(temp_db):
    """Verify deleting advice record."""
    adv_id = advice_tracker.add_advice(
        advice_date="2026-10-20",
        advice_text="Add 10 INFY",
        status="Not Followed",
        db_path=temp_db,
    )
    assert advice_tracker.get_advice_by_id(adv_id, db_path=temp_db) is not None

    deleted = advice_tracker.delete_advice(adv_id, db_path=temp_db)
    assert deleted is True
    assert advice_tracker.get_advice_by_id(adv_id, db_path=temp_db) is None


def test_validation_constraints(temp_db):
    """Verify validation errors on malformed dates and invalid status."""
    # Invalid advice date
    with pytest.raises(ValueError, match="Date of Advice must be in YYYY-MM-DD"):
        advice_tracker.add_advice(
            advice_date="invalid-date",
            advice_text="Buy 10 TCS",
            db_path=temp_db,
        )

    # Empty advice text
    with pytest.raises(ValueError, match="Advice Given cannot be empty"):
        advice_tracker.add_advice(
            advice_date="2026-10-28",
            advice_text="",
            db_path=temp_db,
        )

    # Invalid status
    with pytest.raises(ValueError, match="Status must be one of"):
        advice_tracker.add_advice(
            advice_date="2026-10-28",
            advice_text="Buy 10 TCS",
            status="Unknown Status",
            db_path=temp_db,
        )

    # Invalid execution date
    with pytest.raises(ValueError, match="Execution Date must be in YYYY-MM-DD"):
        advice_tracker.add_advice(
            advice_date="2026-10-28",
            advice_text="Buy 10 TCS",
            status="Fully Followed",
            execution_date="2026-13-45",
            db_path=temp_db,
        )


def test_filtering_and_search(temp_db):
    """Verify get_all_advices status filter and search query."""
    advice_tracker.add_advice("2026-10-21", "Buy 30 HDFCBANK", "Fully Followed", "2026-10-21", db_path=temp_db)
    advice_tracker.add_advice("2026-10-22", "Add 10 INFY", "Partially Followed", "2026-10-22", db_path=temp_db)
    advice_tracker.add_advice("2026-10-23", "Trim 50% IOC", "Not Followed", None, db_path=temp_db)

    # Status filter
    fully_list = advice_tracker.get_all_advices(db_path=temp_db, status_filter="Fully Followed")
    assert len(fully_list) == 1
    assert fully_list[0]["advice_text"] == "Buy 30 HDFCBANK"

    not_list = advice_tracker.get_all_advices(db_path=temp_db, status_filter="Not Followed")
    assert len(not_list) == 1
    assert not_list[0]["advice_text"] == "Trim 50% IOC"

    # Search query
    search_infy = advice_tracker.get_all_advices(db_path=temp_db, search_query="INFY")
    assert len(search_infy) == 1
    assert search_infy[0]["advice_text"] == "Add 10 INFY"


def test_parse_advice_from_pick_of_the_day():
    """Verify extraction of date, action, and winner from Pick of the Day markdown."""
    report_sample = """# 🏆 Daily Pick of the Day — Universe & Portfolio Intelligence Report

## Market Snapshot & Sector Balance

**Date:** 2026-10-25 **Market Context:** Nifty 50 consolidated.

## Pick of the Day: Winner Deep-Dive

**Winner:** HDFC Bank Limited (HDFC) **Score:** 92/100 **Thesis:** Asset quality resilient.
- Action: BUY 30 shares of HDFC Bank at CMP (~₹52,000 allocation). Hold remaining ₹48,000 for dips.
"""
    parsed = advice_tracker.parse_advice_from_pick_of_the_day(report_sample)
    assert parsed["advice_date"] == "2026-10-25"
    assert "BUY 30 shares of HDFC Bank" in parsed["advice_text"]
    assert "HDFC Bank Limited (HDFC)" in parsed["winner"]


def test_excel_export_creates_advice_log_sheet(temp_db):
    """
    Verify update_portfolio_excel appends the dedicated 'Advice_Log' worksheet
    with the exact columns: Date of Advice, The Advice Given, Execution Status, Execution Date, Notes.
    """
    # 1. Populate advice_log table
    advice_tracker.add_advice(
        advice_date="2026-10-27",
        advice_text="Buy 30 HDFCBANK",
        status="Fully Followed",
        execution_date="2026-10-27",
        notes="Executed via Zerodha",
        db_path=temp_db,
    )
    advice_tracker.add_advice(
        advice_date="2026-10-25",
        advice_text="Trim 50% IOC",
        status="Not Followed",
        execution_date=None,
        notes="Waiting for rally",
        db_path=temp_db,
    )

    # 2. Create stocks table in temp_db to verify portfolio sheet co-existence
    conn = sqlite3.connect(temp_db)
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
            (1, 'HDFCBANK', 'INE040A01034', 'HDFC Bank Ltd', 1720.0, 30, 0)
        """)
        conn.commit()
    finally:
        conn.close()

    # 3. Export to Excel
    tmp_xlsx = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    xlsx_path = tmp_xlsx.name
    tmp_xlsx.close()
    # Remove 0-byte NamedTemporaryFile placeholder so target represents a genuinely new workbook
    if os.path.exists(xlsx_path):
        os.remove(xlsx_path)

    try:
        _, _, seq = drive_sync._read_investment_parameters_with_seq(xlsx_path)
        drive_sync.update_portfolio_excel(
            excel_path=xlsx_path,
            current_appetite=2000000.0,
            cash_available=100000.0,
            db_path=temp_db,
            expected_seq=seq,
        )

        wb = openpyxl.load_workbook(xlsx_path, data_only=True)
        try:
            assert "Portfolio" in wb.sheetnames
            assert "Advice_Log" in wb.sheetnames

            # Verify Advice_Log Sheet Headers
            ws_adv = wb["Advice_Log"]
            expected_headers = [
                "Date of Advice",
                "The Advice Given",
                "Execution Status",
                "Execution Date",
                "Notes",
            ]
            actual_headers = [ws_adv.cell(row=1, column=c).value for c in range(1, 6)]
            assert actual_headers == expected_headers

            # Verify Row 2 (2026-10-27, Buy 30 HDFCBANK, Fully Followed, 2026-10-27)
            assert ws_adv.cell(row=2, column=1).value == "2026-10-27"
            assert ws_adv.cell(row=2, column=2).value == "Buy 30 HDFCBANK"
            assert ws_adv.cell(row=2, column=3).value == "Fully Followed"
            assert ws_adv.cell(row=2, column=4).value == "2026-10-27"
            assert ws_adv.cell(row=2, column=5).value == "Executed via Zerodha"

            # Verify Row 3 (2026-10-25, Trim 50% IOC, Not Followed)
            assert ws_adv.cell(row=3, column=1).value == "2026-10-25"
            assert ws_adv.cell(row=3, column=2).value == "Trim 50% IOC"
            assert ws_adv.cell(row=3, column=3).value == "Not Followed"
            assert ws_adv.cell(row=3, column=4).value in (None, "")
        finally:
            wb.close()
    finally:
        if os.path.exists(xlsx_path):
            os.remove(xlsx_path)


def test_find_matching_advice_for_trade(temp_db):
    """
    Verify auto-matching logic correctly matches stock ticker/synonyms,
    trade direction, and calculates appropriate status based on quantity.
    """
    # Set up stocks table with HDFC Bank
    conn = sqlite3.connect(temp_db)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS stocks (
                id_stk INTEGER PRIMARY KEY,
                stk_code TEXT,
                short_name TEXT,
                company_name TEXT,
                ticker TEXT,
                curr_avg_price REAL,
                buy_qty INTEGER,
                sell_qty INTEGER
            )
        """)
        conn.execute("""
            INSERT INTO stocks (id_stk, stk_code, short_name, company_name, ticker)
            VALUES (101, 'HDFC', 'HDFC Bank', 'HDFC Bank Limited', 'HDFCBANK.NS')
        """)
        conn.commit()
    finally:
        conn.close()

    # Add open advice
    adv_id = advice_tracker.add_advice(
        advice_date="2026-10-27",
        advice_text="Buy 30 HDFCBANK",
        status="Not Followed",
        db_path=temp_db,
    )

    conn = sqlite3.connect(temp_db)
    try:
        # Case 1: Partial match (buying 15 shares of 30 recommended)
        match_partial = advice_tracker.find_matching_advice_for_trade(
            conn,
            {
                "id_stk": 101,
                "company_name": "HDFC Bank Limited",
                "trade_type_trd": "BUY",
                "qty_trd": 15,
                "trd_dt": "2026-10-28",
            },
        )
        assert match_partial is not None
        assert match_partial["id_advice"] == adv_id
        assert match_partial["new_status"] == "Partially followed on 2026-10-28"
        assert match_partial["execution_date"] == "2026-10-28"

        # Case 2: Full match (buying 30 or more shares)
        match_full = advice_tracker.find_matching_advice_for_trade(
            conn,
            {
                "id_stk": 101,
                "company_name": "HDFC Bank Limited",
                "trade_type_trd": "BUY",
                "qty_trd": 30,
                "trd_dt": "2026-10-28",
            },
        )
        assert match_full is not None
        assert match_full["new_status"] == "Fully followed on 2026-10-28"

        # Case 3: Direction mismatch (selling instead of buying)
        match_sell = advice_tracker.find_matching_advice_for_trade(
            conn,
            {
                "id_stk": 101,
                "company_name": "HDFC Bank Limited",
                "trade_type_trd": "SELL",
                "qty_trd": 30,
                "trd_dt": "2026-10-28",
            },
        )
        assert match_sell is None
    finally:
        conn.close()


def test_auto_sync_trade_with_advice(temp_db, temp_excel):
    """
    Verify auto_sync_trade_with_advice updates the database record in advice_log
    and updates only the isolated temporary portfolio workbook.
    """
    _assert_not_live_data_path(temp_excel)
    _assert_not_live_data_path(drive_sync.PORTFOLIO_EXCEL_PATH)
    _assert_not_live_data_path(drive_sync.STATE_FILE_PATH)

    conn = sqlite3.connect(temp_db)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS stocks (
                id_stk INTEGER PRIMARY KEY,
                stk_code TEXT,
                isin TEXT,
                short_name TEXT,
                company_name TEXT,
                ticker TEXT,
                curr_avg_price REAL,
                buy_qty INTEGER,
                sell_qty INTEGER
            )
        """)
        conn.execute("""
            INSERT INTO stocks (id_stk, stk_code, isin, short_name, company_name, ticker)
            VALUES (201, 'TCS', 'INE467B01029', 'TCS', 'Tata Consultancy Services Ltd', 'TCS.NS')
        """)
        conn.commit()
    finally:
        conn.close()

    adv_id = advice_tracker.add_advice(
        advice_date="2026-10-26",
        advice_text="Buy 10 TCS at CMP",
        status="Not Followed",
        db_path=temp_db,
    )

    trade_info = {
        "id_stk": 201,
        "company_name": "Tata Consultancy Services Ltd",
        "trade_type_trd": "BUY",
        "qty_trd": 10,
        "trd_dt": "2026-10-28",
    }

    res = advice_tracker.auto_sync_trade_with_advice(
        trade_info,
        db_path=temp_db,
        trigger_drive_upload=False,
        excel_path=temp_excel,
    )
    assert res is not None
    assert res["matched"] is True
    assert res["new_status"] == "Fully followed on 2026-10-28"
    assert res["execution_date"] == "2026-10-28"
    assert res["excel_path"] == temp_excel
    _assert_not_live_data_path(res["excel_path"])

    # Check database status
    record = advice_tracker.get_advice_by_id(adv_id, db_path=temp_db)
    assert record["status"] == "Fully followed on 2026-10-28"
    assert record["execution_date"] == "2026-10-28"
    assert "Auto-matched with BUY 10" in record["notes"]

    # Check temporary Excel output
    wb = openpyxl.load_workbook(temp_excel, data_only=True)
    try:
        ws_adv = wb["Advice_Log"]
        assert ws_adv.cell(row=2, column=2).value == "Buy 10 TCS at CMP"
        assert ws_adv.cell(row=2, column=3).value == "Fully followed on 2026-10-28"
    finally:
        wb.close()


def test_auto_sync_trade_with_advice_adjusts_cash(temp_db):
    """
    Verify auto_sync_trade_with_advice adjusts cash available in Excel
    when net_amt_trd is present.
    """
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp_xlsx:
        xlsx_path = tmp_xlsx.name

    try:
        _ensure_test_stocks_table(temp_db)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Portfolio"
        ws.cell(1, 1, "Current Appetite")
        ws.cell(1, 2, 1000000.0)
        ws.cell(2, 1, "Cash Available for Investment")
        ws.cell(2, 2, 50000.0)
        wb.save(xlsx_path)
        wb.close()

        trade_info = {
            "id_stk": 201,
            "company_name": "Tata Consultancy Services Ltd",
            "trade_type_trd": "BUY",
            "qty_trd": 10,
            "trd_dt": "2026-10-28",
            "net_amt_trd": 15000.0,
        }
        res = advice_tracker.auto_sync_trade_with_advice(
            trade_info,
            db_path=temp_db,
            trigger_drive_upload=False,
            excel_path=xlsx_path,
        )
        assert res is not None
        assert res.get("new_cash") == 35000.0

        # Verify persisted to Excel
        app, cash = drive_sync.read_investment_parameters(xlsx_path)
        assert cash == 35000.0
        assert app == 1000000.0
    finally:
        if os.path.exists(xlsx_path):
            os.remove(xlsx_path)


def test_auto_sync_trades_batch_with_advice(temp_db, temp_excel):
    """
    Verify auto_sync_trades_batch_with_advice processes multiple trades
    (e.g., from a Zerodha contract note) and updates advice_log in temp Excel.
    """
    _assert_not_live_data_path(temp_excel)
    _assert_not_live_data_path(drive_sync.PORTFOLIO_EXCEL_PATH)
    _assert_not_live_data_path(drive_sync.STATE_FILE_PATH)

    conn = sqlite3.connect(temp_db)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS stocks (
                id_stk INTEGER PRIMARY KEY,
                stk_code TEXT,
                isin TEXT,
                short_name TEXT,
                company_name TEXT,
                ticker TEXT,
                curr_avg_price REAL,
                buy_qty INTEGER,
                sell_qty INTEGER
            )
        """)
        conn.execute("""
            INSERT INTO stocks (id_stk, stk_code, isin, short_name, company_name, ticker)
            VALUES (301, 'INFY', 'INE009A01021', 'Infosys', 'Infosys Limited', 'INFY.NS'),
                   (302, 'ITC', 'INE154A01025', 'ITC', 'ITC Limited', 'ITC.NS')
        """)
        conn.commit()
    finally:
        conn.close()

    adv_infy = advice_tracker.add_advice(
        "2026-10-25", "Buy 25 INFY", "Not Followed", db_path=temp_db
    )
    adv_itc = advice_tracker.add_advice(
        "2026-10-25", "Buy 100 ITC", "Not Followed", db_path=temp_db
    )

    batch_trades = [
        {
            "id_stk": 301,
            "company_name": "Infosys Limited",
            "trade_type_trd": "BUY",
            "qty_trd": 25,
            "trd_dt": "2026-10-28",
        },
        {
            "id_stk": 302,
            "company_name": "ITC Limited",
            "trade_type_trd": "BUY",
            "qty_trd": 50,  # Partial
            "trd_dt": "2026-10-28",
        },
    ]

    results = advice_tracker.auto_sync_trades_batch_with_advice(
        batch_trades,
        db_path=temp_db,
        trigger_drive_upload=False,
        excel_path=temp_excel,
    )
    assert len(results) == 2
    assert results[0]["matched"] is True
    assert results[0]["new_status"] == "Fully followed on 2026-10-28"
    assert results[1]["matched"] is True
    assert results[1]["new_status"] == "Partially followed on 2026-10-28"

    rec_infy = advice_tracker.get_advice_by_id(adv_infy, db_path=temp_db)
    assert rec_infy["status"] == "Fully followed on 2026-10-28"
    assert rec_infy["execution_date"] == "2026-10-28"

    rec_itc = advice_tracker.get_advice_by_id(adv_itc, db_path=temp_db)
    assert rec_itc["status"] == "Partially followed on 2026-10-28"
    assert rec_itc["execution_date"] == "2026-10-28"

    wb = openpyxl.load_workbook(temp_excel, data_only=True)
    try:
        ws_adv = wb["Advice_Log"]
        exported = [
            (ws_adv.cell(row=r, column=2).value, ws_adv.cell(row=r, column=3).value)
            for r in range(2, ws_adv.max_row + 1)
        ]
        assert ("Buy 25 INFY", "Fully followed on 2026-10-28") in exported
        assert ("Buy 100 ITC", "Partially followed on 2026-10-28") in exported
    finally:
        wb.close()


def test_parse_rebalancing_strategy_and_action():
    """Verify extraction of rebalancing strategy and action from 2026-11-03 style report."""
    report_text = """# 🏆 Daily Pick of the Day — Universe & Portfolio Intelligence Report

## Market Snapshot & Sector Balance

**Date:** 2026-11-03

| Sector | Invested Value (INR) | Weight (%) | Status | Rebalancing Advice |
| :---- | :---- | :---- | :---- | :---- |
| IT & Tech | ₹105,195.69 | 9.5% | UNDER-INVESTED | Priority sector for the available ₹50,000 cash. |

*Rebalancing Strategy:* Funnel the ₹50,000 available cash into the IT sector (specifically HCLTECH) to balance the high Beta of the Defense and Metals allocations.

## Pick of the Day: Winner Deep-Dive

**Winner:** HCL Technologies Limited (HCLTECH) **Score:** 92/100 **Thesis:** Diversifies IT basket.
- Action: BUY 34 shares of HCLTECH at CMP (~₹1,430). Approximate allocation: ₹48,620. Keep the remaining ₹1,380 as a cash buffer.
"""
    parsed = advice_tracker.parse_advice_from_pick_of_the_day(report_text)
    assert parsed["advice_date"] == "2026-11-03"
    assert "HCL Technologies Limited (HCLTECH)" in parsed["winner"]
    assert "BUY 34 shares of HCLTECH" in parsed["advice_text"]
    assert "Rebalancing Strategy" in parsed["advice_text"]
    assert "Funnel the ₹50,000 available cash into the IT sector (specifically HCLTECH)" in parsed["advice_text"]
    assert "Funnel the ₹50,000 available cash into the IT sector (specifically HCLTECH)" in parsed["notes"]
    assert parsed["ticker"] == "HCLTECH"


def test_parse_advice_log_export_table():
    """Verify parsing from markdown ADVICE_LOG_EXPORT table."""
    report_text = """# 🏆 Daily Pick of the Day
### ADVICE_LOG_EXPORT

| Date | Ticker | Action | Quantity | Target_Price | Status |
| :---- | :---- | :---- | :---- | :---- | :---- |
| 2026-11-03 | HCLTECH | BUY | 34 | CMP (~1,430.40) | Pending |
"""
    parsed = advice_tracker.parse_advice_from_pick_of_the_day(report_text)
    assert parsed["advice_date"] == "2026-11-03"
    assert parsed["ticker"] == "HCLTECH"
    assert "BUY 34 shares of HCLTECH" in parsed["advice_text"]


def test_auto_update_advice_from_pick_of_the_day(temp_db):
    """Verify auto_update_advice_from_pick_of_the_day inserts advice and updates excel."""
    report_sample = """# 🏆 Daily Pick of the Day
**Date:** 2026-11-03
*Rebalancing Strategy:* Funnel the ₹50,000 available cash into the IT sector (specifically HCLTECH) to balance the high Beta of the Defense and Metals allocations.
**Winner:** HCL Technologies Limited (HCLTECH)
- Action: BUY 34 shares of HCLTECH at CMP (~₹1,430). Approximate allocation: ₹48,620.
"""
    tmp_xlsx = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    xlsx_path = tmp_xlsx.name
    tmp_xlsx.close()
    # Remove 0-byte NamedTemporaryFile placeholder so target represents a genuinely new workbook
    if os.path.exists(xlsx_path):
        os.remove(xlsx_path)

    try:
        # Create minimal stocks table
        conn = sqlite3.connect(temp_db)
        try:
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
            conn.commit()
        finally:
            conn.close()

        res = advice_tracker.auto_update_advice_from_pick_of_the_day(
            report_text_or_path=report_sample,
            db_path=temp_db,
            excel_path=xlsx_path,
            trigger_drive_upload=False,
            update_excel=True,
        )
        assert res is not None
        assert res["is_new"] is True
        assert res["advice_date"] == "2026-11-03"

        # Check DB
        rows = advice_tracker.get_all_advices(db_path=temp_db)
        assert len(rows) == 1
        assert "BUY 34 shares of HCLTECH" in rows[0]["advice_text"]
        assert "Rebalancing Strategy" in rows[0]["advice_text"]
        assert "Funnel the ₹50,000 available cash" in rows[0]["notes"]

        # Check Excel
        wb = openpyxl.load_workbook(xlsx_path, data_only=True)
        try:
            assert "Advice_Log" in wb.sheetnames
            ws_adv = wb["Advice_Log"]
            assert ws_adv.cell(row=2, column=1).value == "2026-11-03"
            assert "BUY 34 shares of HCLTECH" in ws_adv.cell(row=2, column=2).value
            assert "Rebalancing Strategy" in ws_adv.cell(row=2, column=2).value
            assert "Funnel the ₹50,000 available cash" in ws_adv.cell(row=2, column=5).value
        finally:
            wb.close()

        # Second call with same report should not duplicate
        res2 = advice_tracker.auto_update_advice_from_pick_of_the_day(
            report_text_or_path=report_sample,
            db_path=temp_db,
            excel_path=xlsx_path,
            trigger_drive_upload=False,
            update_excel=False,
        )
        assert res2["is_new"] is False
        assert len(advice_tracker.get_all_advices(db_path=temp_db)) == 1

    finally:
        if os.path.exists(xlsx_path):
            os.remove(xlsx_path)


def test_hcltech_rebalancing_trade_automatch(temp_db):
    """Verify that a BUY trade for HCLTECH auto-matches the rebalancing advice."""
    conn = sqlite3.connect(temp_db)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS stocks (
                id_stk INTEGER PRIMARY KEY,
                stk_code TEXT,
                short_name TEXT,
                company_name TEXT,
                ticker TEXT,
                curr_avg_price REAL,
                buy_qty INTEGER,
                sell_qty INTEGER
            )
        """)
        conn.execute("""
            INSERT INTO stocks (id_stk, stk_code, short_name, company_name, ticker)
            VALUES (20, 'HCLTECH', 'HCL Tech', 'HCL Technologies Limited', 'HCLTECH.NS')
        """)
        conn.commit()
    finally:
        conn.close()

    adv_text = (
        "BUY 34 shares of HCLTECH at CMP (~₹1,430). Approximate allocation: ₹48,620. "
        "— Rebalancing Strategy: Funnel the ₹50,000 available cash into the IT sector "
        "(specifically HCLTECH) to balance the high Beta of the Defense and Metals allocations."
    )
    adv_id = advice_tracker.add_advice(
        advice_date="2026-11-03",
        advice_text=adv_text,
        status="Not Followed",
        notes="Rebalancing Strategy: Funnel the ₹50,000 available cash into the IT sector (specifically HCLTECH)",
        db_path=temp_db,
    )

    trade_info = {
        "id_stk": 20,
        "company_name": "HCL Technologies Limited",
        "trade_type_trd": "BUY",
        "qty_trd": 34,
        "trd_dt": "2026-11-04",
    }

    conn = sqlite3.connect(temp_db)
    try:
        matched = advice_tracker.find_matching_advice_for_trade(conn, trade_info)
        assert matched is not None
        assert matched["id_advice"] == adv_id
        assert matched["target_qty"] == 34.0
        assert matched["new_status"] == "Fully followed on 2026-11-04"
    finally:
        conn.close()


def test_extract_machine_advice_table_delimiters():
    """
    Verify that extract_machine_advice_table extracts ONLY the table
    between [BEGIN_MACHINE_ADVICE] and [END_MACHINE_ADVICE] and ignores
    conversational text, sector balance tables, and full portfolio tables.
    """
    report = """# 🏆 Daily Pick of the Day — Universe & Portfolio Intelligence Report

Here is some conversational text praising the market and explaining macroeconomic conditions.

## Market Snapshot & Sector Balance

| Sector | Invested Value (INR) | Weight (%) | Status | Rebalancing Advice |
| :---- | :---- | :---- | :---- | :---- |
| IT & Tech | ₹105,195.69 | 9.5% | UNDER-INVESTED | Priority sector for cash. |
| Defense | ₹210,000.00 | 18.9% | OVERWEIGHT | Trim exposure on spikes. |

More conversational text before the actionable advice table.

[BEGIN_MACHINE_ADVICE]
| Date | Ticker | Action | Quantity | Target_Price | Status |
| :---- | :---- | :---- | :---- | :---- | :---- |
| 2026-11-09 | HDFCBANK | BUY | 30 | CMP (~1,720.00) | Pending |
[END_MACHINE_ADVICE]

## Full Portfolio Overview

| Ticker | Shares | CMP | Value |
| :---- | :---- | :---- | :---- |
| TCS | 50 | 3500 | 175000 |

Closing notes and disclaimer text.
"""
    table_text = advice_tracker.extract_machine_advice_table(report)
    assert table_text is not None
    assert "HDFCBANK" in table_text
    assert "IT & Tech" not in table_text
    assert "Full Portfolio Overview" not in table_text
    assert "TCS" not in table_text

    rows = advice_tracker.parse_machine_advice_rows(table_text)
    assert len(rows) == 1
    assert rows[0]["ticker"] == "HDFCBANK"
    assert rows[0]["action"] == "BUY"
    assert rows[0]["quantity"] == 30.0
    assert "1,720.00" in rows[0]["target_price"]
    assert rows[0]["status"] == "Pending"

    parsed = advice_tracker.parse_advice_from_pick_of_the_day(report)
    assert parsed["advice_date"] == "2026-11-09"
    assert parsed["ticker"] == "HDFCBANK"
    assert "BUY 30 shares of HDFCBANK" in parsed["advice_text"]
    assert "IT & Tech" not in parsed["advice_text"]


def test_machine_advice_multiple_rows():
    """Verify parsing multiple actionable items between delimiters."""
    report = """[BEGIN_MACHINE_ADVICE]
| Date | Ticker | Action | Quantity | Target_Price | Status | Notes |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 2026-11-09 | HDFCBANK | BUY | 20 | CMP (~1,700) | Pending | Funnel fresh cash |
| 2026-11-09 | IOC | SELL | 50 | CMP (~135) | Pending | Exit non-core holding |
[END_MACHINE_ADVICE]"""
    parsed = advice_tracker.parse_advice_from_pick_of_the_day(report)
    assert len(parsed.get("all_advices", [])) == 2
    assert parsed["all_advices"][0]["ticker"] == "HDFCBANK"
    assert parsed["all_advices"][0]["action"] == "BUY"
    assert parsed["all_advices"][1]["ticker"] == "IOC"
    assert parsed["all_advices"][1]["action"] == "SELL"


def test_status_vocabulary_validation():
    """
    Verify validation logic for new expanded status vocabulary:
      - Pending
      - Fully followed on YYYY-MM-DD
      - Partially followed on YYYY-MM-DD
      - Not followed
      - To be followed after [Condition]
    """
    valid_statuses = [
        "Pending",
        "Fully followed on 2026-11-09",
        "Partially followed on 2026-11-09",
        "Not followed",
        "To be followed after [Nifty reaches 24,500]",
        "To be followed after Q3 earnings report",
        # Legacy backwards compatibility
        "Fully Followed",
        "Partially Followed",
        "Not Followed",
    ]
    for st in valid_statuses:
        assert advice_tracker.is_valid_advice_status(st) is True, f"Expected {st} to be valid"

    invalid_statuses = [
        "",
        None,
        "Done",
        "Ignored",
        "Cancelled",
        "In Progress",
        "Completed",
        "Fully followed",  # Missing date
        "Partially followed",  # Missing date
        "Fully followed on tomorrow",  # Invalid date
    ]
    for st in invalid_statuses:
        assert advice_tracker.is_valid_advice_status(st) is False, f"Expected {st} to be invalid"

    # Test condition extractor
    assert advice_tracker.extract_condition_from_status("To be followed after [Dip to ₹1,400]") == "Dip to ₹1,400"
    assert advice_tracker.extract_condition_from_status("To be followed after earnings release") == "earnings release"
    assert advice_tracker.extract_condition_from_status("Pending") is None
    assert advice_tracker.extract_condition_from_status("Fully followed on 2026-11-09") is None


def test_add_and_update_with_new_vocabulary(temp_db):
    """Verify adding advice with Pending and cycling through new status vocabulary."""
    # 1. Add advice with default status (Pending)
    adv_id = advice_tracker.add_advice(
        advice_date="2026-11-09",
        advice_text="BUY 20 shares of HDFCBANK",
        status="Pending",
        db_path=temp_db,
    )
    rec = advice_tracker.get_advice_by_id(adv_id, db_path=temp_db)
    assert rec["status"] == "Pending"

    # 2. Update to Conditional status
    advice_tracker.update_advice_status(
        adv_id,
        status="To be followed after [Price drops below 1,680]",
        db_path=temp_db,
    )
    rec = advice_tracker.get_advice_by_id(adv_id, db_path=temp_db)
    assert rec["status"] == "To be followed after [Price drops below 1,680]"

    # 3. Update to Partially followed
    advice_tracker.update_advice_status(
        adv_id,
        status="Partially followed on 2026-11-10",
        execution_date="2026-11-10",
        db_path=temp_db,
    )
    rec = advice_tracker.get_advice_by_id(adv_id, db_path=temp_db)
    assert rec["status"] == "Partially followed on 2026-11-10"
    assert rec["execution_date"] == "2026-11-10"

    # 4. Update to Fully followed
    advice_tracker.update_advice_status(
        adv_id,
        status="Fully followed on 2026-11-11",
        execution_date="2026-11-11",
        db_path=temp_db,
    )
    rec = advice_tracker.get_advice_by_id(adv_id, db_path=temp_db)
    assert rec["status"] == "Fully followed on 2026-11-11"
    assert rec["execution_date"] == "2026-11-11"

    # 5. Update to Not followed
    advice_tracker.update_advice_status(
        adv_id,
        status="Not followed",
        execution_date=None,
        db_path=temp_db,
    )
    rec = advice_tracker.get_advice_by_id(adv_id, db_path=temp_db)
    assert rec["status"] == "Not followed"

    # 6. Attempt invalid status raises ValueError
    with pytest.raises(ValueError):
        advice_tracker.update_advice_status(adv_id, status="Invalid Status", db_path=temp_db)


def test_automatch_handles_pending_and_conditional(temp_db, temp_excel):
    """
    Verify auto-matching correctly finds candidates that are in 'Pending' or
    'To be followed after...' status and updates them to 'Fully followed on YYYY-MM-DD'.
    """
    _assert_not_live_data_path(temp_excel)
    _assert_not_live_data_path(drive_sync.PORTFOLIO_EXCEL_PATH)
    _assert_not_live_data_path(drive_sync.STATE_FILE_PATH)

    conn = sqlite3.connect(temp_db)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS stocks (
                id_stk INTEGER PRIMARY KEY,
                stk_code TEXT,
                isin TEXT,
                short_name TEXT,
                company_name TEXT,
                ticker TEXT,
                curr_avg_price REAL,
                buy_qty INTEGER,
                sell_qty INTEGER
            )
        """)
        conn.execute("""
            INSERT INTO stocks (id_stk, stk_code, isin, short_name, company_name, ticker)
            VALUES (401, 'KOTAKBANK', 'INE237A01028', 'Kotak Bank', 'Kotak Mahindra Bank Ltd', 'KOTAKBANK.NS')
        """)
        conn.commit()
    finally:
        conn.close()

    adv_id = advice_tracker.add_advice(
        advice_date="2026-11-08",
        advice_text="BUY 10 shares of KOTAKBANK at CMP",
        status="To be followed after [Support level holds]",
        db_path=temp_db,
    )

    trade_info = {
        "id_stk": 401,
        "company_name": "Kotak Mahindra Bank Ltd",
        "trade_type_trd": "BUY",
        "qty_trd": 10,
        "trd_dt": "2026-11-09",
    }

    res = advice_tracker.auto_sync_trade_with_advice(
        trade_info,
        db_path=temp_db,
        trigger_drive_upload=False,
        excel_path=temp_excel,
    )
    assert res["matched"] is True
    assert res["new_status"] == "Fully followed on 2026-11-09"
    assert res["excel_path"] == temp_excel
    _assert_not_live_data_path(res["excel_path"])

    rec = advice_tracker.get_advice_by_id(adv_id, db_path=temp_db)
    assert rec["status"] == "Fully followed on 2026-11-09"
    assert rec["execution_date"] == "2026-11-09"

    wb = openpyxl.load_workbook(temp_excel, data_only=True)
    try:
        ws_adv = wb["Advice_Log"]
        assert ws_adv.cell(row=2, column=2).value == "BUY 10 shares of KOTAKBANK at CMP"
        assert ws_adv.cell(row=2, column=3).value == "Fully followed on 2026-11-09"
    finally:
        wb.close()


def test_execute_advice_ledger_update_buy_and_sell(temp_db):
    """
    Verify that execute_advice_ledger_update:
      - Deducts cash when executing a BUY advice.
      - Adds cash when executing a SELL advice.
      - Properly updates StockMan_Portfolio.xlsx.
    """
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        xlsx_path = tmp.name

    try:
        _ensure_test_stocks_table(temp_db)
        # Create Excel workbook with 100,000 cash
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Portfolio"
        ws.cell(1, 1, "Current Appetite")
        ws.cell(1, 2, 2000000.0)
        ws.cell(2, 1, "Cash Available for Investment")
        ws.cell(2, 2, 100000.0)
        wb.save(xlsx_path)
        wb.close()

        # 1. Test BUY advice: 20 shares at CMP 1,500 (Total 30,000)
        adv_buy = advice_tracker.add_advice(
            "2026-11-09",
            "BUY 20 shares of HDFCBANK at CMP (~₹1,500)",
            status="Pending",
            db_path=temp_db,
        )
        res_buy = advice_tracker.execute_advice_ledger_update(
            advice_id=adv_buy,
            actual_qty=20,
            execution_date="2026-11-09",
            db_path=temp_db,
            excel_path=xlsx_path,
        )
        assert res_buy["success"] is True
        assert res_buy["action"] == "BUY"
        # Cash should be 100,000 - 30,000 = 70,000
        assert res_buy["new_cash"] == 70000.0

        app, cash = drive_sync.read_investment_parameters(xlsx_path)
        assert cash == 70000.0

        # 2. Test SELL advice: 10 shares at CMP 2,000 (Total 20,000)
        adv_sell = advice_tracker.add_advice(
            "2026-11-09",
            "SELL 10 shares of RELIANCE at CMP (~₹2,000)",
            status="Pending",
            db_path=temp_db,
        )
        res_sell = advice_tracker.execute_advice_ledger_update(
            advice_id=adv_sell,
            actual_qty=10,
            execution_date="2026-11-09",
            db_path=temp_db,
            excel_path=xlsx_path,
        )
        assert res_sell["success"] is True
        assert res_sell["action"] == "SELL"
        # Cash should be 70,000 + 20,000 = 90,000
        assert res_sell["new_cash"] == 90000.0

        app, cash = drive_sync.read_investment_parameters(xlsx_path)
        assert cash == 90000.0

    finally:
        if os.path.exists(xlsx_path):
            os.remove(xlsx_path)


def test_cleanup_placeholder_advices(temp_db):
    """
    Verify cleanup_placeholder_advices removes rows with 'Daily Pick of the Day Recommendation'
    and preserves actual recommendations.
    """
    # Direct insert placeholders to bypass ensure_advice_log_table cleaning
    with closing(sqlite3.connect(temp_db)) as conn:
        conn.execute(
            "INSERT INTO advice_log (advice_date, advice_text, status) VALUES (?, ?, ?)",
            ("2026-11-09", "Daily Pick of the Day Recommendation (2026-11-09)", "Pending"),
        )
        conn.execute(
            "INSERT INTO advice_log (advice_date, advice_text, status) VALUES (?, ?, ?)",
            ("2026-11-08", "Daily Pick of the Day Recommendation (2026-11-08)", "Pending"),
        )
        conn.execute(
            "INSERT INTO advice_log (advice_date, advice_text, status) VALUES (?, ?, ?)",
            ("2026-11-09", "BUY 30 HDFCBANK", "Pending"),
        )
        conn.commit()
        count_before = conn.execute("SELECT COUNT(*) FROM advice_log").fetchone()[0]
    assert count_before == 3

    deleted_count = advice_tracker.cleanup_placeholder_advices(db_path=temp_db)
    assert deleted_count == 2

    with closing(sqlite3.connect(temp_db)) as conn:
        count_after = conn.execute("SELECT COUNT(*) FROM advice_log").fetchone()[0]
    assert count_after == 1

    all_after = advice_tracker.get_all_advices(db_path=temp_db)
    assert len(all_after) == 1
    assert all_after[0]["advice_text"] == "BUY 30 HDFCBANK"


def test_markdown_escaped_delimiters_and_table_closing():
    """
    Verify delimiter parsing succeeds even when LLM markdown output has
    backslash escapes (e.g. \\[BEGIN\\_MACHINE\\_ADVICE\\]) and closing tag
    inside table pipe syntax (| \\[END\\_MACHINE\\_ADVICE\\] | | |).
    """
    sample_text = """
## Some Conversational Heading

Here is analysis text discussing market conditions.

\\[BEGIN\\_MACHINE\\_ADVICE\\]

| Date | Ticker | Action | Quantity | Target\\_Price | Status |
| :---- | :---- | :---- | :---- | :---- | :---- |
| 2026-11-09 | BHEL | SELL | 50 | CMP (\\~422.95) | Pending |
| \\[END\\_MACHINE\\_ADVICE\\] |  |  |  |  |  |

## Follow up analysis
"""
    extracted_table = advice_tracker.extract_machine_advice_table(sample_text)
    assert extracted_table is not None
    assert "BHEL" in extracted_table
    assert "SELL" in extracted_table

    parsed = advice_tracker.parse_advice_from_pick_of_the_day(sample_text)
    assert parsed["advice_date"] == "2026-11-09"
    assert parsed["ticker"] == "BHEL"
    assert parsed["action"] == "SELL"
    assert parsed["quantity"] == 50.0
    assert "SELL 50 shares of BHEL" in parsed["advice_text"]
    assert parsed["status"] == "Pending"


def test_auto_sync_pick_of_the_day_file_writes_to_excel_without_manual_update(temp_db):
    """
    Verify that update_portfolio_excel automatically syncs any un-synced markdown
    report from disk into SQLite and writes it to StockMan_Portfolio.xlsx
    without requiring any manual user interaction.
    """
    tmp_dir = tempfile.mkdtemp()
    md_path = os.path.join(tmp_dir, "Pick_of_the_day_2026-11-09.md")
    xlsx_tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    xlsx_path = xlsx_tmp.name
    xlsx_tmp.close()
    # Remove 0-byte NamedTemporaryFile placeholder so target represents a genuinely new workbook
    if os.path.exists(xlsx_path):
        os.remove(xlsx_path)

    try:
        _ensure_test_stocks_table(temp_db)
        # Write markdown report with escaped delimiters
        with open(md_path, "w", encoding="utf-8") as f_md:
            f_md.write("""# 🏆 Daily Pick of the Day — 2026-11-09

\\[BEGIN\\_MACHINE\\_ADVICE\\]

| Date | Ticker | Action | Quantity | Target\\_Price | Status |
| :---- | :---- | :---- | :---- | :---- | :---- |
| 2026-11-09 | BHEL | SELL | 50 | CMP (\\~422.95) | Pending |
| \\[END\\_MACHINE\\_ADVICE\\] |  |  |  |  |  |
""")

        # Call sync_all_pending_pick_of_the_day_advices pointing to tmp_dir
        res = advice_tracker.sync_all_pending_pick_of_the_day_advices(
            search_dirs=[tmp_dir],
            db_path=temp_db,
            excel_path=xlsx_path,
            trigger_drive_upload=False,
        )
        assert len(res) == 1
        assert res[0]["advice_date"] == "2026-11-09"
        assert "SELL 50 shares of BHEL" in res[0]["advice_text"]

        # Verify directly in SQLite
        db_rows = advice_tracker.get_all_advices(db_path=temp_db)
        assert len(db_rows) == 1
        assert "SELL 50 shares of BHEL" in db_rows[0]["advice_text"]
        assert db_rows[0]["status"] == "Pending"

        # Verify directly in Excel file sheet 'Advice_Log'
        wb = openpyxl.load_workbook(xlsx_path, data_only=True)
        try:
            assert "Advice_Log" in wb.sheetnames
            ws_adv = wb["Advice_Log"]
            assert ws_adv.cell(row=2, column=1).value == "2026-11-09"
            assert "SELL 50 shares of BHEL" in ws_adv.cell(row=2, column=2).value
            assert ws_adv.cell(row=2, column=3).value == "Pending"
        finally:
            wb.close()
    finally:
        if os.path.exists(md_path):
            os.remove(md_path)
        if os.path.isdir(tmp_dir):
            try:
                os.rmdir(tmp_dir)
            except Exception:
                pass
        if os.path.exists(xlsx_path):
            os.remove(xlsx_path)


def test_advice_sync_forwards_retry_decider_and_defaults_none(temp_db, monkeypatch):
    """D-02 / O-04: Verify retry_decider forwarding in advice auto-sync & ledger update."""
    from StockMan import drive_sync

    _ensure_test_stocks_table(temp_db)
    seen_calls = []

    def _fake_adjust(trades, **kwargs):
        seen_calls.append(("adjust", kwargs.get("retry_decider")))
        return 90000.0, 1000000.0, str(kwargs.get("excel_path") or "mock.xlsx")

    def _fake_export(**kwargs):
        seen_calls.append(("export", kwargs.get("retry_decider")))
        return str(kwargs.get("excel_path") or "mock.xlsx")

    monkeypatch.setattr(drive_sync, "adjust_cash_for_trades", _fake_adjust)
    monkeypatch.setattr(drive_sync, "update_portfolio_excel", _fake_export)

    custom_decider = lambda path, desc, exc: False

    # 1. Single trade with net amount -> forwards retry_decider to adjust_cash_for_trades
    advice_tracker.auto_sync_trade_with_advice(
        {"trade_type_trd": "BUY", "net_amt_trd": 1000.0, "qty_trd": 1, "trd_dt": "2026-12-08"},
        db_path=temp_db,
        trigger_drive_upload=False,
        excel_path="dummy.xlsx",
        retry_decider=custom_decider,
    )
    # 2. Single trade without net amount, default retry_decider=None -> forwards None to update_portfolio_excel
    advice_tracker.auto_sync_trade_with_advice(
        {"trade_type_trd": "BUY", "net_amt_trd": None, "qty_trd": 1, "trd_dt": "2026-12-08"},
        db_path=temp_db,
        trigger_drive_upload=False,
        excel_path="dummy.xlsx",
    )
    # 3. Batch trades with net amount -> forwards retry_decider to adjust_cash_for_trades
    advice_tracker.auto_sync_trades_batch_with_advice(
        [{"trade_type_trd": "SELL", "net_amt_trd": 2500.0, "qty_trd": 2, "trd_dt": "2026-12-08"}],
        db_path=temp_db,
        trigger_drive_upload=False,
        excel_path="dummy.xlsx",
        retry_decider=custom_decider,
    )
    # 4. Batch trades without net amount, explicit retry_decider -> forwards to update_portfolio_excel
    advice_tracker.auto_sync_trades_batch_with_advice(
        [{"trade_type_trd": "BUY", "net_amt_trd": 0.0, "qty_trd": 1, "trd_dt": "2026-12-08"}],
        db_path=temp_db,
        trigger_drive_upload=False,
        excel_path="dummy.xlsx",
        retry_decider=custom_decider,
    )
    # 5. execute_advice_ledger_update with parent_win=None passes retry_decider=None; with parent_win builds Tk decider
    adv_id = advice_tracker.add_advice(
        "2026-12-08", "BUY 5 shares of TCS at 100", "Pending", db_path=temp_db
    )
    advice_tracker.execute_advice_ledger_update(
        adv_id, actual_qty=5, executed_price=100.0, db_path=temp_db, excel_path="dummy.xlsx", parent_win=None
    )
    sentinel_decider = lambda path, desc, exc: True
    monkeypatch.setattr(drive_sync, "_make_tk_retry_decider", lambda parent: sentinel_decider)
    advice_tracker.execute_advice_ledger_update(
        adv_id, actual_qty=5, executed_price=100.0, db_path=temp_db, excel_path="dummy.xlsx", parent_win=object()
    )

    assert seen_calls == [
        ("adjust", custom_decider),
        ("export", None),
        ("adjust", custom_decider),
        ("export", custom_decider),
        ("adjust", None),
        ("adjust", sentinel_decider),
    ]


def test_case_insensitive_status_normalization_and_validation(temp_db):
    """Verify uppercase/lowercase status variants validate and normalize cleanly."""
    assert advice_tracker.is_valid_advice_status("PENDING") is True
    assert advice_tracker.is_valid_advice_status("pending") is True
    assert advice_tracker.is_valid_advice_status("NOT FOLLOWED") is True
    assert advice_tracker.is_valid_advice_status("fully followed on 2026-11-09") is True

    assert advice_tracker.normalize_advice_status("PENDING") == "Pending"
    assert advice_tracker.normalize_advice_status("NOT FOLLOWED") == "Not followed"
    assert advice_tracker.normalize_advice_status("Not Followed") == "Not Followed"
    assert advice_tracker.normalize_advice_status("fully followed on 2026-11-09") == "Fully followed on 2026-11-09"
    assert advice_tracker.normalize_advice_status("TO BE FOLLOWED AFTER [Dip]") == "To be followed after [Dip]"
    assert advice_tracker.normalize_advice_status("Done") == "Done"

    adv_id = advice_tracker.add_advice(
        advice_date="2026-11-01",
        advice_text="BUY 20 shares of JIOFIN at 204.50",
        status="PENDING",
        db_path=temp_db,
    )
    rec = advice_tracker.get_advice_by_id(adv_id, db_path=temp_db)
    assert rec is not None
    assert rec["status"] == "Pending"

    pending_rows = advice_tracker.get_all_advices(db_path=temp_db, status_filter="Pending")
    assert len(pending_rows) == 1
    assert pending_rows[0]["id_advice"] == adv_id


def test_parse_google_docs_blank_header_row_and_uppercase_pending_strict(temp_db):
    """Verify strict parsing handles Google Docs blank leading table rows and PENDING status."""
    tmp_dir = tempfile.mkdtemp()
    md_path = os.path.join(tmp_dir, "Pick_of_the_day_2026-10-30_Sorted.md")
    try:
        _ensure_test_stocks_table(temp_db)
        with open(md_path, "w", encoding="utf-8") as f_md:
            f_md.write("""# Daily Pick of the Day — 2026-10-30

### ADVICE\\_LOG\\_EXPORT

|  |  |  |  |  |  |
| :---- | :---- | :---- | :---- | :---- | :---- |
| **Date** | **Ticker** | **Action** | **Quantity** | **Target\\_Price** | **Status** |
| 2026-10-30 | HDFC | BUY | 5 | CMP | PENDING |
| 2026-10-30 | IOC | SELL | 100 | CMP | PENDING |
""")
        res = advice_tracker.sync_all_pending_pick_of_the_day_advices(
            search_dirs=[tmp_dir],
            db_path=temp_db,
            trigger_drive_upload=False,
            update_excel=False,
            strict=True,
        )
        assert len(res) == 1
        rows = advice_tracker.get_all_advices(db_path=temp_db)
        assert len(rows) == 2
        assert all(r["status"] == "Pending" for r in rows)
        texts = {r["advice_text"] for r in rows}
        assert any("HDFC" in t and "BUY 5 shares of HDFC" in t for t in texts)
        assert any("IOC" in t and "SELL 100 shares of IOC" in t for t in texts)
    finally:
        if os.path.exists(md_path):
            os.remove(md_path)
        if os.path.isdir(tmp_dir):
            os.rmdir(tmp_dir)

