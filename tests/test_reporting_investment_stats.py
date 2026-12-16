# -*- coding: utf-8 -*-
# tests/test_reporting_investment_stats.py
"""
Unit Tests for Investment Summary Statistics & Yearly Passbook Aggregation.

This test suite verifies `StockMan.helpers.calculate_investment_summary_stats` and
`StockMan.reporting_utils.build_yearly_passbook_data` using synthetic trade and
dividend fixtures inside an isolated environment.

Key Scenarios Tested:
    • Overall and per-FY investment/disinvestment totals, min/max invested, and
      same-trade-event grouping in `calculate_investment_summary_stats`.
    • Opening/closing investment continuity across fiscal years and `selected_fy`
      filtering in `build_yearly_passbook_data`.
"""

import builtins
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

    _helpers = importlib.import_module("StockMan.helpers")
    _reporting_utils = importlib.import_module("StockMan.reporting_utils")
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

calculate_investment_summary_stats = _helpers.calculate_investment_summary_stats
build_yearly_passbook_data = _reporting_utils.build_yearly_passbook_data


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
def isolated_reporting_stats_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate logging, protected paths, SQLite, and sockets during runtime tests."""
    tmp_root = tmp_path.resolve()
    temp_log_path = tmp_path / "test_reporting_investment_stats.log"
    temp_db_path = tmp_path / "unused_stats_guard.db"
    temp_backup_dir = tmp_path / "Backup"

    root_logger = logging.getLogger()
    orig_root_level = root_logger.level
    saved_logger_handlers: list[tuple[logging.Logger, list[logging.Handler]]] = []
    temp_file_handler: logging.FileHandler | None = None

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
        raise AssertionError(f"Unexpected SQLite connection in investment_stats tests: {database!r}")

    def _guarded_makedirs(name, mode=0o777, exist_ok=False):
        resolved = Path(os.fsdecode(os.fspath(name))).resolve()
        if not resolved.is_relative_to(tmp_root) and _is_protected_path(resolved):
            raise AssertionError(f"Refusing live directory creation: {resolved}")
        return orig_makedirs(name, mode=mode, exist_ok=exist_ok)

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
    finally:
        socket.getaddrinfo = orig_getaddrinfo
        if network_utils is not None:
            if had_ipv4_flag:
                network_utils._IPV4_PRIORITY_INSTALLED = orig_ipv4_flag
            elif hasattr(network_utils, "_IPV4_PRIORITY_INSTALLED"):
                delattr(network_utils, "_IPV4_PRIORITY_INSTALLED")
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


def test_calculate_investment_summary_stats_tracks_overall_totals():
    """Verify overall and FY investment/disinvestment totals and min/max invested tracking."""
    stats = calculate_investment_summary_stats(
        investment_rows=[
            (1, "2024-04-10", 100.0),
            (2, "2024-08-15", 50.0),
        ],
        disinvestment_rows=[(1, "2024-06-01", 50.0)],
    )

    overall = stats["overall"]
    year_stats = stats["yearly"]["FY 2024-25"]

    assert overall["total_investment"] == pytest.approx(150.0)
    assert overall["total_disinvestment"] == pytest.approx(50.0)
    assert overall["max_invested"] == pytest.approx(100.0)
    assert overall["min_invested"] == pytest.approx(0.0)
    assert overall["largest_investment"] == pytest.approx(100.0)
    assert overall["largest_disinvestment"] == pytest.approx(50.0)

    assert year_stats["total_investment"] == pytest.approx(150.0)
    assert year_stats["total_disinvestment"] == pytest.approx(50.0)
    assert year_stats["max_invested"] == pytest.approx(100.0)
    assert year_stats["min_invested"] == pytest.approx(0.0)


def test_calculate_investment_summary_stats_groups_same_trade_event():
    """Verify rows sharing a trade ID and date are aggregated for largest trade metrics."""
    stats = calculate_investment_summary_stats(
        investment_rows=[
            (10, "2024-04-01", 60.0),
            (10, "2024-04-01", 40.0),
            (11, "2024-07-01", 50.0),
        ],
        disinvestment_rows=[
            (20, "2024-09-01", 30.0),
            (20, "2024-09-01", 70.0),
        ],
    )

    overall = stats["overall"]
    year_stats = stats["yearly"]["FY 2024-25"]

    assert overall["total_investment"] == pytest.approx(150.0)
    assert overall["largest_investment"] == pytest.approx(100.0)
    assert overall["total_disinvestment"] == pytest.approx(100.0)
    assert overall["largest_disinvestment"] == pytest.approx(100.0)
    assert year_stats["largest_investment"] == pytest.approx(100.0)
    assert year_stats["largest_disinvestment"] == pytest.approx(100.0)


def test_calculate_investment_summary_stats_carries_opening_balance_into_year():
    """Verify closing invested capital from one FY carries into the next FY's bounds."""
    stats = calculate_investment_summary_stats(
        investment_rows=[
            (1, "2023-03-15", 100.0),
            (2, "2023-05-01", 50.0),
        ],
        disinvestment_rows=[(1, "2024-01-10", 80.0)],
    )

    fy_2022 = stats["yearly"]["FY 2022-23"]
    fy_2023 = stats["yearly"]["FY 2023-24"]

    assert fy_2022["max_invested"] == pytest.approx(100.0)
    assert fy_2022["min_invested"] == pytest.approx(0.0)

    assert fy_2023["total_investment"] == pytest.approx(50.0)
    assert fy_2023["total_disinvestment"] == pytest.approx(80.0)
    assert fy_2023["max_invested"] == pytest.approx(150.0)
    assert fy_2023["min_invested"] == pytest.approx(70.0)


def test_calculate_investment_summary_stats_handles_empty_inputs():
    """Verify empty investment and disinvestment inputs produce zeroed overall stats."""
    stats = calculate_investment_summary_stats([], [])

    assert stats["overall"] == {
        "total_investment": 0.0,
        "total_disinvestment": 0.0,
        "max_invested": 0.0,
        "min_invested": 0.0,
        "largest_investment": 0.0,
        "largest_disinvestment": 0.0,
    }
    assert stats["yearly"] == {}


def test_yearly_passbook_multi_year_hisaab_continuity():
    """Verify `build_yearly_passbook_data` carries closing investment to next FY opening."""
    from StockMan.reporting_utils import build_yearly_passbook_data

    # Scenario:
    # 2022-05-10: Buy 1,00,000 (FY 2022-23)
    # 2023-01-15: Sell 40,000 cost basis for 45,000 (P&L 5,000) (FY 2022-23)
    # FY 2022-23 closing investment should be: 1,00,000 - 40,000 = 60,000
    #
    # FY 2023-24 opening investment on 01-Apr-2023 should be 60,000!
    # 2023-07-20: Buy 50,000 (FY 2023-24)
    # 2023-11-10: Dividend 3,000 (FY 2023-24)
    # FY 2023-24 closing investment should be: 60,000 + 50,000 = 1,10,000
    #
    # FY 2024-25 opening investment on 01-Apr-2024 should be 1,10,000!
    # 2024-06-15: Sell 60,000 cost basis for 70,000 (P&L 10,000)
    # FY 2024-25 closing investment should be: 1,10,000 - 60,000 = 50,000
    mock_events = {
        "buys": [
            (1, "2022-05-10", "INFY.NS", 100000.0),
            (2, "2023-07-20", "TCS.NS", 50000.0),
        ],
        "sells": [
            (3, "2023-01-15", "INFY.NS", 45000.0, 40000.0, 45000.0, 5000.0, 1000000.0),
            (4, "2024-06-15", "TCS.NS", 70000.0, 60000.0, 70000.0, 10000.0, 2000000.0),
        ],
        "dividends": [
            (1, "2023-11-10", "TCS.NS", 3000.0),
        ],
    }

    res = build_yearly_passbook_data(mock_events)

    # Check FY 2022-23 ledger
    fy_22 = res["fy_ledgers"]["FY 2022-23"]["rows"]
    assert fy_22[0][0] == "2022-04-01"
    assert "Opening Investment" in fy_22[0][1]
    assert fy_22[0][6] == "0.00"  # Opening Investment
    # Closing row for FY 2022-23
    assert fy_22[-1][0] == "2023-03-31"
    assert "Closing Investment" in fy_22[-1][1]
    assert fy_22[-1][6] == "60,000.00"  # Closing: 100,000 - 40,000 = 60,000

    # Check FY 2023-24 ledger: Opening on 01-Apr-2023 must be 60,000.00!
    fy_23 = res["fy_ledgers"]["FY 2023-24"]["rows"]
    assert fy_23[0][0] == "2023-04-01"
    assert "Opening Investment" in fy_23[0][1]
    assert fy_23[0][4] == "60,000.00"
    assert fy_23[0][6] == "60,000.00"  # EXACTLY carried forward!
    # Closing row for FY 2023-24
    assert fy_23[-1][0] == "2024-03-31"
    assert "Closing Investment" in fy_23[-1][1]
    assert fy_23[-1][6] == "110,000.00"  # 60,000 + 50,000 = 110,000

    # Check FY 2024-25 ledger: Opening on 01-Apr-2024 must be 1,10,000.00!
    fy_24 = res["fy_ledgers"]["FY 2024-25"]["rows"]
    assert fy_24[0][0] == "2024-04-01"
    assert "Opening Investment" in fy_24[0][1]
    assert fy_24[0][4] == "110,000.00"
    assert fy_24[0][6] == "110,000.00"  # EXACTLY carried forward!
    # Closing row for FY 2024-25: 110,000 - 60,000 = 50,000.00
    assert fy_24[-1][0] == "2025-03-31"
    assert "Closing Investment" in fy_24[-1][1]
    assert fy_24[-1][6] == "50,000.00"

    # Check summary table has each year's opening and closing balancing out
    summary_map = {r[0]: r for r in res["hisaab_summary_rows"]}
    # FY 2022-23: Opening 0, Added 100k, Disinv 40k, Closing 60k
    assert summary_map["FY 2022-23"][2] == "0.00"
    assert summary_map["FY 2022-23"][3] == "100,000.00"
    assert summary_map["FY 2022-23"][4] == "40,000.00"
    assert summary_map["FY 2022-23"][5] == "60,000.00"

    # FY 2023-24: Opening 60k, Added 50k, Disinv 0, Closing 110k
    assert summary_map["FY 2023-24"][2] == "60,000.00"
    assert summary_map["FY 2023-24"][3] == "50,000.00"
    assert summary_map["FY 2023-24"][4] == "0.00"
    assert summary_map["FY 2023-24"][5] == "110,000.00"

    # FY 2024-25: Opening 110k, Added 0, Disinv 60k, Closing 50k
    assert summary_map["FY 2024-25"][2] == "110,000.00"
    assert summary_map["FY 2024-25"][3] == "0.00"
    assert summary_map["FY 2024-25"][4] == "60,000.00"
    assert summary_map["FY 2024-25"][5] == "50,000.00"


def test_yearly_passbook_filtered_by_fy():
    """Verify `selected_fy` filters output while preserving carried-forward opening balance."""
    from StockMan.reporting_utils import build_yearly_passbook_data

    mock_events = {
        "buys": [
            (1, "2023-06-01", "INFY.NS", 50000.0),
            (2, "2024-06-01", "TCS.NS", 75000.0),
        ],
        "sells": [],
        "dividends": [],
    }

    # Filter to FY 2024-25
    res = build_yearly_passbook_data(mock_events, selected_fy="FY 2024-25")
    assert len(res["hisaab_summary_rows"]) == 1
    row = res["hisaab_summary_rows"][0]
    assert row[0] == "FY 2024-25"
    assert row[2] == "50,000.00"  # Opening carried forward from FY 2023-24!
    assert row[3] == "75,000.00"  # Added in FY 2024-25
    assert row[5] == "125,000.00"  # Closing at year end

