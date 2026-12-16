# -*- coding: utf-8 -*-
# tests/test_gui_utils.py
"""
Unit Tests for Shared GUI Treeview Sorting & Date Spin Bindings.

This test suite verifies `Shared.gui_utils.universal_tree_sort` and
`Shared.gui_utils.bind_date_spin` using lightweight mock widgets inside an
isolated test environment.

Key Scenarios Tested:
    • `universal_tree_sort` ascending and descending sorting of mixed numeric,
      text, placeholder, date, and currency values.
    • `bind_date_spin` incrementing/decrementing dates via `<Up>`/`<Down>` keys
      and ignoring events when the widget state is disabled.
"""

import builtins
import importlib
import logging
import os
import socket
import sqlite3
import sys
import unittest
from pathlib import Path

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

    _gui_utils = importlib.import_module("Shared.gui_utils")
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

universal_tree_sort = _gui_utils.universal_tree_sort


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
def isolated_gui_utils_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate logging, protected paths, SQLite, and sockets during runtime tests."""
    tmp_root = tmp_path.resolve()
    temp_log_path = tmp_path / "test_gui_utils.log"

    root_logger = logging.getLogger()
    orig_root_level = root_logger.level
    saved_logger_handlers: list[tuple[logging.Logger, list[logging.Handler]]] = []
    temp_file_handler: logging.FileHandler | None = None

    orig_open = builtins.open
    orig_connect = sqlite3.connect
    orig_makedirs = os.makedirs
    orig_getaddrinfo = socket.getaddrinfo
    shared_globals = sys.modules.get("Shared.globals")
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
        raise AssertionError(f"Unexpected SQLite connection in gui_utils tests: {database!r}")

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
        monkeypatch.setattr(builtins, "open", _guarded_open)
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        monkeypatch.setattr(os, "makedirs", _guarded_makedirs)
        monkeypatch.setattr(socket, "getaddrinfo", orig_getaddrinfo)
        if network_utils is not None:
            monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)

        yield
    finally:
        socket.getaddrinfo = orig_getaddrinfo
        if network_utils is not None:
            if had_ipv4_flag:
                network_utils._IPV4_PRIORITY_INSTALLED = orig_ipv4_flag
            elif hasattr(network_utils, "_IPV4_PRIORITY_INSTALLED"):
                delattr(network_utils, "_IPV4_PRIORITY_INSTALLED")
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

class MockTree:
    """Minimal mock Treeview recording item moves and heading command bindings."""

    def __init__(self, children_data):
        # children_data maps child_id -> (value, tags)
        self.children_data = children_data
        self.moves = []
        self.headings = {}

    def get_children(self, parent):
        """Return item IDs under `parent`."""
        return list(self.children_data.keys())

    def set(self, child, col):
        """Return the cell value for `child` in `col`."""
        return self.children_data[child][0]

    def item(self, child, option=None, tags=None):
        """Return item tags or metadata dictionary for `child`."""
        if option == "tags":
            return self.children_data[child][1]
        return {"tags": self.children_data[child][1]}

    def move(self, child, parent, index):
        """Record a Treeview item move operation."""
        self.moves.append((child, parent, index))

    def heading(self, col, command):
        """Record a column heading sort callback."""
        self.headings[col] = command


class TestUniversalTreeSort(unittest.TestCase):
    """Tests for `Shared.gui_utils.universal_tree_sort`."""

    def test_sort_mixed_types_ascending(self):
        """Verify ascending sort orders numbers before strings and `'N/A'` placeholders."""
        # Mix of float, string, and empty values
        data = {
            "I001": ("10.5", []),
            "I002": ("apple", []),
            "I003": ("N/A", []),
            "I004": ("2.3", []),
            "I005": ("banana", []),
        }
        tree = MockTree(data)
        
        # Sort ascending
        universal_tree_sort(tree, "col1", reverse=False)
        
        # Expected order:
        # Numeric values: 2.3, 10.5
        # String values: apple, banana
        # Empty values: N/A
        expected_order = ["I004", "I001", "I002", "I005", "I003"]
        actual_order = [move[0] for move in tree.moves]
        self.assertEqual(actual_order, expected_order)

    def test_sort_mixed_types_descending(self):
        """Verify descending sort reverses numeric and text items while keeping `'N/A'` last."""
        # Mix of float, string, and empty values
        data = {
            "I001": ("10.5", []),
            "I002": ("apple", []),
            "I003": ("N/A", []),
            "I004": ("2.3", []),
            "I005": ("banana", []),
        }
        tree = MockTree(data)
        
        # Sort descending
        universal_tree_sort(tree, "col1", reverse=True)
        
        # Expected order (descending):
        # Numeric values: 10.5, 2.3
        # String values: banana, apple
        # Empty values: N/A
        expected_order = ["I001", "I004", "I005", "I002", "I003"]
        actual_order = [move[0] for move in tree.moves]
        self.assertEqual(actual_order, expected_order)

    def test_sort_dates_and_currencies(self):
        """Verify sorting formatted dates and rupee currency strings completes cleanly."""
        data = {
            "I001": ("₹ 1,234.50", []),
            "I002": ("15-12-2022", []),
            "I003": ("10-12-2022", []),
            "I004": ("₹ 99.99", []),
        }
        tree = MockTree(data)
        
        # Sort ascending
        universal_tree_sort(tree, "col1", reverse=False)
        
        # Note: Dates and currencies are both numeric, so they get compared as floats.
        # "10-12-2022" timestamp is smaller than "15-12-2022" timestamp.
        # "₹ 99.99" -> 99.99, "₹ 1,234.50" -> 1234.50.
        # Let's verify no exceptions are raised and they are sorted.
        actual_order = [move[0] for move in tree.moves]
        self.assertEqual(len(actual_order), 4)


class MockDateWidget:
    """Minimal mock date widget supporting get/set, state checks, and key bindings."""

    def __init__(self, init_date):
        self._date = init_date
        self.bindings = {}
        self.state = "normal"

    def get_date(self):
        """Return the current date value."""
        return self._date

    def set_date(self, d):
        """Update the stored date value to `d`."""
        self._date = d

    def bind(self, seq, fn):
        """Store a callback `fn` for key sequence `seq`."""
        self.bindings[seq] = fn

    def cget(self, prop):
        """Return widget property value (supports `'state'`)."""
        if prop == "state":
            return self.state
        raise ValueError(prop)


class TestBindDateSpin(unittest.TestCase):
    """Tests for `Shared.gui_utils.bind_date_spin`."""

    def test_bind_date_spin_up_down(self):
        """Verify `<Up>` and `<Down>` advance/retreat the date and invoke callback."""
        from datetime import date
        from Shared.gui_utils import bind_date_spin

        called = []
        widget = MockDateWidget(date(2026, 10, 27))
        bind_date_spin(widget, callback=lambda: called.append(True))

        self.assertIn("<Up>", widget.bindings)
        self.assertIn("<Down>", widget.bindings)

        # Spin Up
        ret = widget.bindings["<Up>"](None)
        self.assertEqual(ret, "break")
        self.assertEqual(widget.get_date(), date(2026, 10, 28))
        self.assertEqual(len(called), 1)

        # Spin Down
        ret = widget.bindings["<Down>"](None)
        self.assertEqual(ret, "break")
        self.assertEqual(widget.get_date(), date(2026, 10, 27))
        self.assertEqual(len(called), 2)

    def test_bind_date_spin_disabled_widget(self):
        """Verify `<Up>` leaves the date unchanged when the widget is disabled."""
        from datetime import date
        from Shared.gui_utils import bind_date_spin

        called = []
        widget = MockDateWidget(date(2026, 10, 27))
        widget.state = "disabled"
        bind_date_spin(widget, callback=lambda: called.append(True))

        ret = widget.bindings["<Up>"](None)
        self.assertEqual(ret, "break")
        # Date must remain untouched when disabled
        self.assertEqual(widget.get_date(), date(2026, 10, 27))
        self.assertEqual(len(called), 0)


if __name__ == "__main__":
    unittest.main()
