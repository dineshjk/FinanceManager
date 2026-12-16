# -*- coding: utf-8 -*-
# tests/test_demerger_company_flow.py

"""
Integration Tests for Corporate Demergers & Spun-Off Entity Creation.

This test suite verifies the corporate demerger UI and workflow in `StockMan.demerger_entry`
and `StockMan.company_add` inside an isolated temporary database, guarded file/logging setup,
and deterministically cleaned-up Tkinter environment.

Key Scenarios Tested:
    • `add_company` initial company-name and short-name initialization.
    • Demerger dialog initialization and cancel cleanup.
    • Missing child company prompt workflow (accepting and declining creation).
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
    company_add = importlib.import_module("StockMan.company_add")
    company_ex_import = importlib.import_module("StockMan.company_ex_import")
    demerger_entry = importlib.import_module("StockMan.demerger_entry")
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
    monkeypatch.setattr(company_ex_import, "STOCK_DB_PATH", db_str)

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
    """Reset child widgets, pending `after` callbacks, and `_window_stack` around each test."""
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


@pytest.fixture(autouse=True)
def isolated_demerger_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate DB paths, backups, company export files, logging, and sockets."""
    db_path = tmp_path / "demerger_test.db"
    backup_dir = tmp_path / "Backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    temp_log_path = tmp_path / "test_demerger_company_flow.log"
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


def _find_descendant_entries(widget: tk.Widget) -> list[tk.Entry]:
    entries: list[tk.Entry] = []
    for child in widget.winfo_children():
        if isinstance(child, tk.Entry):
            entries.append(child)
        entries.extend(_find_descendant_entries(child))
    return entries


def _find_demerger_controls(dem_win: tk.Toplevel):
    """Locate Execute Demerger button, Cancel button, and Combobox widgets in `dem_win`."""
    save_btn = None
    cancel_btn = None
    for w in dem_win.winfo_children():
        if isinstance(w, tk.Frame):
            for sub_w in w.winfo_children():
                if isinstance(sub_w, tk.Button):
                    txt = sub_w.cget("text")
                    if "Execute Demerger" in txt:
                        save_btn = sub_w
                    elif "Cancel" in txt:
                        cancel_btn = sub_w

    combos = []

    def _find_combos(widget: tk.Widget):
        for child in widget.winfo_children():
            if child.winfo_class() == "TCombobox":
                combos.append(child)
            _find_combos(child)

    _find_combos(dem_win)
    return save_btn, cancel_btn, combos


def test_add_company_initial_name(clean_root):
    """Verify add_company initializes company_name and short_name entries cleanly."""
    with patch.object(clean_root, "wait_window", return_value=None), \
         patch.object(clean_root, "grab_set", return_value=None), \
         patch.object(company_add, "calculate_dialog_size", return_value=(600, 400)), \
         patch.object(company_add, "push_window"), \
         patch.object(company_add, "safe_close_modal"), \
         patch.object(company_add, "setup_footer_tooltip", return_value=tk.StringVar(master=clean_root)):

        company_add.add_company(clean_root, initial_company_name="  Jio Financial Services Ltd  ")

        toplevels = [c for c in clean_root.winfo_children() if isinstance(c, tk.Toplevel)]
        assert len(toplevels) == 1
        ac = toplevels[0]
        try:
            entries = _find_descendant_entries(ac)
            company_entries = [
                e for e in entries
                if e.grid_info().get("row") == 1 and e.grid_info().get("column") == 1
            ]
            short_entries = [
                e for e in entries
                if e.grid_info().get("row") == 1 and e.grid_info().get("column") == 3
            ]
            assert len(company_entries) == 1
            assert len(short_entries) == 1
            assert company_entries[0].get() == "Jio Financial Services Ltd"
            assert short_entries[0].get() == "Jio Financial Servic"
        finally:
            try:
                ac.grab_release()
            except tk.TclError:
                pass
            if ac.winfo_exists():
                ac.destroy()


def test_demerger_init_and_cancel(clean_root):
    """Verify demerger window initializes cleanly with child row and cancel handler."""
    company_add.add_company_db(
        stk_code="RELIANCE",
        isin="INE002A01018",
        company_name="Reliance Industries Ltd",
        short_name="RELIANCE",
        ticker="RELIANCE.NS",
        sector="Energy",
        face_value=10.0,
        tick=0.05,
        is_active=1,
        is_etf=0,
    )

    with patch.object(clean_root, "wait_window", return_value=None), \
         patch.object(demerger_entry, "disable_parent", return_value="modal_1"), \
         patch.object(demerger_entry, "push_window"), \
         patch.object(demerger_entry, "safe_close_modal", side_effect=lambda win, *_a, **_kw: win.destroy()) as mock_close, \
         patch.object(demerger_entry, "setup_footer_tooltip", return_value=tk.StringVar(master=clean_root)):

        demerger_entry.add_demerger(clean_root)
        toplevels = [c for c in clean_root.winfo_children() if isinstance(c, tk.Toplevel)]
        assert len(toplevels) == 1
        dem_win = toplevels[0]
        try:
            assert "Corporate Demerger Entry" in dem_win.title()
            save_btn, cancel_btn, combos = _find_demerger_controls(dem_win)
            assert save_btn is not None
            assert cancel_btn is not None
            assert len(combos) >= 2
            assert "Reliance Industries Ltd" in list(combos[0].cget("values"))

            cancel_btn.invoke()
            mock_close.assert_called_once()
            assert not dem_win.winfo_exists()
        finally:
            if dem_win.winfo_exists():
                dem_win.destroy()


def test_demerger_missing_child_company_invokes_add(clean_root):
    """Test that missing child company during demerger execution prompts user and invokes add company."""
    company_add.add_company_db(
        stk_code="RELIANCE",
        isin="INE002A01018",
        company_name="Reliance Industries Ltd",
        short_name="RELIANCE",
        ticker="RELIANCE.NS",
        sector="Energy",
        face_value=10.0,
        tick=0.05,
        is_active=1,
        is_etf=0,
    )
    with shared_globals.get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id_stk FROM stocks WHERE company_name = 'Reliance Industries Ltd'")
        id_parent = cursor.fetchone()[0]
        cursor.execute(
            """INSERT INTO contracts (cont_no, trd_dt, settle_no, settle_dt, no_of_trades)
               VALUES ('C1', '2026-01-01', 12345, '2026-01-01', 1)"""
        )
        cursor.execute(
            """INSERT INTO transactions (id_stk, cont_no, trd_dt, company_name, trade_type_trd, exchange, qty_trd, wap_unit_trd, price_lot_trd, net_amt_trd, net_amt_trd_applicable)
               VALUES (?, 'C1', '2026-01-01', 'Reliance Industries Ltd', 'BUY', 'NSE', 100, 2500.0, 250000.0, 250000.0, 250000.0)""",
            (id_parent,),
        )
        conn.commit()

    with patch.object(clean_root, "wait_window", return_value=None), \
         patch.object(demerger_entry, "disable_parent", return_value="modal_1"), \
         patch.object(demerger_entry, "push_window"), \
         patch.object(demerger_entry, "safe_close_modal", side_effect=lambda win, *_a, **_kw: win.destroy()), \
         patch.object(demerger_entry, "setup_footer_tooltip", return_value=tk.StringVar(master=clean_root)):

        demerger_entry.add_demerger(clean_root)
        dem_win = [c for c in clean_root.winfo_children() if isinstance(c, tk.Toplevel)][0]
        try:
            save_btn, _cancel_btn, combos = _find_demerger_controls(dem_win)
            assert save_btn is not None
            parent_combo = combos[0]
            child_combo = combos[1]

            parent_var_name = parent_combo.cget("textvariable")
            dem_win.setvar(parent_var_name, "Reliance Industries Ltd")

            child_var_name = child_combo.cget("textvariable")
            dem_win.setvar(child_var_name, "Jio Financial Services")

            def mock_add_and_yes(win, title, msg):
                if "Company Not Found" in title or "not found" in msg.lower():
                    company_add.add_company_db(
                        stk_code="JIOFIN",
                        isin="INE758E01017",
                        company_name="Jio Financial Services",
                        short_name="JIOFIN",
                        ticker="JIOFIN.NS",
                        sector="Finance",
                        face_value=10.0,
                        tick=0.05,
                        is_active=1,
                        is_etf=0,
                    )
                    if not hasattr(win, "company_added_list"):
                        setattr(win, "company_added_list", [])
                    win.company_added_list.append("Jio Financial Services")
                    return True
                return False

            with patch.object(demerger_entry, "show_colorful_yesno", side_effect=mock_add_and_yes), \
                 patch.object(demerger_entry, "add_company") as mock_add_comp, \
                 patch.object(demerger_entry, "export_company") as mock_export_comp, \
                 patch.object(demerger_entry, "show_colorful_error") as mock_err:

                save_btn.invoke()

                mock_add_comp.assert_called_once()
                mock_export_comp.assert_called_once()
                for call in mock_err.call_args_list:
                    assert "Ensure all Child companies are valid" not in str(call)

                with shared_globals.get_db_connection() as conn:
                    c = conn.cursor()
                    c.execute("SELECT company_name FROM stocks WHERE stk_code = 'JIOFIN'")
                    row = c.fetchone()
                    assert row is not None
                    assert row[0] == "Jio Financial Services"
                    assert c.execute("SELECT COUNT(*) FROM demerger_events").fetchone()[0] == 1
        finally:
            if dem_win.winfo_exists():
                dem_win.destroy()


def test_demerger_missing_child_company_declined(clean_root):
    """Test that if user declines adding missing child company, error is shown and submission aborts."""
    company_add.add_company_db(
        stk_code="RELIANCE",
        isin="INE002A01018",
        company_name="Reliance Industries Ltd",
        short_name="RELIANCE",
        ticker="RELIANCE.NS",
        sector="Energy",
        face_value=10.0,
        tick=0.05,
        is_active=1,
        is_etf=0,
    )
    with shared_globals.get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id_stk FROM stocks WHERE company_name = 'Reliance Industries Ltd'")
        id_parent = cursor.fetchone()[0]
        cursor.execute(
            """INSERT INTO contracts (cont_no, trd_dt, settle_no, settle_dt, no_of_trades)
               VALUES ('C2', '2026-01-01', 12346, '2026-01-01', 1)"""
        )
        cursor.execute(
            """INSERT INTO transactions (id_stk, cont_no, trd_dt, company_name, trade_type_trd, exchange, qty_trd, wap_unit_trd, price_lot_trd, net_amt_trd, net_amt_trd_applicable)
               VALUES (?, 'C2', '2026-01-01', 'Reliance Industries Ltd', 'BUY', 'NSE', 50, 2500.0, 125000.0, 125000.0, 125000.0)""",
            (id_parent,),
        )
        conn.commit()

    with patch.object(clean_root, "wait_window", return_value=None), \
         patch.object(demerger_entry, "disable_parent", return_value="modal_1"), \
         patch.object(demerger_entry, "push_window"), \
         patch.object(demerger_entry, "safe_close_modal", side_effect=lambda win, *_a, **_kw: win.destroy()), \
         patch.object(demerger_entry, "setup_footer_tooltip", return_value=tk.StringVar(master=clean_root)):

        demerger_entry.add_demerger(clean_root)
        dem_win = [c for c in clean_root.winfo_children() if isinstance(c, tk.Toplevel)][0]
        try:
            save_btn, _cancel_btn, combos = _find_demerger_controls(dem_win)
            assert save_btn is not None
            parent_combo = combos[0]
            child_combo = combos[1]

            parent_var_name = parent_combo.cget("textvariable")
            dem_win.setvar(parent_var_name, "Reliance Industries Ltd")

            child_var_name = child_combo.cget("textvariable")
            dem_win.setvar(child_var_name, "Unknown Company Ltd")

            with patch.object(demerger_entry, "show_colorful_yesno", return_value=False), \
                 patch.object(demerger_entry, "export_company"), \
                 patch.object(demerger_entry, "show_colorful_error") as mock_err:

                save_btn.invoke()

                err_messages = [str(call) for call in mock_err.call_args_list]
                assert any("not valid or was not added" in msg for msg in err_messages)
                with shared_globals.get_db_connection() as conn:
                    assert conn.execute("SELECT COUNT(*) FROM demerger_events").fetchone()[0] == 0
        finally:
            if dem_win.winfo_exists():
                dem_win.destroy()
