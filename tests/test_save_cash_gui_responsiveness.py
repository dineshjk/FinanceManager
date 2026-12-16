# -*- coding: utf-8 -*-
# tests/test_save_cash_gui_responsiveness.py
"""
Regression Tests for Save Cash GUI Responsiveness, Workbook Verification, & Step E Skip.

This test suite verifies linear-time `read_only=True` workbook verification in
`StockMan.representation_workbook`, Step E unchanged-advice skip in
`StockMan.advice_tracker`, and asynchronous startup/Save Cash Tkinter responsiveness
and shutdown coordination in `StockMan.stocks` and `StockMan.drive_sync`.

Key Scenarios Tested:
    • `verify_worksheets` linear-time verification and tampering detection in `read_only=True`.
    • Skipping redundant Excel regeneration when advice is unchanged.
    • Non-blocking Save Cash modal execution, main-thread prompt marshaling, window-close
      retry unblocking, and clean exit during active `Workbook.save()`.
"""

import json
import sqlite3
import threading
import time
import tkinter as tk
from pathlib import Path

import openpyxl
import pytest

from Shared import globals as shared_globals
from StockMan import (
    advice_tracker,
    drive_sync,
    investment_settings,
    portfolio_workbook,
    representation_workbook as rw,
    stock_database_setup,
    stocks,
)
from StockMan.export_errors import ConcurrencyConflictError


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
def _isolate_paths(tmp_path, monkeypatch):
    """Redirect all StockMan DB, workbook, state, and backup paths to tmp_path."""
    before = _live_data_snapshot()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = str(data_dir / "mystocks.db")
    excel_path = str(data_dir / "FinanceManager_Data.xlsx")
    state_path = str(data_dir / "startup_sync_state.json")
    backup_dir = str(data_dir / "Backup")

    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", db_path)
    monkeypatch.setattr(stock_database_setup, "STOCK_DB_PATH", db_path)
    monkeypatch.setattr(stock_database_setup, "DEFAULT_BACKUP_DIR", backup_dir)
    monkeypatch.setattr(advice_tracker, "STOCK_DB_PATH", db_path)
    monkeypatch.setattr(drive_sync, "STOCK_DB_PATH", db_path)
    monkeypatch.setattr(drive_sync, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(drive_sync, "PORTFOLIO_EXCEL_PATH", excel_path)
    monkeypatch.setattr(drive_sync, "STATE_FILE_PATH", state_path)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", False)
    monkeypatch.setattr(drive_sync, "_STARTUP_COMPLETED", False)
    monkeypatch.setattr(drive_sync, "_STARTUP_IN_PROGRESS", False)
    monkeypatch.setattr(drive_sync, "_ACTIVE_STARTUP_WORKER", None)
    drive_sync._SHUTDOWN_REQUESTED.clear()
    monkeypatch.setattr(drive_sync, "_LAST_STARTUP_DRIVE_STATE", "pending")
    monkeypatch.setattr(drive_sync, "fetch_multiple_cmp", lambda tickers: {})

    yield {
        "data_dir": data_dir,
        "db_path": db_path,
        "excel_path": excel_path,
        "state_path": state_path,
    }

    assert _live_data_snapshot() == before, "Live data directory was modified during test!"


def _create_populated_db(db_path: str, *, num_stocks: int = 90, num_tx: int = 300, num_orders: int = 400):
    """Create a realistic StockMan SQLite DB with all 20 representation tables populated."""
    ok, msg = stock_database_setup.create_stockman_database(None)
    assert ok, msg
    investment_settings.save_investment_settings(
        1000000.0, 200000.0, effective_date="2026-01-01",
        reason="Test setup", source="user", db_path=db_path,
    )
    conn = sqlite3.connect(db_path)
    try:
        for i in range(1, num_stocks + 1):
            conn.execute(
                "INSERT INTO stocks (id_stk, stk_code, short_name, company_name, isin, ticker, curr_avg_price, buy_qty, sell_qty) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (i, f"STK{i:03d}", f"S{i}", f"Company {i} Ltd", f"INE{i:09d}", f"STK{i:03d}", 100.0 + i, 10, 0),
            )
        max_c = max(num_tx, num_orders)
        for i in range(1, max_c + 1):
            conn.execute(
                "INSERT INTO contracts (id_cont, cont_no, trd_dt, settle_no, settle_dt, no_of_trades) "
                "VALUES (?, ?, '2026-01-10', 1, '2026-01-12', 1)",
                (i, f"C-{i:04d}"),
            )
        for i in range(1, num_tx + 1):
            stk_id = ((i - 1) % num_stocks) + 1
            t_type = "BUY" if i % 3 != 0 else "SELL"
            conn.execute(
                "INSERT INTO transactions "
                "(id_trd, id_stk, cont_no, trd_dt, company_name, trade_type_trd, exchange, qty_trd, wap_unit_trd, "
                "brok_unit_trd, price_lot_trd, brok_lot_trd, etc_trd, sebi_trd, sell_chrg_trd, gst_trd, stamp_trd, "
                "stt_trd, igst_trd, net_amt_trd, etc_trd_applicable, gst_trd_applicable, stt_trd_applicable, "
                "net_amt_trd_applicable, sold_qty, note_trd) "
                "VALUES (?, ?, ?, ?, ?, ?, 'NSE', 10, 100.0, 1.0, 1000.0, 10.0, 0.5, 0.05, 0.0, 1.8, 0.15, 1.0, 0.0, "
                "1013.5, 0.5, 1.8, 1.0, 1013.5, 0, '')",
                (i, stk_id, f"C-{i:04d}", "2026-01-10", f"Company {stk_id} Ltd", t_type),
            )
        for i in range(1, num_orders + 1):
            trd_id = ((i - 1) % max(1, num_tx)) + 1
            conn.execute(
                "INSERT INTO exchange_orders "
                "(id_eo, id_trd, exchange_eo, ord_no, ord_dt, trd_no, qty_eo, rate_eo, brok_unit_eo, net_rate_eo, net_total_eo, note_eo) "
                "VALUES (?, ?, 'NSE', ?, '2026-01-10', ?, 10, 100.0, 1.0, 101.0, 1010.0, '')",
                (i, trd_id, 100000000000000000 + i, 200000000000000000 + i),
            )
        for i in range(1, 41):
            conn.execute(
                "INSERT INTO advice_log (advice_date, advice_text, status, notes) VALUES (?, ?, 'Pending', ?)",
                (f"2026-02-{(i % 28) + 1:02d}", f"BUY 5 shares of STK{i:03d}", ""),
            )
        conn.commit()
    finally:
        conn.close()


def test_verify_worksheets_read_only_linear_performance_and_accuracy(_isolate_paths):
    """Multi-hundred-row 20-table verification completes in seconds in read_only=True and catches tampering."""
    db_path = _isolate_paths["db_path"]
    excel_path = _isolate_paths["excel_path"]
    _create_populated_db(db_path, num_stocks=90, num_tx=300, num_orders=400)

    _, _, seq = drive_sync._read_investment_parameters_with_seq(excel_path)
    t0 = time.perf_counter()
    res = drive_sync.export_portfolio_workbook(
        excel_path=excel_path,
        current_appetite=1000000.0,
        cash_available=50000.0,
        db_path=db_path,
        expected_seq=seq,
    )
    elapsed = time.perf_counter() - t0
    assert res.outcome == drive_sync.ExportOutcome.CANONICAL_REPLACED
    assert elapsed < 15.0, f"Realistic 20-table export took too long: {elapsed:.2f}s"

    # Re-verify read_only=True verification pass directly in isolation to enforce strict O(R*C) budget.
    conn = sqlite3.connect(db_path)
    try:
        reps = rw.materialize_representations(conn)
    finally:
        conn.close()

    wb_ro = openpyxl.load_workbook(excel_path, read_only=True, data_only=True)
    try:
        v0 = time.perf_counter()
        rw.verify_worksheets(wb_ro, reps)
        v_elapsed = time.perf_counter() - v0
    finally:
        wb_ro.close()
    assert v_elapsed < 5.0, f"read_only verify_worksheets took {v_elapsed:.2f}s (expected < 5s)"

    # Verify tampering is still caught in read_only=True mode (value mismatch & empty table row 2).
    tampered_path = Path(_isolate_paths["data_dir"]) / "tampered.xlsx"
    wb_edit = openpyxl.load_workbook(excel_path)
    wb_edit["stocks"]["B2"] = "TAMPERED"
    wb_edit.save(tampered_path)
    wb_edit.close()
    rw.restore_empty_string_cells(tampered_path, reps)
    wb_ro_bad = openpyxl.load_workbook(tampered_path, read_only=True, data_only=True)
    try:
        with pytest.raises(ValueError, match="Data mismatch in representation worksheet 'stocks' row 2"):
            rw.verify_worksheets(wb_ro_bad, reps)
    finally:
        wb_ro_bad.close()

    tampered_empty_path = Path(_isolate_paths["data_dir"]) / "tampered_empty.xlsx"
    wb_edit = openpyxl.load_workbook(excel_path)
    wb_edit["demerger_events"]["A2"] = "UNEXPECTED"
    wb_edit.save(tampered_empty_path)
    wb_edit.close()
    rw.restore_empty_string_cells(tampered_empty_path, reps)
    wb_ro_empty_bad = openpyxl.load_workbook(tampered_empty_path, read_only=True, data_only=True)
    try:
        with pytest.raises(ValueError, match="non-null placeholder row 2"):
            rw.verify_worksheets(wb_ro_empty_bad, reps)
    finally:
        wb_ro_empty_bad.close()


def test_step_e_unchanged_advice_skips_redundant_excel_regeneration(_isolate_paths, monkeypatch):
    """Calling auto_update_advice_from_pick_of_the_day with unchanged advice does not rebuild Excel."""
    db_path = _isolate_paths["db_path"]
    excel_path = _isolate_paths["excel_path"]
    _create_populated_db(db_path, num_stocks=2, num_tx=0, num_orders=0)

    report = """# Daily Pick of the Day
**Date:** 2026-12-16
**Winner:** Company 1 Ltd (STK001)
- Action: BUY 5 shares of STK001 at CMP (~100).
"""
    export_calls = []
    orig_update = drive_sync.update_portfolio_excel

    def _spy_update(**kw):
        export_calls.append(kw)
        return orig_update(**kw)

    monkeypatch.setattr(drive_sync, "update_portfolio_excel", _spy_update)

    res1 = advice_tracker.auto_update_advice_from_pick_of_the_day(
        report_text_or_path=report,
        db_path=db_path,
        excel_path=excel_path,
        trigger_drive_upload=False,
        update_excel=True,
    )
    assert res1 is not None and res1["is_new"] is True
    assert len(export_calls) == 1
    assert Path(excel_path).exists()

    res2 = advice_tracker.auto_update_advice_from_pick_of_the_day(
        report_text_or_path=report,
        db_path=db_path,
        excel_path=excel_path,
        trigger_drive_upload=False,
        update_excel=True,
    )
    assert res2 is not None and res2["is_new"] is False and res2["is_updated"] is False
    assert len(export_calls) == 1, "Unchanged advice must not trigger redundant Excel rebuild"


def test_save_cash_gui_does_not_freeze_and_completes_async(_isolate_paths, monkeypatch):
    """Live Tkinter test: clicking Save Cash closes modal immediately and keeps GUI responsive during export."""
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Live Tkinter display unavailable: {exc}")

    db_path = _isolate_paths["db_path"]
    excel_path = _isolate_paths["excel_path"]
    state_path = _isolate_paths["state_path"]
    _create_populated_db(db_path, num_stocks=5, num_tx=5, num_orders=5)
    _, _, seq = drive_sync._read_investment_parameters_with_seq(excel_path)
    drive_sync.export_portfolio_workbook(
        excel_path=excel_path,
        current_appetite=1000000.0,
        cash_available=25000.0,
        db_path=db_path,
        expected_seq=seq,
    )

    entered_export = threading.Event()
    allow_export_finish = threading.Event()
    orig_export = drive_sync.export_portfolio_workbook
    export_thread_ids = []

    def _gated_export(*args, **kwargs):
        export_thread_ids.append(threading.get_ident())
        entered_export.set()
        assert allow_export_finish.wait(timeout=5.0), "Timed out waiting to release export gate"
        return orig_export(*args, **kwargs)

    monkeypatch.setattr(drive_sync, "export_portfolio_workbook", _gated_export)

    observations = {
        "clicked_save": False,
        "ticks_during_export": 0,
        "menu_win": None,
        "notice_shown": False,
    }

    def _find_button(widget, label):
        for child in widget.winfo_children():
            if isinstance(child, tk.Button) and child.cget("text") == label:
                return child
            found = _find_button(child, label)
            if found is not None:
                return found
        return None

    def _drive_gui():
        if not observations["clicked_save"]:
            for w in root.winfo_children():
                if isinstance(w, tk.Toplevel) and w.title() == "Stock Portfolio Management":
                    observations["menu_win"] = w
                for sub in w.winfo_children():
                    if isinstance(sub, tk.Toplevel) and sub.title() == "Available Cash — StockMan":
                        btn = _find_button(sub, "Save Cash")
                        if btn is not None:
                            observations["clicked_save"] = True
                            btn.invoke()
                            break
            root.after(25, _drive_gui)
            return

        if entered_export.is_set() and not allow_export_finish.is_set():
            observations["ticks_during_export"] += 1
            # Once we've proven the Tkinter event loop kept pumping ticks while Step C is blocked,
            # release Step C to finish on the background thread.
            if observations["ticks_during_export"] >= 3:
                allow_export_finish.set()
            root.after(20, _drive_gui)
            return

        menu_win = observations["menu_win"]
        if menu_win is not None and stocks._is_window_valid(menu_win):
            active_notice = getattr(menu_win, "_active_startup_notice", None)
            if active_notice is not None and stocks._is_window_valid(active_notice):
                observations["notice_shown"] = True
                menu_win.destroy()
                return
        root.after(25, _drive_gui)

    try:
        root.geometry("1x1+-10000+-10000")
        root.after(50, _drive_gui)
        root.after(10000, lambda: root.destroy() if stocks._is_window_valid(root) else None)
        stocks.show_stock_portfolio_menu(root)
    finally:
        allow_export_finish.set()
        if stocks._is_window_valid(root):
            root.destroy()

    assert observations["clicked_save"] is True
    assert observations["ticks_during_export"] >= 3, "Tkinter event loop froze while Step C export ran!"
    assert observations["notice_shown"] is True
    assert len(export_thread_ids) == 1
    assert export_thread_ids[0] != threading.main_thread().ident
    persisted = json.loads(Path(state_path).read_text(encoding="utf-8"))
    assert persisted["workbook_state"] == "canonical_replaced"
    assert persisted["confirmed_cash"] == 25000.0


def test_async_startup_marshals_retry_and_conflict_reprompt_to_main_thread(_isolate_paths, monkeypatch):
    """Retry decider, conflict notice, and cash re-prompt run on main thread even when worker triggers them."""
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Live Tkinter display unavailable: {exc}")

    db_path = _isolate_paths["db_path"]
    excel_path = _isolate_paths["excel_path"]
    _create_populated_db(db_path, num_stocks=2, num_tx=1, num_orders=1)
    _, _, seq = drive_sync._read_investment_parameters_with_seq(excel_path)
    drive_sync.export_portfolio_workbook(
        excel_path=excel_path,
        current_appetite=1000000.0,
        cash_available=10000.0,
        db_path=db_path,
        expected_seq=seq,
    )

    main_tid = threading.main_thread().ident
    observed_threads = {"prompt": [], "retry": [], "conflict_notice": []}
    prompt_calls = {"n": 0}

    def _fake_cash_prompt(parent=None, default_cash=0.0):
        observed_threads["prompt"].append(threading.get_ident())
        prompt_calls["n"] += 1
        return 12000.0 if prompt_calls["n"] == 1 else 15000.0

    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", _fake_cash_prompt)
    monkeypatch.setattr(
        drive_sync,
        "_notify_concurrency_conflict",
        lambda parent, msg: observed_threads["conflict_notice"].append(threading.get_ident()),
    )

    from tkinter import messagebox
    monkeypatch.setattr(
        messagebox,
        "askretrycancel",
        lambda *a, **kw: observed_threads["retry"].append(threading.get_ident()) or False,
    )

    orig_export = drive_sync.export_portfolio_workbook
    export_attempts = {"n": 0}

    def _export_with_conflict_then_retry_prompt(*args, **kwargs):
        export_attempts["n"] += 1
        if export_attempts["n"] == 1:
            raise ConcurrencyConflictError("simulated seq mismatch")
        # Exercise retry_decider from the background worker thread!
        rd = kwargs.get("retry_decider")
        assert rd is not None
        assert rd(excel_path, "replace canonical portfolio workbook", PermissionError("locked")) is False
        return orig_export(*args, **kwargs)

    monkeypatch.setattr(drive_sync, "export_portfolio_workbook", _export_with_conflict_then_retry_prompt)

    try:
        root.withdraw()
        ctx = stocks._init_startup_event_context(root)
        stocks._launch_startup_sequence_async(root, ctx)

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            root.update()
            if getattr(root, "_active_startup_notice", None) is not None or (
                not drive_sync._STARTUP_IN_PROGRESS and export_attempts["n"] >= 2
            ):
                break
            time.sleep(0.02)
    finally:
        if stocks._is_window_valid(root):
            root.destroy()

    assert export_attempts["n"] == 2
    assert observed_threads["prompt"] == [main_tid, main_tid]
    assert observed_threads["conflict_notice"] == [main_tid]
    assert observed_threads["retry"] == [main_tid]


def test_window_close_mid_export_unblocks_worker_retry_decider(_isolate_paths, monkeypatch):
    """Closing the StockMan window mid-export unblocks any pending retry_decider without hanging."""
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Live Tkinter display unavailable: {exc}")

    db_path = _isolate_paths["db_path"]
    excel_path = _isolate_paths["excel_path"]
    _create_populated_db(db_path, num_stocks=2, num_tx=1, num_orders=1)
    _, _, seq = drive_sync._read_investment_parameters_with_seq(excel_path)
    drive_sync.export_portfolio_workbook(
        excel_path=excel_path,
        current_appetite=1000000.0,
        cash_available=10000.0,
        db_path=db_path,
        expected_seq=seq,
    )

    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 10000.0)

    worker_entered = threading.Event()
    close_done = threading.Event()
    worker_finished = threading.Event()
    retry_result = {}

    def _export_after_close(*args, **kwargs):
        worker_entered.set()
        assert close_done.wait(timeout=5.0)
        rd = kwargs.get("retry_decider")
        t0 = time.monotonic()
        retry_result["val"] = rd(excel_path, "replace canonical portfolio workbook", PermissionError("locked"))
        retry_result["elapsed"] = time.monotonic() - t0
        worker_finished.set()
        raise drive_sync.PortfolioExportError("aborted after window close")

    monkeypatch.setattr(drive_sync, "export_portfolio_workbook", _export_after_close)

    try:
        root.withdraw()
        win = tk.Toplevel(root)
        win.withdraw()
        ctx = stocks._init_startup_event_context(win)
        stocks._launch_startup_sequence_async(win, ctx)
        assert worker_entered.wait(timeout=5.0)
        win.destroy()
        root.update()
        close_done.set()
        assert worker_finished.wait(timeout=5.0), "Worker hung in retry_decider after window closed"
    finally:
        close_done.set()
        if stocks._is_window_valid(root):
            root.destroy()

    assert retry_result["val"] is False
    assert retry_result["elapsed"] < 1.0


def test_exit_during_active_wb_save_waits_for_openpyxl_cleanup_without_winerror32(_isolate_paths, monkeypatch):
    """Exiting while StockMan-StartupSync is inside wb.save() waits cleanly and avoids WinError 32."""
    import openpyxl.worksheet._writer as ox_writer

    db_path = _isolate_paths["db_path"]
    excel_path = _isolate_paths["excel_path"]
    state_path = _isolate_paths["state_path"]
    _create_populated_db(db_path, num_stocks=10, num_tx=10, num_orders=10)
    _, _, seq = drive_sync._read_investment_parameters_with_seq(excel_path)
    drive_sync.export_portfolio_workbook(
        excel_path=excel_path,
        current_appetite=1000000.0,
        cash_available=10000.0,
        db_path=db_path,
        expected_seq=seq,
    )

    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 77777.0)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", True)
    creds_file = Path(_isolate_paths["data_dir"]) / "creds.json"
    creds_file.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(drive_sync, "get_credentials_file", lambda: str(creds_file))
    drive_calls = []
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda: drive_calls.append("svc") or object())
    monkeypatch.setattr(drive_sync, "upload_portfolio_to_drive", lambda *a, **kw: drive_calls.append("up"))

    save_started = threading.Event()
    orig_save = openpyxl.workbook.workbook.Workbook.save

    def _slow_save(self, filename):
        save_started.set()
        time.sleep(0.25)
        return orig_save(self, filename)

    monkeypatch.setattr(openpyxl.workbook.workbook.Workbook, "save", _slow_save)

    done_statuses = []
    done_event = threading.Event()

    def _on_complete(st):
        done_statuses.append(st)
        done_event.set()

    try:
        res = drive_sync.run_startup_sequence(
            parent=None,
            interactive=True,
            db_path=db_path,
            excel_path=excel_path,
            state_file=state_path,
            on_complete=_on_complete,
        )
        assert res["completion_status"] == "in_progress"
        assert res["worker_started"] is True
        assert save_started.wait(timeout=5.0), "Worker never entered Workbook.save"

        # Simulate process exit: our atexit hook runs before _openpyxl_shutdown
        drive_sync._wait_for_startup_worker_on_exit(timeout=10.0)
        ox_writer._openpyxl_shutdown()
        assert done_event.wait(timeout=2.0)
    finally:
        drive_sync._SHUTDOWN_REQUESTED.clear()

    assert len(done_statuses) == 1
    assert done_statuses[0]["completion_status"] == "local_complete_drive_pending"
    assert drive_calls == [], "Remote Drive sync should be skipped when shutdown is requested"
    assert not list(Path(_isolate_paths["data_dir"]).glob(".stockman_export_*.tmp.xlsx"))
    _, cash_saved, _ = drive_sync._read_investment_parameters_with_seq(excel_path)
    assert cash_saved == 77777.0

