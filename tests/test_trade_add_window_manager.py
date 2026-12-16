# -*- coding: utf-8 -*-
# tests/test_trade_add_window_manager.py
"""
Unit Tests for Trade Add Field Helpers & Window Manager Stack Cleanup.

This test suite verifies `StockMan.trade_add` helper functions (`validate_required_fields`,
`update_and_calculate_settle_no`, `update_settle_date_on_focus`) and
`Shared.window_manager` modal lifecycle cleanup (`safe_close_modal`, `push_window`
`WM_DELETE_WINDOW` handler) using lightweight fake widget objects.

Key Scenarios Tested:
    • Required-field validation and error dialog dispatch in `StockMan.trade_add`.
    • Settlement number extraction from contract strings and next-working-day date updates.
    • Window stack cleanup, grab release, parent re-enablement, and focus restoration.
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
_import_named_loggers = [
    logging.getLogger("StockMan"),
    logging.getLogger("Shared.modal_utils"),
]
_orig_named_handlers = {lg: list(lg.handlers) for lg in _import_named_loggers}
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
            if (
                not _import_root_logger.handlers
                and "handlers" not in safe_kwargs
                and "stream" not in safe_kwargs
            ):
                safe_kwargs["handlers"] = [logging.NullHandler()]
            return _orig_import_basic_config(**safe_kwargs)
    return _orig_import_basic_config(**kwargs)


try:
    _import_root_logger.handlers[:] = [
        h for h in _import_root_logger.handlers if not _is_live_portfolio_log_handler(h)
    ]
    for _lg in _import_named_loggers:
        _lg.handlers[:] = [h for h in _lg.handlers if not _is_live_portfolio_log_handler(h)]
    if not _import_root_logger.handlers:
        _import_null_handler = logging.NullHandler()
        _import_root_logger.addHandler(_import_null_handler)

    logging.basicConfig = _guarded_import_basic_config
    os.makedirs = _guarded_import_makedirs
    builtins.open = _guarded_import_open
    sqlite3.connect = _guarded_import_connect

    trade_add = importlib.import_module("StockMan.trade_add")
    window_manager = importlib.import_module("Shared.window_manager")
finally:
    logging.basicConfig = _orig_import_basic_config
    os.makedirs = _orig_import_makedirs
    builtins.open = _orig_import_open
    sqlite3.connect = _orig_import_connect
    if _import_null_handler is not None:
        _import_root_logger.removeHandler(_import_null_handler)
    _import_root_logger.handlers[:] = _orig_import_handlers
    _import_root_logger.setLevel(_orig_import_level)
    for _lg, _lg_handlers in _orig_named_handlers.items():
        _lg.handlers[:] = _lg_handlers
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


class _FakeEntry:
    """Minimal Entry stub supporting `get`, `delete`, and `insert`."""

    def __init__(self, value=""):
        self.value = value

    def get(self):
        """Return the stored entry text."""
        return self.value

    def delete(self, _start, _end):
        """Clear the stored entry text."""
        self.value = ""

    def insert(self, _index, value):
        """Set the stored entry text to `str(value)`."""
        self.value = str(value)


class _FakeVar:
    """Minimal Tkinter variable stub supporting `get` and `set`."""

    def __init__(self, value=None):
        self.value = value

    def set(self, value):
        """Store `value`."""
        self.value = value

    def get(self):
        """Return the stored value."""
        return self.value


class _FakeDateEntry:
    """Minimal DateEntry stub supporting `get_date` and `set_date`."""

    def __init__(self, current_date):
        self.current_date = current_date

    def get_date(self):
        """Return the current date."""
        return self.current_date

    def set_date(self, new_date):
        """Update the stored date to `new_date`."""
        self.current_date = new_date


class _FakeParent:
    """Minimal parent window stub tracking lift and focus calls."""

    def __init__(self):
        self.lift_called = 0
        self.focus_force_called = 0
        self.focus_set_called = 0

    def lift(self):
        """Record a `lift()` call."""
        self.lift_called += 1

    def focus_force(self):
        """Record a `focus_force()` call."""
        self.focus_force_called += 1

    def focus_set(self):
        """Record a `focus_set()` call."""
        self.focus_set_called += 1


class _FakeButton:
    """Minimal Button stub tracking `focus_set()` calls."""

    def __init__(self):
        self.focus_set_called = 0

    def focus_set(self):
        """Record a `focus_set()` call."""
        self.focus_set_called += 1


class _FakeWindow:
    """Minimal modal window stub tracking protocol handlers, grabs, and destruction."""

    def __init__(self):
        self.protocol_handlers = {}
        self.destroy_bindings = []
        self.exists = True
        self.destroy_called = 0
        self.grab_release_called = 0
        self.master = None

    def protocol(self, name, callback):
        """Register a window-manager protocol callback."""
        self.protocol_handlers[name] = callback

    def bind(self, name, callback):
        """Record an event binding."""
        self.destroy_bindings.append((name, callback))

    def winfo_exists(self):
        """Return whether the fake window is still open."""
        return self.exists

    def destroy(self):
        """Mark the fake window destroyed and increment `destroy_called`."""
        self.destroy_called += 1
        self.exists = False

    def grab_release(self):
        """Record a `grab_release()` call."""
        self.grab_release_called += 1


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


def _is_destroyed_tk_widget(widget) -> bool:
    try:
        return hasattr(widget, "winfo_exists") and not widget.winfo_exists()
    except tk.TclError:
        return True


@pytest.fixture(autouse=True)
def isolated_trade_add_wm_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate logging, paths, file/DB guards, callbacks, Tk lifecycle, and window stack."""
    tmp_root = tmp_path.resolve()
    temp_log_path = tmp_path / "test_trade_add_window_manager.log"
    temp_db_path = tmp_path / "unused_trade_add_guard.db"
    temp_bank_db_path = tmp_path / "unused_bank_trade_add_guard.db"
    temp_backup_dir = tmp_path / "Backup"

    root_logger = logging.getLogger()
    saved_logger_state: list[tuple[logging.Logger, list[logging.Handler], int, bool]] = []
    temp_file_handler: logging.FileHandler | None = None
    orig_window_stack = list(window_manager._window_stack)

    owned_roots: list[tk.Tk] = []
    owned_toplevels: list[tk.Toplevel] = []
    scheduled_callbacks: list[tuple[object, str]] = []

    orig_open = builtins.open
    orig_connect = sqlite3.connect
    orig_makedirs = os.makedirs
    orig_getaddrinfo = socket.getaddrinfo
    orig_tk_init = tk.Tk.__init__
    orig_toplevel_init = tk.Toplevel.__init__
    orig_misc_after = tk.Misc.after
    orig_misc_after_idle = tk.Misc.after_idle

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
        raise AssertionError(f"Refusing unexpected SQLite connection in window manager tests: {database!r}")

    def _guarded_makedirs(name, mode=0o777, exist_ok=False):
        resolved = Path(os.fsdecode(os.fspath(name))).resolve()
        if not resolved.is_relative_to(tmp_root) and _is_protected_path(resolved):
            raise AssertionError(f"Refusing live directory creation: {resolved}")
        return orig_makedirs(name, mode=mode, exist_ok=exist_ok)

    def _tracked_tk_init(self, *args, **kwargs):
        orig_tk_init(self, *args, **kwargs)
        if self not in owned_roots:
            owned_roots.append(self)

    def _tracked_toplevel_init(self, master=None, *args, **kwargs):
        orig_toplevel_init(self, master, *args, **kwargs)
        if self not in owned_toplevels:
            owned_toplevels.append(self)

    def _tracked_after(self, ms, func=None, *args):
        cb_id = orig_misc_after(self, ms, func, *args)
        if func is not None and cb_id:
            scheduled_callbacks.append((self, cb_id))
        return cb_id

    def _tracked_after_idle(self, func, *args):
        cb_id = orig_misc_after_idle(self, func, *args)
        if cb_id:
            scheduled_callbacks.append((self, cb_id))
        return cb_id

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

        saved_logger_state.append(
            (root_logger, list(root_logger.handlers), root_logger.level, root_logger.propagate)
        )
        root_logger.handlers[:] = [
            h for h in root_logger.handlers if not _is_external_file_handler(h, tmp_root)
        ]
        root_logger.addHandler(temp_file_handler)
        root_logger.setLevel(logging.DEBUG)

        for candidate in list(logging.Logger.manager.loggerDict.values()):
            if isinstance(candidate, logging.Logger) and candidate is not root_logger:
                has_ext = any(_is_external_file_handler(h, tmp_root) for h in candidate.handlers)
                if has_ext or candidate.name in ("StockMan", "Shared.modal_utils"):
                    saved_logger_state.append(
                        (candidate, list(candidate.handlers), candidate.level, candidate.propagate)
                    )
                    if has_ext:
                        candidate.handlers[:] = [
                            h for h in candidate.handlers if not _is_external_file_handler(h, tmp_root)
                        ]
                    if candidate.name in ("StockMan", "Shared.modal_utils"):
                        candidate.setLevel(logging.DEBUG)
                        candidate.propagate = True

        if shared_globals is not None:
            monkeypatch.setattr(shared_globals, "LOG_DIR", str(tmp_path))
            monkeypatch.setattr(shared_globals, "LOG_PATH", str(temp_log_path))
            monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", str(temp_db_path))
            monkeypatch.setattr(shared_globals, "BANK_DB_PATH", str(temp_bank_db_path))
        if db_setup is not None and hasattr(db_setup, "DEFAULT_BACKUP_DIR"):
            monkeypatch.setattr(db_setup, "DEFAULT_BACKUP_DIR", str(temp_backup_dir))
        for mod_name, mod in list(sys.modules.items()):
            if mod is not None and mod_name.startswith("StockMan.") and hasattr(mod, "STOCK_DB_PATH"):
                monkeypatch.setattr(mod, "STOCK_DB_PATH", str(temp_db_path))

        monkeypatch.setattr(builtins, "open", _guarded_open)
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        monkeypatch.setattr(os, "makedirs", _guarded_makedirs)
        monkeypatch.setattr(socket, "getaddrinfo", orig_getaddrinfo)
        monkeypatch.setattr(tk.Tk, "__init__", _tracked_tk_init)
        monkeypatch.setattr(tk.Toplevel, "__init__", _tracked_toplevel_init)
        monkeypatch.setattr(tk.Misc, "after", _tracked_after)
        monkeypatch.setattr(tk.Misc, "after_idle", _tracked_after_idle)
        if network_utils is not None:
            monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)

        window_manager._window_stack.clear()
        yield
    finally:
        # 1. Cancel scheduled callbacks
        for widget, cb_id in scheduled_callbacks:
            try:
                widget.after_cancel(cb_id)
            except (tk.TclError, AttributeError):
                pass

        # 2. Release modal grabs owned by test-created Tk windows
        for win in list(owned_toplevels) + list(owned_roots):
            try:
                if win.winfo_exists():
                    win.grab_release()
            except (tk.TclError, AttributeError):
                pass

        # 3. Destroy test-owned Toplevels
        for top in reversed(owned_toplevels):
            try:
                if top.winfo_exists():
                    top.destroy()
            except tk.TclError:
                pass

        # 4. Destroy test-owned Tk roots
        for root in reversed(owned_roots):
            try:
                if root.winfo_exists():
                    root.destroy()
            except tk.TclError:
                pass

        # 5. Clean any leftover test stack entries and restore original stack (excluding destroyed widgets)
        for win, _parent in list(window_manager._window_stack):
            if hasattr(win, "grab_release") and (
                isinstance(win, tk.BaseWidget) and (win in owned_toplevels or win in owned_roots)
            ):
                try:
                    win.grab_release()
                except Exception:
                    pass
        window_manager._window_stack[:] = [
            entry for entry in orig_window_stack if not _is_destroyed_tk_widget(entry[0])
        ]

        # 6. Flush & close temporary logger handler
        if temp_file_handler is not None:
            try:
                temp_file_handler.flush()
            except Exception:
                pass
            try:
                temp_file_handler.close()
            except Exception:
                pass

        # 7. Restore logger handlers, levels, propagation, and socket state
        for logger_obj, orig_handlers, orig_level, orig_propagate in saved_logger_state:
            logger_obj.handlers[:] = orig_handlers
            logger_obj.setLevel(orig_level)
            logger_obj.propagate = orig_propagate

        socket.getaddrinfo = orig_getaddrinfo
        if network_utils is not None:
            if had_ipv4_flag:
                network_utils._IPV4_PRIORITY_INSTALLED = orig_ipv4_flag
            elif hasattr(network_utils, "_IPV4_PRIORITY_INSTALLED"):
                delattr(network_utils, "_IPV4_PRIORITY_INSTALLED")


def test_validate_required_fields_returns_true_for_complete_payload():
    """Verify `validate_required_fields` returns True when all required keys are populated."""
    assert (
        trade_add.validate_required_fields(
            {"cont_no": "ABC/12", "company_name": "Acme"},
            ["cont_no", "company_name"],
        )
        is True
    )


def test_validate_required_fields_reports_missing_data(monkeypatch):
    """Verify `validate_required_fields` reports missing keys via `show_validation_error`."""
    captured = {}

    def fake_show_validation_error(parent, exc, title):
        captured["parent"] = parent
        captured["message"] = str(exc)
        captured["title"] = title

    monkeypatch.setattr(
        trade_add, "show_validation_error", fake_show_validation_error
    )

    result = trade_add.validate_required_fields(
        {"cont_no": "", "company_name": "Acme"},
        ["cont_no", "company_name"],
        parent_window="parent-window",
    )

    assert result is False
    assert captured == {
        "parent": "parent-window",
        "message": (
            "Required field(s) missing: cont_no. Please complete all "
            "required steps before submitting."
        ),
        "title": "Missing Data",
    }


def test_update_and_calculate_settle_no_extracts_number_from_contract():
    """Verify `update_and_calculate_settle_no` parses the settlement number into entry and var."""
    cont_no_entry = _FakeEntry("ABC/42/2025")
    settle_no_entry = _FakeEntry()
    settle_no_var = _FakeVar()

    result = trade_add.update_and_calculate_settle_no(
        cont_no_entry,
        settle_no_entry,
        settle_no_var,
    )

    assert result == 42
    assert settle_no_entry.get() == "42"
    assert settle_no_var.get() == 42


def test_update_settle_date_on_focus_uses_next_working_day(monkeypatch):
    """Verify `update_settle_date_on_focus` sets settlement date using `next_working_day`."""
    trade_date_entry = _FakeDateEntry(date(2025, 4, 4))
    settle_date_entry = _FakeDateEntry(date(2025, 4, 4))

    monkeypatch.setattr(
        trade_add,
        "next_working_day",
        lambda current_date: date(2025, 4, 7),
    )

    trade_add.update_settle_date_on_focus(trade_date_entry, settle_date_entry)

    assert settle_date_entry.get_date() == date(2025, 4, 7)


def test_safe_close_modal_cleans_stack_and_restores_focus(monkeypatch):
    """Verify `safe_close_modal` releases grab, destroys window, pops stack, and restores focus."""
    parent = _FakeParent()
    button = _FakeButton()
    window = _FakeWindow()
    enable_calls = []

    monkeypatch.setattr(
        window_manager,
        "enable_parent",
        lambda parent_arg: enable_calls.append(parent_arg),
    )

    window_manager.push_window(window, parent)

    result = window_manager.safe_close_modal(
        window,
        parent=parent,
        calling_button=button,
    )

    assert result == "break"
    assert window.grab_release_called == 1
    assert window.destroy_called == 1
    assert window_manager.stack_size() == 0
    assert enable_calls == [parent]
    assert parent.lift_called == 1
    assert parent.focus_force_called == 1
    assert button.focus_set_called == 1


def test_push_window_delete_handler_cleans_up_stack(monkeypatch):
    """Verify `WM_DELETE_WINDOW` registered by `push_window` pops stack and re-enables parent."""
    parent = _FakeParent()
    window = _FakeWindow()
    disable_calls = []
    enable_calls = []

    monkeypatch.setattr(
        window_manager,
        "disable_parent",
        lambda parent_arg: disable_calls.append(parent_arg),
    )
    monkeypatch.setattr(
        window_manager,
        "enable_parent",
        lambda parent_arg: enable_calls.append(parent_arg),
    )

    window_manager.push_window(window, parent)
    window.protocol_handlers["WM_DELETE_WINDOW"]()

    assert window_manager.stack_size() == 0
    assert disable_calls == [parent]
    assert enable_calls == [parent]
    assert window.destroy_called == 1
