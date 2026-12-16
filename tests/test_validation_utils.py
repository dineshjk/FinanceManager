# -*- coding: utf-8 -*-
# tests/test_validation_utils.py
"""
Unit Tests for `StockMan.validation_utils` Payload & Error Utilities.

This test suite verifies exception mapping, validation error dialogs, required-field
checks, and trade/exchange-order payload validation in `StockMan.validation_utils`
inside an isolated environment.

Key Scenarios Tested:
    • `map_validation_exception` and mocked `show_validation_error` dialog dispatch.
    • `validate_required_mapping` and `validate_order_quantity_progress` error paths.
    • `validate_trade_import_payload`, `validate_trade_core_payload`, and
      `validate_exchange_order_payload` normalization and rejection rules.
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

    validation_utils = importlib.import_module("StockMan.validation_utils")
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
def isolated_validation_utils_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate logging, protected paths, SQLite, and sockets during runtime tests."""
    tmp_root = tmp_path.resolve()
    temp_log_path = tmp_path / "test_validation_utils.log"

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
        raise AssertionError(f"Unexpected SQLite connection in validation_utils tests: {database!r}")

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


def test_map_validation_exception_with_validation_error():
    """Verify `map_validation_exception` preserves `ValidationError` messages."""
    exc = validation_utils.ValidationError("ISIN invalid: must start with IN")
    msg = validation_utils.map_validation_exception(exc)
    assert "ISIN invalid" in msg


def test_show_validation_error_calls_dialog(monkeypatch):
    """Verify `show_validation_error` forwards the mapped error to `show_colorful_error`."""
    called = {}

    def fake_show(parent, title, message):
        called["parent"] = parent
        called["title"] = title
        called["message"] = message

    # validation_utils imported show_colorful_error at import-time, so
    # monkeypatch that symbol directly on validation_utils.
    monkeypatch.setattr(validation_utils, "show_colorful_error", fake_show)

    validation_utils.show_validation_error(
        None, validation_utils.ValidationError("Bad date")
    )
    assert called["title"] == "Validation Error"
    assert "Bad date" in called["message"]


def test_validate_required_mapping_raises_for_missing_fields():
    """Verify `validate_required_mapping` raises `ValidationError` naming missing keys."""
    with pytest.raises(validation_utils.ValidationError) as exc_info:
        validation_utils.validate_required_mapping(
            {"cont_no": "CN-1", "company_name": "ABC"},
            ("cont_no", "trd_dt", "company_name"),
        )

    assert "trd_dt" in str(exc_info.value)


def test_validate_trade_import_payload_normalizes_trade_type_and_dates():
    """Verify `validate_trade_import_payload` uppercases trade type, defaults `settle_dt`, and casts ints."""
    payload = validation_utils.validate_trade_import_payload(
        {
            "cont_no": "CN-1",
            "trd_dt": "2025-01-01",
            "company_name": "ABC LTD",
            "trade_type_trd": "buy",
            "id_stk": "7",
            "qty_trd": "10",
            "exchange_orders": [
                {
                    "ord_no": 1,
                    "ord_dt": "2025-01-01",
                    "trd_no": 1,
                    "qty_eo": 10,
                    "rate_eo": 50.0,
                }
            ],
        }
    )

    assert payload["trade_type_trd"] == "BUY"
    assert payload["settle_dt"] == "2025-01-01"
    assert payload["id_stk"] == 7
    assert payload["qty_trd"] == 10


def test_validate_trade_import_payload_rejects_bad_exchange_order_date():
    """Verify invalid calendar dates in `exchange_orders` raise `ValidationError` with index."""
    with pytest.raises(validation_utils.ValidationError) as exc_info:
        validation_utils.validate_trade_import_payload(
            {
                "cont_no": "CN-1",
                "trd_dt": "2025-01-01",
                "company_name": "ABC LTD",
                "trade_type_trd": "BUY",
                "id_stk": 7,
                "qty_trd": 10,
                "exchange_orders": [
                    {
                        "ord_no": 1,
                        "ord_dt": "2025-02-30",
                        "trd_no": 1,
                        "qty_eo": 10,
                        "rate_eo": 50.0,
                    }
                ],
            }
        )

    assert "exchange_orders[1].ord_dt" in str(exc_info.value)


def test_validate_trade_core_payload_rejects_settlement_before_trade():
    """Verify `validate_trade_core_payload` rejects `settle_dt` earlier than `trd_dt`."""
    with pytest.raises(validation_utils.ValidationError) as exc_info:
        validation_utils.validate_trade_core_payload(
            {
                "cont_no": "CN-1",
                "trd_dt": "2025-01-02",
                "settle_dt": "2025-01-01",
                "company_name": "ABC LTD",
                "trade_type_trd": "BUY",
                "qty_trd": 10,
                "id_stk": 7,
            },
            require_id_stk=True,
        )

    assert "settle_dt must be on or after trd_dt" in str(exc_info.value)


def test_validate_exchange_order_payload_rejects_negative_trade_number():
    """Verify `validate_exchange_order_payload` rejects negative `trd_no` values."""
    with pytest.raises(validation_utils.ValidationError) as exc_info:
        validation_utils.validate_exchange_order_payload(
            {
                "ord_no": 1,
                "ord_dt": "2025-01-01",
                "trd_no": -1,
                "qty_eo": 10,
                "rate_eo": 50.0,
            },
            order_index=1,
        )

    assert "exchange_orders[1].trd_no" in str(exc_info.value)


def test_validate_order_quantity_progress_rejects_excess_ordered_qty():
    """Verify `validate_order_quantity_progress` raises when ordered qty exceeds traded qty."""
    with pytest.raises(validation_utils.ValidationError) as exc_info:
        validation_utils.validate_order_quantity_progress(11, 10)

    assert "Ordered quantity is greater than the traded quantity" in str(
        exc_info.value
    )
