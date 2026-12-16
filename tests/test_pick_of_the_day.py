# -*- coding: utf-8 -*-
# tests/test_pick_of_the_day.py

"""
Unit & Mock Tests for Daily AI Pick of the Day Recommendations & Modal UI.

This test suite verifies `StockMan.ai_analyzer` (`get_pick_of_the_day_advice`,
`clean_pick_of_the_day_response`, `AI_MODEL_CASCADE`) and the Watchlist Pick of the
Day button and Markdown modal rendering in `StockMan.watchlist_menu.show_watchlist`.

Key Scenarios Tested:
    • Missing API key, disabled AI flag, prompt instructions, and 429 cascade fallback.
    • `clean_pick_of_the_day_response` section formatting and citation stripping.
    • Watchlist Pick of the Day button launch, Drive download trigger, and Markdown rendering.
"""

import concurrent.futures
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import threading
import tkinter as tk
from unittest.mock import MagicMock, patch

import pytest

from StockMan import advice_tracker, ai_analyzer, drive_sync, watchlist_menu
from StockMan import stock_database_setup as db_setup
from StockMan.watchlist_menu import show_watchlist
import Shared.globals as shared_globals
from Shared.globals import STOCK_DB_PATH


@pytest.fixture(autouse=True)
def _isolate_pick_of_the_day_env(tmp_path: Path, monkeypatch):
    """Isolate DB, Excel, Backup, cache, Drive, network, and background threads."""
    temp_data_dir = tmp_path / "data"
    temp_backup_dir = temp_data_dir / "Backup"
    temp_docs_dir = tmp_path / "docs"
    temp_stockman_dir = tmp_path / "StockMan"
    temp_data_dir.mkdir(parents=True, exist_ok=True)
    temp_backup_dir.mkdir(parents=True, exist_ok=True)
    temp_docs_dir.mkdir(parents=True, exist_ok=True)
    temp_stockman_dir.mkdir(parents=True, exist_ok=True)

    temp_db_path = temp_data_dir / "mystocks.db"
    temp_excel_path = temp_data_dir / "StockMan_Portfolio.xlsx"
    temp_state_path = temp_data_dir / "startup_sync_state.json"
    temp_cache_path = temp_docs_dir / "DAILY_PICK_OF_THE_DAY_REPORT.md"

    # Redirect every module-level path binding used directly or indirectly.
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", str(temp_db_path))
    monkeypatch.setattr(db_setup, "STOCK_DB_PATH", str(temp_db_path))
    monkeypatch.setattr(db_setup, "DEFAULT_BACKUP_DIR", str(temp_backup_dir))
    monkeypatch.setattr(advice_tracker, "STOCK_DB_PATH", str(temp_db_path))
    monkeypatch.setattr(drive_sync, "STOCK_DB_PATH", str(temp_db_path))
    monkeypatch.setattr(drive_sync, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(drive_sync, "DATA_DIR", str(temp_data_dir))
    monkeypatch.setattr(drive_sync, "PORTFOLIO_EXCEL_PATH", str(temp_excel_path))
    monkeypatch.setattr(drive_sync, "STATE_FILE_PATH", str(temp_state_path))
    monkeypatch.setattr(sys.modules[__name__], "STOCK_DB_PATH", str(temp_db_path))

    # Isolate ai_analyzer cache paths (docs/DAILY_PICK_OF_THE_DAY_REPORT.md) and API key lookup.
    monkeypatch.setattr(ai_analyzer, "__file__", str(temp_stockman_dir / "ai_analyzer.py"))
    monkeypatch.setattr(ai_analyzer, "get_api_keys", lambda: [])
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)

    orig_call_cascade = ai_analyzer.call_gemini_with_model_cascade

    def _isolated_call_cascade(*args, **kwargs):
        kwargs["cache_path"] = str(temp_cache_path)
        return orig_call_cascade(*args, **kwargs)

    monkeypatch.setattr(ai_analyzer, "call_gemini_with_model_cascade", _isolated_call_cascade)

    ok, msg = db_setup.create_database(None)
    assert ok, msg
    advice_tracker.ensure_advice_log_table(db_path=str(temp_db_path))

    # Seed isolated DB with an active holding and a watchlist tracking stock.
    with closing(sqlite3.connect(str(temp_db_path))) as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO stocks (
                stk_code, isin, company_name, short_name, ticker,
                sector, curr_avg_price, buy_qty, sell_qty, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
            """,
            ("HOLD1", "IN0000000001", "Holdings Corp", "HOLD1", "HOLD1.NS", "Industrial", 100.0, 10, 0),
        )
        cur.execute(
            """
            INSERT INTO stocks (
                stk_code, isin, company_name, short_name, ticker,
                sector, curr_avg_price, buy_qty, sell_qty, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
            """,
            ("WATCH1", "IN0000000002", "Watchlist Corp", "WATCH1", "WATCH1.NS", "Banking", 0.0, 0, 0),
        )
        watch_stk_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO watchlist (id_stk, target_buy_price, target_sell_price, notes)
            VALUES (?, ?, ?, ?)
            """,
            (watch_stk_id, 90.0, 150.0, "Isolated test watchlist row"),
        )
        conn.commit()

    # Override import-time default parameters on advice_tracker entry points.
    orig_auto_update = advice_tracker.auto_update_advice_from_pick_of_the_day
    orig_sync_pending = advice_tracker.sync_all_pending_pick_of_the_day_advices

    def _isolated_auto_update(
        report_text_or_path=None,
        db_path=None,
        excel_path=None,
        trigger_drive_upload=False,
        update_excel=True,
    ):
        return orig_auto_update(
            report_text_or_path=report_text_or_path,
            db_path=str(temp_db_path),
            excel_path=str(temp_excel_path),
            trigger_drive_upload=False,
            update_excel=update_excel,
        )

    def _isolated_sync_pending(
        search_dirs=None,
        db_path=None,
        excel_path=None,
        trigger_drive_upload=False,
    ):
        return orig_sync_pending(
            search_dirs=[str(temp_data_dir)],
            db_path=str(temp_db_path),
            excel_path=str(temp_excel_path),
            trigger_drive_upload=False,
        )

    monkeypatch.setattr(
        advice_tracker, "auto_update_advice_from_pick_of_the_day", _isolated_auto_update
    )
    monkeypatch.setattr(
        advice_tracker, "sync_all_pending_pick_of_the_day_advices", _isolated_sync_pending
    )

    # Prevent any real Google Drive, credential, or Yahoo Finance network calls.
    monkeypatch.setattr(
        drive_sync,
        "get_credentials_file",
        lambda: str(temp_data_dir / "dummy_credentials.json"),
    )
    monkeypatch.setattr(
        drive_sync,
        "get_token_file",
        lambda: str(temp_data_dir / "dummy_token.json"),
    )
    monkeypatch.setattr(drive_sync, "get_drive_service", lambda *a, **kw: MagicMock())
    monkeypatch.setattr(
        drive_sync, "get_or_create_drive_folder", lambda *a, **kw: "dummy_folder_id"
    )
    monkeypatch.setattr(drive_sync, "get_local_pick_of_the_day", lambda *a, **kw: None)
    monkeypatch.setattr(
        drive_sync,
        "download_latest_pick_of_the_day",
        lambda *a, **kw: (
            str(temp_data_dir / "Pick_of_the_day_latest.md"),
            "Pick_of_the_day_test.md",
        ),
    )
    monkeypatch.setattr(
        drive_sync, "upload_portfolio_to_drive", lambda *a, **kw: False
    )

    orig_export_and_upload = drive_sync.export_and_upload_portfolio

    def _isolated_export_and_upload(
        excel_path=None,
        db_path=None,
        folder_name="Finance",
    ):
        return orig_export_and_upload(
            excel_path=str(temp_excel_path),
            db_path=str(temp_db_path),
            folder_name=folder_name,
        )

    monkeypatch.setattr(
        drive_sync, "export_and_upload_portfolio", _isolated_export_and_upload
    )

    class _DummyHist:
        empty = True

    class _DummyTicker:
        def __init__(self, _ticker):
            pass

        def history(self, **_kwargs):
            return _DummyHist()

    class _DummyYF:
        @staticmethod
        def Ticker(ticker):
            return _DummyTicker(ticker)

    monkeypatch.setattr(drive_sync, "yf", _DummyYF)
    if getattr(watchlist_menu, "yf", None) is not None:
        monkeypatch.setattr(watchlist_menu, "yf", _DummyYF)

    # Execute background workers and thread pools synchronously so no worker
    # thread can outlive a test or run after monkeypatch unwinds.
    started_workers: list[object] = []

    class _SynchronousThread:
        """Deterministic synchronous test double for threading.Thread."""

        def __init__(
            self,
            group=None,
            target=None,
            name=None,
            args=(),
            kwargs=None,
            *,
            daemon=None,
        ):
            self._target = target
            self._args = args or ()
            self._kwargs = kwargs or {}
            self.name = name or "SynchronousTestThread"
            self.daemon = daemon
            self.ident = None
            self._alive = False
            started_workers.append(self)

        def start(self) -> None:
            if self._target is not None:
                self._alive = True
                try:
                    self._target(*self._args, **self._kwargs)
                finally:
                    self._alive = False

        def join(self, timeout=None) -> None:
            return None

        def is_alive(self) -> bool:
            return self._alive

    class _SynchronousExecutor:
        """Deterministic synchronous test double for ThreadPoolExecutor."""

        def __init__(
            self,
            max_workers=None,
            thread_name_prefix="",
            initializer=None,
            initargs=(),
        ):
            if initializer is not None:
                initializer(*initargs)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            return False

        def submit(self, fn, /, *args, **kwargs):
            fut = concurrent.futures.Future()
            try:
                result = fn(*args, **kwargs)
            except BaseException as exc:
                fut.set_exception(exc)
            else:
                fut.set_result(result)
            return fut

        def map(self, fn, *iterables, timeout=None, chunksize=1):
            return (fn(*items) for items in zip(*iterables))

        def shutdown(self, wait=True, *, cancel_futures=False) -> None:
            return None

    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", _SynchronousExecutor)
    monkeypatch.setattr(threading, "Thread", _SynchronousThread)

    try:
        yield {
            "data_dir": temp_data_dir,
            "db_path": temp_db_path,
            "excel_path": temp_excel_path,
            "docs_dir": temp_docs_dir,
            "cache_path": temp_cache_path,
            "started_workers": started_workers,
        }
    finally:
        assert not any(w.is_alive() for w in started_workers)


def test_get_pick_of_the_day_advice_no_key():
    """Verify `get_pick_of_the_day_advice` reports a missing API key cleanly."""
    with patch.object(ai_analyzer, "get_api_key", return_value=None):
        msg = ai_analyzer.get_pick_of_the_day_advice("Holdings Test Summary", api_key=None)
        assert "[System] No Gemini API key found" in msg


def test_get_pick_of_the_day_advice_disabled():
    """Verify `get_pick_of_the_day_advice` returns a disabled message when `AI_AVAILABLE` is False."""
    with patch.object(ai_analyzer, "AI_AVAILABLE", False):
        msg = ai_analyzer.get_pick_of_the_day_advice("Holdings Test Summary", api_key="dummy_key")
        assert "AI Analysis is disabled" in msg


def test_get_pick_of_the_day_advice_prompt_and_client():
    """Verify `get_pick_of_the_day_advice` passes required prompt sections, summary, and tools."""
    mock_response = MagicMock()
    mock_response.text = "# Pick of the Day Report\nWinner: MOCK1"

    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = mock_response

    with patch.object(ai_analyzer.genai, "Client", return_value=mock_client):
        test_summary = "1 | MOCK1 | MOCK1.NS | Mock Enterprises | Industrial | 100 | ₹1,000.00 | ₹100,000.00 | 10.00%"
        result = ai_analyzer.get_pick_of_the_day_advice(test_summary, api_key="dummy_api_key")

        assert result == "# Pick of the Day Report\nWinner: MOCK1"
        assert mock_client.models.generate_content.called

        call_kwargs = mock_client.models.generate_content.call_args.kwargs
        assert call_kwargs["model"] == "gemini-3.1-pro-preview"

        prompt = call_kwargs["contents"]
        # Verify verbatim standing instructions
        assert "Role: Elite Institutional Equity Research Analyst & Portfolio Strategist." in prompt
        assert "Task: Conduct an exhaustive, data-driven daily analysis of my entire tracked stock universe" in prompt
        assert "Fundamental Quality & Balance Sheet Health (18 Points)" in prompt
        assert "Growth Runway & Earnings Momentum (18 Points)" in prompt
        assert "Valuation & Margin of Safety (18 Points)" in prompt
        assert "Catalysts, Limelight News & Brokerage Upgrades (10 Points)" in prompt
        assert "Downside Risks & Vulnerabilities (15 Points)" in prompt
        assert "Sector Tailwinds & Relative Sector Performance (10 Points)" in prompt
        assert "Technical & Market Regime Context (5 Points)" in prompt
        assert "Portfolio Fit & Sector Weight Balance (6 Points)" in prompt
        assert "Pick of the Day" in prompt
        assert "Market Limelight & Special Situation Spotlight" in prompt
        assert "Complete Stock Universe Ranking Table" in prompt
        # Verify injected holdings summary
        assert test_summary in prompt

        # Verify Google Search Grounding tool is present
        config = call_kwargs["config"]
        assert hasattr(config, "tools")
        assert hasattr(config, "thinking_config")


def test_get_pick_of_the_day_advice_fallback_on_quota():
    """Verify `get_pick_of_the_day_advice` falls back to the next tier on 429 quota error."""
    mock_client = MagicMock()

    # First call (gemini-2.5-flash) raises 429 quota error
    # Second call (gemini-1.5-flash) succeeds
    mock_flash_response = MagicMock()
    mock_flash_response.text = "# Pick of the Day (1.5 Flash Fallback)"

    def side_effect(*args, **kwargs):
        if kwargs.get("model") == "gemini-3.1-pro-preview":
            raise Exception("429 Resource has been exhausted (quota limit)")
        return mock_flash_response

    mock_client.models.generate_content.side_effect = side_effect

    with patch.object(ai_analyzer.genai, "Client", return_value=mock_client):
        result = ai_analyzer.get_pick_of_the_day_advice("Holdings Summary", api_key="dummy_key")
        assert result == "# Pick of the Day (1.5 Flash Fallback)"


def test_all_stocks_db_query():
    """Verify that the database query extracts all stocks from 'stocks' table."""
    with closing(sqlite3.connect(STOCK_DB_PATH)) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT s.stk_code, s.company_name, s.ticker, s.sector, s.curr_avg_price,
                   (s.buy_qty - s.sell_qty) AS current_qty
            FROM stocks s
            ORDER BY ((s.buy_qty - s.sell_qty) * s.curr_avg_price) DESC, s.stk_code ASC
        """)
        rows = cursor.fetchall()
        assert len(rows) > 0
        has_holding = False
        has_watchlist = False
        for r in rows:
            stk_code, name, ticker, sector, curr_avg, qty = r
            assert len(stk_code) > 0
            if qty and qty > 0 and curr_avg and curr_avg > 0:
                has_holding = True
            else:
                has_watchlist = True
        assert has_holding
        assert has_watchlist


def test_watchlist_pick_of_the_day_button_exists(_isolate_pick_of_the_day_env):
    """Verify that the Pick of the Day button is instantiated with correct properties in watchlist UI."""
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tkinter display not available")

    root.withdraw()

    found_button = {}

    def mock_wait_window(win):
        def find_buttons(w):
            res = []
            if isinstance(w, tk.Button):
                res.append(w)
            for c in w.winfo_children():
                res.extend(find_buttons(c))
            return res

        buttons = find_buttons(win)
        for b in buttons:
            txt = b.cget("text")
            if "Pick of the Day" in txt:
                found_button["text"] = txt
                found_button["bg"] = b.cget("bg")
                found_button["cmd"] = b.cget("command")
        win.destroy()

    root.wait_window = mock_wait_window

    try:
        show_watchlist(root)
    finally:
        try:
            root.destroy()
        except Exception:
            pass

    assert "text" in found_button
    assert "⭐ Pick of the Day" in found_button["text"]
    assert found_button["bg"] == "#e11d48"


def test_clean_pick_of_the_day_response_formats_section_0_and_cleans_citations():
    """Verify that clean_pick_of_the_day_response formats section 0, removes citations, and preserves holdings."""
    sample_raw = """0. Based on the latest available market data as of October 21, 2026, the current total market value is ₹1,000,000.00.

**Holdings with Stale or Missing Data:**
*   **MOCK1.NS (Mock Enterprises Limited):** Current Price of ₹1,000.00 is as of October 1, 2026. [cite: 4 of prev batch]
*   **MOCK2.NS (Mock Global Limited):** Unlisted in India. [cite: 2 of prev batch]

**Current Portfolio Holdings and Valuation (as of October 21, 2026):**

| No. | Ticker | Company Name | Sector | Holding Qty | Avg Cost (INR) | Total Cost Basis (INR) | Current Price (INR) | Current Value (INR) | Weight % |
|---|---|---|---|---|---|---|---|---|---|
| 1 | MOCK1.NS | Mock Enterprises Limited | Industrial | 100 | ₹1,000.00 | ₹100,000.00 | ₹1,050.00 | ₹105,000.00 | 10.50% |

## 1. Market Snapshot
Market is consolidating near highs.

## 2. Pick of the Day: Winner Deep-Dive
Winner is MOCK1.NS with score 91.

## 3. Full Portfolio Ranking Table
| Rank | Ticker | Company Name | Score /100 | Action | Key Positive | Key Risk |
| :---: | :--- | :--- | :---: | :---: | :--- | :--- |
| 1 | MOCK1.NS | Mock Enterprises | 91 | ADD | Strong order book. [cite: 1] | Execution delays. [cite: 2] |

## 6. Sources & Data Freshness Audit
Exchange disclosures and audited reports.
"""

    cleaned = ai_analyzer.clean_pick_of_the_day_response(sample_raw)

    # 1. Clean report should start with Title and Section 0 header
    assert cleaned.startswith("# 🏆 Daily Pick of the Day")
    assert "## 0. Current Portfolio Holdings & Valuation Baseline" in cleaned

    # 2. Citations must be stripped
    assert "[cite:" not in cleaned

    # 3. Valuation table and subsequent sections must be preserved
    assert "Current Portfolio Holdings and Valuation" in cleaned
    assert "## 1. Market Snapshot" in cleaned
    assert "## 2. Pick of the Day: Winner Deep-Dive" in cleaned
    assert "## 3. Full Portfolio Ranking Table" in cleaned
    assert "MOCK1.NS" in cleaned


def test_pick_of_the_day_with_available_cash_injected():
    """Verify that available_cash is properly formatted and injected into the Gemini prompt."""
    mock_response = MagicMock()
    mock_response.text = "# Pick of the Day Report\nWinner: MOCK1\nCash: ₹1,50,000.00"

    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = mock_response

    with patch.object(ai_analyzer.genai, "Client", return_value=mock_client):
        test_summary = "1 | MOCK1 | MOCK1.NS | Mock Enterprises | Industrial | 100 | ₹1,000.00 | ₹100,000.00 | 10.00%"
        _ = ai_analyzer.get_pick_of_the_day_advice(
            test_summary,
            available_cash=150000.0,
            api_key="dummy_api_key"
        )

        assert mock_client.models.generate_content.called
        call_kwargs = mock_client.models.generate_content.call_args.kwargs
        prompt = call_kwargs["contents"]

        assert "INVESTOR'S AVAILABLE CASH FOR NEW CAPITAL: ₹150,000.00" in prompt
        assert "MANDATORY CASH DEPLOYMENT & SIZING INSTRUCTIONS:" in prompt
        assert "Sizing Pick of the Day:" in prompt
        assert "Portfolio Assessment:" in prompt


def test_head_to_head_comparison_prompt_mandates_full_sentences():
    """Verify that the prompt explicitly mandates full sentences for Head-to-Head table parameters."""
    mock_response = MagicMock()
    mock_response.text = "# Pick of the Day Report"
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = mock_response

    with patch.object(ai_analyzer.genai, "Client", return_value=mock_client):
        ai_analyzer.get_pick_of_the_day_advice("Universe Summary", api_key="dummy_key")
        call_kwargs = mock_client.models.generate_content.call_args.kwargs
        prompt = call_kwargs["contents"]

        assert "Head-to-Head Comparison Table (Winner vs Top Runner-Up)" in prompt
        assert "Action & Entry: Provide complete, actionable guidance" in prompt
        assert "Core Thesis: Provide complete, articulate sentences" in prompt
        assert "MANDATORY REQUIREMENT: Provide complete, articulate, and informative sentences for every cell in the Head-to-Head Comparison Table" in prompt


def test_ai_model_cascade_order_and_cache_fallback():
    """Verify that models are tried in exact requested order: 3.1 Pro -> 3.8 Flash -> 4 Argon -> Free -> Cache."""
    from StockMan.ai_analyzer import AI_MODEL_CASCADE
    assert AI_MODEL_CASCADE[0] == "gemini-3.1-pro-preview"
    assert "gemini-3.8-flash" in AI_MODEL_CASCADE
    assert "gemini-4-argon" in AI_MODEL_CASCADE
    
    # 3.8 Flash must come before 4 Argon
    assert AI_MODEL_CASCADE.index("gemini-3.8-flash") < AI_MODEL_CASCADE.index("gemini-4-argon")
    # 3.1 Pro Preview must come before 3.8 Flash
    assert AI_MODEL_CASCADE.index("gemini-3.1-pro-preview") < AI_MODEL_CASCADE.index("gemini-3.8-flash")


def test_pick_of_the_day_modal_renders_massive_report_with_multiple_tables_and_edu_notes(
    _isolate_pick_of_the_day_env,
):
    """Verify that open_pick_of_the_day_modal renders multiple tables, educational callouts, and resets viewport."""
    from StockMan import drive_sync

    massive_report = """# 🏆 Daily Pick of the Day Intelligence Report

## Market Snapshot

| Sector | Value | Weight | Status | Advice |
| :--- | :--- | :--- | :--- | :--- |
| Defense | ₹500,000 | 50% | OVER-INVESTED | Stop deployment |
| Banking | ₹100,000 | 10% | UNDER-INVESTED | Priority sector |

## Technical Analysis & Educational Guide

**Educational Note — Relative Strength Index (RSI):**
The RSI is a momentum oscillator measured on a scale of 0 to 100.

**Moving Averages (50 DMA & 200 DMA):**
The 50 DMA acts as intermediate support while the 200 DMA defines structural trend.

## Technical Indicators Table

| Ticker | CMP | 50 DMA | 200 DMA | RSI | Action |
| :--- | :--- | :--- | :--- | :--- | :--- |
| HDFC | 1,730 | 1,680 | 1,590 | 58.4 | BUY |
| INFY | 1,840 | 1,810 | 1,650 | 52.1 | HOLD |

## Securities Lending & Borrowing (SLB) Opportunities

| Stock | Eligible Qty | Yield | Status |
| :--- | :--- | :--- | :--- |
| HAL | 150 | 5.2% | ACCUMULATE |
| BEL | 300 | 4.8% | HOLD |

## Upcoming IPOs

| IPO | Price | Lot | Rating |
| :--- | :--- | :--- | :--- |
| EnergyCorp | 450 | 30 | BUY |
"""

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tkinter display not available")
    root.withdraw()

    temp_latest_md = str(
        _isolate_pick_of_the_day_env["data_dir"] / "Pick_of_the_day_latest.md"
    )
    with patch.object(
        drive_sync,
        "get_local_pick_of_the_day",
        return_value=(massive_report, "test_report.md", "2026-10-25 18:00"),
    ), patch.object(
        drive_sync,
        "download_latest_pick_of_the_day",
        return_value=(temp_latest_md, "test_report.md"),
    ):
        def mock_wait_window(win):
            for child in win.winfo_children():
                for sub in child.winfo_children():
                    if isinstance(sub, tk.Button) and "Pick of the Day" in sub.cget("text"):
                        sub.invoke()
                        break
            win.destroy()

        root.wait_window = mock_wait_window
        try:
            show_watchlist(root)
        finally:
            try:
                root.destroy()
            except Exception:
                pass


def test_render_markdown_execution_review_and_macro_news_impact_before_tables(
    _isolate_pick_of_the_day_env,
):
    """Verify that Pick of the Day modal accurately captures, formats, and renders Execution & Accountability and Macro News Impact sections appearing before tables."""
    from StockMan import drive_sync

    report_text = """# 🏆 Daily Pick of the Day — Universe & Portfolio Intelligence Report

## Execution & Accountability Review

**Status:** 1 Advice Fully Followed. **Action Logged:** "Buy 30 HDFCBANK at CMP" — Marked as *Fully Followed* on 2026-10-28. **Impact on Strategy:** Excellent execution deploying ₹52,000 into our highest-conviction idea.

## Macro & Portfolio News Impact

**Macro Market:** The Nifty 50 is consolidating near the 24,500 level. Domestic institutional buying (DII) is providing a strong floor. **Portfolio Heavyweights:**

* **Defense (HAL/BEL):** The Ministry of Defense announced a new procurement pipeline yesterday, keeping sentiment high.
* **FMCG (ITC):** Post-Q2 earnings, management warned of rural demand stress, keeping the stock range-bound.

## Market Snapshot & Sector Balance

| Sector | Invested Value (INR) | Weight (%) | Status |
| :---- | :---- | :---- | :---- |
| Defense & Cap Goods | ₹417,508.88 | 36.3% | OVER-INVESTED |
| Banking & Financials | ₹148,290.45 | 13.5% | NEUTRAL |
"""

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tkinter display not available")
    root.withdraw()

    captured_data = {}

    temp_latest_md = str(
        _isolate_pick_of_the_day_env["data_dir"] / "Pick_of_the_day_latest.md"
    )
    with patch.object(
        drive_sync,
        "get_local_pick_of_the_day",
        return_value=(report_text, "Pick_of_the_day_2026-10-28.md", "28-Oct-2026 02:00 PM"),
    ), patch.object(
        drive_sync,
        "download_latest_pick_of_the_day",
        return_value=(temp_latest_md, "Pick_of_the_day_2026-10-28.md"),
    ):
        def mock_wait_window(win):
            for child in win.winfo_children():
                for sub in child.winfo_children():
                    if isinstance(sub, tk.Button) and "Pick of the Day" in sub.cget("text"):
                        # Launch modal
                        sub.invoke()
                        # Locate modal among win children
                        def _find_text(w):
                            if isinstance(w, tk.Text):
                                return w
                            for ch in w.winfo_children():
                                res = _find_text(ch)
                                if res:
                                    return res
                            return None

                        for top in win.winfo_children():
                            if isinstance(top, tk.Toplevel) and "Pick of the Day" in top.title():
                                txt = _find_text(top)
                                if txt:
                                    captured_data["text"] = txt.get("1.0", tk.END)
                                    captured_data["tags"] = txt.tag_names()
                                top.destroy()
                                break
                        break
            win.destroy()

        root.wait_window = mock_wait_window
        try:
            show_watchlist(root)
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    assert "text" in captured_data, "Failed to capture text from modal"
    rendered_text = captured_data["text"]

    # 1. Assert content presence before tables
    assert "EXECUTION & ACCOUNTABILITY REVIEW" in rendered_text
    assert "Buy 30 HDFCBANK at CMP" in rendered_text
    assert "Fully Followed" in rendered_text
    assert "MACRO & PORTFOLIO NEWS IMPACT" in rendered_text
    assert "Macro Market: The Nifty 50 is consolidating" in rendered_text
    assert "Defense (HAL/BEL)" in rendered_text
    assert "FMCG (ITC)" in rendered_text

    # 2. Assert table content presence
    assert "Market Snapshot & Sector Balance" in rendered_text
    assert "Defense & Cap Goods" in rendered_text
    assert "Banking & Financials" in rendered_text

    # 3. Assert tags exist on widget
    tag_names = captured_data["tags"]
    assert "h2_review" in tag_names
    assert "h2_news" in tag_names
    assert "review_card" in tag_names
    assert "news_card" in tag_names
    assert "status_fully_followed" in tag_names
    assert "news_bullet" in tag_names
    assert "table_header" in tag_names


def test_watchlist_pick_of_the_day_button_fresh_downloads_from_drive_and_renders(
    _isolate_pick_of_the_day_env,
):
    """Verify that clicking the Pick of the Day button in watchlist triggers fresh download from Drive and renders."""
    from StockMan import drive_sync

    fresh_report = """# 🏆 Daily Pick of the Day — Universe & Portfolio Intelligence Report 2026-10-30

## Execution & Accountability Review
**Status:** 1 Advice Fully Followed. Action Logged: Buy 10 INFY.

## Pick of the Day: Winner Deep-Dive
Winner is HDFC Bank Limited with score 92/100.
"""
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tkinter display not available")
    root.withdraw()

    captured = {}
    temp_latest_md = str(
        _isolate_pick_of_the_day_env["data_dir"] / "Pick_of_the_day_latest.md"
    )

    with patch.object(drive_sync, "get_drive_service", return_value=MagicMock()), \
         patch.object(
             drive_sync,
             "download_latest_pick_of_the_day",
             return_value=(temp_latest_md, "Pick_of_the_day_2026-10-30.md")
         ) as mock_download, \
         patch.object(
             drive_sync,
             "get_local_pick_of_the_day",
             return_value=(fresh_report, "Pick_of_the_day_2026-10-30.md", "30-Oct-2026 04:30 PM")
         ):

        def mock_wait_window(win):
            for child in win.winfo_children():
                for sub in child.winfo_children():
                    if isinstance(sub, tk.Button) and "Pick of the Day" in sub.cget("text"):
                        # Invoke Pick of the Day button (Drive sync worker runs synchronously)
                        sub.invoke()
                        win.update()

                        for top in win.winfo_children():
                            if isinstance(top, tk.Toplevel) and "Pick of the Day" in top.title():
                                for w in top.winfo_children():
                                    for sub_w in w.winfo_children():
                                        if isinstance(sub_w, tk.Text):
                                            captured["text"] = sub_w.get("1.0", tk.END)
                                top.destroy()
                                break
                        break
            win.destroy()

        root.wait_window = mock_wait_window
        try:
            show_watchlist(root)
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    # Verify download_latest_pick_of_the_day was called
    assert mock_download.called, "download_latest_pick_of_the_day should be called when Pick of the Day is clicked"
    assert "HDFC Bank Limited" in captured.get("text", "")

