# -*- coding: utf-8 -*-
# tests/test_stk03_first_installation.py
"""
Isolated Integration & Unit Tests for STK-03 First-Installation Workflow.

This test suite verifies `StockMan.stock_database_setup.create_stockman_database`,
`StockMan.drive_sync.run_startup_sequence`, and `StockMan.stocks` launch/feedback
handling across clean installs, partial failures, corrupt/older DBs, and legacy
workbook conflicts inside an isolated temporary directory.

Key Scenarios Tested:
    • Clean launch skipping quietly with no DB or workbook created.
    • Fresh DB creation, export verification, exporter failure, and fallback-only reporting.
    • Corrupt/partial DB rejection, older DB migration readiness, and legacy workbook preservation.
    • Launch path wiring and `create_stock_database_gui` outcome dialogs.
"""

import hashlib
import os
import sqlite3
from pathlib import Path

import openpyxl
import pytest

from Shared import globals as shared_globals
from StockMan import (
    drive_sync,
    investment_settings,
    portfolio_workbook,
    representation_workbook,
    stock_database_setup,
    stocks,
)
from StockMan.export_errors import ExportOutcome, PortfolioExportResult


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _live_data_snapshot():
    data_dir = Path(shared_globals.PROJECT_ROOT) / "data"
    if not data_dir.exists():
        return {}
    snap = {}
    for p in sorted(data_dir.iterdir()):
        if p.is_file():
            st = p.stat()
            snap[p.name] = (st.st_size, st.st_mtime_ns)
    return snap


@pytest.fixture(autouse=True)
def _isolate_stk03_paths(tmp_path, monkeypatch):
    """Redirect all StockMan DB, workbook, state, and backup paths to tmp_path."""
    before = _live_data_snapshot()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = str(data_dir / "mystocks.db")
    excel_path = str(data_dir / "FinanceManager_Data.xlsx")
    legacy_path = str(data_dir / "StockMan_Portfolio.xlsx")
    state_path = str(data_dir / "startup_sync_state.json")
    backup_dir = str(data_dir / "Backup")

    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", db_path)
    monkeypatch.setattr(stock_database_setup, "STOCK_DB_PATH", db_path)
    monkeypatch.setattr(stock_database_setup, "DEFAULT_BACKUP_DIR", backup_dir)
    monkeypatch.setattr(drive_sync, "STOCK_DB_PATH", db_path)
    monkeypatch.setattr(drive_sync, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(drive_sync, "PORTFOLIO_EXCEL_PATH", excel_path)
    monkeypatch.setattr(drive_sync, "STATE_FILE_PATH", state_path)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", False)
    monkeypatch.setattr(drive_sync, "_STARTUP_COMPLETED", False)
    monkeypatch.setattr(drive_sync, "_LAST_STARTUP_DRIVE_STATE", "pending")
    monkeypatch.setattr(drive_sync, "fetch_multiple_cmp", lambda tickers: {})

    yield {
        "data_dir": data_dir,
        "db_path": db_path,
        "excel_path": excel_path,
        "legacy_path": legacy_path,
        "state_path": state_path,
        "backup_dir": backup_dir,
    }

    assert _live_data_snapshot() == before, "Live data directory was modified during isolated test!"


def test_stk03_01_clean_launch_skips_quietly_without_creating_files(_isolate_stk03_paths, monkeypatch):
    """Test 1: Clean launch with no DB or workbook skips normally and creates neither file."""
    db_path = Path(_isolate_stk03_paths["db_path"])
    excel_path = Path(_isolate_stk03_paths["excel_path"])
    state_path = Path(_isolate_stk03_paths["state_path"])

    monkeypatch.setattr(
        stock_database_setup,
        "ensure_investment_settings_tables",
        lambda *a, **kw: pytest.fail("ensure_investment_settings_tables must not be called"),
    )
    monkeypatch.setattr(
        stock_database_setup,
        "ensure_advice_log_table",
        lambda *a, **kw: pytest.fail("ensure_advice_log_table must not be called"),
    )
    monkeypatch.setattr(
        investment_settings,
        "ensure_initial_investment_settings",
        lambda *a, **kw: pytest.fail("ensure_initial_investment_settings must not be called"),
    )
    monkeypatch.setattr(
        drive_sync,
        "export_portfolio_workbook",
        lambda *a, **kw: pytest.fail("export_portfolio_workbook must not be called"),
    )

    status = drive_sync.run_startup_sequence(
        parent=None,
        interactive=True,
        db_path=str(db_path),
        excel_path=str(excel_path),
        state_file=str(state_path),
    )

    assert status["success"] is True
    assert status["completion_status"] == "skipped_no_database"
    assert status["error"] is None
    assert not db_path.exists()
    assert not excel_path.exists()
    assert not state_path.exists()
    assert drive_sync._STARTUP_COMPLETED is False
    assert stocks._format_startup_status_notice(status) is None


def test_stk03_02_03_new_database_creation_closes_conn_and_exports_verified_workbook(
    _isolate_stk03_paths, monkeypatch
):
    """Tests 2 & 3: New DB commits/closes connection before real export and passes full workbook verification."""
    db_path = Path(_isolate_stk03_paths["db_path"])
    excel_path = Path(_isolate_stk03_paths["excel_path"])

    export_observations = []
    orig_export = drive_sync.export_portfolio_workbook

    def _spy_export(*args, **kwargs):
        # Verify DB already exists, is committed, and can be exclusively checked (no lingering write lock).
        assert db_path.exists()
        with sqlite3.connect(str(db_path), timeout=0.5) as check_conn:
            check_conn.execute("BEGIN IMMEDIATE")
            check_conn.rollback()
            table_names = {
                r[0]
                for r in check_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        assert {"stocks", "contracts", "transactions", "advice_log", "investment_settings"}.issubset(
            table_names
        )
        export_observations.append(kwargs)
        return orig_export(*args, **kwargs)

    monkeypatch.setattr(drive_sync, "export_portfolio_workbook", _spy_export)

    ok, msg = stock_database_setup.create_stockman_database(None)

    assert ok is True, msg
    assert "created successfully" in msg.lower()
    assert db_path.exists()
    assert excel_path.exists()
    assert len(export_observations) == 1
    assert export_observations[0]["db_path"] == str(db_path)
    assert export_observations[0]["excel_path"] == str(excel_path)
    assert export_observations[0]["current_appetite"] == drive_sync.DEFAULT_APPETITE
    assert export_observations[0]["cash_available"] == drive_sync.DEFAULT_CASH

    # Verify full workbook contents using the existing verification routine.
    with sqlite3.connect(str(db_path)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        reps = representation_workbook.materialize_representations(conn)

    portfolio_workbook.verify_temp_workbook(
        str(excel_path),
        expected_portfolio_rows=0,
        expected_advice_rows=0,
        representations=reps,
    )

    wb = openpyxl.load_workbook(str(excel_path), read_only=True, data_only=False)
    try:
        expected_sheets = {
            "Portfolio",
            "Advice_Log",
            *representation_workbook.REPRESENTATION_SHEET_NAMES,
            representation_workbook.TRADE_SUMMARY_SHEET_NAME,
        }
        assert expected_sheets.issubset(set(wb.sheetnames))
        ws_p = wb["Portfolio"]
        assert ws_p.cell(1, 1).value == "Current Appetite"
        assert ws_p.cell(1, 2).value == drive_sync.DEFAULT_APPETITE
        assert ws_p.cell(2, 1).value == "Cash Available for Investment"
        assert ws_p.cell(2, 2).value == drive_sync.DEFAULT_CASH
    finally:
        wb.close()


def test_stk03_04_exporter_failure_retains_valid_database_and_reports_split_outcome(
    _isolate_stk03_paths, monkeypatch
):
    """Test 4: Exporter failure retains committed DB and clearly distinguishes workbook failure."""
    db_path = Path(_isolate_stk03_paths["db_path"])
    excel_path = Path(_isolate_stk03_paths["excel_path"])

    def _boom_export(**kwargs):
        raise RuntimeError("simulated disk full during export")

    monkeypatch.setattr(drive_sync, "export_portfolio_workbook", _boom_export)

    ok, msg = stock_database_setup.create_stockman_database(None)

    assert ok is False
    assert "database created successfully" in msg.lower()
    assert "could not be created" in msg.lower()
    assert "simulated disk full during export" in msg
    assert db_path.exists()
    assert not excel_path.exists()

    with sqlite3.connect(str(db_path)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert {"stocks", "contracts", "transactions", "advice_log", "investment_settings"}.issubset(
            tables
        )


def test_stk03_04b_fallback_only_outcome_does_not_claim_full_success(
    _isolate_stk03_paths, monkeypatch
):
    """Test 4b: Non-canonical fallback result is not reported as full first-installation success."""
    db_path = Path(_isolate_stk03_paths["db_path"])
    excel_path = Path(_isolate_stk03_paths["excel_path"])
    fb_path = Path(drive_sync._fallback_path_for(str(excel_path)))

    def _fallback_only(**kwargs):
        wb = openpyxl.Workbook()
        wb.save(str(fb_path))
        wb.close()
        return PortfolioExportResult(
            outcome=ExportOutcome.FALLBACK_SAVED,
            saved_path=str(fb_path),
            canonical_path=str(excel_path),
            fallback_path=str(fb_path),
            canonical_replaced=False,
            fallback_saved=True,
        )

    monkeypatch.setattr(drive_sync, "export_portfolio_workbook", _fallback_only)

    ok, msg = stock_database_setup.create_stockman_database(None)

    assert ok is False
    assert "database created successfully" in msg.lower()
    assert "fallback_saved" in msg
    assert db_path.exists()
    assert not excel_path.exists()


def test_stk03_05_subsequent_launch_creates_missing_workbook_via_startup_exporter(
    _isolate_stk03_paths, monkeypatch
):
    """Test 5: Valid DB with missing workbook creates FinanceManager_Data.xlsx via real startup exporter."""
    db_path = Path(_isolate_stk03_paths["db_path"])
    excel_path = Path(_isolate_stk03_paths["excel_path"])
    state_path = Path(_isolate_stk03_paths["state_path"])

    # Simulate initial DB creation where workbook failed so DB exists without workbook.
    orig_export = drive_sync.export_portfolio_workbook
    monkeypatch.setattr(
        drive_sync,
        "export_portfolio_workbook",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("initial export failed")),
    )
    ok, _ = stock_database_setup.create_stockman_database(None)
    assert ok is False
    assert db_path.exists()
    assert not excel_path.exists()

    # Restore real exporter and launch startup sequence (keep advice sync isolated from repo root).
    import StockMan.advice_tracker as advice_tracker_mod

    monkeypatch.setattr(drive_sync, "export_portfolio_workbook", orig_export)
    monkeypatch.setattr(
        advice_tracker_mod,
        "sync_all_pending_pick_of_the_day_advices",
        lambda *a, **kw: [],
    )
    monkeypatch.setattr(
        drive_sync,
        "prompt_initial_investment_settings_dialog",
        lambda **kw: (1250000.0, 100000.0, "2026-12-16"),
    )
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 75000.0)

    status = drive_sync.run_startup_sequence(
        parent=None,
        interactive=True,
        db_path=str(db_path),
        excel_path=str(excel_path),
        state_file=str(state_path),
    )

    assert status["success"] is True, status
    assert status["completion_status"] == "complete_offline"
    assert excel_path.exists()

    with sqlite3.connect(str(db_path)) as conn:
        reps = representation_workbook.materialize_representations(conn)
    portfolio_workbook.verify_temp_workbook(
        str(excel_path),
        expected_portfolio_rows=0,
        expected_advice_rows=0,
        representations=reps,
    )
    assert drive_sync.read_investment_parameters(str(excel_path), promote_fallback=False) == (
        1250000.0,
        75000.0,
    )


def test_stk03_06_existing_database_runs_migration_and_preserves_existing_workbook(
    _isolate_stk03_paths, monkeypatch
):
    """Test 6: Existing DB runs migration/repair branch and does not replace existing central workbook."""
    db_path = Path(_isolate_stk03_paths["db_path"])
    excel_path = Path(_isolate_stk03_paths["excel_path"])

    ok1, msg1 = stock_database_setup.create_stockman_database(None)
    assert ok1 is True, msg1
    assert excel_path.exists()

    # Customize existing workbook so any replacement would change its SHA-256.
    wb = openpyxl.load_workbook(str(excel_path))
    wb["Portfolio"].cell(2, 2, 98765.0)
    wb.save(str(excel_path))
    wb.close()
    workbook_hash_before = _sha256(excel_path)

    monkeypatch.setattr(
        drive_sync,
        "export_portfolio_workbook",
        lambda *a, **kw: pytest.fail("exporter must not run when DB already exists"),
    )

    ok2, msg2 = stock_database_setup.create_stockman_database(None)

    assert ok2 is True, msg2
    assert "already exists" in msg2.lower()
    assert _sha256(excel_path) == workbook_hash_before


@pytest.mark.parametrize(
    "case_name",
    ["empty_bytes", "corrupt_header", "no_tables_sqlite", "partial_missing_stocks"],
)
def test_stk03_07_invalid_or_partial_database_blocks_startup_and_preserves_file(
    _isolate_stk03_paths, monkeypatch, case_name
):
    """Test 7: Invalid/partial DB fails startup readiness check without modifying or deleting file."""
    db_path = Path(_isolate_stk03_paths["db_path"])
    excel_path = Path(_isolate_stk03_paths["excel_path"])
    state_path = Path(_isolate_stk03_paths["state_path"])

    if case_name == "empty_bytes":
        db_path.write_bytes(b"")
    elif case_name == "corrupt_header":
        db_path.write_bytes(b"not a valid sqlite database file at all")
    elif case_name == "no_tables_sqlite":
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
            conn.commit()
    elif case_name == "partial_missing_stocks":
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute("CREATE TABLE contracts (id_cont INTEGER PRIMARY KEY)")
            conn.commit()

    before_hash = _sha256(db_path)

    monkeypatch.setattr(
        stock_database_setup,
        "ensure_investment_settings_tables",
        lambda *a, **kw: pytest.fail("ensure_investment_settings_tables must not run"),
    )
    monkeypatch.setattr(
        stock_database_setup,
        "ensure_advice_log_table",
        lambda *a, **kw: pytest.fail("ensure_advice_log_table must not run"),
    )
    monkeypatch.setattr(
        drive_sync,
        "export_portfolio_workbook",
        lambda *a, **kw: pytest.fail("exporter must not run on invalid DB"),
    )

    status = drive_sync.run_startup_sequence(
        parent=None,
        interactive=True,
        db_path=str(db_path),
        excel_path=str(excel_path),
        state_file=str(state_path),
    )

    assert status["success"] is False
    assert status["completion_status"] == "invalid_database"
    assert status["error"]
    assert db_path.exists()
    assert _sha256(db_path) == before_hash
    assert not excel_path.exists()

    notice = stocks._format_startup_status_notice(status)
    assert notice is not None
    assert notice[0] == "warning"
    assert "corrupt or incomplete" in notice[2].lower()

    # Also verify Create Database refuses to overwrite/migrate an invalid existing DB.
    ok_create, msg_create = stock_database_setup.create_stockman_database(None)
    assert ok_create is False
    assert "corrupt or incomplete" in msg_create.lower()
    assert _sha256(db_path) == before_hash


def test_stk03_07b_supported_older_db_with_pending_migrations_is_accepted(
    _isolate_stk03_paths, monkeypatch
):
    """Readiness check must not reject a supported older DB simply because migrations are pending."""
    db_path = Path(_isolate_stk03_paths["db_path"])
    excel_path = Path(_isolate_stk03_paths["excel_path"])
    state_path = Path(_isolate_stk03_paths["state_path"])

    # Older supported StockMan DB: has base StockMan tables, missing investment_settings & advice_log.
    ok_init, msg_init = stock_database_setup.create_stockman_database(None)
    assert ok_init is True, msg_init
    if excel_path.exists():
        excel_path.unlink()
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("DROP TABLE investment_settings")
        conn.execute("DROP TABLE investment_settings_history")
        conn.execute("DROP TABLE advice_log")
        conn.commit()

    import StockMan.advice_tracker as advice_tracker_mod

    monkeypatch.setattr(
        advice_tracker_mod,
        "sync_all_pending_pick_of_the_day_advices",
        lambda *a, **kw: [],
    )
    monkeypatch.setattr(
        drive_sync,
        "prompt_initial_investment_settings_dialog",
        lambda **kw: (900000.0, 50000.0, "2026-12-16"),
    )
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 25000.0)

    status = drive_sync.run_startup_sequence(
        parent=None,
        interactive=True,
        db_path=str(db_path),
        excel_path=str(excel_path),
        state_file=str(state_path),
    )

    assert status["success"] is True, status
    assert status["completion_status"] == "complete_offline"
    assert excel_path.exists()


def test_stk03_08_legacy_workbook_present_is_preserved_without_data_loss(
    _isolate_stk03_paths,
):
    """Test 8: Pre-existing StockMan_Portfolio.xlsx is preserved intact when central workbook is absent."""
    db_path = Path(_isolate_stk03_paths["db_path"])
    excel_path = Path(_isolate_stk03_paths["excel_path"])
    legacy_path = Path(_isolate_stk03_paths["legacy_path"])
    state_path = Path(_isolate_stk03_paths["state_path"])

    wb = openpyxl.Workbook()
    ws_p = wb.active
    ws_p.title = "Portfolio"
    ws_p.cell(1, 1, "Current Appetite")
    ws_p.cell(1, 2, 1500000.0)
    ws_p.cell(2, 1, "Cash Available for Investment")
    ws_p.cell(2, 2, 42000.0)
    for col_idx, header in enumerate(portfolio_workbook._PORTFOLIO_COLUMNS, 1):
        ws_p.cell(3, col_idx, header)
    ws_p.append([1, "INFY", "INE009A01021", "Infosys Ltd", 1500.0, 10, 15000.0, 1600.0, 1000.0, 6.67])
    ws_a = wb.create_sheet("Advice_Log")
    ws_a.append(portfolio_workbook._ADVICE_LOG_HEADERS)
    ws_a.append(["2026-12-01", "BUY INFY", "Pending", "", "Legacy row"])
    wb.save(str(legacy_path))
    wb.close()

    legacy_hash_before = _sha256(legacy_path)

    ok, msg = stock_database_setup.create_stockman_database(None)

    assert ok is False
    assert "database created successfully" in msg.lower()
    assert "legacy workbook" in msg.lower()
    assert db_path.exists()
    assert legacy_path.exists()
    assert _sha256(legacy_path) == legacy_hash_before
    assert not excel_path.exists()

    # Subsequent startup with empty DB and legacy workbook present also halts safely without losing data.
    startup_status = drive_sync.run_startup_sequence(
        parent=None,
        interactive=True,
        db_path=str(db_path),
        excel_path=str(excel_path),
        state_file=str(state_path),
    )
    assert startup_status["success"] is False
    assert startup_status["completion_status"] == "legacy_workbook_conflict"
    assert _sha256(legacy_path) == legacy_hash_before
    assert not excel_path.exists()


def test_stk03_09_both_stockman_launch_paths_use_shared_startup_guard_and_gui_wrapper(
    _isolate_stk03_paths, monkeypatch
):
    """Test 9: Both StockMan launch paths invoke run_startup_sequence() and route Create Database to GUI wrapper."""
    db_path = Path(_isolate_stk03_paths["db_path"])
    excel_path = Path(_isolate_stk03_paths["excel_path"])

    captured_configs = []
    scheduled_callbacks = []

    class _FakeWindow:
        def __init__(self, master=None):
            self.master = master
            self._is_stockman_launch_window = False
            self._startup_event_context = None
            self._active_startup_notice = None

        def winfo_exists(self):
            return 1

        def state(self):
            return "normal"

        def bind(self, *args, **kwargs):
            return None

        def after(self, _delay, fn):
            scheduled_callbacks.append(fn)

        def protocol(self, *args, **kwargs):
            return None

        def wait_window(self, *args, **kwargs):
            while scheduled_callbacks:
                scheduled_callbacks.pop(0)()

        def grab_set(self):
            return None

        def mainloop(self):
            while scheduled_callbacks:
                scheduled_callbacks.pop(0)()

        def destroy(self):
            return None

    fake_root = _FakeWindow()
    fake_menu = _FakeWindow(master=fake_root)

    monkeypatch.setattr(stocks.tk, "Tk", lambda: fake_root)
    monkeypatch.setattr(stocks, "disable_parent", lambda _p: "modal-1")
    monkeypatch.setattr(stocks, "enable_parent", lambda _id: None)
    monkeypatch.setattr(stocks, "push_window", lambda *a, **kw: None)
    monkeypatch.setattr(stocks, "pop_window", lambda *a, **kw: None)

    def _fake_create_menu_window(menu_config):
        captured_configs.append(menu_config)
        return (fake_menu if menu_config.get("modal") else fake_root), []

    monkeypatch.setattr(stocks, "create_menu_window", _fake_create_menu_window)

    startup_calls = []
    orig_startup = drive_sync.run_startup_sequence

    def _spy_startup(*args, **kwargs):
        res = orig_startup(*args, **kwargs)
        startup_calls.append(res)
        return res

    monkeypatch.setattr(drive_sync, "run_startup_sequence", _spy_startup)

    gui_calls = []
    monkeypatch.setattr(stocks, "create_stock_database_gui", lambda p=None: gui_calls.append(p))

    notices = []
    monkeypatch.setattr(
        stocks,
        "_show_nonblocking_startup_notice",
        lambda parent, status, **kw: notices.append((parent, status)) or False,
    )

    # Path 1: show_stock_portfolio_menu()
    stocks.show_stock_portfolio_menu(fake_root)

    # Path 2: main()
    stocks.main()

    assert len(startup_calls) == 2
    assert all(r["completion_status"] == "skipped_no_database" for r in startup_calls)
    assert not db_path.exists()
    assert not excel_path.exists()
    assert len(notices) == 2
    assert all(stocks._format_startup_status_notice(st) is None for _, st in notices)

    # Verify both menu configurations wire Create Database through create_stock_database_gui
    assert len(captured_configs) == 2
    for cfg in captured_configs:
        create_btn = next(b for b in cfg["buttons"] if b["text"] == "Create Database")
        create_btn["command"]()
    assert gui_calls == [fake_menu, fake_root]


def test_stk03_gui_feedback_distinguishes_all_outcomes(monkeypatch):
    """User feedback wrapper distinguishes full success, partial failure, existing DB, DB fail, and invalid DB."""
    info_calls = []
    error_calls = []
    monkeypatch.setattr(stocks, "show_colorful_info", lambda p, t, m: info_calls.append((t, m)))
    monkeypatch.setattr(stocks, "show_colorful_error", lambda p, t, m: error_calls.append((t, m)))

    cases = [
        (True, "Database and portfolio workbook created successfully!"),
        (False, "Database created successfully at 'x', but FinanceManager_Data.xlsx could not be created at 'y': err."),
        (True, "Database already exists. Schema migrations, link repairs, and verification completed successfully!"),
        (False, "Database creation failed: disk I/O error"),
        (False, "Existing database at 'x' is corrupt or incomplete and was preserved untouched: bad header"),
    ]
    for res in cases:
        monkeypatch.setattr(stocks, "create_stockman_database", lambda _p, r=res: r)
        stocks.create_stock_database_gui(None)

    assert [t for t, _ in info_calls] == ["Success!", "Database Already Exists"]
    assert [t for t, _ in error_calls] == [
        "Partial Setup — Workbook Not Created",
        "Error!",
        "Invalid Existing Database",
    ]
