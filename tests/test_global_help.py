# -*- coding: utf-8 -*-
# tests/test_global_help.py
"""
UI Behavior Tests for the Standalone Global Help Window.

This test suite verifies `Shared.global_help` (`GlobalHelpWindow`, `show_global_help`)
and backward-compatible `Shared.help_utils.show_standard_help` inside an isolated
Tkinter and logging environment.

Key Scenarios Tested:
    • Window construction, singleton behavior, Escape close, and focus restoration.
    • Guide section, FAQ, and module directory navigation.
    • Case-insensitive search, highlight tagging, theme toggling, and font controls.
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
from tkinter import font as tkfont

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

    global_help = importlib.import_module("Shared.global_help")
    _help_utils = importlib.import_module("Shared.help_utils")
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
def isolated_global_help_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate logging, paths, file/DB guards, sockets, and shared window stack."""
    tmp_root = tmp_path.resolve()
    temp_log_path = tmp_path / "test_global_help.log"
    temp_db_path = tmp_path / "unused_global_help_guard.db"
    temp_bank_db_path = tmp_path / "unused_bank_global_help_guard.db"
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
        raise AssertionError(f"Refusing unexpected SQLite connection in help tests: {database!r}")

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
        # 5. Restore original window-manager stack contents/order without retaining destroyed widgets
        _window_manager._window_stack[:] = [
            entry for entry in orig_window_stack if not _is_destroyed_tk_widget(entry[0])
        ]

        # 6. Flush & close temporary logging handler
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


@pytest.fixture
def root(isolated_global_help_env, monkeypatch: pytest.MonkeyPatch):
    """Function-scoped withdrawn Tk root with deterministic callback, grab, and widget cleanup."""
    try:
        window = tk.Tk()
    except (tk.TclError, RuntimeError) as exc:
        pytest.skip(f"Tkinter display/initialization unavailable: {exc}")

    window.withdraw()
    initial_after_ids = set(window.tk.splitlist(window.tk.call("after", "info")))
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
        yield window
    finally:
        # 1. Cancel test-created scheduled callbacks (including any Tcl after info diff)
        try:
            current_after_ids = set(window.tk.splitlist(window.tk.call("after", "info"))) - initial_after_ids
        except tk.TclError:
            current_after_ids = set()
        for cb_id in list(dict.fromkeys([*scheduled_after_ids, *current_after_ids])):
            try:
                window.after_cancel(cb_id)
            except tk.TclError:
                pass

        # 2. Release modal grabs owned by this test's windows
        try:
            grab_win = window.grab_current()
        except tk.TclError:
            grab_win = None
        if grab_win is not None and (
            grab_win is window
            or grab_win in owned_toplevels
            or str(grab_win).startswith(str(window))
        ):
            try:
                grab_win.grab_release()
            except tk.TclError:
                pass
        for top in list(owned_toplevels) + [window]:
            try:
                if top.winfo_exists():
                    top.grab_release()
            except tk.TclError:
                pass

        # 3. Destroy test-created Toplevels and child widgets
        child_widgets = []
        try:
            child_widgets = list(window.winfo_children())
        except tk.TclError:
            pass
        child_toplevels = [w for w in child_widgets if isinstance(w, tk.Toplevel)]
        for top in list(dict.fromkeys([*reversed(owned_toplevels), *reversed(child_toplevels)])):
            try:
                if top.winfo_exists():
                    top.destroy()
            except tk.TclError:
                pass
        for child in reversed([w for w in child_widgets if not isinstance(w, tk.Toplevel)]):
            try:
                if child.winfo_exists():
                    child.destroy()
            except tk.TclError:
                pass
        if hasattr(window, "_global_help_window"):
            try:
                delattr(window, "_global_help_window")
            except (tk.TclError, AttributeError):
                pass
        if hasattr(window, "_suppressed_escape"):
            try:
                delattr(window, "_suppressed_escape")
            except (tk.TclError, AttributeError):
                pass

        # 4. Destroy test-owned Tk root
        try:
            if window.winfo_exists():
                window.destroy()
        except tk.TclError:
            pass


@pytest.fixture
def help_window(root):
    """Open `show_global_help(root)` with a focused entry widget and close it on teardown."""
    widget = ttk.Entry(root)
    widget.pack()
    root.update()
    widget.focus_force()
    root.update()
    help_widget = global_help.show_global_help(root)
    root.update()
    try:
        yield help_widget
    finally:
        try:
            if help_widget.winfo_exists():
                help_widget.close()
                root.update()
        except tk.TclError:
            pass
        try:
            if widget.winfo_exists():
                widget.destroy()
        except tk.TclError:
            pass


def reader_text(window):
    """Return the full text currently displayed in `window._reader`."""
    return window._reader.get("1.0", "end-1c")


def widget_exists(widget):
    """Return True if the Tkinter `widget` still exists, handling `TclError` safely."""
    try:
        return bool(widget.winfo_exists())
    except tk.TclError:
        return False


def select_search_result(window, root, query, destination):
    """Set `query` in the help search box, select `destination`, and verify navigation."""
    window._search_var.set(query)
    item_id = next(
        item
        for item, result in window._result_destinations.items()
        if result == destination
    )
    window._search_tree.selection_set(item_id)
    window._search_tree.event_generate("<<TreeviewSelect>>")
    root.update()
    assert window._current_destination == destination


def highlighted_text(window):
    """Return all text slices tagged with `'search-highlight'` in `window._reader`."""
    ranges = window._reader.tag_ranges("search-highlight")
    return [
        window._reader.get(ranges[index], ranges[index + 1])
        for index in range(0, len(ranges), 2)
    ]


def test_global_help_construction_and_public_entry_point(root):
    """Verify `show_global_help` builds a `GlobalHelpWindow` transient to `root`."""
    window = global_help.show_global_help(root)
    try:
        root.update()
        assert isinstance(window, global_help.GlobalHelpWindow)
        assert window.title().startswith("Global Help")
        assert len(global_help.GUIDE_SECTIONS) == 13
        assert len(global_help.FAQ_ENTRIES) == 34
        assert str(window.transient()) == str(root)
    finally:
        if widget_exists(window):
            window.close()


def test_contents_navigation_covers_all_sections(help_window, root):
    """Verify selecting each guide section updates the title label and destination."""
    for section_id, title, _blocks in global_help.GUIDE_SECTIONS:
        assert help_window._contents_tree.exists(section_id)
        help_window._contents_tree.selection_set(section_id)
        help_window._contents_tree.event_generate("<<TreeviewSelect>>")
        root.update()
        assert help_window._title_label.cget("text") == title
        assert help_window._current_destination == ("section", section_id)


def test_search_finds_guide_faq_answer_and_module(help_window):
    """Verify search queries match guide sections, FAQ entries, and module directory items."""
    for query, expected_kind in (("FIFO", "section"), ("fractional refund", "faq"), ("Shared facilities", "module")):
        help_window._search_var.set(query)
        destinations = list(help_window._result_destinations.values())
        assert any(kind == expected_kind for kind, _identifier in destinations)

    help_window._search_var.set("scheduled SIP")
    assert any(kind == "faq" for kind, _identifier in help_window._result_destinations.values())


def test_search_result_navigates_to_guide_faq_and_module(help_window, root):
    """Verify selecting search results navigates to the corresponding section, FAQ, or module."""
    for query, expected in (("FIFO", "section"), ("fractional refund", "faq"), ("Shared facilities", "module")):
        help_window._search_var.set(query)
        item = next(iid for iid, dest in help_window._result_destinations.items() if dest[0] == expected)
        help_window._search_tree.selection_set(item)
        help_window._search_tree.event_generate("<<TreeviewSelect>>")
        root.update()
        assert help_window._current_destination[0] == expected
        assert help_window._reader.get("1.0", "end-1c").strip()


def test_faq_display_and_navigation(help_window, root):
    """Verify selecting an FAQ entry displays its question and answer in the reader."""
    faq_id, question, answer = global_help.FAQ_ENTRIES[-1]
    help_window._faq_tree.selection_set(faq_id)
    help_window._faq_tree.event_generate("<<TreeviewSelect>>")
    root.update()
    assert question in reader_text(help_window)
    assert answer in reader_text(help_window)
    assert help_window._current_destination == ("faq", faq_id)


def test_theme_toggle_updates_palette(help_window):
    """Verify `toggle_theme` switches between dark and light palettes and updates widgets."""
    assert help_window.theme_name == "dark"
    help_window.toggle_theme()
    assert help_window.theme_name == "light"
    assert help_window._reader.cget("bg") == global_help.PALETTES["light"]["panel"]
    help_window.toggle_theme()
    assert help_window.theme_name == "dark"


def test_font_controls_have_bounds_and_reset(help_window):
    """Verify `increase_font`, `decrease_font`, and `reset_font` enforce size bounds."""
    help_window.body_size = 22
    help_window.increase_font()
    assert help_window.body_size == 22
    help_window.body_size = 14
    help_window.decrease_font()
    assert help_window.body_size == 14
    help_window.increase_font()
    assert help_window.body_size == 15
    help_window.reset_font()
    assert help_window.body_size == 16


def test_navigation_can_be_hidden_and_restored(help_window):
    """Verify `toggle_navigation` hides and restores the navigation sidebar."""
    assert help_window._nav_visible
    help_window.toggle_navigation()
    assert not help_window._nav_visible
    help_window.toggle_navigation()
    assert help_window._nav_visible


def test_home_returns_to_welcome_section(help_window, root):
    """Verify `go_home` returns from an FAQ page to the welcome guide section."""
    help_window._render_faq(global_help.FAQ_ENTRIES[0][0])
    help_window.go_home()
    root.update()
    assert help_window._current_destination == ("section", "welcome")
    assert help_window._title_label.cget("text") == "Welcome to FinanceManager"


def test_reader_is_scrollable_and_text_can_be_selected(help_window):
    """Verify the reader pane supports word-wrap scrolling and text selection."""
    assert help_window._reader.cget("wrap") == "word"
    assert help_window._reader.cget("yscrollcommand")
    help_window._reader.configure(state="normal")
    help_window._reader.tag_add("sel", "1.0", "1.5")
    selected = help_window._reader.get("sel.first", "sel.last")
    help_window._reader.configure(state="disabled")
    assert selected


def test_modal_escape_close_and_focus_restoration(help_window, root):
    """Verify `<Escape>` closes the help modal, releases its grab, and restores focus."""
    original_focus = help_window._original_focus
    assert str(help_window.transient()) == str(root)
    assert help_window.grab_current() == help_window

    orig_geometry = root.geometry()
    try:
        # Synthetic key events require a mapped window hierarchy and real Tk focus.
        root.geometry("1x1+0+0")
        root.deiconify()
        root.update()
        help_window.deiconify()
        help_window.lift()
        help_window.focus_force()
        help_window._search_entry.focus_force()
        help_window.update()

        focused = help_window.focus_get()
        assert focused is not None and (
            focused == help_window or str(focused).startswith(f"{help_window}.")
        )
        focused.event_generate("<Escape>")
        root.update()

        assert not widget_exists(help_window)
        assert not hasattr(root, "_global_help_window")
        assert root.grab_current() == root
        if original_focus is not None:
            assert root.focus_get() == original_focus
    finally:
        if widget_exists(root):
            try:
                root.geometry(orig_geometry)
            except tk.TclError:
                pass
            try:
                root.withdraw()
            except tk.TclError:
                pass


def test_repeated_opening_raises_existing_singleton(help_window, root):
    """Verify repeated `show_global_help(root)` calls return the existing instance."""
    same = global_help.show_global_help(root)
    assert same is help_window
    same.close()


def test_module_specific_standard_help_callback_remains_supported(root):
    """Verify `show_standard_help` invokes optional extra-tab callbacks on its notebook."""
    show_standard_help = _help_utils.show_standard_help

    called = []

    def add_reference_tab(notebook):
        frame = tk.Frame(notebook)
        notebook.add(frame, text="Budget Heads Reference")
        called.append(True)

    dialog = show_standard_help(root, "Module Help Test", ["Guide"], [("Question", "Answer")], add_reference_tab)
    try:
        root.update()
        assert called == [True]
        notebook = next(child for child in dialog.winfo_children() if isinstance(child, ttk.Notebook))
        assert any(notebook.tab(tab, "text") == "Budget Heads Reference" for tab in notebook.tabs())
    finally:
        if widget_exists(dialog):
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            dialog.destroy()
            root.update()


def test_module_directory_selection_displays_description(help_window, root):
    """Verify selecting a module in the directory tree renders its name and description."""
    name, description = global_help.MODULE_DIRECTORY[0]
    item_id = f"module:{name}"
    help_window._module_tree.selection_set(item_id)
    help_window._module_tree.event_generate("<<TreeviewSelect>>")
    root.update()
    assert help_window._current_destination == ("module", name)
    assert name in reader_text(help_window)
    assert description in reader_text(help_window)


def test_theme_colors_navigation_frames_and_toolbar_controls(help_window):
    """Verify dark and light theme palettes apply to toolbar, navigation, and scrollbars."""
    for theme_name in ("dark", "light"):
        help_window.theme_name = theme_name
        help_window._apply_theme()
        colors = global_help.PALETTES[theme_name]
        assert help_window._toolbar.cget("bg") == colors["bg"]
        assert all(frame.cget("bg") == colors["bg"] for frame in help_window._navigation_frames)
        assert all(button.cget("bg") == colors["panel"] for button in help_window._toolbar_buttons)
        assert all(button.cget("fg") == colors["body"] for button in help_window._toolbar_buttons)
        assert help_window._search_entry.cget("bg") == colors["field"]
        assert help_window._reader_scroll.cget("bg") == colors["panel"]
        assert help_window._search_scroll.cget("troughcolor") == colors["bg"]


def test_font_family_selection_prefers_segoe_and_uses_available_fallback(root):
    """Verify `_choose_font_family` prefers Segoe UI and falls back to available families."""
    assert global_help._choose_font_family(["Arial", "Segoe UI"]) == "Segoe UI"
    assert global_help._choose_font_family(["Courier New", "Arial"]) == "Arial"
    assert global_help._choose_font_family(["Courier New"], "Courier New") == "Courier New"
    window = global_help.show_global_help(root)
    try:
        root.update()
        assert window.font_family in {str(family) for family in tkfont.families(root)}
    finally:
        if widget_exists(window):
            window.close()


def test_search_highlights_every_case_insensitive_occurrence(help_window, root):
    """Verify search highlights all case-insensitive occurrences of the active query."""
    destination = ("section", "relationships")
    select_search_result(help_window, root, "cOmPuTeD cAsH", destination)
    assert help_window._search_var.get() == "cOmPuTeD cAsH"
    assert help_window._active_search_query == "cOmPuTeD cAsH"
    matches = highlighted_text(help_window)
    displayed = reader_text(help_window).casefold()
    assert len(matches) == displayed.count("computed cash")
    assert len(matches) > 1
    assert all(match.casefold() == "computed cash" for match in matches)


def test_selecting_another_search_result_replaces_highlights(help_window, root):
    """Verify navigating to a new search result replaces previous search highlights."""
    select_search_result(
        help_window, root, "computed cash", ("section", "relationships")
    )
    assert highlighted_text(help_window)

    select_search_result(
        help_window, root, "policy transaction", ("faq", "faq-20")
    )
    matches = highlighted_text(help_window)
    assert matches
    assert all(match.casefold() == "policy transaction" for match in matches)


def test_search_highlights_multiple_matches_in_one_paragraph(help_window, root):
    """Verify search highlights multiple matches occurring within the same paragraph."""
    select_search_result(
        help_window, root, "bankman", ("section", "relationships")
    )
    ranges = help_window._reader.tag_ranges("search-highlight")
    start_lines = [
        int(str(ranges[index]).split(".")[0])
        for index in range(0, len(ranges), 2)
    ]
    assert len(start_lines) == reader_text(help_window).casefold().count("bankman")
    assert any(start_lines.count(line) > 1 for line in start_lines)


def test_clearing_or_shortening_search_clears_highlights(help_window, root):
    """Verify shortening below minimum length or clearing search removes highlights."""
    select_search_result(
        help_window, root, "computed cash", ("section", "relationships")
    )
    assert highlighted_text(help_window)

    help_window._search_var.set("c")
    root.update()
    assert not highlighted_text(help_window)

    select_search_result(
        help_window, root, "computed cash", ("section", "relationships")
    )
    help_window._search_var.set("")
    root.update()
    assert not highlighted_text(help_window)


def test_search_highlight_contrast_is_consistent_across_themes(help_window, root):
    """Verify search highlight foreground/background colors stay consistent across themes."""
    select_search_result(
        help_window, root, "computed cash", ("section", "relationships")
    )
    for theme_name in ("dark", "light"):
        help_window.theme_name = theme_name
        help_window._apply_theme()
        assert highlighted_text(help_window)
        assert help_window._reader.tag_cget("search-highlight", "background") == "#FDE047"
        assert help_window._reader.tag_cget("search-highlight", "foreground") == "#1F2937"


def test_ctrl_mousewheel_increases_and_decreases_font(help_window, root):
    """Verify Ctrl+MouseWheel increments and decrements the reader font size."""
    initial_size = help_window.body_size
    help_window._reader.event_generate("<MouseWheel>", delta=120, state=0x0004)
    root.update()
    assert help_window.body_size == initial_size + 1

    help_window._reader.event_generate("<MouseWheel>", delta=-120, state=0x0004)
    root.update()
    assert help_window.body_size == initial_size


def test_ctrl_mousewheel_respects_font_limits(help_window, root):
    """Verify Ctrl+MouseWheel clamps font size at configured minimum and maximum bounds."""
    help_window.body_size = 22
    help_window._reader.event_generate("<MouseWheel>", delta=120, state=0x0004)
    root.update()
    assert help_window.body_size == 22

    help_window.body_size = 14
    help_window._reader.event_generate("<MouseWheel>", delta=-120, state=0x0004)
    root.update()
    assert help_window.body_size == 14


def test_ordinary_mousewheel_still_scrolls_reading_pane(help_window, root):
    """Verify plain MouseWheel events scroll the reading pane normally."""
    reader = help_window._reader
    reader.configure(state="normal")
    reader.delete("1.0", "end")
    reader.insert("1.0", "scroll test line\n" * 100)
    reader.configure(state="disabled")
    root.update()
    reader.update_idletasks()
    before = reader.index("@0,0")
    reader.event_generate("<MouseWheel>", delta=-120)
    root.update()
    after = reader.index("@0,0")
    assert reader.compare(after, ">", before)

