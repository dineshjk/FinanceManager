# -*- coding: utf-8 -*-
# tests/test_zerodha_bifurcation.py
"""
Unit & UI Tests for Zerodha Contract Note Fee Bifurcation & Entry Window.

This test suite verifies statutory fee calculation and trade bifurcation in
`StockMan.trade_utils.bifurcate_zerodha_levies`, FY contract prefix generation in
`StockMan.trade_add_zerodha.get_current_fy_prefix`, and the `add_trade_zerodha`
Tkinter UI layout and default field initialization.

Key Scenarios Tested:
    • Multi-trade fee allocation, integer STT distribution, and BUY-only stamp duty.
    • Validation errors and single-GST-key contract levy aggregation.
    • `get_current_fy_prefix` financial year boundary formatting.
    • `add_trade_zerodha` Tkinter LabelFrames, charge labels, defaults, and Cancel close.
"""

import builtins
from datetime import date
import importlib
import logging
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tkinter as tk
from tkinter import ttk
from unittest.mock import patch
from urllib.parse import unquote

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_LIVE_LOG_TARGET = os.path.normcase(str((_REPO_ROOT / "log" / "stock_portfolio.log").resolve()))
_PROTECTED_ROOTS = (
    (_REPO_ROOT / "data").resolve(),
    (_REPO_ROOT / "docs").resolve(),
    (_REPO_ROOT / "log").resolve(),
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
    window_manager = importlib.import_module("Shared.window_manager")
    db_setup = importlib.import_module("StockMan.stock_database_setup")
    trade_utils = importlib.import_module("StockMan.trade_utils")
    company_ex_import = importlib.import_module("StockMan.company_ex_import")
    advice_tracker = importlib.import_module("StockMan.advice_tracker")
    drive_sync = importlib.import_module("StockMan.drive_sync")
    trade_add_zerodha = importlib.import_module("StockMan.trade_add_zerodha")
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

bifurcate_zerodha_levies = trade_utils.bifurcate_zerodha_levies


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
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Redirect StockMan DB, backup, Excel, and sync state paths into tmp_path."""
    db_str = str(target_db)
    backup_str = str(backup_dir)
    tmp_str = str(tmp_path)
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", db_str)
    monkeypatch.setattr(db_setup, "STOCK_DB_PATH", db_str)
    monkeypatch.setattr(db_setup, "DEFAULT_BACKUP_DIR", backup_str)
    monkeypatch.setattr(company_ex_import, "STOCK_DB_PATH", db_str)
    monkeypatch.setattr(advice_tracker, "STOCK_DB_PATH", db_str)
    monkeypatch.setattr(drive_sync, "STOCK_DB_PATH", db_str)
    monkeypatch.setattr(drive_sync, "DATA_DIR", tmp_str)
    monkeypatch.setattr(
        drive_sync,
        "PORTFOLIO_EXCEL_PATH",
        str(tmp_path / "StockMan_Portfolio.xlsx"),
    )
    monkeypatch.setattr(
        drive_sync,
        "STATE_FILE_PATH",
        str(tmp_path / "startup_sync_state.json"),
    )

    for mod_name, mod in list(sys.modules.items()):
        if mod is not None and mod_name.startswith("StockMan.") and hasattr(mod, "STOCK_DB_PATH"):
            monkeypatch.setattr(mod, "STOCK_DB_PATH", db_str)


def _pending_after_ids(root: tk.Tk) -> set[str]:
    try:
        raw = root.tk.call("after", "info")
        if not raw:
            return set()
        if isinstance(raw, str):
            return set(raw.split())
        return {str(item) for item in raw}
    except tk.TclError:
        return set()


def _cancel_after_ids(root: tk.Tk, ids: set[str]) -> None:
    for after_id in ids:
        try:
            root.after_cancel(after_id)
        except tk.TclError:
            pass


@pytest.fixture(autouse=True)
def isolated_runtime_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate file access, SQLite connections, StockMan paths, logging, and sockets."""
    db_path = tmp_path / "zerodha_test.db"
    backup_dir = tmp_path / "Backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    temp_log_path = tmp_path / "test_zerodha_bifurcation.log"
    tmp_root = tmp_path.resolve()

    root_logger = logging.getLogger()
    orig_root_level = root_logger.level
    saved_logger_handlers: list[tuple[logging.Logger, list[logging.Handler]]] = []
    temp_file_handler: logging.FileHandler | None = None
    opened_conns: list[sqlite3.Connection] = []

    orig_connect = sqlite3.connect
    orig_open = builtins.open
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

    def _guarded_open(file, *args, **kwargs):
        if isinstance(file, (str, bytes, os.PathLike)):
            resolved = Path(os.fsdecode(os.fspath(file))).resolve()
            if not resolved.is_relative_to(tmp_root):
                if resolved in _PROTECTED_FILES or any(
                    resolved.is_relative_to(root) for root in _PROTECTED_ROOTS
                ):
                    raise AssertionError(f"Refusing live project file access: {resolved}")
        return orig_open(file, *args, **kwargs)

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
        monkeypatch.setattr(builtins, "open", _guarded_open)
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        monkeypatch.setattr(socket, "getaddrinfo", orig_getaddrinfo)
        monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)
        _redirect_stockman_paths(db_path, backup_dir, tmp_path, monkeypatch)

        yield {"db_path": db_path, "opened_conns": opened_conns}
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


@pytest.fixture(scope="module")
def tk_root():
    """Create a module-scoped withdrawn Tkinter root window and tear it down safely."""
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tkinter not available")
    root.withdraw()
    yield root
    _cancel_after_ids(root, _pending_after_ids(root))
    try:
        root.destroy()
    except tk.TclError:
        pass


@pytest.fixture
def clean_root(tk_root):
    """Reset child widgets, pending `after` callbacks, and `_window_stack` per test."""
    baseline_after_ids = _pending_after_ids(tk_root)
    orig_window_stack = list(window_manager._window_stack)

    for child in list(tk_root.winfo_children()):
        try:
            child.destroy()
        except tk.TclError:
            pass

    try:
        yield tk_root
    finally:
        for child in list(tk_root.winfo_children()):
            try:
                child.grab_release()
            except tk.TclError:
                pass
            try:
                child.destroy()
            except tk.TclError:
                pass
        new_after_ids = _pending_after_ids(tk_root) - baseline_after_ids
        _cancel_after_ids(tk_root, new_after_ids)
        window_manager._window_stack[:] = orig_window_stack


@pytest.fixture
def isolated_zerodha_db(isolated_runtime_guards, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create an isolated schema in tmp_path and stub save-time sync hooks."""
    db_path: Path = isolated_runtime_guards["db_path"]
    opened_conns: list[sqlite3.Connection] = isolated_runtime_guards["opened_conns"]

    init_start_idx = len(opened_conns)
    ok, msg = db_setup.create_database(None)
    assert ok, msg
    for init_conn in opened_conns[init_start_idx:]:
        init_conn.close()

    monkeypatch.setattr(trade_add_zerodha, "export_company", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        advice_tracker,
        "auto_sync_trades_batch_with_advice",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        drive_sync,
        "adjust_cash_for_trades",
        lambda *args, **kwargs: None,
    )
    return db_path


def test_bifurcate_single_buy():
    """Verify `bifurcate_zerodha_levies` allocates levies and balances `net_amt_trd` for 1 BUY."""
    trades = [
        {
            "id_stk": 1,
            "company_name": "Reliance Industries Ltd",
            "trade_type": "BUY",
            "exchange": "NSE",
            "qty": 100,
            "wap": 2500.0,
        }
    ]
    contract_levies = {
        "brok": 0.0,
        "etc": 7.43,
        "clearing": 0.0,
        "cgst": 0.67,
        "sgst": 0.67,
        "igst": 0.0,
        "stt": 250,
        "sebi": 0.25,
        "stamp": 37.50,
    }

    res = bifurcate_zerodha_levies(trades, contract_levies, trd_dt="2026-01-15")
    b_trades = res["bifurcated_trades"]

    assert len(b_trades) == 1
    t = b_trades[0]
    assert t["qty_trd"] == 100
    assert t["wap_unit_trd"] == 2500.0
    assert t["price_lot_trd"] == 250000.0
    assert t["etc_trd"] == 7.43
    assert t["stt_trd"] == 250
    assert isinstance(t["stt_trd"], int)
    assert t["stamp_trd"] == 37.50
    assert t["gst_trd"] == pytest.approx(1.34, 0.01)
    assert t["tax_trd"] == pytest.approx(1.34 + 37.50 + 250, 0.01)
    assert t["chrg_trd"] == pytest.approx(7.43 + 0.25, 0.01)

    # Generated column validation: error == 0 for BUY: net_amt - price_lot - tax - chrg == 0
    computed_err = t["net_amt_trd"] - t["price_lot_trd"] - t["tax_trd"] - t["chrg_trd"]
    assert abs(computed_err) < 0.0001


def test_bifurcate_mixed_buy_and_sell_with_integer_stt():
    """Verify integer STT allocation, BUY-only stamp duty, and SELL-only `sell_chrg`."""
    trades = [
        {
            "id_stk": 1,
            "company_name": "Infosys Ltd",
            "trade_type": "BUY",
            "exchange": "NSE",
            "qty": 50,
            "wap": 1500.0,  # 75,000
        },
        {
            "id_stk": 2,
            "company_name": "Tata Consultancy Services",
            "trade_type": "SELL",
            "exchange": "NSE",
            "qty": 20,
            "wap": 3500.0,  # 70,000
            "sell_chrg": 15.93,
        },
        {
            "id_stk": 3,
            "company_name": "HDFC Bank Ltd",
            "trade_type": "BUY",
            "exchange": "BSE",
            "qty": 35,
            "wap": 1600.0,  # 56,000
        },
    ]
    # Total turnover = 75,000 + 70,000 + 56,000 = 201,000
    # Buy turnover = 75,000 + 56,000 = 131,000
    # Sell turnover = 70,000

    contract_levies = {
        "brok": 0.0,
        "etc": 5.97,
        "clearing": 0.0,
        "cgst": 0.55,
        "sgst": 0.55,
        "igst": 0.0,
        "stt": 201,      # odd number to test integer allocation
        "sebi": 0.20,
        "stamp": 19.65,  # must only go to BUY trades
        "sell_chrg": 15.93,
    }

    res = bifurcate_zerodha_levies(trades, contract_levies, trd_dt="2026-01-15")
    b_trades = res["bifurcated_trades"]
    c_totals = res["contract_totals"]

    assert len(b_trades) == 3

    # Check that STT sum matches contract note exactly and every single trade STT is an int
    assert sum(t["stt_trd"] for t in b_trades) == 201
    for t in b_trades:
        assert isinstance(t["stt_trd"], int)

    # Check Stamp duty: only BUY trades have stamp duty > 0
    t_infy, t_tcs, t_hdfc = b_trades[0], b_trades[1], b_trades[2]
    assert t_infy["stamp_trd"] > 0
    assert t_hdfc["stamp_trd"] > 0
    assert t_tcs["stamp_trd"] == 0.0
    assert pytest.approx(t_infy["stamp_trd"] + t_hdfc["stamp_trd"], 0.01) == 19.65

    # Check Sell charges: only SELL trade has sell_chrg > 0
    assert t_infy["sell_chrg_trd"] == 0.0
    assert t_hdfc["sell_chrg_trd"] == 0.0
    assert t_tcs["sell_chrg_trd"] == 15.93

    # Check error formula for each trade
    for t in b_trades:
        if t["trade_type_trd"] == "BUY":
            err = t["net_amt_trd"] - t["price_lot_trd"] - t["tax_trd"] - t["chrg_trd"]
        else:
            err = t["net_amt_trd"] - t["price_lot_trd"] + t["tax_trd"] + t["chrg_trd"]
        assert abs(err) < 0.0001

    # Check contract totals
    assert c_totals["total_turnover"] == 201000.0
    assert c_totals["buy_turnover"] == 131000.0
    assert c_totals["sell_turnover"] == 70000.0
    assert c_totals["payin_payout_obligation"] == 61000.0
    assert c_totals["stt_cont"] == 201


def test_bifurcate_validation_errors():
    """Verify `bifurcate_zerodha_levies` raises `ValueError` on empty trades or invalid fields."""
    with pytest.raises(ValueError, match="At least one trade is required"):
        bifurcate_zerodha_levies([], {})

    with pytest.raises(ValueError, match="invalid quantity"):
        bifurcate_zerodha_levies([{"company_name": "ABC", "qty": 0, "wap": 100}], {})

    with pytest.raises(ValueError, match="invalid trade type"):
        bifurcate_zerodha_levies([{"company_name": "ABC", "qty": 10, "wap": 100, "trade_type": "INVALID"}], {})


def test_get_current_fy_prefix():
    """Verify `get_current_fy_prefix` returns `CNT-YY/YY-` across April 1 / March 31 boundaries."""
    from datetime import date
    from StockMan.trade_add_zerodha import get_current_fy_prefix

    # FY 2026-2027 (Apr 2026 to Mar 2027)
    assert get_current_fy_prefix(date(2026, 9, 16)) == "CNT-26/27-"
    assert get_current_fy_prefix(date(2026, 4, 1)) == "CNT-26/27-"
    assert get_current_fy_prefix(date(2027, 3, 31)) == "CNT-26/27-"
    assert get_current_fy_prefix(date(2027, 1, 15)) == "CNT-26/27-"

    # FY 2025-2026
    assert get_current_fy_prefix(date(2025, 4, 1)) == "CNT-25/26-"
    assert get_current_fy_prefix(date(2026, 3, 31)) == "CNT-25/26-"

    # FY 2024-2025
    assert get_current_fy_prefix(date(2025, 2, 10)) == "CNT-24/25-"


def test_bifurcate_single_gst_key():
    """Verify `bifurcate_zerodha_levies` handles a consolidated `gst` key and `taxable_value`."""
    trades = [
        {
            "id_stk": 1,
            "company_name": "Infosys Ltd",
            "trade_type": "BUY",
            "exchange": "NSE",
            "qty": 10,
            "wap": 1500.0,
        }
    ]
    # Single GST key provided instead of separate cgst/sgst
    contract_levies = {
        "taxable_value": 0.01,
        "etc": 0.50,
        "clearing": 0.0,
        "gst": 0.09,
        "igst": 0.0,
        "stt": 15,
        "sebi": 0.02,
        "stamp": 0.0,
    }

    res = bifurcate_zerodha_levies(trades, contract_levies, trd_dt="2026-09-16")
    c_totals = res["contract_totals"]
    assert c_totals["gst_cont"] == 0.09
    assert c_totals["brok_cont"] == 0.01
    assert c_totals["stt_cont"] == 15


def _find_cancel_button(widget: tk.Misc) -> tk.Button | None:
    for child in widget.winfo_children():
        if isinstance(child, tk.Button) and "Cancel" in str(child.cget("text")):
            return child
        found = _find_cancel_button(child)
        if found is not None:
            return found
    return None


def test_zerodha_window_launch_and_close(clean_root, isolated_zerodha_db):
    """Verify `add_trade_zerodha` layout, charge labels, and Cancel modal close."""
    add_trade_zerodha = trade_add_zerodha.add_trade_zerodha
    close_calls: list[tuple] = []

    def _mock_close(win, parent=None, calling_button=None):
        close_calls.append((win, parent, calling_button))
        try:
            if win.winfo_exists():
                win.grab_release()
                win.destroy()
        except tk.TclError:
            pass

    def _check_win(win):
        assert win.minsize() == (1080, 720)

        # Find main_frame
        frames = [w for w in win.winfo_children() if isinstance(w, tk.Frame)]
        assert len(frames) >= 2

        # Find all LabelFrames across the window
        label_frames = []
        for f in win.winfo_children():
            for cf in f.winfo_children():
                if isinstance(cf, tk.LabelFrame):
                    label_frames.append(cf)

        assert len(label_frames) == 3
        titles = [lf["text"].strip() for lf in label_frames]
        assert "Contract Note Header" in titles
        assert "Trades in this Contract (One row per ISIN)" in titles
        assert "Statutory Levies & Charges (Contract Note Footer)" in titles

        for lf in label_frames:
            assert lf.pack_info()["fill"] == "x"

        # Verify no (m), (n), (o) enumerations in any label
        all_labels = []

        def _collect_labels(widget):
            for child in widget.winfo_children():
                if isinstance(child, tk.Label):
                    all_labels.append(child.cget("text"))
                _collect_labels(child)

        _collect_labels(win)

        for txt in all_labels:
            assert not txt.startswith("(m)")
            assert not txt.startswith("(n)")
            assert not txt.startswith("(o)")
            assert not txt.startswith("(p)")
            assert not txt.startswith("(w)")

        # Verify all 10 fields in lg_frame exist in order
        expected_labels = [
            "Pay in / Pay Out (₹):",
            "Taxable Value (₹):",
            "Exchange Trans. Charges (₹):",
            "Clearing Charges (₹):",
            "GST (18%) (₹):",
            "IGST (₹):",
            "Securities Trans. Tax (₹):",
            "SEBI Turnover Fees (₹):",
            "Stamp Duty (₹):",
            "Net Amt Rec/Pay by Client (₹):",
        ]
        for el in expected_labels:
            assert el in all_labels, f"Expected label '{el}' not found in GUI labels."

        cancel_btn = _find_cancel_button(win)
        assert cancel_btn is not None, "Cancel button not found in Zerodha entry window."
        cancel_btn.invoke()
        assert len(close_calls) == 1
        assert close_calls[0] == (win, clean_root, None)
        assert not win.winfo_exists()

    with patch.object(clean_root, "wait_window", side_effect=_check_win), \
         patch.object(trade_add_zerodha, "disable_parent", return_value="modal_1"), \
         patch.object(trade_add_zerodha, "push_window"), \
         patch.object(trade_add_zerodha, "safe_close_modal", side_effect=_mock_close):
        add_trade_zerodha(clean_root)


def test_zerodha_window_prefill_and_default_calculations(clean_root, isolated_zerodha_db):
    """Verify `add_trade_zerodha` prefills contract/settlement defaults and stock choices."""
    add_trade_zerodha = trade_add_zerodha.add_trade_zerodha
    get_current_fy_prefix = trade_add_zerodha.get_current_fy_prefix

    today = date.today()
    today_str = today.strftime("%Y-%m-%d")
    expected_settle_no = int(f"{today.year}999")

    conn = sqlite3.connect(str(isolated_zerodha_db))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "INSERT INTO stocks (stk_code, isin, company_name, short_name) VALUES (?, ?, ?, ?)",
            ("SYNT", "INE000Z01019", "Synthetic Zerodha Test Corp", "SYNT"),
        )
        conn.execute(
            "INSERT INTO contracts (cont_no, trd_dt, settle_no, settle_dt, no_of_trades) VALUES (?, ?, ?, ?, ?)",
            ("CNT-SYNTH-001", today_str, expected_settle_no, today_str, 0),
        )
        conn.commit()
    finally:
        conn.close()

    def _mock_close(win, _parent=None, _calling_button=None):
        try:
            if win.winfo_exists():
                win.grab_release()
                win.destroy()
        except tk.TclError:
            pass

    def _collect_labeled_entries(widget: tk.Misc) -> dict[str, str]:
        values_by_label: dict[str, str] = {}
        try:
            if not widget.winfo_exists():
                return values_by_label
            children = list(widget.winfo_children())
        except tk.TclError:
            return values_by_label

        grid_map: dict[tuple[int, int], tk.Misc] = {}
        for child in children:
            if isinstance(child, (tk.Toplevel, tk.Tk)):
                continue
            try:
                if not child.winfo_exists():
                    continue
                grid_info_fn = getattr(child, "grid_info", None)
                if not callable(grid_info_fn):
                    continue
                info = grid_info_fn()
            except tk.TclError:
                continue
            if info and "row" in info and "column" in info:
                grid_map[(int(info["row"]), int(info["column"]))] = child

        for (row, col), child in grid_map.items():
            if isinstance(child, tk.Label):
                mate = grid_map.get((row, col + 1))
                if isinstance(mate, (tk.Entry, tk.Spinbox)):
                    try:
                        values_by_label[str(child.cget("text"))] = mate.get()
                    except tk.TclError:
                        continue

        for child in children:
            if isinstance(child, (tk.Toplevel, tk.Tk)):
                continue
            values_by_label.update(_collect_labeled_entries(child))
        return values_by_label

    def _collect_combobox_values(widget: tk.Misc) -> list[list[str]]:
        combos: list[list[str]] = []
        for child in widget.winfo_children():
            if isinstance(child, ttk.Combobox):
                combos.append(list(child.cget("values")))
            combos.extend(_collect_combobox_values(child))
        return combos

    def _check_win(win):
        entries = []

        def _collect_entries(w):
            for child in w.winfo_children():
                if isinstance(child, tk.Entry):
                    entries.append(child)
                _collect_entries(child)

        _collect_entries(win)

        # Check that contract number entry starts with FY prefix
        fy_prefix = get_current_fy_prefix(today)
        assert any(e.get().startswith(fy_prefix) for e in entries)

        labeled_values = _collect_labeled_entries(win)
        assert labeled_values.get("Settlement No:") == str(expected_settle_no)

        expected_default_levies = {
            "Pay in / Pay Out (₹):": "0.00",
            "Taxable Value (₹):": "0.00",
            "Exchange Trans. Charges (₹):": "0.00",
            "Clearing Charges (₹):": "0.00",
            "GST (18%) (₹):": "0.00",
            "IGST (₹):": "0.00",
            "Securities Trans. Tax (₹):": "0",
            "SEBI Turnover Fees (₹):": "0.00",
            "Stamp Duty (₹):": "0.00",
            "Net Amt Rec/Pay by Client (₹):": "0.00",
        }
        for label_text, expected_val in expected_default_levies.items():
            assert labeled_values.get(label_text) == expected_val

        combo_lists = _collect_combobox_values(win)
        assert any("Synthetic Zerodha Test Corp" in vals for vals in combo_lists)

        cancel_btn = _find_cancel_button(win)
        assert cancel_btn is not None
        cancel_btn.invoke()
        assert not win.winfo_exists()

    with patch.object(clean_root, "wait_window", side_effect=_check_win), \
         patch.object(trade_add_zerodha, "disable_parent", return_value="modal_1"), \
         patch.object(trade_add_zerodha, "push_window"), \
         patch.object(trade_add_zerodha, "safe_close_modal", side_effect=_mock_close):
        add_trade_zerodha(clean_root)


