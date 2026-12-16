# -*- coding: utf-8 -*-
# tests/test_date_utils.py
"""
Unit Tests for ISO Date Validation & Normalization Utilities.

This test suite verifies `is_valid_iso_date`, `normalize_iso_date`, and
`validate_iso_date_or_raise` in `StockMan.date_utils`, using an isolated
environment that blocks live data, log, and SQLite access.

Key Scenarios Tested:
    • Valid and invalid ISO `YYYY-MM-DD` strings via `is_valid_iso_date`.
    • `normalize_iso_date` handling `date`, `datetime`, valid/invalid strings, and `None`.
    • `validate_iso_date_or_raise` returning valid strings and raising `ValueError`.
"""

import builtins
import importlib
import logging
import os
import socket
import sqlite3
import sys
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

    date_utils = importlib.import_module("StockMan.date_utils")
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
def isolated_date_utils_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate logging, protected paths, SQLite, and sockets during runtime tests."""
    tmp_root = tmp_path.resolve()
    temp_log_path = tmp_path / "test_date_utils.log"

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
        raise AssertionError(f"Unexpected SQLite connection in date_utils tests: {database!r}")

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


def test_is_valid_iso_date():
    """Verify `is_valid_iso_date` accepts valid ISO dates and rejects invalid ones."""
    assert date_utils.is_valid_iso_date("2025-10-11")
    assert not date_utils.is_valid_iso_date("2025-02-30")
    assert not date_utils.is_valid_iso_date("2025-13-01")
    assert not date_utils.is_valid_iso_date("not-a-date")


def test_normalize_iso_date_with_various_inputs():
    """Verify `normalize_iso_date` converts `date`/`datetime`/str inputs and returns None on invalid input."""
    from datetime import date, datetime

    assert date_utils.normalize_iso_date(date(2025, 10, 11)) == "2025-10-11"
    assert (
        date_utils.normalize_iso_date(datetime(2025, 10, 11, 12, 0))
        == "2025-10-11"
    )
    assert date_utils.normalize_iso_date("2025-10-11") == "2025-10-11"
    assert date_utils.normalize_iso_date("2025-02-30") is None
    assert date_utils.normalize_iso_date(None) is None


def test_validate_iso_date_or_raise():
    """Verify `validate_iso_date_or_raise` returns valid ISO dates and raises `ValueError` on invalid input."""
    assert date_utils.validate_iso_date_or_raise("2025-10-11") == "2025-10-11"
    with pytest.raises(ValueError):
        date_utils.validate_iso_date_or_raise(
            "2025-02-30", field_name="testdate"
        )
