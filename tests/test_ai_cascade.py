# -*- coding: utf-8 -*-
# tests/test_ai_cascade.py
"""
Unit & Resiliency Tests for Gemini AI Multi-Tier Model Cascade.

This test suite verifies the model cascade engine in `StockMan.ai_analyzer`. It tests
resilient fallback across Gemini model tiers (`gemini-3.1-pro-preview` ->
`gemini-3.8-flash` -> `gemini-4-argon` -> disk cache) upon encountering rate limits,
service unavailability, or quota exhaustion.

Key Scenarios Tested:
    • Tier fallback progression upon 429 and 503 API errors, plus disk cache fallback.
    • Multi-key API rotation on quota exhaustion.
    • API key file parsing from `api_key.txt`.
    • Search grounding quota fallback to direct generation without search.
    • Prompt recency rules and report path isolation for `get_portfolio_buy_advice`.
"""

import builtins
import datetime
import importlib
import logging
import os
import socket
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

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


_import_root_logger = logging.getLogger()
_orig_import_handlers = list(_import_root_logger.handlers)
_orig_import_level = _import_root_logger.level
_import_null_handler: logging.NullHandler | None = None
_pre_import_getaddrinfo = socket.getaddrinfo
try:
    _import_root_logger.handlers[:] = [
        h for h in _import_root_logger.handlers if not _is_live_portfolio_log_handler(h)
    ]
    if not _import_root_logger.handlers:
        _import_null_handler = logging.NullHandler()
        _import_root_logger.addHandler(_import_null_handler)

    globals_mod = importlib.import_module("Shared.globals")
    network_utils = importlib.import_module("Shared.network_utils")
    ai_analyzer = importlib.import_module("StockMan.ai_analyzer")
finally:
    if _import_null_handler is not None:
        _import_root_logger.removeHandler(_import_null_handler)
    _import_root_logger.handlers[:] = _orig_import_handlers
    _import_root_logger.setLevel(_orig_import_level)
    # Restore process-wide socket.getaddrinfo if import-time enable_ipv4_priority() patched it.
    socket.getaddrinfo = _pre_import_getaddrinfo
    if "network_utils" in locals() and hasattr(network_utils, "_IPV4_PRIORITY_INSTALLED"):
        network_utils._IPV4_PRIORITY_INSTALLED = False

_ORIG_GET_API_KEYS = ai_analyzer.get_api_keys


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
def isolated_ai_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate logging, API keys, cache/report paths, network sockets, and sleeps."""
    temp_pkg_dir = tmp_path / "StockMan"
    temp_pkg_dir.mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "ai_cache").mkdir(parents=True, exist_ok=True)
    (tmp_path / "docs").mkdir(parents=True, exist_ok=True)
    temp_log_path = tmp_path / "test_ai_cascade.log"
    tmp_root = tmp_path.resolve()

    root_logger = logging.getLogger()
    orig_root_level = root_logger.level
    saved_logger_handlers: list[tuple[logging.Logger, list[logging.Handler]]] = []
    temp_file_handler: logging.FileHandler | None = None

    orig_open = builtins.open
    orig_connect = sqlite3.connect
    orig_getaddrinfo = socket.getaddrinfo
    orig_ipv4_flag = getattr(network_utils, "_IPV4_PRIORITY_INSTALLED", False)

    def _guarded_open(file, *args, **kwargs):
        if isinstance(file, (str, bytes, os.PathLike)):
            resolved = Path(os.fsdecode(os.fspath(file))).resolve()
            if not resolved.is_relative_to(tmp_root):
                if resolved in _PROTECTED_FILES or any(
                    resolved.is_relative_to(root) for root in _PROTECTED_ROOTS
                ):
                    raise AssertionError(f"Refusing live project file access: {resolved}")
        return orig_open(file, *args, **kwargs)

    def _forbid_live_sqlite(*args, **kwargs):
        raise AssertionError(f"Unexpected SQLite connection in AI cascade unit test: {args!r}")

    def _forbid_real_client(*args, **kwargs):
        raise AssertionError("Unexpected unmocked genai.Client() network call")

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

        monkeypatch.setattr(globals_mod, "LOG_DIR", str(tmp_path))
        monkeypatch.setattr(globals_mod, "LOG_PATH", str(temp_log_path))
        monkeypatch.setattr(builtins, "open", _guarded_open)
        monkeypatch.setattr(sqlite3, "connect", _forbid_live_sqlite)
        monkeypatch.setattr(socket, "getaddrinfo", orig_getaddrinfo)
        monkeypatch.setattr(network_utils, "_IPV4_PRIORITY_INSTALLED", False)
        monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)
        monkeypatch.setattr(ai_analyzer, "enable_ipv4_priority", lambda: True)
        monkeypatch.setattr(ai_analyzer, "__file__", str(temp_pkg_dir / "ai_analyzer.py"))
        monkeypatch.setattr(ai_analyzer, "get_local_config_dir", lambda: tmp_path / "external_config")
        monkeypatch.setattr(ai_analyzer, "get_api_keys", lambda: ["SYNTHETIC_TEST_KEY"])
        monkeypatch.setattr(ai_analyzer.time, "sleep", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(ai_analyzer.genai, "Client", _forbid_real_client)

        yield tmp_path
    finally:
        socket.getaddrinfo = orig_getaddrinfo
        network_utils._IPV4_PRIORITY_INSTALLED = orig_ipv4_flag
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
        assert sqlite3.connect is not None or orig_connect is not None


def test_cascade_tier1_gemini_3_1_pro_preview():
    """Tier 1 (gemini-3.1-pro-preview) is called first and returns response on success."""
    mock_resp = MagicMock()
    mock_resp.text = "Analysis from 3.1 Pro Preview"
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = mock_resp

    with patch.object(ai_analyzer.genai, "Client", return_value=mock_client):
        result = ai_analyzer.get_market_insight("TCS", "Bullish", api_key="dummy_key")
        assert "Analysis from 3.1 Pro Preview" in result
        assert (
            mock_client.models.generate_content.call_args_list[0].kwargs["model"]
            == "gemini-3.1-pro-preview"
        )


def test_cascade_falls_back_to_gemini_3_8_flash():
    """When 3.1 Pro Preview fails, cascade tries 3.8 Flash."""
    mock_client = MagicMock()
    called_models = []

    def fake_generate(*args, **kwargs):
        m = kwargs.get("model")
        called_models.append(m)
        if m in ("gemini-3.1-pro-preview", "gemini-3.1-pro"):
            raise Exception("429 Resource has been exhausted")
        resp = MagicMock()
        resp.text = f"Analysis from {m}"
        return resp

    mock_client.models.generate_content.side_effect = fake_generate

    with patch.object(ai_analyzer.genai, "Client", return_value=mock_client):
        result = ai_analyzer.get_market_insight("INFY", "Buy", api_key="dummy_key")
        assert "Analysis from gemini-3.8-flash" in result
        assert "gemini-3.1-pro-preview" in called_models
        assert "gemini-3.8-flash" in called_models


def test_cascade_falls_back_to_gemini_4_argon():
    """When 3.1 Pro and 3.8 Flash fail, cascade tries 4 Argon."""
    mock_client = MagicMock()
    called_models = []

    def fake_generate(*args, **kwargs):
        m = kwargs.get("model")
        called_models.append(m)
        if m in ("gemini-3.1-pro-preview", "gemini-3.1-pro", "gemini-3.8-flash"):
            raise Exception("503 Service Unavailable")
        resp = MagicMock()
        resp.text = f"Analysis from {m}"
        return resp

    mock_client.models.generate_content.side_effect = fake_generate

    with patch.object(ai_analyzer.genai, "Client", return_value=mock_client):
        result = ai_analyzer.get_market_insight("WIPRO", "Neutral", api_key="dummy_key")
        assert "Analysis from gemini-4-argon" in result
        assert called_models.index("gemini-3.8-flash") < called_models.index("gemini-4-argon")


def test_cascade_falls_back_to_cache_when_all_fail(tmp_path: Path):
    """When all models in the cascade fail, disk cache under tmp_path is returned."""
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = Exception("All models exhausted")

    cache_file = tmp_path / "cached_report.md"
    cache_file.write_text("# Cached Verified Report\nDetailed investment advice.", encoding="utf-8")

    text, tag = ai_analyzer.call_gemini_with_model_cascade(
        mock_client,
        "Prompt",
        cache_path=str(cache_file),
        cache_title="Portfolio Report",
    )
    assert tag == "cache"
    assert "> [!NOTE]" in text
    assert "# Cached Verified Report" in text


def test_multi_key_rotation_on_quota():
    """When Key 1 hits quota limits on all models, engine rotates to Key 2."""
    clients_created = []

    mock_client1 = MagicMock()
    mock_client1.models.generate_content.side_effect = Exception("429 Quota exhausted for Key 1")

    mock_client2 = MagicMock()
    mock_resp2 = MagicMock()
    mock_resp2.text = "Success from Key 2 via Gemini 3.8 Flash"
    mock_client2.models.generate_content.return_value = mock_resp2

    def client_factory(api_key, **kwargs):
        clients_created.append(api_key)
        if api_key == "KEY_ALPHA":
            return mock_client1
        return mock_client2

    with patch.object(ai_analyzer.genai, "Client", side_effect=client_factory):
        text, model = ai_analyzer.call_gemini_with_model_cascade(
            ["KEY_ALPHA", "KEY_BETA"],
            "Analyze portfolio",
        )
        assert "Success from Key 2" in text
        assert model == "gemini-3.1-pro-preview"
        assert "KEY_ALPHA" in clients_created
        assert "KEY_BETA" in clients_created


def test_get_api_keys_multi_line_parsing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verifies that multiple keys with comments and empty lines are cleanly parsed."""
    fake_content = (
        "# Account 1\n"
        "KEY_1111111111\n\n"
        "# Account 2 (Work)\n"
        "KEY_2222222222\n"
        "# Empty comment\n"
        "KEY_3333333333\n"
    )
    key_file = tmp_path / "api_key.txt"
    key_file.write_text(fake_content, encoding="utf-8")

    monkeypatch.setattr(ai_analyzer, "get_api_keys", _ORIG_GET_API_KEYS)
    with patch.dict(os.environ, {}, clear=True):
        keys = ai_analyzer.get_api_keys()
        assert keys == ["KEY_1111111111", "KEY_2222222222", "KEY_3333333333"]


def test_get_api_keys_prefers_external_config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """External %APPDATA% config directory keys load first, followed by legacy root and env vars."""
    ext_dir = tmp_path / "appdata" / "FinanceManager"
    ext_dir.mkdir(parents=True)
    (ext_dir / "api_key.txt").write_text("# External\nEXT_KEY_001\n", encoding="utf-8")
    (tmp_path / "api_key.txt").write_text("ROOT_KEY_002\n", encoding="utf-8")

    from Shared import local_settings

    monkeypatch.setattr(ai_analyzer, "get_local_config_dir", local_settings.get_local_config_dir)
    monkeypatch.setattr(ai_analyzer, "get_api_keys", _ORIG_GET_API_KEYS)
    with patch.dict(
        os.environ,
        {"APPDATA": str(tmp_path / "appdata"), "GEMINI_API_KEY": "ENV_KEY_003"},
        clear=True,
    ):
        assert ai_analyzer.get_api_keys() == ["EXT_KEY_001", "ROOT_KEY_002", "ENV_KEY_003"]


def test_search_grounding_quota_fallback_to_direct_generation():
    """When search grounding hits quota on all keys, fallback generates directly without search."""
    calls = []

    def fake_generate(model, contents, config=None):
        calls.append(config)
        if config and getattr(config, "tools", None):
            raise Exception("429 RESOURCE_EXHAUSTED: Search quota exceeded")
        resp = MagicMock()
        resp.text = "Direct Institutional Analysis without Search Grounding"
        return resp

    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = fake_generate

    search_cfg = ai_analyzer.types.GenerateContentConfig(tools=[{"google_search": {}}])

    with patch.object(ai_analyzer.genai, "Client", return_value=mock_client):
        text, model = ai_analyzer.call_gemini_with_model_cascade(
            ["KEY_1"],
            "Analyze portfolio",
            config=search_cfg,
        )
        assert "Direct Institutional Analysis without Search Grounding" in text
        assert "(direct)" in model
        assert "Google Search grounding daily quota was reached" in text


def test_get_portfolio_buy_advice_prompt_recency(tmp_path: Path):
    """Verify get_portfolio_buy_advice includes current year, date anchors, and isolates report path."""
    captured_prompt = []
    mock_resp = MagicMock()
    mock_resp.text = (
        "**Table of Institutional Buy Advice:**\n\n"
        "| Scrip | Buy Price Band | Target Price | Target Period | Broker House | Date of Report |\n"
        "| :--- | :--- | :--- | :--- | :--- | :--- |\n"
        "| TCS.NS | 4100-4200 | 4800 | 12M | Motilal Oswal | 20-Oct-2026 |\n"
        "| INFY.NS | 1800-1850 | 2150 | 12M | ICICI Direct | 21-Oct-2026 |\n"
        "| HDFCBANK.NS | 1650-1700 | 1980 | 12M | Kotak Institutional Equities | 22-Oct-2026 |\n"
        "| RELIANCE.NS | 2900-2960 | 3400 | 12M | Jefferies India | 23-Oct-2026 |\n"
        "| ICICIBANK.NS | 1220-1260 | 1450 | 12M | Axis Securities | 24-Oct-2026 |"
    )

    mock_client = MagicMock()

    def fake_generate(model, contents, config=None):
        captured_prompt.append(contents)
        return mock_resp

    mock_client.models.generate_content.side_effect = fake_generate

    with patch.object(ai_analyzer.genai, "Client", return_value=mock_client):
        res = ai_analyzer.get_portfolio_buy_advice(
            ["TCS.NS", "INFY.NS"], api_key="dummy_key"
        )
        assert "Table of Institutional Buy Advice" in res
        assert len(captured_prompt) > 0
        prompt_text = captured_prompt[0]

        today = datetime.date.today()
        current_year = str(today.year)
        today_str = today.strftime("%d-%b-%Y")

        assert today_str in prompt_text
        assert current_year in prompt_text
        assert "STRICTLY FORBIDDEN: Do NOT include any outdated reports from 2024" in prompt_text
        assert "Table of Institutional Buy Advice" in prompt_text
        assert "Date of Report" in prompt_text
        assert (tmp_path / "docs" / "PORTFOLIO_BUY_ADVICE_REPORT.md").exists()


def test_cascade_logging_never_emits_api_key_characters(caplog):
    """Ensure cascade logs never expose any prefix or suffix of API key strings."""
    secret_val = "SYNTHETIC_KEY_SECRET_987654"
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = Exception("429 RESOURCE_EXHAUSTED")

    with caplog.at_level(logging.INFO, logger="StockMan.AI"):
        with patch.object(ai_analyzer.genai, "Client", return_value=mock_client):
            ai_analyzer.call_gemini_with_model_cascade([secret_val], "Analyze portfolio")

    combined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "API Key #1" in combined
    assert "987654" not in combined
    assert secret_val not in combined
