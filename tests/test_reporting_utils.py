# -*- coding: utf-8 -*-
# tests/test_reporting_utils.py
"""
Comprehensive Unit Tests for Financial Reporting Helpers (`StockMan.reporting_utils`).

This test suite covers calculation, query, formatting, and display-row builders in
`StockMan.reporting_utils` using `:memory:` SQLite databases and synthetic inputs.

Key Scenarios Tested:
    • Financial year, stock, cashflow, dividend, corp-action, and passbook SQL queries.
    • XNPV/XIRR, pooled-cost reality summary, realized P&L, and intraday VWAP metrics.
    • Portfolio summary, holdings, dividend, ledger, and passbook tree/text builders.
"""

import builtins
from datetime import date, datetime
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

assemble_detail_tree_data = _reporting_utils.assemble_detail_tree_data
build_capital_stats_tree_rows = _reporting_utils.build_capital_stats_tree_rows
build_current_holdings_header_values = _reporting_utils.build_current_holdings_header_values
build_current_holdings_row = _reporting_utils.build_current_holdings_row
build_detail_header_fragments = _reporting_utils.build_detail_header_fragments
build_grand_summary_row = _reporting_utils.build_grand_summary_row
build_intraday_analysis_lines = _reporting_utils.build_intraday_analysis_lines
build_live_market_snapshot = _reporting_utils.build_live_market_snapshot
build_detail_corp_tree_rows = _reporting_utils.build_detail_corp_tree_rows
build_detail_existing_action_keys = _reporting_utils.build_detail_existing_action_keys
build_detail_ledger_display_rows = _reporting_utils.build_detail_ledger_display_rows
build_detail_ledger_tree_rows = _reporting_utils.build_detail_ledger_tree_rows
build_detail_dividend_tree_rows = _reporting_utils.build_detail_dividend_tree_rows
build_detail_position_overview_fragments = _reporting_utils.build_detail_position_overview_fragments
build_master_existing_action_keys = _reporting_utils.build_master_existing_action_keys
build_master_corp_tree_rows = _reporting_utils.build_master_corp_tree_rows
build_master_dividend_tree_rows = _reporting_utils.build_master_dividend_tree_rows
build_master_ledger_display_rows = _reporting_utils.build_master_ledger_display_rows
build_passbook_display_rows = _reporting_utils.build_passbook_display_rows
build_yearly_passbook_data = _reporting_utils.build_yearly_passbook_data
build_scrip_wise_dividend_data = _reporting_utils.build_scrip_wise_dividend_data
build_performance_summary_rows = _reporting_utils.build_performance_summary_rows
build_online_action_entries = _reporting_utils.build_online_action_entries
build_pooled_cost_reality_summary = _reporting_utils.build_pooled_cost_reality_summary
build_online_corp_action_rows = _reporting_utils.build_online_corp_action_rows
build_report_value_fragments = _reporting_utils.build_report_value_fragments
build_realized_pnl_report_fragments = _reporting_utils.build_realized_pnl_report_fragments
build_stock_tree_initial_row = _reporting_utils.build_stock_tree_initial_row
build_stock_tree_update_row = _reporting_utils.build_stock_tree_update_row
build_summary_selection_fragments = _reporting_utils.build_summary_selection_fragments
build_summary_tree_rows = _reporting_utils.build_summary_tree_rows
compute_intraday_price_bounds = _reporting_utils.compute_intraday_price_bounds
compute_intraday_vwap_analysis = _reporting_utils.compute_intraday_vwap_analysis
fetch_detail_investment_summary = _reporting_utils.fetch_detail_investment_summary
fetch_holding_bounds = _reporting_utils.fetch_holding_bounds
fetch_detail_timeline_rows = _reporting_utils.fetch_detail_timeline_rows
build_detail_corp_action_records = _reporting_utils.build_detail_corp_action_records
build_detail_dividend_display_data = _reporting_utils.build_detail_dividend_display_data
build_master_corp_action_records = _reporting_utils.build_master_corp_action_records
build_master_dividend_display_data = _reporting_utils.build_master_dividend_display_data
build_realized_pnl_rows = _reporting_utils.build_realized_pnl_rows
build_reality_pnl_rows = _reporting_utils.build_reality_pnl_rows
build_xirr_cashflows = _reporting_utils.build_xirr_cashflows
build_portfolio_summary = _reporting_utils.build_portfolio_summary
compute_position_xirr = _reporting_utils.compute_position_xirr
fetch_detail_bonus_rows = _reporting_utils.fetch_detail_bonus_rows
fetch_detail_dividend_source_rows = _reporting_utils.fetch_detail_dividend_source_rows
fetch_detail_ledger_rows = _reporting_utils.fetch_detail_ledger_rows
fetch_position_cashflow_rows = _reporting_utils.fetch_position_cashflow_rows
fetch_realized_detail_rows = _reporting_utils.fetch_realized_detail_rows
fetch_report_stock_rows = _reporting_utils.fetch_report_stock_rows
fetch_yearly_realized_amount = _reporting_utils.fetch_yearly_realized_amount
fetch_detail_split_rows = _reporting_utils.fetch_detail_split_rows
fetch_master_bonus_rows = _reporting_utils.fetch_master_bonus_rows
fetch_master_dividend_source_rows = _reporting_utils.fetch_master_dividend_source_rows
fetch_master_ledger_rows = _reporting_utils.fetch_master_ledger_rows
fetch_master_split_rows = _reporting_utils.fetch_master_split_rows
fetch_passbook_events = _reporting_utils.fetch_passbook_events
has_corporate_action_history = _reporting_utils.has_corporate_action_history
format_dividend_value_with_yield = _reporting_utils.format_dividend_value_with_yield
get_financial_years = _reporting_utils.get_financial_years
resolve_optional_date_filters = _reporting_utils.resolve_optional_date_filters
resolve_reporting_period = _reporting_utils.resolve_reporting_period
resolve_intraday_chart_window = _reporting_utils.resolve_intraday_chart_window
resolve_action_window = _reporting_utils.resolve_action_window
xirr = _reporting_utils.xirr
xnpv = _reporting_utils.xnpv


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
def isolated_reporting_utils_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate logging, paths, sockets, and verify :memory: SQLite connection closure."""
    tmp_root = tmp_path.resolve()
    temp_log_path = tmp_path / "test_reporting_utils.log"
    temp_db_path = tmp_path / "unused_reporting_guard.db"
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


def _create_reporting_source_schema(conn):
    """Create minimal StockMan reporting tables in an in-memory SQLite connection."""
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE stocks (
            id_stk INTEGER PRIMARY KEY,
            short_name TEXT NOT NULL,
            company_name TEXT DEFAULT '',
            ticker TEXT DEFAULT '',
            current_qty REAL DEFAULT 0,
            rpnl_amt REAL DEFAULT 0,
            curr_investment_amt REAL DEFAULT 0,
            total_investment_amt REAL DEFAULT 0,
            disinvestment_amt REAL DEFAULT 0,
            sell_amt REAL DEFAULT 0,
            div_amt REAL DEFAULT 0,
            sector TEXT DEFAULT NULL
        );
        CREATE TABLE transactions (
            id_trd INTEGER PRIMARY KEY,
            id_stk INTEGER NOT NULL,
            cont_no TEXT NOT NULL,
            trd_dt TEXT NOT NULL,
            trade_type_trd TEXT NOT NULL,
            qty_trd INTEGER NOT NULL,
            wap_unit_trd REAL,
            net_amt_trd REAL NOT NULL
        );
        CREATE TABLE contracts (
            cont_no TEXT PRIMARY KEY,
            settle_dt TEXT NOT NULL
        );
        CREATE TABLE dividends (
            id_div INTEGER PRIMARY KEY,
            id_stk INTEGER NOT NULL,
            record_dt TEXT NOT NULL,
            credit_dt TEXT NOT NULL,
            div_type TEXT NOT NULL,
            entitled_qty INTEGER NOT NULL,
            per_share_amt REAL NOT NULL DEFAULT 0.0,
            gross_amt REAL NOT NULL,
            net_amt REAL NOT NULL,
            tds_amt REAL NOT NULL
        );
        CREATE TABLE splits (
            id_split INTEGER PRIMARY KEY,
            id_stk INTEGER NOT NULL,
            ex_dt TEXT NOT NULL,
            old_fv REAL NOT NULL,
            new_fv REAL NOT NULL
        );
        CREATE TABLE bonus_issues (
            id_bonus INTEGER PRIMARY KEY,
            id_stk INTEGER NOT NULL,
            ex_dt TEXT NOT NULL,
            ratio_old INTEGER NOT NULL,
            ratio_new INTEGER NOT NULL
        );
        CREATE TABLE sell_records (
            id_sell INTEGER PRIMARY KEY,
            sell_id_trd INTEGER DEFAULT 0,
            id_stk INTEGER NOT NULL,
            buy_dt TEXT NOT NULL,
            sell_dt TEXT NOT NULL,
            buy_value REAL NOT NULL,
            sell_value REAL NOT NULL,
            sell_qty INTEGER NOT NULL,
            pnl_amt REAL NOT NULL,
            holding_days INTEGER NOT NULL
        );
        """
    )
    conn.commit()


def test_get_financial_years_returns_descending_financial_year_labels():
    """Verify `get_financial_years` returns distinct FY labels in descending order."""
    conn = sqlite3.connect(":memory:")
    try:
        cur = conn.cursor()
        cur.execute(
            "CREATE TABLE transactions (id_trd INTEGER PRIMARY KEY, trd_dt TEXT)"
        )
        cur.executemany(
            "INSERT INTO transactions (trd_dt) VALUES (?)",
            [("2023-03-31",), ("2023-04-01",), ("2025-01-15",)],
        )

        assert get_financial_years(conn) == [
            "FY 2024-25",
            "FY 2023-24",
            "FY 2022-23",
        ]
    finally:
        conn.close()


def test_fetch_report_stock_rows_returns_all_or_filtered_rows():
    """Verify `fetch_report_stock_rows` returns all stocks or filters by `id_stk` list."""
    conn = sqlite3.connect(":memory:")
    try:
        _create_reporting_source_schema(conn)
        cur = conn.cursor()
        cur.executemany(
            "INSERT INTO stocks (id_stk, short_name, company_name, ticker) VALUES (?, ?, ?, ?)",
            [
                (1, "AAA", "Alpha Ltd", "AAA.NS"),
                (2, "BBB", "Beta Ltd", "BBB.NS"),
            ],
        )

        assert [row[0] for row in fetch_report_stock_rows(cur)] == [1, 2]
        assert [row[0] for row in fetch_report_stock_rows(cur, [2])] == [2]
    finally:
        conn.close()


def test_fetch_yearly_realized_amount_returns_zero_when_missing():
    """Verify `fetch_yearly_realized_amount` sums realized P&L in range or returns 0.0."""
    conn = sqlite3.connect(":memory:")
    try:
        _create_reporting_source_schema(conn)
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO sell_records (id_stk, buy_dt, sell_dt, buy_value, sell_value, sell_qty, pnl_amt, holding_days) VALUES (1, '2024-01-01', '2024-05-01', 100.0, 120.0, 1, 20.0, 121)"
        )

        assert fetch_yearly_realized_amount(
            cur, 1, "2024-04-01", "2025-03-31"
        ) == pytest.approx(20.0)
        assert fetch_yearly_realized_amount(
            cur, 1, "2025-04-01", "2026-03-31"
        ) == pytest.approx(0.0)
    finally:
        conn.close()


def test_fetch_position_cashflow_rows_applies_optional_date_filters():
    """Verify `fetch_position_cashflow_rows` filters BUY/SELL cashflows by date range."""
    conn = sqlite3.connect(":memory:")
    try:
        _create_reporting_source_schema(conn)
        cur = conn.cursor()
        cur.executemany(
            "INSERT INTO transactions (id_stk, cont_no, trd_dt, trade_type_trd, qty_trd, net_amt_trd) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (1, "C1", "2024-04-10", "BUY", 1, 100.0),
                (1, "C2", "2024-06-10", "SELL", 1, 130.0),
                (1, "C3", "2025-04-10", "BUY", 1, 140.0),
            ],
        )

        purchases, sells = fetch_position_cashflow_rows(
            cur,
            1,
            "2024-04-01",
            "2025-03-31",
        )

        assert purchases == [("2024-04-10", 100.0)]
        assert sells == [("2024-06-10", 130.0)]
    finally:
        conn.close()


def test_xnpv_rejects_mismatched_cashflow_lengths():
    """Verify `xnpv` raises `ValueError` when cashflow and date lengths differ."""
    with pytest.raises(ValueError):
        xnpv(0.1, [-100.0, 110.0], [date(2024, 1, 1)])


def test_xirr_returns_expected_rate_for_simple_cashflow():
    """Verify `xirr` computes the expected annualized return for a one-year cashflow."""
    result = xirr(
        [-1000.0, 1100.0],
        [date(2024, 1, 1), date(2025, 1, 1)],
    )

    assert result == pytest.approx(0.0997135859)


def test_build_xirr_cashflows_includes_live_position_when_requested():
    """Verify `build_xirr_cashflows` appends current holding valuation when requested."""
    amounts, dates = build_xirr_cashflows(
        purchase_rows=[("2024-01-01", 1000.0)],
        sell_rows=[("2024-06-01", 200.0)],
        current_qty=5,
        current_price=100.0,
        include_live_position=True,
        valuation_date=date(2024, 12, 31),
    )

    assert amounts == [-1000.0, 200.0, 500.0]
    assert dates == [
        date(2024, 1, 1),
        date(2024, 6, 1),
        date(2024, 12, 31),
    ]


def test_compute_position_xirr_returns_none_without_mixed_cashflows():
    """Verify `compute_position_xirr` returns `None` when cashflows lack opposite signs."""
    assert (
        compute_position_xirr(
            purchase_rows=[("2024-01-01", 1000.0)],
            sell_rows=[],
            include_live_position=False,
        )
        is None
    )


def test_compute_position_xirr_uses_live_position_for_open_holding():
    """Verify `compute_position_xirr` uses live position value for open buy-only holdings."""
    result = compute_position_xirr(
        purchase_rows=[("2024-01-01", 1000.0)],
        sell_rows=[],
        current_qty=10,
        current_price=110.0,
        include_live_position=True,
        valuation_date=date(2025, 1, 1),
    )

    assert result == pytest.approx(0.0997135859)


def test_format_dividend_value_with_yield_handles_unavailable_metrics():
    """Verify `format_dividend_value_with_yield` renders `'unavailable'` for None/inf metrics."""
    assert format_dividend_value_with_yield(1250.0, None, float("inf")) == (
        "₹1,250.00 | Return unavailable | Annualized unavailable"
    )


def test_format_dividend_value_with_yield_formats_both_metrics():
    """Verify `format_dividend_value_with_yield` formats return and annualized yield percentages."""
    assert format_dividend_value_with_yield(1250.0, 3.456, 6.789) == (
        "₹1,250.00 | Ret 3.46% | Ann 6.79% p.a."
    )


def test_build_portfolio_summary_aggregates_realized_tax_and_opportunity():
    """Verify `build_portfolio_summary` aggregates FY investment, P&L, PAT, dividends, and opportunity."""
    summary = build_portfolio_summary(
        sell_rows=[
            ("2024-06-10", "2023-05-01", 200.0, 10, 1000.0, 1),
            ("2024-11-10", "2024-08-01", -50.0, 5, 450.0, 2),
        ],
        investment_rows=[("2024-04-05", 300.0), ("2023-02-01", 999.0)],
        dividend_rows=[("2024-08-01", 40.0), ("1900-01-01", 99.0)],
        stock_prices={1: 120.0, 2: 80.0},
        capital_gains_tax_rates=lambda _date: (0.15, 0.1),
    )

    assert summary == {
        "FY 2024-25": {
            "inv": pytest.approx(300.0),
            "pnl": pytest.approx(150.0),
            "pat": pytest.approx(130.0),
            "div": pytest.approx(40.0),
            "miss_profit": pytest.approx(200.0),
            "save_loss": pytest.approx(50.0),
        }
    }


def test_build_portfolio_summary_preserves_realized_year_gate():
    """Verify `build_portfolio_summary` omits FYs with no realized sell events."""
    summary = build_portfolio_summary(
        sell_rows=[],
        investment_rows=[("2024-04-05", 300.0)],
        dividend_rows=[("2024-08-01", 40.0)],
        stock_prices={},
        capital_gains_tax_rates=lambda _date: (0.15, 0.1),
    )

    assert summary == {}


def test_fetch_master_query_helpers_respect_date_filters():
    """Verify master ledger, dividend, split, and bonus queries respect FY date filters."""
    conn = sqlite3.connect(":memory:")
    try:
        _create_reporting_source_schema(conn)
        cur = conn.cursor()
        cur.executemany(
            "INSERT INTO stocks (id_stk, short_name, ticker) VALUES (?, ?, ?)",
            [(1, "AAA", "AAA.NS"), (2, "BBB", "")],
        )
        cur.executemany(
            "INSERT INTO transactions (id_trd, id_stk, cont_no, trd_dt, trade_type_trd, qty_trd, net_amt_trd) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 1, "C1", "2024-05-01", "BUY", 10, 1000.0),
                (2, 2, "C2", "2023-05-01", "SELL", 4, 500.0),
            ],
        )
        cur.executemany(
            "INSERT INTO dividends (id_div, id_stk, record_dt, credit_dt, div_type, entitled_qty, per_share_amt, gross_amt, net_amt, tds_amt) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    1,
                    1,
                    "2024-05-10",
                    "2024-05-20",
                    "FINAL",
                    10,
                    5.0,
                    50.0,
                    45.0,
                    5.0,
                ),
                (
                    2,
                    2,
                    "2023-05-10",
                    "2023-05-20",
                    "FINAL",
                    4,
                    4.5,
                    20.0,
                    18.0,
                    2.0,
                ),
            ],
        )
        cur.executemany(
            "INSERT INTO splits (id_split, id_stk, ex_dt, old_fv, new_fv) VALUES (?, ?, ?, ?, ?)",
            [(1, 1, "2024-06-01", 10.0, 5.0), (2, 2, "2023-06-01", 10.0, 2.0)],
        )
        cur.executemany(
            "INSERT INTO bonus_issues (id_bonus, id_stk, ex_dt, ratio_old, ratio_new) VALUES (?, ?, ?, ?, ?)",
            [(1, 1, "2024-07-01", 1, 1), (2, 2, "2023-07-01", 2, 1)],
        )
        conn.commit()

        assert fetch_master_ledger_rows(cur, "2024-04-01", "2025-03-31") == [
            ("C1", "AAA.NS", "2024-05-01", "BUY", 10, None, 1000.0)
        ]
        assert fetch_master_dividend_source_rows(
            cur, "2024-04-01", "2025-03-31"
        ) == [
            (
                "AAA.NS",
                1,
                "2024-05-10",
                "2024-05-20",
                "FINAL",
                10,
                5.0,
                50.0,
                45.0,
                5.0,
            )
        ]
        assert fetch_master_split_rows(cur, "2024-04-01", "2025-03-31") == [
            ("AAA.NS", "2024-06-01", 10.0, 5.0)
        ]
        assert fetch_master_bonus_rows(cur, "2024-04-01", "2025-03-31") == [
            ("AAA.NS", "2024-07-01", 1, 1)
        ]
    finally:
        conn.close()


def test_fetch_detail_query_helpers_return_stock_scoped_rows():
    """Verify detail ledger, dividend, split, and bonus queries filter by `id_stk` and dates."""
    conn = sqlite3.connect(":memory:")
    try:
        _create_reporting_source_schema(conn)
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO stocks (id_stk, short_name, ticker) VALUES (1, 'AAA', '')"
        )
        cur.execute(
            "INSERT INTO contracts (cont_no, settle_dt) VALUES ('C1', '2024-05-03')"
        )
        cur.execute(
            "INSERT INTO transactions (id_trd, id_stk, cont_no, trd_dt, trade_type_trd, qty_trd, net_amt_trd) VALUES (1, 1, 'C1', '2024-05-01', 'BUY', 10, 1000.0)"
        )
        cur.execute(
            "INSERT INTO dividends (id_div, id_stk, record_dt, credit_dt, div_type, entitled_qty, gross_amt, net_amt, tds_amt) VALUES (1, 1, '2024-05-10', '2024-05-20', 'FINAL', 10, 50.0, 45.0, 5.0)"
        )
        cur.execute(
            "INSERT INTO splits (id_split, id_stk, ex_dt, old_fv, new_fv) VALUES (1, 1, '2024-06-01', 10.0, 5.0)"
        )
        cur.execute(
            "INSERT INTO bonus_issues (id_bonus, id_stk, ex_dt, ratio_old, ratio_new) VALUES (1, 1, '2024-07-01', 1, 1)"
        )
        conn.commit()

        assert fetch_detail_ledger_rows(
            cur, 1, "2024-04-01", "2025-03-31"
        ) == [("2024-05-03", "BUY", 10, 1000.0)]
        assert fetch_detail_dividend_source_rows(
            cur, 1, "2024-04-01", "2025-03-31"
        ) == [("2024-05-10", "2024-05-20", "FINAL", 10, 50.0, 45.0, 5.0)]
        assert fetch_detail_split_rows(cur, 1, "2024-04-01", "2025-03-31") == [
            ("2024-06-01", 10.0, 5.0)
        ]
        assert fetch_detail_bonus_rows(cur, 1, "2024-04-01", "2025-03-31") == [
            ("2024-07-01", 1, 1)
        ]
    finally:
        conn.close()


def test_fetch_realized_detail_rows_respects_date_filter():
    """Verify `fetch_realized_detail_rows` returns realized sells within the date window."""
    conn = sqlite3.connect(":memory:")
    try:
        _create_reporting_source_schema(conn)
        cur = conn.cursor()
        cur.executemany(
            "INSERT INTO sell_records (id_sell, id_stk, buy_dt, sell_dt, buy_value, sell_value, sell_qty, pnl_amt, holding_days) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    1,
                    1,
                    "2024-01-01",
                    "2024-05-01",
                    1000.0,
                    1200.0,
                    10,
                    200.0,
                    121,
                ),
                (
                    2,
                    1,
                    "2023-01-01",
                    "2023-05-01",
                    500.0,
                    600.0,
                    5,
                    100.0,
                    120,
                ),
            ],
        )
        conn.commit()

        assert fetch_realized_detail_rows(
            cur, 1, "2024-04-01", "2025-03-31"
        ) == [(1000.0, 121, 200.0, 10, 1200.0, "2024-05-01")]
    finally:
        conn.close()


def test_fetch_detail_investment_summary_supports_yearly_and_all_time():
    """Verify `fetch_detail_investment_summary` computes yearly and all-time totals."""
    conn = sqlite3.connect(":memory:")
    try:
        _create_reporting_source_schema(conn)
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO stocks (id_stk, short_name, ticker, total_investment_amt, disinvestment_amt) VALUES (1, 'AAA', '', 1500.0, 400.0)"
        )
        cur.executemany(
            "INSERT INTO transactions (id_trd, id_stk, cont_no, trd_dt, trade_type_trd, qty_trd, net_amt_trd) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 1, "C1", "2024-05-01", "BUY", 10, 1000.0),
                (2, 1, "C2", "2023-05-01", "BUY", 5, 500.0),
            ],
        )
        cur.executemany(
            "INSERT INTO sell_records (id_sell, id_stk, buy_dt, sell_dt, buy_value, sell_value, sell_qty, pnl_amt, holding_days) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    1,
                    1,
                    "2024-01-01",
                    "2024-05-01",
                    600.0,
                    800.0,
                    6,
                    200.0,
                    121,
                ),
            ],
        )
        conn.commit()

        assert fetch_detail_investment_summary(
            cur, 1, "2024-04-01", "2025-03-31"
        ) == (1000.0, 600.0)
        assert fetch_detail_investment_summary(cur, 1) == (1500.0, 400.0)
    finally:
        conn.close()


def test_fetch_detail_timeline_rows_and_corp_action_presence():
    """Verify `fetch_detail_timeline_rows` and `has_corporate_action_history` queries."""
    conn = sqlite3.connect(":memory:")
    try:
        _create_reporting_source_schema(conn)
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO contracts (cont_no, settle_dt) VALUES ('C1', '2024-05-03')"
        )
        cur.execute(
            "INSERT INTO transactions (id_trd, id_stk, cont_no, trd_dt, trade_type_trd, qty_trd, net_amt_trd) VALUES (1, 1, 'C1', '2024-05-01', 'BUY', 10, 1000.0)"
        )
        cur.execute(
            "INSERT INTO bonus_issues (id_bonus, id_stk, ex_dt, ratio_old, ratio_new) VALUES (1, 1, '2024-07-01', 1, 1)"
        )
        conn.commit()

        assert fetch_detail_timeline_rows(cur, 1) == [
            ("2024-05-03", "BUY", 10, 1000.0)
        ]
        assert has_corporate_action_history(cur, 1) is True
        assert has_corporate_action_history(cur, 2) is False
    finally:
        conn.close()


def test_fetch_holding_bounds_returns_none_without_transactions():
    """Verify `fetch_holding_bounds` returns `None` when a stock has no transactions."""
    conn = sqlite3.connect(":memory:")
    try:
        _create_reporting_source_schema(conn)
        cur = conn.cursor()
        assert fetch_holding_bounds(cur, 1) is None
    finally:
        conn.close()


def test_fetch_holding_bounds_returns_min_and_max_dates():
    """Verify `fetch_holding_bounds` returns the earliest and latest trade dates."""
    conn = sqlite3.connect(":memory:")
    try:
        _create_reporting_source_schema(conn)
        cur = conn.cursor()
        cur.executemany(
            "INSERT INTO transactions (id_trd, id_stk, cont_no, trd_dt, trade_type_trd, qty_trd, net_amt_trd) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 1, "C1", "2024-05-01", "BUY", 10, 1000.0),
                (2, 1, "C2", "2024-06-01", "SELL", 2, 250.0),
            ],
        )
        conn.commit()

        assert fetch_holding_bounds(cur, 1) == ("2024-05-01", "2024-06-01")
    finally:
        conn.close()


def test_resolve_action_window_applies_filters_and_open_position_now():
    """Verify `resolve_action_window` clamps the holding interval to optional filter bounds."""
    result = resolve_action_window(
        "2024-05-01",
        "2024-06-01",
        current_qty=5,
        filter_start=datetime(2024, 5, 15),
        filter_end=datetime(2024, 5, 20),
        now=datetime(2024, 7, 1),
    )

    assert result == (datetime(2024, 5, 15), datetime(2024, 5, 20))


def test_resolve_action_window_returns_none_for_disjoint_range():
    """Verify `resolve_action_window` returns `None` when filter bounds do not overlap."""
    assert (
        resolve_action_window(
            "2024-05-01",
            "2024-06-01",
            current_qty=0,
            filter_start=datetime(2024, 7, 1),
            filter_end=datetime(2024, 7, 2),
        )
        is None
    )


def test_build_pooled_cost_reality_summary_calculates_pooled_metrics():
    """Verify `build_pooled_cost_reality_summary` computes pooled avg cost and P&L metrics."""
    result = build_pooled_cost_reality_summary(
        [
            ("2024-01-01", "BUY", 10, 1000.0),
            ("2024-02-01", "BUY", 10, 1200.0),
            ("2024-03-01", "SELL", 5, 700.0),
        ],
        current_price=150.0,
    )

    assert result["qty"] == pytest.approx(15.0)
    assert result["invested"] == pytest.approx(1650.0)
    assert result["disinvested"] == pytest.approx(550.0)
    assert result["realized_pnl"] == pytest.approx(150.0)
    assert result["unrealized_pnl"] == pytest.approx(600.0)
    assert result["total_pnl"] == pytest.approx(750.0)
    assert result["avg_price"] == pytest.approx(110.0)
    assert result["sells"][0]["days"] == 60


def test_build_online_corp_action_rows_formats_master_rows_and_dedupes():
    """Verify `build_online_corp_action_rows` formats master rows and skips existing keys."""
    rows, updated_keys = build_online_corp_action_rows(
        [
            ("20-05-2024", 45.0, 0.0),
            ("01-06-2024", 0.0, 2.0),
        ],
        {("20-05-2024", "AAA.NS", "Dividend")},
        display_name="AAA.NS",
    )

    assert rows == [
        (
            "AAA.NS",
            "01-06-2024",
            "Stock Split",
            "Ratio 2.0",
            "Yahoo! Finance",
        )
    ]
    assert ("20-05-2024", "AAA.NS", "Dividend") in updated_keys
    assert ("01-06-2024", "AAA.NS", "Stock Split") in updated_keys


def test_build_online_corp_action_rows_formats_detail_rows():
    """Verify `build_online_corp_action_rows` formats detail-view dividend and split rows."""
    rows, updated_keys = build_online_corp_action_rows(
        [("20-05-2024", 45.0, 3.0)],
        set(),
    )

    assert rows == [
        ("20-05-2024", "Dividend", "₹45.00", "Yahoo! Finance"),
        ("20-05-2024", "Stock Split", "Ratio 3.0", "Yahoo! Finance"),
    ]
    assert ("20-05-2024", "Dividend") in updated_keys
    assert ("20-05-2024", "Stock Split") in updated_keys


def test_build_online_action_entries_normalizes_iterrows_data():
    """Verify `build_online_action_entries` extracts and date-formats dividend/split tuples."""
    rows = build_online_action_entries(
        [
            ("2024-05-20", {"Dividends": 45.0, "Stock Splits": 0.0}),
            ("2024-06-01", {"Dividends": 0.0, "Stock Splits": 2.0}),
        ],
        date_formatter=lambda value: f"fmt:{value}",
    )

    assert rows == [
        ("fmt:2024-05-20", 45.0, 0.0),
        ("fmt:2024-06-01", 0.0, 2.0),
    ]


def test_build_master_existing_action_keys_normalizes_master_records():
    """Verify `build_master_existing_action_keys` normalizes master corporate action tuples."""
    result = build_master_existing_action_keys(
        [
            ("2024-05-20", "AAA.NS", "Dividend (FINAL)", "₹45.00", "₹5.00"),
            ("2024-06-01", "AAA.NS", "Stock Split", "Ratio 2.0", "-"),
        ],
        date_formatter=lambda value: f"fmt:{value}",
    )

    assert result == {
        ("fmt:2024-05-20", "AAA.NS", "Dividend"),
        ("fmt:2024-06-01", "AAA.NS", "Stock Split"),
    }


def test_build_detail_existing_action_keys_normalizes_detail_records():
    """Verify `build_detail_existing_action_keys` normalizes detail corporate action dicts."""
    result = build_detail_existing_action_keys(
        [
            {
                "date": "2024-05-20",
                "nature": "Dividend (FINAL)",
                "val": "₹45.00",
                "tds": "₹5.00",
            },
            {
                "date": "2024-06-01",
                "nature": "Stock Split",
                "val": "Ratio 2.0",
                "tds": "-",
            },
        ],
        date_formatter=lambda value: f"fmt:{value}",
    )

    assert result == {
        ("fmt:2024-05-20", "Dividend"),
        ("fmt:2024-06-01", "Stock Split"),
    }


def test_build_detail_ledger_display_rows_tracks_running_balances():
    """Verify `build_detail_ledger_display_rows` computes running quantity, cost, and average."""
    rows = build_detail_ledger_display_rows(
        [
            ("2024-05-03", "BUY", 10, 1000.0),
            ("2024-05-10", "BUY", 5, 600.0),
            ("2024-05-20", "SELL", 6, 900.0),
            ("2024-05-30", "SELL", 9, 1400.0),
        ]
    )

    assert rows == [
        (
            "2024-05-03",
            0,
            "+10",
            10,
            pytest.approx(1000.0),
            pytest.approx(100.0),
        ),
        (
            "2024-05-10",
            10,
            "+5",
            15,
            pytest.approx(1600.0),
            pytest.approx(106.6666666667),
        ),
        (
            "2024-05-20",
            15,
            "-6",
            9,
            pytest.approx(960.0),
            pytest.approx(106.6666666667),
        ),
        ("2024-05-30", 9, "-9", 0, pytest.approx(0.0), pytest.approx(0.0)),
    ]


def test_build_master_ledger_display_rows_formats_action_and_date():
    """Verify `build_master_ledger_display_rows` formats Credit/Debit labels, prices, and dates."""
    rows = build_master_ledger_display_rows(
        [
            ("C1", "AAA.NS", "2024-05-03", "BUY", 10, 100.0, 1000.0),
            ("C2", "AAA.NS", "2024-05-20", "SELL", 4, None, None),
        ],
        date_formatter=lambda value: f"fmt:{value}",
    )

    assert rows == [
        (
            "C1",
            "AAA.NS",
            "fmt:2024-05-03",
            "BUY",
            "Credit",
            "10",
            "\u20b9100.00",
            "\u20b91,000.00",
        ),
        ("C2", "AAA.NS", "fmt:2024-05-20", "SELL", "Debit", "4", "-", "-"),
    ]


def test_build_master_corp_tree_rows_formats_dates_for_tree():
    """Verify `build_master_corp_tree_rows` formats master corporate action rows for Treeview."""
    rows = build_master_corp_tree_rows(
        [
            ("2024-05-20", "AAA.NS", "Dividend", "₹45.00", "₹5.00"),
            ("2024-06-01", "AAA.NS", "Stock Split", "Ratio 2.0", "-"),
        ],
        date_formatter=lambda value: f"fmt:{value}",
    )

    assert rows == [
        ("AAA.NS", "fmt:2024-05-20", "Dividend", "₹45.00", "₹5.00"),
        ("AAA.NS", "fmt:2024-06-01", "Stock Split", "Ratio 2.0", "-"),
    ]


def test_build_master_dividend_tree_rows_returns_summary_and_details():
    """Verify `build_master_dividend_tree_rows` builds TOTAL summary and detail rows."""
    result = build_master_dividend_tree_rows(
        {
            "dividend_records": [
                ("AAA.NS", "20-05-2024", "10", "₹4.50", "₹1,000.00", "₹45.00", "5.00%", "7.50%")
            ],
            "total_entitled_qty": 10.0,
            "total_invested_amount": 1000.0,
            "total_net_amount": 45.0,
        }
    )

    assert result == {
        "summary_row": (
            "TOTAL",
            "-",
            "10",
            "-",
            "₹1,000.00",
            "₹45.00",
            "-",
            "-",
        ),
        "detail_rows": [
            ("AAA.NS", "20-05-2024", "10", "₹4.50", "₹1,000.00", "₹45.00", "5.00%", "7.50%")
        ],
    }


def test_build_master_dividend_tree_rows_omits_summary_without_detail_rows():
    """Verify `build_master_dividend_tree_rows` returns `summary_row=None` when empty."""
    result = build_master_dividend_tree_rows(
        {
            "dividend_records": [],
            "total_entitled_qty": 0.0,
            "total_invested_amount": 0.0,
            "total_net_amount": 0.0,
        }
    )

    assert result == {"summary_row": None, "detail_rows": []}


def test_build_detail_ledger_tree_rows_formats_detail_tree_values():
    """Verify `build_detail_ledger_tree_rows` formats detail ledger tuples for Treeview."""
    rows = build_detail_ledger_tree_rows(
        [
            ("2024-05-03", 0, "+10", 10, 1000.0, 100.0),
            ("2024-05-20", 10, "-4", 6, 600.0, 100.0),
        ],
        date_formatter=lambda value: f"fmt:{value}",
    )

    assert rows == [
        ("fmt:2024-05-03", "0", "+10", "10", "1,000.00", "100.00"),
        ("fmt:2024-05-20", "10", "-4", "6", "600.00", "100.00"),
    ]


def test_build_detail_corp_tree_rows_formats_dates_for_tree():
    """Verify `build_detail_corp_tree_rows` formats detail corporate action dicts for Treeview."""
    rows = build_detail_corp_tree_rows(
        [
            {
                "date": "2024-05-20",
                "nature": "Dividend (FINAL)",
                "val": "₹45.00",
                "tds": "₹5.00",
            }
        ],
        date_formatter=lambda value: f"fmt:{value}",
    )

    assert rows == [("fmt:2024-05-20", "Dividend (FINAL)", "₹45.00", "₹5.00")]


def test_build_detail_dividend_tree_rows_returns_summary_and_details():
    """Verify `build_detail_dividend_tree_rows` builds TOTAL summary and detail rows."""
    result = build_detail_dividend_tree_rows(
        {
            "dividend_records": [
                (
                    "AAA.NS",
                    "10",
                    "₹1,000.00",
                    "₹45.00",
                    "5.00%",
                    "7.50%",
                    "110.0",
                )
            ],
            "total_entitled_qty": 10.0,
            "total_invested_amount": 1000.0,
            "total_net_amount": 45.0,
        }
    )

    assert result == {
        "summary_row": (
            "TOTAL",
            "10",
            "₹1,000.00",
            "₹45.00",
            "-",
            "-",
            "-",
        ),
        "detail_rows": [
            (
                "AAA.NS",
                "10",
                "₹1,000.00",
                "₹45.00",
                "5.00%",
                "7.50%",
                "110.0",
            )
        ],
    }


def test_build_detail_dividend_tree_rows_omits_summary_without_rows():
    """Verify `build_detail_dividend_tree_rows` returns `summary_row=None` when empty."""
    result = build_detail_dividend_tree_rows(
        {
            "dividend_records": [],
            "total_entitled_qty": 0.0,
            "total_invested_amount": 0.0,
            "total_net_amount": 0.0,
        }
    )

    assert result == {"summary_row": None, "detail_rows": []}


def test_build_detail_position_overview_fragments_formats_comparison_block():
    """Verify `build_detail_position_overview_fragments` renders IT vs Reality comparison lines."""
    fragments = build_detail_position_overview_fragments(
        total_investment=1000.0,
        disinvestment_amount=250.0,
        current_invested_amount=750.0,
        buy_qty=10.0,
        sell_qty=4.0,
        current_qty=6.0,
        avg_price=125.0,
        current_price=150.0,
        reality_summary={
            "disinvested": 200.0,
            "invested": 800.0,
            "qty": 6.0,
            "avg_price": 133.3333,
        },
    )

    assert fragments[0][1] == "subheader"
    assert "Income Tax (IT)" in fragments[0][0]
    assert "Reality (Pooled)" in fragments[0][0]
    assert any(
        text
        == "  Total Bought Quantity:                       10  |                10\n"
        and tag == "normal"
        for text, tag in fragments
    )
    assert any(
        text
        == "  Current Quantity:                             6  |                 6\n"
        and tag == "normal"
        for text, tag in fragments
    )
    assert any(
        text == "          133.33\n" and tag == "positive"
        for text, tag in fragments
    )


def test_build_detail_position_overview_fragments_omits_price_lines_for_empty_position():
    """Verify `build_detail_position_overview_fragments` omits avg/CMP lines when qty is 0."""
    fragments = build_detail_position_overview_fragments(
        total_investment=1000.0,
        disinvestment_amount=1000.0,
        current_invested_amount=0.0,
        buy_qty=10.0,
        sell_qty=10.0,
        current_qty=0.0,
        avg_price=0.0,
        current_price=150.0,
        reality_summary={
            "disinvested": 1000.0,
            "invested": 0.0,
            "qty": 0.0,
            "avg_price": 0.0,
        },
    )

    assert not any(
        "Average Price per Share:" in text
        or "Current Market Price (CMP):" in text
        for text, _tag in fragments
    )


def test_compute_intraday_vwap_analysis_returns_series_and_summary():
    """Verify `compute_intraday_vwap_analysis` computes cumulative VWAP and current metrics."""
    result = compute_intraday_vwap_analysis(
        [
            (110.0, 90.0, 100.0, 10.0),
            (130.0, 110.0, 120.0, 30.0),
        ]
    )

    assert result is not None
    assert result["vwap_values"][0] == pytest.approx(100.0)
    assert result["vwap_values"][1] == pytest.approx(115.0)
    assert result["current_price"] == pytest.approx(120.0)
    assert result["current_vwap"] == pytest.approx(115.0)


def test_assemble_detail_tree_data_gathers_and_formats_all_stock_details():
    """Verify `assemble_detail_tree_data` compiles ledger, dividend, corp action, and P&L data."""
    conn = sqlite3.connect(":memory:")
    try:
        _create_reporting_source_schema(conn)
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO stocks (id_stk, short_name, ticker) VALUES (1, 'AAA', '')"
        )
        cur.execute(
            "INSERT INTO contracts (cont_no, settle_dt) VALUES ('C1', '2024-05-03')"
        )
        cur.execute(
            "INSERT INTO transactions (id_trd, id_stk, cont_no, trd_dt, trade_type_trd, qty_trd, net_amt_trd) VALUES (1, 1, 'C1', '2024-05-01', 'BUY', 10, 1000.0)"
        )
        cur.execute(
            "INSERT INTO dividends (id_div, id_stk, record_dt, credit_dt, div_type, entitled_qty, gross_amt, net_amt, tds_amt) VALUES (1, 1, '2024-05-10', '2024-05-20', 'FINAL', 10, 50.0, 45.0, 5.0)"
        )
        cur.execute(
            "INSERT INTO splits (id_split, id_stk, ex_dt, old_fv, new_fv) VALUES (1, 1, '2024-06-01', 10.0, 5.0)"
        )
        cur.execute(
            "INSERT INTO bonus_issues (id_bonus, id_stk, ex_dt, ratio_old, ratio_new) VALUES (1, 1, '2024-07-01', 1, 1)"
        )
        cur.execute(
            "INSERT INTO sell_records (id_sell, id_stk, buy_dt, sell_dt, buy_value, sell_value, sell_qty, pnl_amt, holding_days) VALUES (1, 1, '2024-01-01', '2024-05-01', 100.0, 120.0, 1, 20.0, 121)"
        )
        conn.commit()

        result = assemble_detail_tree_data(
            cur,
            1,
            "AAA Inc",
            150.0,
            capital_gains_tax_rates=lambda _d: (0.15, 0.10),
            dividend_metric_resolver=lambda *args: (5.0, 10.0, 180),
        )

        assert result["ledger_tree_rows"] == [
            ("2024-05-03", "0", "+10", "10", "1,000.00", "100.00")
        ]
        assert result["dividend_tree_rows_data"]["detail_rows"] == [
            (
                "AAA Inc",
                "10",
                "₹1,000.00",
                "₹45.00",
                "5.00%",
                "10.00%",
                "180.0",
            )
        ]
        assert result["corp_tree_rows"] == [
            (
                "2024-05-20",
                "Dividend (FINAL)",
                "₹45.00 | Ret 5.00% | Ann 10.00% p.a.",
                "₹5.00",
            ),
            ("2024-06-01", "Stock Split", "Ratio 10.0:5.0", "-"),
            ("2024-07-01", "Bonus Issue", "Ratio 1 for 1", "-"),
        ]
        assert len(result["realized_rows"]) == 1
        assert result["realized_rows"][0]["pnl"] == 20.0
        assert result["realized_rows"][0]["pat"] == 17.0
        assert result["reality_summary"]["qty"] == 10.0
    finally:
        conn.close()


def test_compute_intraday_vwap_analysis_returns_none_for_empty_input():
    """Verify `compute_intraday_vwap_analysis` returns `None` on empty OHLCV bars."""
    assert compute_intraday_vwap_analysis([]) is None


def test_compute_intraday_price_bounds_adds_one_percent_padding():
    """Verify `compute_intraday_price_bounds` pads min/max prices by 1%."""
    result = compute_intraday_price_bounds(
        [100.0, 120.0],
        [105.0, 115.0],
        current_price=120.0,
    )

    assert result == (98.8, 121.2)


def test_resolve_intraday_chart_window_uses_market_hours():
    """Verify `resolve_intraday_chart_window` returns 09:15 to 15:30 for the bar's date."""
    start_time, end_time = resolve_intraday_chart_window(
        [datetime(2024, 5, 20, 10, 5)]
    )

    assert start_time == datetime(2024, 5, 20, 9, 15)
    assert end_time == datetime(2024, 5, 20, 15, 30)


def test_resolve_intraday_chart_window_returns_none_for_empty_values():
    """Verify `resolve_intraday_chart_window` returns `None` when given no timestamps."""
    assert resolve_intraday_chart_window([]) is None


def test_build_intraday_analysis_lines_formats_summary_and_guide():
    """Verify `build_intraday_analysis_lines` formats price, VWAP, trend, and legend guide."""
    lines = build_intraday_analysis_lines(
        current_price=120.0,
        current_vwap=115.0,
        trend="BULLISH 🟢",
        delta_pct=4.35,
    )

    assert lines[0] == "Current Price : ₹120.00\n"
    assert lines[1] == "Intraday VWAP : ₹115.00\n"
    assert "Trend Status  : BULLISH 🟢 (Delta: +4.35%)" in lines[2]
    assert any("CHART LEGEND & ANALYSIS GUIDE" in line for line in lines)


def test_build_current_holdings_row_formats_values_and_profit_tag():
    """Verify `build_current_holdings_row` formats holding row strings and `'profit'` tag."""
    result = build_current_holdings_row(
        {
            "ticker": "AAA.NS",
            "qty": 10,
            "price": 120.0,
            "unrealized": 200.0,
            "realized": 50.0,
        },
        avg_price=100.0,
        cost=1000.0,
    )

    assert result == {
        "values": (
            "AAA.NS",
            10,
            "100.00 (₹100.00)",
            "1,000.00 (₹1,000.00)",
            "120.00",
            "200.00 (+20.00%) [₹200.00 (+20.00%)]",
            "50.00",
        ),
        "tag": "profit",
    }


def test_build_current_holdings_header_values_formats_strings_and_color():
    """Verify `build_current_holdings_header_values` formats totals and profit/loss colors."""
    result = build_current_holdings_header_values(
        total_invested=1000.0,
        total_value=1250.0,
        total_unrealized=250.0,
        total_realized=75.0,
        total_invested_ex_stt=1000.0,
    )
    assert result == {
        "invested": "Current Cost Basis: ₹1,000.00 (₹1,000.00)",
        "value": "Live Market Value: ₹1,250.00",
        "unrealized": "Unrealized Gain/Loss: ₹250.00 (+25.00%) [₹250.00 (+25.00%)]",
        "unrealized_color": "#00ff00",
        "realized": "Realized Gain/Loss: ₹75.00",
    }

    # Test negative unrealized produces bright red (#ff4444)
    result_neg = build_current_holdings_header_values(
        total_invested=1000.0,
        total_value=800.0,
        total_unrealized=-200.0,
        total_realized=0.0,
        total_invested_ex_stt=1000.0,
    )
    assert result_neg["unrealized_color"] == "#ff4444"


def test_build_summary_tree_rows_formats_years_and_all_years_totals():
    """Verify `build_summary_tree_rows` formats yearly rows and `ALL YEARS` totals."""
    result = build_summary_tree_rows(
        {
            "FY 2024-25": {
                "inv": 1000.0,
                "pnl": 100.0,
                "pat": 80.0,
                "div": 20.0,
                "miss_profit": 5.0,
                "save_loss": 0.0,
            },
            "FY 2023-24": {
                "inv": 500.0,
                "pnl": 50.0,
                "pat": 40.0,
                "div": 10.0,
                "miss_profit": 0.0,
                "save_loss": 3.0,
            },
        }
    )

    assert result["yearly_rows"][0][0] == "FY 2024-25"
    assert result["summary_row"] == (
        "ALL YEARS",
        "1,500.00",
        "150.00",
        "120.00",
        "30.00",
        "150.00",
        "5.00",
        "3.00",
    )


def test_build_capital_stats_tree_rows_formats_summary_and_sorted_years():
    """Verify `build_capital_stats_tree_rows` formats `ALL YEARS` and sorted FY rows."""
    result = build_capital_stats_tree_rows(
        {
            "overall": {
                "total_investment": 1500.0,
                "total_disinvestment": 600.0,
                "max_invested": 900.0,
                "min_invested": 100.0,
                "largest_investment": 700.0,
                "largest_disinvestment": 300.0,
            },
            "yearly": {
                "FY 2023-24": {
                    "total_investment": 500.0,
                    "total_disinvestment": 200.0,
                    "max_invested": 300.0,
                    "min_invested": 50.0,
                    "largest_investment": 250.0,
                    "largest_disinvestment": 120.0,
                },
                "FY 2024-25": {
                    "total_investment": 1000.0,
                    "total_disinvestment": 400.0,
                    "max_invested": 600.0,
                    "min_invested": 100.0,
                    "largest_investment": 450.0,
                    "largest_disinvestment": 180.0,
                },
            },
        },
        financial_year_sort_key=lambda label: label,
    )

    assert result["summary_row"] == (
        "ALL YEARS",
        "1,500.00",
        "600.00",
        "900.00",
        "100.00",
        "700.00",
        "300.00",
    )
    assert result["yearly_rows"][0][0] == "FY 2024-25"


def test_build_stock_tree_initial_row_formats_fetching_state():
    """Verify `build_stock_tree_initial_row` displays `'Fetching...'` and `'Calculating...'`."""
    result = build_stock_tree_initial_row(
        display_name="AAA.NS",
        realized=125.0,
        is_yearly=False,
        current_qty=10,
    )

    assert result == (
        "AAA.NS",
        "125.00",
        "Fetching...",
        "125.00",
        "Calculating...",
    )


def test_build_stock_tree_update_row_formats_unrealized_and_xirr():
    """Verify `build_stock_tree_update_row` formats realized, unrealized, total, and XIRR."""
    result = build_stock_tree_update_row(
        display_name="AAA.NS",
        realized=125.0,
        total=300.0,
        unrealized=175.0,
        xirr_rate=0.1234,
        show_unrealized=True,
    )

    assert result == (
        "AAA.NS",
        "125.00",
        "175.00",
        "300.00",
        "12.34%",
    )


def test_build_grand_summary_row_formats_with_and_without_unrealized():
    """Verify `build_grand_summary_row` handles omitted and provided unrealized totals."""
    assert build_grand_summary_row(grand_realized=125.0) == (
        "🏆 GRAND SUMMARY",
        "125.00",
        "-",
        "125.00",
        "-",
    )
    assert build_grand_summary_row(
        grand_realized=125.0,
        grand_unrealized=50.0,
    ) == (
        "🏆 GRAND SUMMARY",
        "125.00",
        "50.00",
        "175.00",
        "-",
    )


def test_resolve_reporting_period_for_all_years():
    """Verify `resolve_reporting_period('All Years')` returns `(False, None, None)`."""
    assert resolve_reporting_period("All Years") == (False, None, None)


def test_resolve_reporting_period_for_financial_year():
    """Verify `resolve_reporting_period` maps an FY label to April 1 - March 31 bounds."""
    assert resolve_reporting_period("FY 2024-25") == (
        True,
        "2024-04-01",
        "2025-03-31",
    )


def test_resolve_optional_date_filters_returns_datetimes_when_present():
    """Verify `resolve_optional_date_filters` parses ISO start and end dates."""
    assert resolve_optional_date_filters("2024-04-01", "2025-03-31") == (
        datetime(2024, 4, 1),
        datetime(2025, 3, 31),
    )


def test_resolve_optional_date_filters_returns_none_for_missing_values():
    """Verify `resolve_optional_date_filters` returns `(None, None)` when unset."""
    assert resolve_optional_date_filters(None, None) == (None, None)


def test_build_detail_header_fragments_includes_live_data_for_all_years_view():
    """Verify `build_detail_header_fragments` includes live price and 52-week range when not yearly."""
    result = build_detail_header_fragments(
        {
            "short_name": "AAA",
            "company_name": "Alpha Ltd",
            "ticker": "AAA.NS",
            "price": 123.45,
            "low52": 100.0,
            "high52": 150.0,
        },
        is_yearly=False,
    )

    assert result[0] == (f"{'='*75}\n", "normal")
    assert result[1] == ("Stock: AAA (Alpha Ltd)\n", "header")
    assert result[2] == (
        "Ticker: AAA.NS | Live Price: ₹123.45\n",
        "subheader",
    )
    assert result[3] == (
        "52-Week Range: ₹100.00 - ₹150.00\n",
        "italic",
    )


def test_build_detail_header_fragments_omits_live_section_for_yearly_view():
    """Verify `build_detail_header_fragments` omits live market lines when `is_yearly=True`."""
    result = build_detail_header_fragments(
        {
            "short_name": "AAA",
            "company_name": "Alpha Ltd",
            "ticker": "AAA.NS",
            "price": 123.45,
            "low52": 100.0,
            "high52": 150.0,
        },
        is_yearly=True,
    )

    assert result == [
        (f"{'='*75}\n", "normal"),
        ("Stock: AAA (Alpha Ltd)\n", "header"),
        (f"{'='*75}\n\n", "normal"),
    ]


def test_build_summary_selection_fragments_returns_header_and_message():
    """Verify `build_summary_selection_fragments` returns prompt header and instruction text."""
    result = build_summary_selection_fragments()

    assert result[0] == ("Portfolio Summary\n\n", "header")
    assert "Select an individual stock" in result[1][0]
    assert result[1][1] == "normal"


def test_build_live_market_snapshot_handles_missing_and_invalid_values():
    """Verify `build_live_market_snapshot` safely defaults missing or None market fields."""
    result = build_live_market_snapshot(
        None,
        {"yearHigh": "150.5", "yearLow": None},
    )

    assert result == {"price": 0.0, "high52": 150.5, "low52": 0.0}


def test_build_live_market_snapshot_uses_close_price_and_defaults():
    """Verify `build_live_market_snapshot` uses close price and zeros missing 52-week highs/lows."""
    result = build_live_market_snapshot(123.45)

    assert result == {"price": 123.45, "high52": 0.0, "low52": 0.0}


def test_build_realized_pnl_rows_calculates_pat_and_opportunity():
    """Verify `build_realized_pnl_rows` computes PAT and opportunity delta from sell rows."""
    rows = build_realized_pnl_rows(
        [(1000.0, 200, 150.0, 10, 1200.0, "2024-05-01")],
        current_price=140.0,
        capital_gains_tax_rates=lambda _date: (0.15, 0.1),
    )

    assert rows == [
        {
            "cost": 1000.0,
            "qty": 10,
            "days": 200,
            "pnl": 150.0,
            "pat": pytest.approx(127.5),
            "opportunity_delta": pytest.approx(200.0),
        }
    ]


def test_build_reality_pnl_rows_handles_missing_live_price():
    """Verify `build_reality_pnl_rows` sets `opportunity_delta` to `None` when price is 0."""
    rows = build_reality_pnl_rows(
        [
            {
                "cost": 100.0,
                "qty": 2,
                "days": 10,
                "pnl": 5.0,
                "sell_value": 110.0,
            }
        ],
        current_price=0.0,
    )

    assert rows == [
        {
            "cost": 100.0,
            "qty": 2,
            "days": 10,
            "pnl": 5.0,
            "opportunity_delta": None,
        }
    ]


def test_build_detail_dividend_display_data_formats_rows_and_totals():
    """Verify `build_detail_dividend_display_data` formats corp, dividend, and total fields."""
    result = build_detail_dividend_display_data(
        [("2024-05-10", "2024-05-20", "FINAL", 10, 50.0, 45.0, 5.0)],
        display_name="AAA.NS",
        metric_resolver=lambda *_args: (5.0, 7.5, 110.0),
    )

    assert result["corp_records"] == [
        {
            "date": "2024-05-20",
            "nature": "Dividend (FINAL)",
            "val": "₹45.00 | Ret 5.00% | Ann 7.50% p.a.",
            "tds": "₹5.00",
        }
    ]
    assert result["dividend_records"] == [
        ("AAA.NS", "10", "₹1,000.00", "₹45.00", "5.00%", "7.50%", "110.0")
    ]
    assert result["total_entitled_qty"] == pytest.approx(10.0)
    assert result["total_invested_amount"] == pytest.approx(1000.0)
    assert result["total_net_amount"] == pytest.approx(45.0)


def test_build_master_dividend_display_data_formats_rows_and_totals():
    """Verify `build_master_dividend_display_data` formats master corp/dividend rows and totals."""
    result = build_master_dividend_display_data(
        [
            (
                "AAA.NS",
                1,
                "2024-05-10",
                "2024-05-20",
                "FINAL",
                10,
                4.50,
                50.0,
                45.0,
                5.0,
            )
        ],
        metric_resolver=lambda *_args: (5.0, 7.5),
    )

    assert result["corp_records"] == [
        (
            "2024-05-20",
            "AAA.NS",
            "Dividend (FINAL)",
            "₹45.00 | Ret 5.00% | Ann 7.50% p.a.",
            "₹5.00",
        )
    ]
    assert result["dividend_records"] == [
        ("AAA.NS", "20-05-2024", "10", "₹4.50", "₹1,000.00", "₹45.00", "5.00%", "7.50%")
    ]
    assert result["total_entitled_qty"] == pytest.approx(10.0)
    assert result["total_invested_amount"] == pytest.approx(1000.0)
    assert result["total_net_amount"] == pytest.approx(45.0)


def test_build_master_corp_action_records_merges_and_sorts_rows():
    """Verify `build_master_corp_action_records` merges and chronologically sorts actions."""
    result = build_master_corp_action_records(
        dividend_corp_records=[
            (
                "2024-05-20",
                "AAA.NS",
                "Dividend (FINAL)",
                "₹45.00 | Ret 5.00% | Ann 7.50% p.a.",
                "₹5.00",
            )
        ],
        split_rows=[("AAA.NS", "2024-06-01", 10.0, 5.0)],
        bonus_rows=[("AAA.NS", "2024-04-15", 1, 1)],
    )

    assert result == [
        ("2024-04-15", "AAA.NS", "Bonus Issue", "Ratio 1 for 1", "-"),
        (
            "2024-05-20",
            "AAA.NS",
            "Dividend (FINAL)",
            "₹45.00 | Ret 5.00% | Ann 7.50% p.a.",
            "₹5.00",
        ),
        ("2024-06-01", "AAA.NS", "Stock Split", "Ratio 10.0:5.0", "-"),
    ]


def test_build_detail_corp_action_records_merges_and_sorts_rows():
    """Verify `build_detail_corp_action_records` merges and sorts detail corporate action dicts."""
    result = build_detail_corp_action_records(
        dividend_corp_records=[
            {
                "date": "2024-05-20",
                "nature": "Dividend (FINAL)",
                "val": "₹45.00 | Ret 5.00% | Ann 7.50% p.a.",
                "tds": "₹5.00",
            }
        ],
        split_rows=[("2024-06-01", 10.0, 5.0)],
        bonus_rows=[("2024-04-15", 1, 1)],
    )

    assert result == [
        {
            "date": "2024-04-15",
            "nature": "Bonus Issue",
            "val": "Ratio 1 for 1",
            "tds": "-",
        },
        {
            "date": "2024-05-20",
            "nature": "Dividend (FINAL)",
            "val": "₹45.00 | Ret 5.00% | Ann 7.50% p.a.",
            "tds": "₹5.00",
        },
        {
            "date": "2024-06-01",
            "nature": "Stock Split",
            "val": "Ratio 10.0:5.0",
            "tds": "-",
        },
    ]


def test_build_report_value_fragments_formats_comparison_line():
    """Verify `build_report_value_fragments` tags positive and negative comparison values."""
    assert build_report_value_fragments(
        "Realized Profit/Loss:",
        125.0,
        -50.0,
    ) == [
        ("  Realized Profit/Loss:          ", "normal"),
        ("          125.00", "positive"),
        ("  |  ", "normal"),
        ("          -50.00\n", "negative"),
    ]


def test_build_realized_pnl_report_fragments_formats_sections_and_notes():
    """Verify `build_realized_pnl_report_fragments` builds FIFO and Reality sections with notes."""
    fragments = build_realized_pnl_report_fragments(
        [
            {
                "cost": 1000.0,
                "qty": 10,
                "days": 120,
                "pnl": 150.0,
                "pat": 127.5,
                "opportunity_delta": 200.0,
            }
        ],
        reality_rows=[
            {
                "cost": 900.0,
                "qty": 10,
                "days": 120,
                "pnl": 250.0,
                "opportunity_delta": None,
            }
        ],
    )

    assert fragments[0] == (
        "\nRealized Profit/Loss Breakdown (FIFO):\n",
        "subheader",
    )
    assert any(
        text == "\nRealized Profit/Loss Breakdown (Reality - Pooled Cost):\n"
        and tag == "subheader"
        for text, tag in fragments
    )
    assert fragments[-2][1] == "italic"
    assert fragments[-1][1] == "italic"


def test_build_realized_pnl_report_fragments_handles_empty_rows():
    """Verify `build_realized_pnl_report_fragments` returns fallback message on empty input."""
    assert build_realized_pnl_report_fragments([]) == [
        ("  No realized gain/loss details available.\n", "normal")
    ]


def test_build_scrip_wise_dividend_data():
    """Verify `build_scrip_wise_dividend_data` aggregates per-scrip dividend detail and summary rows."""
    mock_rows = [
        ("AAA", 1, "2024-01-01", "2024-01-10", "FINAL", 100, 2.0, 200.0, 200.0, 0.0),
        ("AAA", 1, "2024-06-01", "2024-06-10", "INTERIM", 150, 3.0, 450.0, 450.0, 0.0),
    ]
    conn = sqlite3.connect(":memory:")
    try:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE transactions (
                id_trd INTEGER PRIMARY KEY,
                id_stk INTEGER,
                trd_dt TEXT,
                trade_type_trd TEXT,
                qty_trd REAL,
                net_amt_trd REAL
            )
        """)
        cur.execute("INSERT INTO transactions (id_stk, trd_dt, trade_type_trd, qty_trd, net_amt_trd) VALUES (1, '2023-01-01', 'BUY', 200, 2000.0)")
        conn.commit()

        res = build_scrip_wise_dividend_data(mock_rows, cur)
        assert "detail_rows" in res
        assert "summary_row" in res
        assert len(res["detail_rows"]) == 1
        assert res["detail_rows"][0][0] == "AAA"
        assert res["detail_rows"][0][3] == "₹650.00"
    finally:
        conn.close()


def test_build_performance_summary_rows():
    """Verify `build_performance_summary_rows` formats detail rows, tags, and TOTAL summary."""
    mock_cache = {
        1: {
            "ticker": "AAA",
            "short_name": "Alpha",
            "total_inv_amt": 10000.0,
            "sell_amt": 5000.0,
            "div_amt": 300.0,
            "qty": 100.0,
            "price": 50.0,
            "unrealized": 2000.0,
        },
        2: {
            "ticker": "",
            "short_name": "Beta",
            "total_inv_amt": 8000.0,
            "sell_amt": 0.0,
            "div_amt": 100.0,
            "qty": 50.0,
            "price": 100.0,
            "unrealized": -500.0,
        }
    }
    res = build_performance_summary_rows(mock_cache)
    assert len(res["detail_rows"]) == 2
    assert res["detail_rows"][0][0] == "AAA"
    assert res["detail_rows"][0][1] == "₹10,000.00"
    assert res["detail_rows"][0][2] == "₹5,000.00"
    assert res["detail_rows"][0][3] == "₹300.00"
    assert res["detail_rows"][0][4] == "₹5,000.00"
    assert res["detail_rows"][0][5] == "₹2,000.00"
    assert res["detail_rows"][0][6] == "₹300.00"
    assert res["tags"][0] == "profit"

    assert res["detail_rows"][1][0] == "Beta"
    assert res["detail_rows"][1][1] == "₹8,000.00"
    assert res["detail_rows"][1][2] == "₹0.00"
    assert res["detail_rows"][1][3] == "₹100.00"
    assert res["detail_rows"][1][4] == "₹5,000.00"
    assert res["detail_rows"][1][5] == "₹-500.00"
    assert res["detail_rows"][1][6] == "₹-2,900.00"
    assert res["tags"][1] == "loss"

    assert res["summary_row"] == ("TOTAL", "₹18,000.00", "₹5,000.00", "₹400.00", "₹10,000.00", "₹1,500.00", "₹-2,600.00")


def test_build_passbook_display_rows():
    """Verify `build_passbook_display_rows` formats chronological BUY, DIV, and SELL rows."""
    mock_events = {
        "buys": [
            (1, "2024-01-10", "INFY.NS", 10000.0),
            (2, "2024-02-15", "TCS.BO", 20000.0),
        ],
        "sells": [
            (3, "2024-06-01", "INFY.NS", 11400.0, 10000.0, 11400.0, 1400.0, 1400000.0),
        ],
        "dividends": [
            (1, "2024-03-01", "ITC", 250.0),
        ],
    }

    res = build_passbook_display_rows(mock_events)
    detail_rows = res["detail_rows"]
    tags = res["tags"]

    assert len(detail_rows) == 4

    # 1. First BUY
    # Date, Description, Deposit, Withdrawal, Cum. Inv, Cum. Disinv, Investment, Day's Disinv, Cum. P&L, Cum. Ann. %
    assert detail_rows[0] == (
        "2024-01-10", "BUY - INFY", "-", "10,000.00", "10,000.00", "0.00", "10,000.00", "-", "0.00", "+0.00%"
    )
    assert tags[0] == "neutral"

    # 2. Second BUY
    assert detail_rows[1] == (
        "2024-02-15", "BUY - TCS", "-", "20,000.00", "30,000.00", "0.00", "30,000.00", "-", "0.00", "+0.00%"
    )
    assert tags[1] == "neutral"

    # 3. Dividend (order 2, on 2024-03-01)
    assert detail_rows[2] == (
        "2024-03-01", "DIV - ITC", "250.00", "-", "30,000.00", "0.00", "30,000.00", "-", "250.00", "+11.27%"
    )
    assert tags[2] == "profit"

    # 4. Multi-lot SELL (2024-06-01)
    assert detail_rows[3] == (
        "2024-06-01", "SELL - INFY", "11,400.00", "-", "30,000.00", "10,000.00", "20,000.00", "10,000.00", "1,650.00", "+16.87%"
    )
    assert tags[3] == "profit"


def test_build_passbook_display_rows_with_date_filter():
    """Verify `build_passbook_display_rows` preserves prior cumulative totals when date-filtered."""
    mock_events = {
        "buys": [
            (1, "2023-05-01", "INFY.NS", 10000.0),
            (2, "2024-05-01", "TCS.NS", 15000.0),
        ],
        "sells": [
            (3, "2024-07-01", "INFY.NS", 12000.0, 10000.0, 12000.0, 2000.0, 4270000.0),
        ],
        "dividends": [
            (1, "2024-06-01", "INFY.NS", 300.0),
        ],
    }

    # Filter to FY 2024-25: 2024-04-01 to 2025-03-31
    res = build_passbook_display_rows(
        mock_events,
        start_date="2024-04-01",
        end_date="2025-03-31",
    )
    detail_rows = res["detail_rows"]

    # The 2023 buy is excluded from display, but Cum. Inv and Rupee-Days carry forward
    assert len(detail_rows) == 3
    # 2024-05-01 Buy: cum_inv = 10,000 + 15,000 = 25,000
    assert detail_rows[0][0] == "2024-05-01"
    assert detail_rows[0][1] == "BUY - TCS"
    assert detail_rows[0][4] == "25,000.00"
    assert detail_rows[0][5] == "0.00"
    assert detail_rows[0][6] == "25,000.00"  # Investment
    assert detail_rows[0][8] == "0.00"

    # 2024-06-01 Div: cum_pnl = 300.00
    assert detail_rows[1][0] == "2024-06-01"
    assert detail_rows[1][1] == "DIV - INFY"
    assert detail_rows[1][6] == "25,000.00"  # Investment unchanged on Dividend
    assert detail_rows[1][8] == "300.00"
    assert detail_rows[1][9] == "+2.47%"

    # 2024-07-01 Sell: cum_disinv = 10,000, cum_pnl = 2,300.00
    assert detail_rows[2][0] == "2024-07-01"
    assert detail_rows[2][1] == "SELL - INFY"
    assert detail_rows[2][4] == "25,000.00"
    assert detail_rows[2][5] == "10,000.00"
    assert detail_rows[2][6] == "15,000.00"  # Investment: 25,000 - 10,000 = 15,000
    assert detail_rows[2][7] == "10,000.00"
    assert detail_rows[2][8] == "2,300.00"
    assert detail_rows[2][9] == "+16.19%"


def test_build_yearly_passbook_data():
    """Verify `build_yearly_passbook_data` generates grand summary, hisaab rows, and FY ledgers."""
    mock_events = {
        "buys": [
            (1, "2023-05-10", "INFY.NS", 10000.0),
            (2, "2024-05-01", "TCS.NS", 20000.0),
        ],
        "sells": [
            (3, "2024-06-01", "INFY.NS", 12000.0, 10000.0, 12000.0, 2000.0, 4270000.0),
        ],
        "dividends": [
            (1, "2024-07-01", "TCS.NS", 500.0),
        ],
    }

    res = build_yearly_passbook_data(mock_events)
    assert "grand_summary_row" in res
    assert "hisaab_summary_rows" in res
    assert "fy_ledgers" in res

    # Grand summary checks
    grand = res["grand_summary_row"]
    assert grand[0] == "ALL YEARS"
    assert grand[2] == "0.00"       # Initial opening investment
    assert grand[3] == "30,000.00"  # Total investment added
    assert grand[4] == "10,000.00"  # Total disinvestment
    assert grand[5] == "20,000.00"  # Latest closing investment (30,000 - 10,000)
    assert grand[6] == "12,000.00"  # Sell proceeds
    assert grand[7] == "500.00"     # Dividends
    assert grand[8] == "2,000.00"   # Realized P&L
    assert grand[9] == "2,500.00"   # Total gain

    # Check FY 2023-24 ledger:
    fy_23 = res["fy_ledgers"]["FY 2023-24"]
    rows_23 = fy_23["rows"]
    # Row 0: 01-Apr-2023 Opening Investment (0.00)
    assert rows_23[0][0] == "2023-04-01"
    assert "Opening Investment" in rows_23[0][1]
    assert rows_23[0][4] == "0.00"
    assert rows_23[0][6] == "0.00"
    # Row 1: Buy INFY (10,000)
    assert rows_23[1][0] == "2023-05-10"
    assert rows_23[1][1] == "BUY - INFY"
    assert rows_23[1][3] == "10,000.00"
    assert rows_23[1][4] == "10,000.00"
    assert rows_23[1][6] == "10,000.00"
    # Row 2: 31-Mar-2024 Closing Investment (10,000.00)
    assert rows_23[2][0] == "2024-03-31"
    assert "Closing Investment" in rows_23[2][1]
    assert rows_23[2][6] == "10,000.00"

    # Check FY 2024-25 ledger:
    fy_24 = res["fy_ledgers"]["FY 2024-25"]
    rows_24 = fy_24["rows"]
    # Row 0: 01-Apr-2024 Opening Investment (brought forward 10,000.00!)
    assert rows_24[0][0] == "2024-04-01"
    assert "Opening Investment" in rows_24[0][1]
    assert rows_24[0][4] == "10,000.00"
    assert rows_24[0][6] == "10,000.00"  # Opening Investment carried forward!
    # Row 1: Buy TCS 20,000 -> Cum. Inv = 30,000, Investment = 30,000
    assert rows_24[1][0] == "2024-05-01"
    assert rows_24[1][1] == "BUY - TCS"
    assert rows_24[1][4] == "30,000.00"
    assert rows_24[1][6] == "30,000.00"
    # Row 2: Sell INFY 12,000 (cost 10,000) -> Investment drops to 20,000!
    assert rows_24[2][0] == "2024-06-01"
    assert rows_24[2][1] == "SELL - INFY"
    assert rows_24[2][5] == "10,000.00"
    assert rows_24[2][6] == "20,000.00"
    assert rows_24[2][8] == "2,000.00"
    # Row 3: Dividend TCS 500 -> Total P&L = 2,500
    assert rows_24[3][0] == "2024-07-01"
    assert rows_24[3][1] == "DIV - TCS"
    assert rows_24[3][6] == "20,000.00"
    assert rows_24[3][8] == "2,500.00"
    # Row 4: Closing Investment on 31-Mar-2025
    assert rows_24[4][0] == "2025-03-31"
    assert "Closing Investment" in rows_24[4][1]
    assert rows_24[4][6] == "20,000.00"


def test_fetch_passbook_events():
    """Verify `fetch_passbook_events` queries and structures buy, sell, and dividend events."""
    conn = sqlite3.connect(":memory:")
    try:
        _create_reporting_source_schema(conn)
        cur = conn.cursor()

        cur.execute("INSERT INTO stocks (id_stk, short_name, ticker) VALUES (1, 'Infosys', 'INFY.NS')")
        cur.execute(
            "INSERT INTO transactions (id_trd, id_stk, cont_no, trd_dt, trade_type_trd, qty_trd, net_amt_trd) "
            "VALUES (10, 1, 'C1', '2024-01-15', 'BUY', 10, 15000.0)"
        )
        cur.execute(
            "INSERT INTO transactions (id_trd, id_stk, cont_no, trd_dt, trade_type_trd, qty_trd, net_amt_trd) "
            "VALUES (20, 1, 'C2', '2024-06-15', 'SELL', 10, 18000.0)"
        )
        cur.execute(
            "INSERT INTO sell_records (id_sell, sell_id_trd, id_stk, buy_dt, sell_dt, buy_value, sell_value, sell_qty, pnl_amt, holding_days) "
            "VALUES (1, 20, 1, '2024-01-15', '2024-06-15', 15000.0, 18000.0, 10, 3000.0, 152)"
        )
        cur.execute(
            "INSERT INTO dividends (id_div, id_stk, record_dt, credit_dt, div_type, entitled_qty, gross_amt, net_amt, tds_amt) "
            "VALUES (1, 1, '2024-05-01', '2024-05-10', 'FINAL', 10, 200.0, 200.0, 0.0)"
        )
        conn.commit()

        events = fetch_passbook_events(cur)
        assert len(events["buys"]) == 1
        assert len(events["sells"]) == 1
        assert len(events["dividends"]) == 1

        # Verify buy row
        assert events["buys"][0][0] == 10
        assert events["buys"][0][1] == "2024-01-15"
        assert events["buys"][0][2] == "INFY.NS"
        assert events["buys"][0][3] == 15000.0

        # Verify sell row (aggregated)
        assert events["sells"][0][0] == 20
        assert events["sells"][0][1] == "2024-06-15"
        assert events["sells"][0][2] == "INFY.NS"
        assert events["sells"][0][3] == 18000.0  # net_amt_trd
        assert events["sells"][0][4] == 15000.0  # total_buy_val
        assert events["sells"][0][5] == 18000.0  # total_sell_val
        assert events["sells"][0][6] == 3000.0   # total_pnl
        assert events["sells"][0][7] == 15000.0 * 152  # total_cost_holding_days

        # Verify dividend row
        assert events["dividends"][0][0] == 1
        assert events["dividends"][0][1] == "2024-05-10"
        assert events["dividends"][0][2] == "INFY.NS"
        assert events["dividends"][0][3] == 200.0
    finally:
        conn.close()

