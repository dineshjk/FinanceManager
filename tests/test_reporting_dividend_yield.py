# -*- coding: utf-8 -*-
# tests/test_reporting_dividend_yield.py
"""
Unit Tests for Dividend Return & Annualized Yield Calculations (`StockMan.trade_utils`).

This test suite verifies `calculate_dividend_return_percent`,
`calculate_annualized_dividend_yield`, `compute_dividend_return_percent`, and
`compute_dividend_annualized_yield` in `StockMan.trade_utils` using synthetic
transaction histories and `:memory:` SQLite databases.

Key Scenarios Tested:
    • Single-lot, multi-lot, partial-sell FIFO, and zero-cost-lot cost basis returns.
    • Annualized dividend yield based on weighted holding duration up to `credit_dt`.
    • Record-date SQLite snapshot queries ignoring post-record sells.
"""

import builtins
from datetime import datetime
import importlib
import logging
import os
from pathlib import Path
import socket
import sqlite3
import sys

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
            if not _import_root_logger.handlers and "handlers" not in safe_kwargs and "stream" not in safe_kwargs:
                safe_kwargs["handlers"] = [logging.NullHandler()]
            return _orig_import_basic_config(**safe_kwargs)
    return _orig_import_basic_config(**kwargs)


try:
    _import_root_logger.handlers[:] = [
        h for h in _import_root_logger.handlers if not _is_live_portfolio_log_handler(h)
    ]
    if not _import_root_logger.handlers:
        _import_null_handler = logging.NullHandler()
        _import_root_logger.addHandler(_import_null_handler)

    logging.basicConfig = _guarded_import_basic_config
    os.makedirs = _guarded_import_makedirs
    builtins.open = _guarded_import_open
    sqlite3.connect = _guarded_import_connect

    _trade_utils = importlib.import_module("StockMan.trade_utils")
finally:
    logging.basicConfig = _orig_import_basic_config
    os.makedirs = _orig_import_makedirs
    builtins.open = _orig_import_open
    sqlite3.connect = _orig_import_connect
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

calculate_annualized_dividend_yield = _trade_utils.calculate_annualized_dividend_yield
calculate_dividend_return_percent = _trade_utils.calculate_dividend_return_percent
compute_dividend_annualized_yield = _trade_utils.compute_dividend_annualized_yield
compute_dividend_return_percent = _trade_utils.compute_dividend_return_percent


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


@pytest.fixture(autouse=True)
def isolated_reporting_dividend_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate logging, paths, sockets, and verify :memory: SQLite connection closure."""
    tmp_root = tmp_path.resolve()
    temp_log_path = tmp_path / "test_reporting_dividend_yield.log"
    temp_db_path = tmp_path / "unused_dividend_guard.db"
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
        assert database == ":memory:", f"Refusing non-:memory: SQLite connection: {database!r}"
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


def _days_between(start_date: str, end_date: str) -> int:
    start = datetime.strptime(start_date, "%Y-%m-%d").date()
    end = datetime.strptime(end_date, "%Y-%m-%d").date()
    return (end - start).days


def test_calculate_dividend_return_percent_single_lot():
    """Verify `calculate_dividend_return_percent` for a single fully-held buy lot."""
    rows = [("2024-01-01", "BUY", 10, 1000.0)]

    result = calculate_dividend_return_percent(
        rows,
        record_dt="2024-06-01",
        entitled_qty=10,
        gross_dividend_amount=50.0,
    )

    expected = 50.0 * 100.0 / 1000.0
    assert result == pytest.approx(expected)


def test_calculate_annualized_dividend_yield_single_lot():
    """Verify `calculate_annualized_dividend_yield` annualizes return over holding days."""
    rows = [("2024-01-01", "BUY", 10, 1000.0)]

    result = calculate_annualized_dividend_yield(
        rows,
        record_dt="2024-06-01",
        credit_dt="2024-06-30",
        entitled_qty=10,
        gross_dividend_amount=50.0,
    )

    expected = (
        50.0
        * 365.0
        * 100.0
        / (1000.0 * _days_between("2024-01-01", "2024-06-30"))
    )
    assert result == pytest.approx(expected)


def test_calculate_dividend_return_percent_multiple_lots():
    """Verify `calculate_dividend_return_percent` sums cost across multiple buy lots."""
    rows = [
        ("2024-01-01", "BUY", 5, 500.0),
        ("2024-03-01", "BUY", 5, 600.0),
    ]

    result = calculate_dividend_return_percent(
        rows,
        record_dt="2024-06-01",
        entitled_qty=10,
        gross_dividend_amount=55.0,
    )

    expected = 55.0 * 100.0 / (500.0 + 600.0)
    assert result == pytest.approx(expected)


def test_calculate_dividend_return_percent_partial_sell_before_record():
    """Verify FIFO sell reduction before `record_dt` leaves remaining lot cost basis."""
    rows = [
        ("2024-01-01", "BUY", 10, 1000.0),
        ("2024-02-01", "BUY", 10, 1200.0),
        ("2024-04-01", "SELL", 12, 1500.0),
    ]

    result = calculate_dividend_return_percent(
        rows,
        record_dt="2024-06-01",
        entitled_qty=8,
        gross_dividend_amount=40.0,
    )

    remaining_cost = (1200.0 / 10.0) * 8.0
    expected = 40.0 * 100.0 / remaining_cost
    assert result == pytest.approx(expected)


def test_calculate_dividend_return_percent_includes_zero_cost_lots():
    """Verify zero-cost bonus/allotment lots contribute quantity without inflating cost."""
    rows = [
        ("2024-01-01", "BUY", 8, 800.0),
        ("2024-03-01", "BUY", 2, 0.0),
    ]

    result = calculate_dividend_return_percent(
        rows,
        record_dt="2024-06-01",
        entitled_qty=10,
        gross_dividend_amount=50.0,
    )

    expected = 50.0 * 100.0 / 800.0
    assert result == pytest.approx(expected)


def test_compute_dividend_return_percent_uses_record_snapshot():
    """Verify `compute_dividend_return_percent` ignores sells occurring after `record_dt`."""
    conn = sqlite3.connect(":memory:")
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE transactions (
                id_trd INTEGER PRIMARY KEY AUTOINCREMENT,
                id_stk INTEGER NOT NULL,
                trd_dt TEXT NOT NULL,
                trade_type_trd TEXT NOT NULL,
                qty_trd INTEGER NOT NULL,
                net_amt_trd REAL NOT NULL
            )
            """
        )
        cur.executemany(
            """
            INSERT INTO transactions (id_stk, trd_dt, trade_type_trd, qty_trd, net_amt_trd)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (1, "2024-01-01", "BUY", 10, 1000.0),
                (1, "2024-06-15", "SELL", 10, 1200.0),
            ],
        )

        result = compute_dividend_return_percent(
            id_stk=1,
            record_dt="2024-06-01",
            entitled_qty=10,
            gross_dividend_amount=50.0,
            cursor=cur,
        )

        expected = 50.0 * 100.0 / 1000.0
        assert result == pytest.approx(expected)
    finally:
        conn.close()


def test_compute_dividend_annualized_yield_uses_record_snapshot():
    """Verify `compute_dividend_annualized_yield` computes yield from record-date snapshot."""
    conn = sqlite3.connect(":memory:")
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE transactions (
                id_trd INTEGER PRIMARY KEY AUTOINCREMENT,
                id_stk INTEGER NOT NULL,
                trd_dt TEXT NOT NULL,
                trade_type_trd TEXT NOT NULL,
                qty_trd INTEGER NOT NULL,
                net_amt_trd REAL NOT NULL
            )
            """
        )
        cur.executemany(
            """
            INSERT INTO transactions (id_stk, trd_dt, trade_type_trd, qty_trd, net_amt_trd)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (1, "2024-01-01", "BUY", 10, 1000.0),
                (1, "2024-06-15", "SELL", 10, 1200.0),
            ],
        )

        result = compute_dividend_annualized_yield(
            id_stk=1,
            record_dt="2024-06-01",
            credit_dt="2024-06-30",
            entitled_qty=10,
            gross_dividend_amount=50.0,
            cursor=cur,
        )

        expected = (
            50.0
            * 365.0
            * 100.0
            / (1000.0 * _days_between("2024-01-01", "2024-06-30"))
        )
        assert result == pytest.approx(expected)
    finally:
        conn.close()


def test_calculate_dividend_return_percent_ignores_credit_date():
    """Verify `calculate_dividend_return_percent` computes return without requiring `credit_dt`."""
    rows = [("2025-01-01", "BUY", 2, 2000.0)]

    result = calculate_dividend_return_percent(
        rows,
        record_dt="2025-09-16",
        entitled_qty=2,
        gross_dividend_amount=16.0,
    )

    expected = 16.0 * 100.0 / 2000.0
    assert result == pytest.approx(expected)
