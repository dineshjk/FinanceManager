# -*- coding: utf-8 -*-
# tests/test_reporting_tabs.py
"""
Integration Tests for Financial Reports Multi-Tab GUI Viewer.

This test suite verifies the interactive report viewer interface in `StockMan.reporting`
inside an isolated temporary StockMan database, guarded SQLite/file/logging environment,
stubbed `yfinance` / background threads, and restored Tkinter/ttk state.

Key Scenarios Tested:
    • Notebook tab order and Treeview column schemas across Passbook and Yearly Passbook.
    • Dark-theme `ttk.Style` and Treeview profit/loss/matched/missing tag colors.
    • Automatic first-item selection and `<Down>` arrow navigation across tabs.
    • Stock-wise right-pane table navigation without altering left-pane selection.
"""

import builtins
import importlib
import logging
import os
import socket
import sqlite3
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace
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
    reporting_mod = importlib.import_module("StockMan.reporting")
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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Redirect every relevant StockMan DB and backup path alias into tmp_path."""
    db_str = str(target_db)
    backup_str = str(backup_dir)
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", db_str)
    monkeypatch.setattr(db_setup, "STOCK_DB_PATH", db_str)
    monkeypatch.setattr(db_setup, "DEFAULT_BACKUP_DIR", backup_str)

    for mod_name, mod in list(sys.modules.items()):
        if mod is not None and mod_name.startswith("StockMan.") and hasattr(mod, "STOCK_DB_PATH"):
            monkeypatch.setattr(mod, "STOCK_DB_PATH", db_str)


def _pending_after_ids(root_widget: tk.Tk) -> set[str]:
    try:
        raw = root_widget.tk.call("after", "info")
        if not raw:
            return set()
        if isinstance(raw, str):
            return set(raw.split())
        return {str(item) for item in raw}
    except tk.TclError:
        return set()


def _cancel_after_ids(root_widget: tk.Tk, ids: set[str]) -> None:
    for after_id in ids:
        try:
            root_widget.after_cancel(after_id)
        except tk.TclError:
            pass


class _NoOpThread:
    """Thread stand-in that records thread metadata without starting an OS thread."""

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
        self.group = group
        self.target = target
        self.name = name or "NoOpThread"
        self.args = args
        self.kwargs = dict(kwargs) if kwargs is not None else {}
        self.daemon = bool(daemon) if daemon is not None else False
        self.ident = None
        self._started = False

    def start(self) -> None:
        """Record that the no-op thread was started without spawning an OS thread."""
        self._started = True

    def join(self, timeout=None) -> None:
        """Return immediately since no OS thread is running."""
        return None

    def is_alive(self) -> bool:
        """Always return False for the no-op thread stand-in."""
        return False


def _forbid_yfinance_ticker(*args, **kwargs):
    raise AssertionError(f"Unexpected yfinance.Ticker network access: {args!r}")


_STUB_YFINANCE = SimpleNamespace(Ticker=_forbid_yfinance_ticker)


@pytest.fixture(scope="module")
def root():
    """Provide a module-scoped withdrawn Tkinter root window and tear it down safely."""
    try:
        r = tk.Tk()
    except tk.TclError:
        pytest.skip("Tkinter not available")
    r.withdraw()
    yield r
    _cancel_after_ids(r, _pending_after_ids(r))
    try:
        r.destroy()
    except tk.TclError:
        pass


@pytest.fixture(autouse=True)
def isolated_reporting_env(root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate DB, backups, files, logging, threads, yfinance, window stack, and ttk styles."""
    db_path = tmp_path / "test_reporting_tabs.sqlite"
    backup_dir = tmp_path / "Backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    temp_log_path = tmp_path / "test_reporting_tabs.log"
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
    orig_window_stack = list(window_manager._window_stack)
    baseline_after_ids = _pending_after_ids(root)

    style = ttk.Style(root)
    orig_theme = style.theme_use()
    tracked_styles = (
        "Treeview",
        "Treeview.Heading",
        "TNotebook",
        "TNotebook.Tab",
        "TFrame",
        "TLabelframe",
        "TLabelframe.Label",
        "TPanedwindow",
    )
    orig_style_cfg = {name: (style.configure(name) or {}) for name in tracked_styles}
    orig_style_map = {name: (style.map(name) or {}) for name in tracked_styles}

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
                    resolved.is_relative_to(root_dir) for root_dir in _PROTECTED_ROOTS
                ):
                    raise AssertionError(f"Refusing live project file access: {resolved}")
        return orig_open(file, *args, **kwargs)

    def _forbid_filedialog(*args, **kwargs):
        raise AssertionError("Unexpected file dialog invocation during reporting tab test")

    def _forbid_startfile(*args, **kwargs):
        raise AssertionError("Unexpected os.startfile invocation during reporting tab test")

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
        monkeypatch.setattr(reporting_mod, "yf", _STUB_YFINANCE)
        monkeypatch.setattr(reporting_mod.threading, "Thread", _NoOpThread)
        monkeypatch.setattr(reporting_mod.filedialog, "asksaveasfilename", _forbid_filedialog)
        if hasattr(os, "startfile"):
            monkeypatch.setattr(os, "startfile", _forbid_startfile)
        _redirect_stockman_paths(db_path, backup_dir, monkeypatch)

        init_start_idx = len(opened_conns)
        ok, msg = db_setup.create_database(None)
        assert ok is True, msg
        for init_conn in opened_conns[init_start_idx:]:
            init_conn.close()

        yield str(db_path)
    except BaseException:
        test_failed = True
        raise
    finally:
        for child in list(root.winfo_children()):
            try:
                child.grab_release()
            except tk.TclError:
                pass
            try:
                child.destroy()
            except tk.TclError:
                pass

        _cancel_after_ids(root, _pending_after_ids(root) - baseline_after_ids)
        window_manager._window_stack[:] = orig_window_stack

        try:
            style.theme_use(orig_theme)
            for name in tracked_styles:
                if orig_style_cfg[name]:
                    style.configure(name, **orig_style_cfg[name])
                if orig_style_map[name]:
                    style.map(name, **orig_style_map[name])
        except tk.TclError:
            pass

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


def _open_reporting_toplevel(root: tk.Tk) -> tk.Toplevel:
    reporting_mod.p_and_l(root)
    top = None
    for child in root.winfo_children():
        if isinstance(child, tk.Toplevel):
            top = child
            break
    assert top is not None, "Reporting Toplevel window not created"
    return top


def _close_reporting_toplevel(top: tk.Toplevel | None) -> None:
    if top is None:
        return
    try:
        if top.winfo_exists():
            try:
                top.event_generate("<Escape>")
            except tk.TclError:
                pass
            if top.winfo_exists():
                top.destroy()
    except tk.TclError:
        pass


def test_reporting_notebook_tab_order_and_columns(root):
    """Verify reporting notebook tab count/order and Passbook/Yearly Passbook columns."""
    with patch.object(tk.Misc, "wait_window", lambda self, *args, **kwargs: None):
        top = _open_reporting_toplevel(root)
        try:
            notebook = next(
                (w for w in top.winfo_children() if isinstance(w, ttk.Notebook)),
                None,
            )
            assert notebook is not None, "Main Notebook not found"

            tab_count = len(notebook.tabs())
            assert tab_count == 7, f"Expected 7 tabs, got {tab_count}"

            tab_texts = [notebook.tab(i, "text") for i in range(tab_count)]
            assert "📊 Stock-wise Analysis" in tab_texts[0]
            assert "📈 Portfolio Summary" in tab_texts[1]
            assert "📖 Passbook" in tab_texts[2]
            assert "📅 Yearly Passbook" in tab_texts[3]  # Directly after Passbook!
            assert "💼 Current Holdings" in tab_texts[4]
            assert "🥧 Portfolio Allocation" in tab_texts[5]
            assert "📚 Portfolio Ledgers" in tab_texts[6]

            passbook_tab = top.nametowidget(notebook.tabs()[2])

            def find_tree(widget):
                if isinstance(widget, ttk.Treeview):
                    return [widget]
                res = []
                for child in widget.winfo_children():
                    res.extend(find_tree(child))
                return res

            pb_trees = find_tree(passbook_tab)
            assert len(pb_trees) >= 1
            pb_tree = pb_trees[0]
            cols = pb_tree["columns"]
            assert "Investment" in cols, f"'Investment' column missing from Passbook columns: {cols}"
            assert list(cols) == [
                "Date",
                "Description",
                "Deposit",
                "Withdrawal",
                "Cum. Inv",
                "Cum. Disinv",
                "Investment",
                "Day's Disinv",
                "Cum. P&L",
                "Cum. Ann. %",
            ]

            yp_tab = top.nametowidget(notebook.tabs()[3])
            yp_trees = find_tree(yp_tab)
            assert len(yp_trees) == 2, f"Expected 2 Treeviews in Yearly Passbook, found {len(yp_trees)}"

            hisaab_tree = yp_trees[0]
            hisaab_cols = list(hisaab_tree["columns"])
            assert hisaab_cols == [
                "Financial Year",
                "Opening Date",
                "Opening Investment",
                "Investment Added",
                "Disinvestment",
                "Closing Investment",
                "Sell Proceeds",
                "Net Dividends",
                "Realized Gain/Loss",
                "Total Return",
                "Annualized Return %",
            ]

            ledger_tree = yp_trees[1]
            ledger_cols = list(ledger_tree["columns"])
            assert ledger_cols == [
                "Date",
                "Description",
                "Deposit",
                "Withdrawal",
                "Cum. Inv",
                "Cum. Disinv",
                "Investment",
                "Day's Disinv",
                "Cum. P&L",
                "Cum. Ann. %",
            ]
        finally:
            _close_reporting_toplevel(top)


def test_reporting_black_background(root):
    """Verify that reporting module sets dark/black theme for tabs and treeviews."""
    with patch.object(tk.Misc, "wait_window", lambda self, *args, **kwargs: None):
        top = _open_reporting_toplevel(root)
        try:
            top.transient("")
            top.focus_force()
            top.update()

            style = ttk.Style(top)
            assert style.lookup("Treeview", "background") == "black"
            assert style.lookup("Treeview", "fieldbackground") == "black"
            assert style.lookup("Treeview", "foreground") == "white"

            def find_all_trees(widget):
                trees = []
                if isinstance(widget, ttk.Treeview):
                    trees.append(widget)
                for child in widget.winfo_children():
                    trees.extend(find_all_trees(child))
                return trees

            all_trees = find_all_trees(top)
            assert len(all_trees) > 0
            checked_profit = False
            checked_matched = False
            for tree in all_trees:
                profit_fg = tree.tag_configure("profit", "foreground")
                if profit_fg:
                    assert str(profit_fg) == "#00ff00"
                    checked_profit = True
                loss_fg = tree.tag_configure("loss", "foreground")
                if loss_fg:
                    assert str(loss_fg) == "#ff4444"
                matched_fg = tree.tag_configure("matched", "foreground")
                if matched_fg:
                    assert str(matched_fg) == "#00ff00"
                    checked_matched = True
                missing_fg = tree.tag_configure("missing", "foreground")
                if missing_fg:
                    assert str(missing_fg) == "#ff4444"
            assert checked_profit
            assert checked_matched
        finally:
            _close_reporting_toplevel(top)


def test_reporting_tab_first_item_selection_and_down_arrow(root):
    """Verify that arriving at tabs selects the first item and Down arrow selects second."""
    with patch.object(tk.Misc, "wait_window", lambda self, *args, **kwargs: None):
        top = _open_reporting_toplevel(root)
        try:
            top.transient("")
            top.focus_force()
            top.update()

            notebook = next(
                (w for w in top.winfo_children() if isinstance(w, ttk.Notebook)),
                None,
            )
            assert notebook is not None

            def get_all_trees(widget):
                trees = []
                if isinstance(widget, ttk.Treeview):
                    trees.append(widget)
                for c in widget.winfo_children():
                    trees.extend(get_all_trees(c))
                return trees

            all_trees = get_all_trees(top)
            for t in all_trees:
                cols = t["columns"] or ("Col1",)
                for k in range(1, 4):
                    t.insert("", "end", iid=f"{t._name}_row_{k}", values=[f"Val_{k}"] * len(cols))

            for i in range(len(notebook.tabs())):
                notebook.select(i)
                notebook.event_generate("<<NotebookTabChanged>>")
                top.update()
                tab_w = top.nametowidget(notebook.tabs()[i])
                trees = get_all_trees(tab_w)
                primary = trees[0]
                ch = primary.get_children()
                assert primary.selection() == (ch[0],), f"Tab {i} first item not selected"
                primary.event_generate("<Down>")
                top.update()
                assert primary.selection() == (ch[1],), f"Tab {i} Down arrow did not select second item"
        finally:
            _close_reporting_toplevel(top)


def test_stock_wise_right_pane_navigation_does_not_jump_to_left_pane(root):
    """Verify that arrow key navigation in right-pane tabs stays within that table and does not jump to the left pane."""
    with patch.object(tk.Misc, "wait_window", lambda self, *args, **kwargs: None):
        top = _open_reporting_toplevel(root)
        try:
            top.transient("")
            top.focus_force()
            top.update()

            notebook = next(
                (w for w in top.winfo_children() if isinstance(w, ttk.Notebook)),
                None,
            )
            assert notebook is not None

            notebook.select(0)
            notebook.event_generate("<<NotebookTabChanged>>")
            top.update()

            tab_stocks = top.nametowidget(notebook.tabs()[0])
            paned = [c for c in tab_stocks.winfo_children() if isinstance(c, ttk.Panedwindow)][0]
            left_frame, right_frame = paned.winfo_children()[0], paned.winfo_children()[1]
            stock_tree = [c for c in left_frame.winfo_children() if isinstance(c, ttk.Treeview)][0]
            detail_notebook = [c for c in right_frame.winfo_children() if isinstance(c, ttk.Notebook)][0]

            stock_tree.delete(*stock_tree.get_children())
            stock_tree.insert("", "end", iid="HAL", values=("", "HAL", "1000", "500", "1500", "25.0"))
            stock_tree.insert("", "end", iid="HCLTech.ns", values=("", "HCLTech.ns", "2000", "1000", "3000", "18.0"))
            stock_tree.insert("", "end", iid="HDFCBANK.ns", values=("", "HDFCBANK.ns", "3000", "1500", "4500", "12.0"))

            stock_tree.selection_set("HAL")
            stock_tree.focus("HAL")
            top.update()
            assert stock_tree.selection() == ("HAL",)

            tab_ledger = top.nametowidget(detail_notebook.tabs()[1])
            ledger_tree = [c for c in tab_ledger.winfo_children() if isinstance(c, ttk.Treeview)][0]

            ledger_tree.delete(*ledger_tree.get_children())
            for i in range(1, 7):
                ledger_tree.insert(
                    "",
                    "end",
                    iid=f"ledger_row_{i}",
                    values=(f"2026-0{i}-15", f"{i*10}", f"{i*5}", f"{i*15}", f"₹{i*1000}", f"₹{i*100}"),
                )

            detail_notebook.select(1)
            detail_notebook.event_generate("<<NotebookTabChanged>>")
            top.update()

            assert ledger_tree.selection() == ("ledger_row_1",)
            assert stock_tree.selection() == ("HAL",)

            ledger_tree.event_generate("<Down>")
            top.update()
            assert ledger_tree.selection() == ("ledger_row_2",), f"Expected row 2, got {ledger_tree.selection()}"
            assert stock_tree.selection() == ("HAL",), f"Left pane stock jumped! Got {stock_tree.selection()}"

            ledger_tree.event_generate("<Down>")
            top.update()
            assert ledger_tree.selection() == ("ledger_row_3",), f"Expected row 3, got {ledger_tree.selection()}"
            assert stock_tree.selection() == ("HAL",), f"Left pane stock jumped on 2nd down! Got {stock_tree.selection()}"

            ledger_tree.event_generate("<Down>")
            top.update()
            assert ledger_tree.selection() == ("ledger_row_4",), f"Expected row 4, got {ledger_tree.selection()}"
            assert stock_tree.selection() == ("HAL",), f"Left pane stock jumped on 3rd down! Got {stock_tree.selection()}"

            ledger_tree.selection_set("ledger_row_3")
            ledger_tree.focus("ledger_row_3")
            ledger_tree.event_generate("<<TreeviewSelect>>")
            ledger_tree.event_generate("<Button-1>")
            top.update()
            ledger_tree.event_generate("<Down>")
            top.update()
            assert ledger_tree.selection() == ("ledger_row_4",)
            assert stock_tree.selection() == ("HAL",)

            ledger_tree.event_generate("<Up>")
            top.update()
            assert ledger_tree.selection() == ("ledger_row_3",)
            assert stock_tree.selection() == ("HAL",)

            tab_corp = top.nametowidget(detail_notebook.tabs()[2])
            corp_tree = [c for c in tab_corp.winfo_children() if isinstance(c, ttk.Treeview)][0]
            corp_tree.delete(*corp_tree.get_children())
            for i in range(1, 5):
                corp_tree.insert("", "end", iid=f"corp_row_{i}", values=(f"2026-0{i}-01", "DIVIDEND", f"₹{i*50}", "₹0"))

            detail_notebook.select(2)
            detail_notebook.event_generate("<<NotebookTabChanged>>")
            top.update()

            assert corp_tree.selection() == ("corp_row_1",)
            assert stock_tree.selection() == ("HAL",)

            corp_tree.event_generate("<Down>")
            top.update()
            assert corp_tree.selection() == ("corp_row_2",)
            assert stock_tree.selection() == ("HAL",)

            corp_tree.event_generate("<Down>")
            top.update()
            assert corp_tree.selection() == ("corp_row_3",)
            assert stock_tree.selection() == ("HAL",)
        finally:
            _close_reporting_toplevel(top)
