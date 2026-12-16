# -*- coding: utf-8 -*-
# tests/test_dialog_destroyed_parent.py
"""
Unit Tests for Dialog Safety with Destroyed or Closing Parent Windows.

This test suite verifies that `Shared.dialog_utils` helpers (`show_colorful_error`,
`show_colorful_yesno`, and `show_colorful_info`) handle already-destroyed parent windows
and mid-dialog parent closure without raising `tk.TclError`.

Key Scenarios Tested:
    • Calling `show_colorful_error`, `show_colorful_yesno`, and `show_colorful_info`
      on a destroyed `tk.Toplevel` parent.
    • Simulating window destruction while a confirmation dialog is open during focus-out.
"""

import builtins
import importlib
import logging
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tkinter as tk
from tkinter import ttk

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

    _dialog_utils = importlib.import_module("Shared.dialog_utils")
    _window_manager = importlib.import_module("Shared.window_manager")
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

show_colorful_error = _dialog_utils.show_colorful_error
show_colorful_info = _dialog_utils.show_colorful_info
show_colorful_yesno = _dialog_utils.show_colorful_yesno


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
def isolated_dialog_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate logging, paths, SQLite/file guards, sockets, and window stack."""
    tmp_root = tmp_path.resolve()
    temp_log_path = tmp_path / "test_dialog_destroyed_parent.log"
    temp_db_path = tmp_path / "unused_dialog_guard.db"
    temp_bank_db_path = tmp_path / "unused_bank_dialog_guard.db"
    temp_backup_dir = tmp_path / "Backup"

    root_logger = logging.getLogger()
    saved_logger_state: list[tuple[logging.Logger, list[logging.Handler], int, bool]] = []
    temp_file_handler: logging.FileHandler | None = None
    orig_window_stack = list(_window_manager._window_stack)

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
        raise AssertionError(f"Refusing unexpected SQLite connection in dialog tests: {database!r}")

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
        if network_utils is not None:
            monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)

        _window_manager._window_stack.clear()
        yield
    finally:
        # Step 5: Restore window-stack state (ordered after tk_root widget teardown)
        _window_manager._window_stack[:] = orig_window_stack

        # Step 6: Flush & close temporary logger handler (no SQLite connections allowed here)
        if temp_file_handler is not None:
            try:
                temp_file_handler.flush()
            except Exception:
                pass
            try:
                temp_file_handler.close()
            except Exception:
                pass

        # Step 7: Restore logger handlers, levels, propagation, and socket state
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


@pytest.fixture
def tk_root(isolated_dialog_env, monkeypatch: pytest.MonkeyPatch):
    """Provide an isolated per-test withdrawn Tk root with deterministic GUI teardown."""
    try:
        root = tk.Tk()
    except (tk.TclError, RuntimeError) as exc:
        pytest.skip(f"Tkinter display/initialization unavailable: {exc}")

    root.withdraw()
    initial_after_ids = set(root.tk.splitlist(root.tk.call("after", "info")))
    owned_toplevels: list[tk.Toplevel] = []
    scheduled_after_ids: list[str] = []

    orig_toplevel_init = tk.Toplevel.__init__
    orig_misc_after = tk.Misc.after
    orig_misc_after_idle = tk.Misc.after_idle

    def _tracked_toplevel_init(self, master=None, *args, **kwargs):
        orig_toplevel_init(self, master, *args, **kwargs)
        if self not in owned_toplevels:
            owned_toplevels.append(self)

    def _tracked_after(self, ms, func=None, *args):
        cb_id = orig_misc_after(self, ms, func, *args)
        if func is not None and cb_id:
            scheduled_after_ids.append(cb_id)
        return cb_id

    def _tracked_after_idle(self, func, *args):
        cb_id = orig_misc_after_idle(self, func, *args)
        if cb_id:
            scheduled_after_ids.append(cb_id)
        return cb_id

    monkeypatch.setattr(tk.Toplevel, "__init__", _tracked_toplevel_init)
    monkeypatch.setattr(tk.Misc, "after", _tracked_after)
    monkeypatch.setattr(tk.Misc, "after_idle", _tracked_after_idle)

    try:
        yield root
    finally:
        # 1. Cancel scheduled after()/after_idle() callbacks owned by the test
        try:
            current_after_ids = set(root.tk.splitlist(root.tk.call("after", "info"))) - initial_after_ids
        except tk.TclError:
            current_after_ids = set()
        for cb_id in list(dict.fromkeys([*scheduled_after_ids, *current_after_ids])):
            try:
                root.after_cancel(cb_id)
            except tk.TclError:
                pass

        # 2. Release any modal grab owned by this test's windows
        try:
            grab_win = root.grab_current()
        except tk.TclError:
            grab_win = None
        if grab_win is not None and (
            grab_win is root
            or grab_win in owned_toplevels
            or str(grab_win).startswith(str(root))
        ):
            try:
                grab_win.grab_release()
            except tk.TclError:
                pass
        for top in list(owned_toplevels) + [root]:
            try:
                if top.winfo_exists():
                    top.grab_release()
            except tk.TclError:
                pass

        # 3. Destroy test-owned Toplevels
        child_toplevels = []
        try:
            child_toplevels = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
        except tk.TclError:
            pass
        for top in list(dict.fromkeys([*reversed(owned_toplevels), *reversed(child_toplevels)])):
            try:
                if top.winfo_exists():
                    top.destroy()
            except tk.TclError:
                pass

        # 4. Destroy test-owned Tk root
        try:
            if root.winfo_exists():
                root.destroy()
        except tk.TclError:
            pass


def test_show_colorful_error_with_destroyed_parent(tk_root):
    """Verify `show_colorful_error` returns cleanly when `parent` is already destroyed."""
    parent = tk.Toplevel(tk_root)
    try:
        parent.destroy()
        tk_root.update()

        # Calling show_colorful_error with a destroyed parent must not raise TclError
        show_colorful_error(parent, "Error", "Test error message")
    finally:
        try:
            if parent.winfo_exists():
                parent.destroy()
        except tk.TclError:
            pass


def test_show_colorful_yesno_with_destroyed_parent(tk_root):
    """Verify `show_colorful_yesno` returns False cleanly when `parent` is already destroyed."""
    parent = tk.Toplevel(tk_root)
    try:
        parent.destroy()
        tk_root.update()

        # Calling show_colorful_yesno with a destroyed parent must safely return False
        res = show_colorful_yesno(parent, "Confirm", "Test confirm message?")
        assert res is False
    finally:
        try:
            if parent.winfo_exists():
                parent.destroy()
        except tk.TclError:
            pass


def test_show_colorful_info_with_destroyed_parent(tk_root):
    """Verify `show_colorful_info` invokes `on_close` cleanly when `parent` is already destroyed."""
    parent = tk.Toplevel(tk_root)
    try:
        parent.destroy()
        tk_root.update()

        callback_called = [False]

        def _callback():
            callback_called[0] = True

        # Calling show_colorful_info with a destroyed parent must invoke on_close and return cleanly
        show_colorful_info(parent, "Info", "Test info message", on_close=_callback)
        assert callback_called[0] is True
    finally:
        try:
            if parent.winfo_exists():
                parent.destroy()
        except tk.TclError:
            pass


def test_on_account_focus_out_when_window_destroyed_during_dialog(tk_root, monkeypatch):
    """Simulate user closing/cancelling window while 'Account Not Found' dialog is running."""
    win = tk.Toplevel(tk_root)
    scheduled_after_id = None
    try:
        _closing = [False]
        close_calls = [0]

        def cleanup_and_close(_event=None):
            close_calls[0] += 1
            _closing[0] = True
            if win.winfo_exists():
                win.destroy()

        win.protocol("WM_DELETE_WINDOW", cleanup_and_close)

        account_combo = ttk.Combobox(win)
        account_combo.pack()
        account_map = {"Savings : [1]": 1}

        orig_yesno = show_colorful_yesno
        orig_error = show_colorful_error
        parent_alive_at_yesno_entry = [False]
        error_calls = []

        def _spy_show_colorful_error(parent, title, message):
            error_calls.append((parent, title, message))
            return orig_error(parent, title, message)

        def _close_window_during_yesno(parent, title, message):
            nonlocal scheduled_after_id
            # Enter confirmation while parent is alive; schedule closure inside wait_window().
            parent_alive_at_yesno_entry[0] = bool(parent.winfo_exists())
            assert parent_alive_at_yesno_entry[0] is True
            scheduled_after_id = tk_root.after(10, cleanup_and_close)
            return orig_yesno(parent, title, message)

        monkeypatch.setattr(
            sys.modules[__name__],
            "show_colorful_yesno",
            _close_window_during_yesno,
        )
        monkeypatch.setattr(
            sys.modules[__name__],
            "show_colorful_error",
            _spy_show_colorful_error,
        )

        def on_account_focus_out(_event=None):
            if _closing[0]:
                return
            try:
                if not win.winfo_exists():
                    return
            except (tk.TclError, NameError):
                return
            typed = account_combo.get().strip()
            if not typed:
                return
            if typed not in account_map:
                if _closing[0]:
                    return
                response = show_colorful_yesno(
                    win,
                    "Account Not Found",
                    f"'{typed}' was not found. Add a new bank account now?",
                )
                if _closing[0]:
                    return
                try:
                    if not win.winfo_exists():
                        return
                except (tk.TclError, NameError):
                    return
                if not response:
                    show_colorful_error(
                        win,
                        "Invalid Selection",
                        "Please select a valid account from the list.",
                    )

        account_combo.insert(0, "NonExistentAccount")
        # This must not raise _tkinter.TclError
        on_account_focus_out()

        assert parent_alive_at_yesno_entry[0] is True
        assert close_calls[0] == 1
        assert _closing[0] is True
        assert not win.winfo_exists()
        assert error_calls == []
    finally:
        if scheduled_after_id is not None:
            try:
                tk_root.after_cancel(scheduled_after_id)
            except tk.TclError:
                pass
        try:
            if win.winfo_exists():
                win.destroy()
        except tk.TclError:
            pass
