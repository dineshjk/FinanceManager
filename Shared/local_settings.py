# -*- coding: utf-8 -*-
# Shared/local_settings.py

"""
External Local Settings Reader & Safe Path Resolvers.

Manages non-secret user-specific preferences stored outside the project
repository so personal filesystem paths and optional dashboard background
preferences remain local to the machine.

Supported keys:
    - ``bank_import_default_path``: Optional path to a preferred Excel statement
      workbook or directory for BankMan Excel import.
    - ``dashboard_background_image``: Optional path (absolute or relative to the
      project root) to a dashboard background image.

This module intentionally avoids importing ``Shared.globals`` to prevent
import-time coupling or logging side effects, and never logs or prints setting
values.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from typing import Any, Mapping
import warnings

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DOCUMENTED_KEYS = (
    "bank_import_default_path",
    "dashboard_background_image",
)


def get_local_config_dir() -> Path:
    """Return the external per-user FinanceManager configuration directory."""
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        return Path(appdata) / "FinanceManager"
    return Path.home() / ".config" / "FinanceManager"


def get_local_settings_path() -> Path:
    """Return the external user-local settings file path."""
    return get_local_config_dir() / "settings.json"


def _default_settings() -> dict[str, str | None]:
    return {
        "bank_import_default_path": None,
        "dashboard_background_image": None,
    }


def _expand_path_string(raw_value: Any) -> str | None:
    """Expand environment variables and ``~`` for a non-empty string path."""
    if not isinstance(raw_value, str):
        return None
    cleaned = raw_value.strip()
    if not cleaned:
        return None
    expanded = os.path.expandvars(os.path.expanduser(cleaned))
    return expanded.strip() or None


def _resolve_project_relative(raw_path: str, project_root: Path) -> str:
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return os.path.normpath(str(candidate))
    return os.path.normpath(str(project_root / candidate))


def _warn_non_sensitive(message: str) -> None:
    warnings.warn(message, RuntimeWarning, stacklevel=3)


def load_local_settings(
    settings_path: str | os.PathLike[str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
) -> dict[str, str | None]:
    """Load documented local settings safely without exposing values.

    Missing, malformed, or invalidly typed settings files return safe defaults
    without raising exceptions or disrupting application startup. Unknown keys
    are ignored without modifying the file.
    """
    defaults = _default_settings()
    target = Path(settings_path) if settings_path is not None else get_local_settings_path()
    root = Path(project_root) if project_root is not None else PROJECT_ROOT

    if not target.exists():
        return defaults

    try:
        raw_text = target.read_text(encoding="utf-8")
        parsed = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        _warn_non_sensitive(
            "Local settings file is unreadable or malformed JSON; using defaults."
        )
        return defaults

    if not isinstance(parsed, dict):
        _warn_non_sensitive(
            "Local settings root must be a JSON object; using defaults."
        )
        return defaults

    result = dict(defaults)
    for key in DOCUMENTED_KEYS:
        if key not in parsed or parsed[key] is None:
            continue
        raw_val = parsed[key]
        if not isinstance(raw_val, str):
            _warn_non_sensitive(
                f"Local setting '{key}' has an invalid type; ignoring value."
            )
            continue
        expanded = _expand_path_string(raw_val)
        if expanded is None:
            continue
        if key == "dashboard_background_image":
            result[key] = _resolve_project_relative(expanded, root)
        else:
            result[key] = os.path.normpath(expanded)
    return result


def get_bank_import_default_path(
    settings_path: str | os.PathLike[str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
) -> str | None:
    """Return the configured ``bank_import_default_path`` if valid, else None."""
    return load_local_settings(
        settings_path, project_root=project_root
    ).get("bank_import_default_path")


def get_dashboard_background_image(
    settings_path: str | os.PathLike[str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
) -> str | None:
    """Return the resolved ``dashboard_background_image`` path if configured."""
    return load_local_settings(
        settings_path, project_root=project_root
    ).get("dashboard_background_image")


def _fallback_dialog_dir() -> str:
    home = Path.home()
    documents = home / "Documents"
    if documents.is_dir():
        return str(documents)
    return str(home)


def resolve_bank_import_dialog_options(
    explicit_default_path: str | os.PathLike[str] | None = None,
    *,
    settings_path: str | os.PathLike[str] | None = None,
    project_root: str | os.PathLike[str] | None = None,
) -> tuple[str, str | None]:
    """Return ``(initialdir, initialfile)`` for the BankMan Excel file picker."""
    if explicit_default_path is not None:
        explicit_str = os.fspath(explicit_default_path)
        if explicit_str:
            if os.path.isdir(explicit_str):
                return explicit_str, None
            parent = os.path.dirname(explicit_str)
            name = os.path.basename(explicit_str) or None
            return (parent or _fallback_dialog_dir()), name

    configured = get_bank_import_default_path(
        settings_path, project_root=project_root
    )
    if configured:
        if os.path.isdir(configured):
            return configured, None
        if os.path.isfile(configured):
            return os.path.dirname(configured), os.path.basename(configured)
        parent = os.path.dirname(configured)
        if parent and os.path.isdir(parent):
            return parent, None

    return _fallback_dialog_dir(), None


def resolve_dashboard_background_image(
    pics_dir: str | os.PathLike[str] | None = None,
    *,
    settings_path: str | os.PathLike[str] | None = None,
    project_root: str | os.PathLike[str] | None = None,
) -> str | None:
    """Select an existing dashboard background image or return None.

    Precedence:
        1. Configured ``dashboard_background_image`` if it points to an existing file.
        2. Generic ``dashboard_bg.jpg`` or ``dashboard_bg.png`` in ``pics_dir``.
        3. ``None`` (caller falls back to the plain dashboard background).
    """
    root = Path(project_root) if project_root is not None else PROJECT_ROOT
    configured = get_dashboard_background_image(settings_path, project_root=root)
    if configured and os.path.isfile(configured):
        return configured

    resolved_pics = Path(pics_dir) if pics_dir is not None else (root / "Pics")
    if resolved_pics.is_dir():
        for candidate in ("dashboard_bg.jpg", "dashboard_bg.png"):
            candidate_path = resolved_pics / candidate
            if candidate_path.is_file():
                return str(candidate_path)
    return None


def merge_missing_local_settings(
    updates: Mapping[str, str],
    settings_path: str | os.PathLike[str] | None = None,
) -> Path:
    """Atomically write missing setting keys without overwriting existing values.

    Raises ValueError if an existing settings file is malformed or not a JSON
    object, refusing to overwrite user configuration.
    """
    target = Path(settings_path) if settings_path is not None else get_local_settings_path()
    existing: dict[str, Any] = {}

    if target.exists():
        try:
            parsed = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Existing local settings file is unreadable or malformed.") from exc
        if not isinstance(parsed, dict):
            raise ValueError("Existing local settings root must be a JSON object.")
        existing = dict(parsed)

    merged = dict(existing)
    for key, value in updates.items():
        if key not in DOCUMENTED_KEYS:
            raise ValueError(f"Unsupported local settings key: {key!r}")
        if key not in merged and isinstance(value, str) and value.strip():
            merged[key] = value.strip()

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=".settings_",
        suffix=".tmp",
        dir=str(target.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(merged, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise

    return target
