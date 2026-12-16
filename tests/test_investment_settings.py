# -*- coding: utf-8 -*-
# tests/test_investment_settings.py
"""
Tests for StockMan investment settings persistence, schema migrations, and drive sync integration.

Verifies append-only investment settings and cash projection tables, schema
creation and backup-gate behavior, validation/rounding/date contracts,
path-resolution and parameter fallback in `StockMan.drive_sync`, cash and
appetite propagation, and modal window-stack cleanup under filesystem/DB
import guards.
"""

import builtins
from datetime import date, datetime, timedelta
import glob
import importlib
import inspect
import io
import logging
import math
import ntpath
import os
from pathlib import Path
import re
import site
import socket
import sqlite3
import sys
import tempfile
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest


def _normalize_lexical_path(raw_path: str | bytes | os.PathLike) -> Path:
    raw_str = os.fsdecode(os.fspath(raw_path))
    return Path(os.path.normcase(os.path.normpath(os.path.abspath(raw_str))))


def _resolve_path_pair(raw_path: str | bytes | os.PathLike) -> tuple[Path, Path]:
    raw_str = os.fsdecode(os.fspath(raw_path))
    lexical = Path(os.path.normcase(os.path.normpath(os.path.abspath(raw_str))))
    resolved = Path(os.path.normcase(os.path.normpath(str(Path(raw_str).resolve()))))
    return lexical, resolved


_REPO_ROOT = Path(__file__).resolve().parent.parent
_LEXICAL_REPO_ROOT = _normalize_lexical_path(Path(__file__).parent.parent)
_RESOLVED_REPO_ROOT = _normalize_lexical_path(_REPO_ROOT)
_REPO_ROOT_CANDIDATES = tuple(dict.fromkeys((_LEXICAL_REPO_ROOT, _RESOLVED_REPO_ROOT)))
_IMPORT_SYS_TEMP_ROOTS = tuple(
    dict.fromkeys(
        (
            _normalize_lexical_path(tempfile.gettempdir()),
            _normalize_lexical_path(Path(tempfile.gettempdir()).resolve()),
        )
    )
)
_LIVE_LOG_DIR_LEX = _normalize_lexical_path(_LEXICAL_REPO_ROOT / "log")
_LIVE_LOG_DIR_RES = _normalize_lexical_path(_RESOLVED_REPO_ROOT / "log")
_LIVE_LOG_DIR_CANDIDATES = tuple(dict.fromkeys((_LIVE_LOG_DIR_LEX, _LIVE_LOG_DIR_RES)))
_LIVE_LOG_TARGETS = tuple(
    dict.fromkeys(
        str(log_dir / "stock_portfolio.log") for log_dir in _LIVE_LOG_DIR_CANDIDATES
    )
)
_PROTECTED_ROOTS = tuple(
    dict.fromkeys(
        p
        for root in _REPO_ROOT_CANDIDATES
        for sub in ("data", "docs", "log")
        for p in (
            _normalize_lexical_path(root / sub),
            _normalize_lexical_path((root / sub).resolve()),
        )
    )
)
_PROTECTED_FILES = tuple(
    dict.fromkeys(
        p
        for root in _REPO_ROOT_CANDIDATES
        for p in (
            _normalize_lexical_path(root / "api_key.txt"),
            _normalize_lexical_path((root / "api_key.txt").resolve()),
        )
    )
)


def _is_live_portfolio_log_handler(handler: logging.Handler) -> bool:
    if isinstance(handler, logging.FileHandler):
        base_file = getattr(handler, "baseFilename", None)
        if not base_file:
            return False
        try:
            lexical, resolved = _resolve_path_pair(base_file)
            return str(lexical) in _LIVE_LOG_TARGETS or str(resolved) in _LIVE_LOG_TARGETS
        except Exception:
            return False
    return False


def _is_protected_path(candidate: Path) -> bool:
    norm = Path(os.path.normcase(os.path.normpath(str(candidate))))
    return (
        norm in _PROTECTED_FILES
        or any(norm.is_relative_to(root) for root in _PROTECTED_ROOTS)
        or (
            norm.parent in _REPO_ROOT_CANDIDATES
            and norm.name.lower().startswith("pick_of_the_day_")
        )
    )


def _is_protected_path_pair(lexical: Path, resolved: Path) -> bool:
    return _is_protected_path(lexical) or _is_protected_path(resolved)


def _is_write_open_mode(mode: object) -> bool:
    if not isinstance(mode, str):
        return True
    return any(ch in mode for ch in ("w", "a", "x", "+"))


def _assert_permitted_fs_path(
    path_obj,
    *,
    allowed_roots: tuple[Path, ...],
    action: str,
    dir_fd=None,
    forbid_repo_root: bool = False,
) -> tuple[Path, Path]:
    """Validate that a filesystem path stays within allowed roots during import guards."""
    if dir_fd is not None:
        raise AssertionError(f"Refusing {action} with dir_fd={dir_fd!r}: {path_obj!r}")
    if isinstance(path_obj, int) or not isinstance(path_obj, (str, bytes, os.PathLike)):
        raise AssertionError(f"Refusing non-path {action} argument: {path_obj!r}")
    raw_str = os.fsdecode(os.fspath(path_obj))
    if raw_str == "":
        raise AssertionError(f"Refusing empty path for {action}")
    lexical, resolved = _resolve_path_pair(raw_str)
    if _is_protected_path_pair(lexical, resolved):
        raise AssertionError(
            f"Refusing protected {action}: lexical={lexical}, resolved={resolved}"
        )
    if forbid_repo_root and (
        lexical in _REPO_ROOT_CANDIDATES or resolved in _REPO_ROOT_CANDIDATES
    ):
        raise AssertionError(
            f"Refusing repository-root {action}: lexical={lexical}, resolved={resolved}"
        )
    if not (
        any(lexical.is_relative_to(root) for root in allowed_roots)
        and any(resolved.is_relative_to(root) for root in allowed_roots)
    ):
        raise AssertionError(
            f"Refusing non-temporary {action}: lexical={lexical}, resolved={resolved}"
        )
    return lexical, resolved


def _assert_permitted_open_path(
    file,
    *,
    allowed_roots: tuple[Path, ...] = (),
    stage: str = "import",
    mode: object = "r",
) -> None:
    """Validate that a file open target and mode comply with import-time path restrictions."""
    if isinstance(file, int):
        raise AssertionError(f"Refusing file-descriptor open during {stage}: {file!r}")
    if not isinstance(file, (str, bytes, os.PathLike)):
        raise AssertionError(f"Refusing non-path file open during {stage}: {file!r}")
    raw_str = os.fsdecode(os.fspath(file))
    if raw_str == "":
        raise AssertionError(f"Refusing empty file path during {stage}")
    lexical, resolved = _resolve_path_pair(raw_str)
    if _is_protected_path_pair(lexical, resolved):
        raise AssertionError(
            f"Refusing protected file access during {stage}: "
            f"lexical={lexical}, resolved={resolved}"
        )
    if stage == "import":
        if _is_write_open_mode(mode) and not (
            any(lexical.is_relative_to(root) for root in allowed_roots)
            and any(resolved.is_relative_to(root) for root in allowed_roots)
        ):
            raise AssertionError(
                f"Refusing non-temporary file write during {stage} (mode={mode!r}): "
                f"lexical={lexical}, resolved={resolved}"
            )
    elif not (
        any(lexical.is_relative_to(root) for root in allowed_roots)
        and any(resolved.is_relative_to(root) for root in allowed_roots)
    ):
        raise AssertionError(
            f"Refusing non-temporary file access during {stage}: "
            f"lexical={lexical}, resolved={resolved}"
        )


def _assert_permitted_symlink_args(
    src,
    dst,
    *,
    allowed_roots: tuple[Path, ...],
    action: str,
    dir_fd=None,
) -> None:
    """Validate source and destination arguments for guarded symlink operations."""
    dst_lex, dst_res = _assert_permitted_fs_path(
        dst,
        allowed_roots=allowed_roots,
        action=f"{action} destination",
        dir_fd=dir_fd,
    )
    if isinstance(src, int) or not isinstance(src, (str, bytes, os.PathLike)):
        raise AssertionError(f"Refusing non-path {action} target: {src!r}")
    src_str = os.fsdecode(os.fspath(src))
    if src_str == "" or "\x00" in src_str:
        raise AssertionError(f"Refusing empty or NUL {action} target: {src!r}")
    win_drive, win_rest = ntpath.splitdrive(src_str)
    if src_str.startswith(("\\\\", "//")) or win_drive.startswith(("\\\\", "//")):
        raise AssertionError(
            f"Refusing UNC, device, or extended-length {action} target: {src!r}"
        )
    if win_drive and (not win_rest or win_rest[0] not in ("\\", "/")):
        raise AssertionError(
            f"Refusing drive-relative {action} target: {src!r}"
        )
    if not win_drive and src_str.startswith(("\\", "/")):
        if os.name == "nt" or src_str.startswith("\\"):
            raise AssertionError(
                f"Refusing ambiguous root-relative {action} target without drive: {src!r}"
            )
        target_lex, target_res = _assert_permitted_fs_path(
            src_str,
            allowed_roots=allowed_roots,
            action=f"{action} target",
        )
        if target_lex.drive.startswith("\\\\") or target_res.drive.startswith("\\\\"):
            raise AssertionError(f"Refusing UNC-resolved {action} target: {src!r}")
        return
    if win_drive:
        target_lex, target_res = _assert_permitted_fs_path(
            src_str,
            allowed_roots=allowed_roots,
            action=f"{action} target",
        )
        if target_lex.drive.startswith("\\\\") or target_res.drive.startswith("\\\\"):
            raise AssertionError(f"Refusing UNC-resolved {action} target: {src!r}")
        return
    rel_lex_lex, rel_lex_res = _assert_permitted_fs_path(
        dst_lex.parent / src_str,
        allowed_roots=allowed_roots,
        action=f"{action} relative target",
    )
    rel_res_lex, rel_res_res = _assert_permitted_fs_path(
        dst_res.parent / src_str,
        allowed_roots=allowed_roots,
        action=f"{action} relative target",
    )
    if (
        rel_lex_lex.drive.startswith("\\\\")
        or rel_lex_res.drive.startswith("\\\\")
        or rel_res_lex.drive.startswith("\\\\")
        or rel_res_res.drive.startswith("\\\\")
    ):
        raise AssertionError(f"Refusing UNC-resolved {action} target: {src!r}")


def _assert_permitted_os_open(
    path,
    flags: int,
    *,
    allowed_roots: tuple[Path, ...],
    stage: str,
    dir_fd=None,
) -> None:
    """Validate path and open flags for guarded `os.open` calls."""
    if dir_fd is not None:
        raise AssertionError(f"Refusing os.open with dir_fd={dir_fd!r} during {stage}: {path!r}")
    if isinstance(path, int) or not isinstance(path, (str, bytes, os.PathLike)):
        raise AssertionError(f"Refusing non-path os.open during {stage}: {path!r}")
    raw_str = os.fsdecode(os.fspath(path))
    if raw_str == "":
        raise AssertionError(f"Refusing empty os.open path during {stage}")
    lexical, resolved = _resolve_path_pair(raw_str)
    if _is_protected_path_pair(lexical, resolved):
        raise AssertionError(
            f"Refusing protected os.open during {stage}: lexical={lexical}, resolved={resolved}"
        )
    write_flags = (
        getattr(os, "O_WRONLY", 1)
        | getattr(os, "O_RDWR", 2)
        | getattr(os, "O_CREAT", 0)
        | getattr(os, "O_APPEND", 0)
        | getattr(os, "O_TRUNC", 0)
    )
    is_write = bool(flags & write_flags)
    if stage == "import":
        if is_write and not (
            any(lexical.is_relative_to(root) for root in allowed_roots)
            and any(resolved.is_relative_to(root) for root in allowed_roots)
        ):
            raise AssertionError(
                f"Refusing non-temporary os.open write during {stage}: "
                f"lexical={lexical}, resolved={resolved}"
            )
    elif not (
        any(lexical.is_relative_to(root) for root in allowed_roots)
        and any(resolved.is_relative_to(root) for root in allowed_roots)
    ):
        raise AssertionError(
            f"Refusing non-temporary os.open during {stage}: "
            f"lexical={lexical}, resolved={resolved}"
        )


def _validate_basic_config_handlers(
    handlers_arg,
    *,
    allowed_roots: tuple[Path, ...],
    action: str,
) -> None:
    if handlers_arg is None:
        return
    for handler in handlers_arg:
        if isinstance(handler, logging.FileHandler):
            base_file = getattr(handler, "baseFilename", None)
            _assert_permitted_fs_path(
                base_file,
                allowed_roots=allowed_roots,
                action=action,
            )


def _resolve_glob_target_dirs(pathname, root_dir=None) -> tuple[Path, ...]:
    """Resolve target directories implied by a glob pattern and optional root directory."""
    pat_str = os.fsdecode(os.fspath(pathname))
    if pat_str == "":
        raise AssertionError("Refusing empty glob pathname")
    checked: list[Path] = []
    base = Path.cwd()
    if root_dir is not None:
        base_str = os.fsdecode(os.fspath(root_dir))
        if base_str == "":
            raise AssertionError("Refusing empty glob root_dir")
        base = _normalize_lexical_path(base_str)
        checked.append(base)
    pat_obj = Path(pat_str)
    prefix_parts: list[str] = []
    for part in pat_obj.parts:
        if any(ch in part for ch in "*?["):
            break
        prefix_parts.append(part)
    if prefix_parts:
        prefix_path = Path(*prefix_parts)
        target_dir = (
            _normalize_lexical_path(base / prefix_path)
            if not prefix_path.is_absolute()
            else _normalize_lexical_path(prefix_path)
        )
    else:
        target_dir = _normalize_lexical_path(base)
    checked.append(target_dir)
    return tuple(checked)


def _build_scan_allowlist(
    allowed_roots: tuple[Path, ...],
    *,
    extra_dirs: tuple[object, ...] = (),
) -> tuple[Path, ...]:
    """Explicit scan allowlist: temp roots, Python/Tcl/site-packages runtime dirs, and StockMan/Shared subdirs."""
    candidates: list[Path] = list(allowed_roots)
    raw_dirs: list[object] = [
        sys.prefix,
        sys.base_prefix,
        sys.exec_prefix,
        site.getusersitepackages(),
        os.environ.get("TCL_LIBRARY"),
        os.environ.get("TK_LIBRARY"),
        Path(pytest.__file__).resolve().parent,
        _REPO_ROOT / "StockMan",
        _REPO_ROOT / "Shared",
    ]
    raw_dirs.extend(site.getsitepackages())
    raw_dirs.extend(extra_dirs)
    for raw_dir in raw_dirs:
        if not raw_dir:
            continue
        p = Path(str(raw_dir))
        if p.exists():
            lex, res = _resolve_path_pair(p)
            candidates.extend((lex, res))
    return tuple(dict.fromkeys(candidates))


_IMPORT_SCAN_ALLOWLIST = _build_scan_allowlist(_IMPORT_SYS_TEMP_ROOTS)

_import_root_logger = logging.getLogger()
_orig_import_sys_path = list(sys.path)
_orig_import_dont_write_bytecode = sys.dont_write_bytecode
_import_logger_names = (
    "StockMan",
    "StockMan.Network",
    "StockMan.DriveSync",
    "StockMan.AI",
    "FinanceManagerUI",
    "Shared.modal_utils",
)
_import_saved_loggers: list[tuple[logging.Logger, list[logging.Handler], int, bool]] = []
_seen_import_loggers: set[int] = set()
_import_saved_handler_ids_by_logger: dict[int, set[int]] = {}
for _lobj in [_import_root_logger] + [
    _cand
    for _cand in logging.Logger.manager.loggerDict.values()
    if isinstance(_cand, logging.Logger)
]:
    if id(_lobj) not in _seen_import_loggers:
        _seen_import_loggers.add(id(_lobj))
        _import_saved_loggers.append(
            (_lobj, list(_lobj.handlers), _lobj.level, _lobj.propagate)
        )
        _import_saved_handler_ids_by_logger[id(_lobj)] = {id(h) for h in _lobj.handlers}
_import_saved_logger_ids = set(_seen_import_loggers)

_import_null_handler: logging.NullHandler | None = None
_orig_import_basic_config = logging.basicConfig
_orig_import_file_handler_init = logging.FileHandler.__init__
_orig_import_makedirs = os.makedirs
_orig_import_mkdir = os.mkdir
_orig_import_open = builtins.open
_orig_import_io_open = io.open
_orig_import_os_open = os.open
_orig_import_remove = os.remove
_orig_import_unlink = os.unlink
_orig_import_rmdir = os.rmdir
_orig_import_replace = os.replace
_orig_import_rename = os.rename
_orig_import_symlink = os.symlink
_orig_import_link = os.link
_orig_import_scandir = os.scandir
_orig_import_listdir = os.listdir
_orig_import_glob = glob.glob
_orig_import_iglob = glob.iglob
_orig_import_connect = sqlite3.connect
_sqlite_dbapi2 = getattr(sqlite3, "dbapi2", None)
_orig_import_dbapi2_connect = (
    _sqlite_dbapi2.connect if _sqlite_dbapi2 is not None else None
)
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
    if isinstance(name, (str, bytes, os.PathLike)):
        raw_str = os.fsdecode(os.fspath(name))
        if raw_str != "":
            lexical, resolved = _resolve_path_pair(raw_str)
            if (
                exist_ok
                and lexical in _LIVE_LOG_DIR_CANDIDATES
                and resolved in _LIVE_LOG_DIR_CANDIDATES
                and _LIVE_LOG_DIR_RES.is_dir()
                and not _LIVE_LOG_DIR_LEX.is_symlink()
            ):
                return None
    _assert_permitted_fs_path(
        name,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="directory creation during import",
    )
    return _orig_import_makedirs(name, mode=mode, exist_ok=exist_ok)


def _guarded_import_mkdir(path, mode=0o777, *, dir_fd=None):
    _assert_permitted_fs_path(
        path,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="directory creation during import",
        dir_fd=dir_fd,
    )
    return _orig_import_mkdir(path, mode=mode, dir_fd=dir_fd)


def _guarded_import_open(file, *args, **kwargs):
    open_mode = args[0] if args else kwargs.get("mode", "r")
    _assert_permitted_open_path(
        file,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        stage="import",
        mode=open_mode,
    )
    return _orig_import_open(file, *args, **kwargs)


def _guarded_import_io_open(file, *args, **kwargs):
    open_mode = args[0] if args else kwargs.get("mode", "r")
    _assert_permitted_open_path(
        file,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        stage="import",
        mode=open_mode,
    )
    return _orig_import_io_open(file, *args, **kwargs)


def _guarded_import_os_open(path, flags, mode=0o777, *, dir_fd=None):
    _assert_permitted_os_open(
        path,
        flags,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        stage="import",
        dir_fd=dir_fd,
    )
    return _orig_import_os_open(path, flags, mode=mode, dir_fd=dir_fd)


def _guarded_import_remove(path, *, dir_fd=None):
    _assert_permitted_fs_path(
        path,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="file deletion during import",
        dir_fd=dir_fd,
    )
    return _orig_import_remove(path, dir_fd=dir_fd)


def _guarded_import_unlink(path, *, dir_fd=None):
    _assert_permitted_fs_path(
        path,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="file unlink during import",
        dir_fd=dir_fd,
    )
    return _orig_import_unlink(path, dir_fd=dir_fd)


def _guarded_import_rmdir(path, *, dir_fd=None):
    _assert_permitted_fs_path(
        path,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="directory removal during import",
        dir_fd=dir_fd,
    )
    return _orig_import_rmdir(path, dir_fd=dir_fd)


def _guarded_import_replace(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
    _assert_permitted_fs_path(
        src,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="file replace source during import",
        dir_fd=src_dir_fd,
    )
    _assert_permitted_fs_path(
        dst,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="file replace target during import",
        dir_fd=dst_dir_fd,
    )
    return _orig_import_replace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)


def _guarded_import_rename(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
    _assert_permitted_fs_path(
        src,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="file rename source during import",
        dir_fd=src_dir_fd,
    )
    _assert_permitted_fs_path(
        dst,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="file rename target during import",
        dir_fd=dst_dir_fd,
    )
    return _orig_import_rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)


def _guarded_import_symlink(src, dst, target_is_directory=False, *, dir_fd=None):
    _assert_permitted_symlink_args(
        src,
        dst,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="symlink creation during import",
        dir_fd=dir_fd,
    )
    return _orig_import_symlink(
        src, dst, target_is_directory=target_is_directory, dir_fd=dir_fd
    )


def _guarded_import_link(src, dst, *, src_dir_fd=None, dst_dir_fd=None, follow_symlinks=True):
    """Guarded replacement for `os.link` enforcing import-time filesystem boundaries."""
    _assert_permitted_fs_path(
        src,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="hard-link source during import",
        dir_fd=src_dir_fd,
    )
    _assert_permitted_fs_path(
        dst,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="hard-link destination during import",
        dir_fd=dst_dir_fd,
    )
    return _orig_import_link(
        src,
        dst,
        src_dir_fd=src_dir_fd,
        dst_dir_fd=dst_dir_fd,
        follow_symlinks=follow_symlinks,
    )


def _guarded_import_scandir(path=None):
    target = Path.cwd() if path is None else path
    _assert_permitted_fs_path(
        target,
        allowed_roots=_IMPORT_SCAN_ALLOWLIST,
        action="os.scandir during import",
        forbid_repo_root=True,
    )
    return _orig_import_scandir(path)


def _guarded_import_listdir(path=None):
    target = Path.cwd() if path is None else path
    _assert_permitted_fs_path(
        target,
        allowed_roots=_IMPORT_SCAN_ALLOWLIST,
        action="os.listdir during import",
        forbid_repo_root=True,
    )
    return _orig_import_listdir(path)


def _guarded_import_glob(
    pathname, *, root_dir=None, dir_fd=None, recursive=False, include_hidden=False
):
    """Guarded replacement for `glob.glob` enforcing import-time directory boundaries."""
    if dir_fd is not None:
        raise AssertionError(
            f"Refusing glob.glob with dir_fd={dir_fd!r} during import: {pathname!r}"
        )
    for candidate_dir in _resolve_glob_target_dirs(pathname, root_dir=root_dir):
        _assert_permitted_fs_path(
            candidate_dir,
            allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
            action="glob.glob during import",
            forbid_repo_root=True,
        )
    return _orig_import_glob(
        pathname,
        root_dir=root_dir,
        dir_fd=dir_fd,
        recursive=recursive,
        include_hidden=include_hidden,
    )


def _guarded_import_iglob(
    pathname, *, root_dir=None, dir_fd=None, recursive=False, include_hidden=False
):
    """Guarded replacement for `glob.iglob` enforcing import-time directory boundaries."""
    if dir_fd is not None:
        raise AssertionError(
            f"Refusing glob.iglob with dir_fd={dir_fd!r} during import: {pathname!r}"
        )
    for candidate_dir in _resolve_glob_target_dirs(pathname, root_dir=root_dir):
        _assert_permitted_fs_path(
            candidate_dir,
            allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
            action="glob.iglob during import",
            forbid_repo_root=True,
        )
    return _orig_import_iglob(
        pathname,
        root_dir=root_dir,
        dir_fd=dir_fd,
        recursive=recursive,
        include_hidden=include_hidden,
    )


def _guarded_import_connect(database, *args, **kwargs):
    raise AssertionError(f"Refusing SQLite connection during import: {database!r}")


def _guarded_import_file_handler_init(
    self, filename, mode="a", encoding=None, delay=False, errors=None
):
    _assert_permitted_fs_path(
        filename,
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="FileHandler creation during import",
    )
    return _orig_import_file_handler_init(
        self, filename, mode=mode, encoding=encoding, delay=delay, errors=errors
    )


def _guarded_import_basic_config(**kwargs):
    """Guarded replacement for `logging.basicConfig` validating handler paths."""
    _validate_basic_config_handlers(
        kwargs.get("handlers"),
        allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
        action="basicConfig FileHandler during import",
    )
    safe_kwargs = {k: v for k, v in kwargs.items() if k != "force"}
    filename = safe_kwargs.get("filename")
    if filename:
        if not isinstance(filename, (str, bytes, os.PathLike)):
            raise AssertionError(
                f"Refusing non-path basicConfig filename during import: {filename!r}"
            )
        raw_str = os.fsdecode(os.fspath(filename))
        if raw_str == "":
            raise AssertionError("Refusing empty basicConfig filename during import")
        lexical, resolved = _resolve_path_pair(raw_str)
        if (
            _is_protected_path_pair(lexical, resolved)
            or str(lexical) in _LIVE_LOG_TARGETS
            or str(resolved) in _LIVE_LOG_TARGETS
        ):
            if _import_root_logger.handlers:
                return None
            safe_kwargs = {
                k: v for k, v in safe_kwargs.items() if k not in ("filename", "filemode")
            }
            if "handlers" not in safe_kwargs and "stream" not in safe_kwargs:
                safe_kwargs["handlers"] = [logging.NullHandler()]
            return _orig_import_basic_config(**safe_kwargs)
        _assert_permitted_fs_path(
            filename,
            allowed_roots=_IMPORT_SYS_TEMP_ROOTS,
            action="basicConfig file log during import",
        )
    if kwargs.get("force") and _import_root_logger.handlers:
        return None
    return _orig_import_basic_config(**safe_kwargs)


try:
    sys.dont_write_bytecode = True
    for _lobj, _, _, _ in _import_saved_loggers:
        _lobj.handlers[:] = [
            h for h in _lobj.handlers if not _is_live_portfolio_log_handler(h)
        ]
    if not _import_root_logger.handlers:
        _import_null_handler = logging.NullHandler()
        _import_root_logger.addHandler(_import_null_handler)

    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))

    logging.basicConfig = _guarded_import_basic_config
    logging.FileHandler.__init__ = _guarded_import_file_handler_init
    os.makedirs = _guarded_import_makedirs
    os.mkdir = _guarded_import_mkdir
    builtins.open = _guarded_import_open
    io.open = _guarded_import_io_open
    os.open = _guarded_import_os_open
    os.remove = _guarded_import_remove
    os.unlink = _guarded_import_unlink
    os.rmdir = _guarded_import_rmdir
    os.replace = _guarded_import_replace
    os.rename = _guarded_import_rename
    os.symlink = _guarded_import_symlink
    os.link = _guarded_import_link
    os.scandir = _guarded_import_scandir
    os.listdir = _guarded_import_listdir
    glob.glob = _guarded_import_glob
    glob.iglob = _guarded_import_iglob
    sqlite3.connect = _guarded_import_connect
    if _sqlite_dbapi2 is not None:
        _sqlite_dbapi2.connect = _guarded_import_connect

    importlib.import_module("shutil")
    _shared_globals = importlib.import_module("Shared.globals")
    importlib.import_module("Shared.network_utils")
    importlib.import_module("Shared.dialog_utils")
    importlib.import_module("Shared.modal_utils")
    importlib.import_module("Shared.style_utils")
    _window_manager = importlib.import_module("Shared.window_manager")
    _settings_mod = importlib.import_module("StockMan.investment_settings")
    _schema_mod = importlib.import_module("StockMan.stock_database_setup")
    importlib.import_module("StockMan.date_utils")
    importlib.import_module("StockMan.validation_utils")
    _drive_sync = importlib.import_module("StockMan.drive_sync")
    _representation_workbook = importlib.import_module("StockMan.representation_workbook")
    _advice_tracker = importlib.import_module("StockMan.advice_tracker")
    _tk_mod = importlib.import_module("tkinter")
    _openpyxl_mod = importlib.import_module("openpyxl")
finally:
    sys.dont_write_bytecode = _orig_import_dont_write_bytecode
    logging.basicConfig = _orig_import_basic_config
    logging.FileHandler.__init__ = _orig_import_file_handler_init
    os.makedirs = _orig_import_makedirs
    os.mkdir = _orig_import_mkdir
    builtins.open = _orig_import_open
    io.open = _orig_import_io_open
    os.open = _orig_import_os_open
    os.remove = _orig_import_remove
    os.unlink = _orig_import_unlink
    os.rmdir = _orig_import_rmdir
    os.replace = _orig_import_replace
    os.rename = _orig_import_rename
    os.symlink = _orig_import_symlink
    os.link = _orig_import_link
    os.scandir = _orig_import_scandir
    os.listdir = _orig_import_listdir
    glob.glob = _orig_import_glob
    glob.iglob = _orig_import_iglob
    sqlite3.connect = _orig_import_connect
    if _sqlite_dbapi2 is not None and _orig_import_dbapi2_connect is not None:
        _sqlite_dbapi2.connect = _orig_import_dbapi2_connect

    try:
        sys.path[:] = _orig_import_sys_path
    except Exception:
        pass

    try:
        socket.getaddrinfo = _pre_import_getaddrinfo
    except Exception:
        pass

    try:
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
    except Exception:
        pass

    try:
        if _import_null_handler is not None:
            _import_root_logger.removeHandler(_import_null_handler)
    except Exception:
        pass

    _import_new_handlers: list[logging.Handler] = []
    for _lobj, _orig_h, _orig_lvl, _orig_prop in _import_saved_loggers:
        try:
            _orig_ids = _import_saved_handler_ids_by_logger.get(id(_lobj), set())
            for _h in list(_lobj.handlers):
                if _h is not _import_null_handler and id(_h) not in _orig_ids:
                    _import_new_handlers.append(_h)
            _lobj.handlers[:] = _orig_h
            _lobj.setLevel(_orig_lvl)
            _lobj.propagate = _orig_prop
        except Exception:
            pass
    for _cand in list(logging.Logger.manager.loggerDict.values()):
        if isinstance(_cand, logging.Logger) and id(_cand) not in _import_saved_logger_ids:
            try:
                for _h in list(_cand.handlers):
                    if _h is not _import_null_handler:
                        _import_new_handlers.append(_h)
                _cand.handlers.clear()
                _cand.setLevel(logging.NOTSET)
                _cand.propagate = True
            except Exception:
                pass
    for _extra_h in _import_new_handlers:
        try:
            _extra_h.flush()
        except Exception:
            pass
        try:
            _extra_h.close()
        except Exception:
            pass

shared_globals = _shared_globals
window_manager = _window_manager
settings = _settings_mod
schema = _schema_mod
drive_sync = _drive_sync
representation_workbook = _representation_workbook
advice_tracker = _advice_tracker
tk = _tk_mod
openpyxl_mod = _openpyxl_mod


def _resolve_sqlite_target(
    database, *, uri: bool = False
) -> tuple[Path, Path, str | None]:
    """Resolve a SQLite database target or URI into lexical path, resolved path, and URI mode."""
    if isinstance(database, bytes):
        db_str = os.fsdecode(database)
    elif isinstance(database, os.PathLike):
        raw_path = os.fspath(database)
        db_str = os.fsdecode(raw_path) if isinstance(raw_path, bytes) else raw_path
    elif isinstance(database, str):
        db_str = database
    else:
        raise AssertionError(f"Unexpected SQLite connection target: {database!r}")
    if db_str == "":
        raise AssertionError(f"Refusing empty SQLite connection target: {database!r}")
    if "\x00" in db_str:
        raise AssertionError(f"Refusing NUL byte in SQLite connection target: {database!r}")
    if db_str == ":memory:":
        raise AssertionError(
            f"Refusing non-literal in-memory SQLite connection target: {database!r}"
        )
    if not uri:
        if db_str.lower().startswith("file:"):
            raise AssertionError(
                f"Refusing ambiguous file: SQLite target with uri=False: {database!r}"
            )
        if (
            db_str.startswith(("\\\\", "//"))
            or (
                len(db_str) >= 2
                and db_str[0].isalpha()
                and db_str[1] == ":"
                and (len(db_str) < 3 or db_str[2] not in ("/", "\\"))
            )
            or Path(db_str).drive.startswith("\\\\")
        ):
            raise AssertionError(
                f"Refusing UNC or drive-relative SQLite target: {database!r}"
            )
        lexical, resolved = _resolve_path_pair(db_str)
        if (
            lexical.drive.startswith("\\\\")
            or resolved.drive.startswith("\\\\")
            or str(resolved).startswith("\\\\")
        ):
            raise AssertionError(f"Refusing UNC-resolved SQLite target: {database!r}")
        return lexical, resolved, None

    if db_str.startswith("file:"):
        if not isinstance(database, str):
            raise AssertionError(
                f"Refusing non-str file: SQLite URI target: {database!r}"
            )
        if re.search(r"%(?![0-9A-Fa-f]{2})", db_str):
            raise AssertionError(
                f"Refusing malformed percent-encoding in SQLite URI: {database!r}"
            )
        parsed = urlsplit(db_str)
        if parsed.scheme != "file":
            raise AssertionError(f"Refusing unsupported SQLite URI scheme: {database!r}")
        if parsed.fragment:
            raise AssertionError(f"Refusing SQLite URI fragment: {database!r}")
        if parsed.netloc not in ("", "localhost"):
            raise AssertionError(
                f"Refusing SQLite URI with non-local authority: {database!r}"
            )
        try:
            query_pairs = parse_qsl(
                parsed.query, keep_blank_values=True, strict_parsing=True
            )
        except ValueError as exc:
            raise AssertionError(
                f"Refusing malformed SQLite URI query: {database!r}"
            ) from exc
        if parsed.query != "mode=ro" or query_pairs != [("mode", "ro")]:
            raise AssertionError(
                f"Refusing SQLite URI without single canonical mode=ro: {database!r}"
            )
        try:
            raw_path = unquote(parsed.path or "", encoding="utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise AssertionError(
                f"Refusing invalid UTF-8 percent-encoding in SQLite URI: {database!r}"
            ) from exc
        if (
            not raw_path
            or raw_path == ":memory:"
            or "\x00" in raw_path
            or "?" in raw_path
            or "#" in raw_path
            or "%" in raw_path
            or raw_path.startswith(("\\\\", "//"))
            or raw_path.lstrip("/").startswith("\\\\")
        ):
            raise AssertionError(
                f"Refusing invalid, in-memory, or UNC SQLite URI: {database!r}"
            )
        if (
            len(raw_path) > 2
            and raw_path[0] == "/"
            and raw_path[1].isalpha()
            and raw_path[2] == ":"
        ):
            raw_path = raw_path[1:]
        if (
            len(raw_path) >= 2
            and raw_path[0].isalpha()
            and raw_path[1] == ":"
            and (len(raw_path) < 3 or raw_path[2] not in ("/", "\\"))
        ):
            raise AssertionError(
                f"Refusing drive-relative SQLite file: URI path: {database!r}"
            )
        is_abs_win = (
            len(raw_path) >= 3
            and raw_path[0].isalpha()
            and raw_path[1] == ":"
            and raw_path[2] in ("/", "\\")
        )
        is_abs_posix = raw_path.startswith("/") and not (
            len(raw_path) >= 2 and raw_path[1] in ("/", "\\")
        )
        if not (is_abs_posix or is_abs_win):
            raise AssertionError(
                f"Refusing non-absolute SQLite file: URI path: {database!r}"
            )
        if "\\" in raw_path and not is_abs_win:
            raise AssertionError(
                f"Refusing backslash SQLite file: URI path: {database!r}"
            )
        lexical, resolved = _resolve_path_pair(raw_path)
        resolved_fs = Path(raw_path).resolve()
        if (
            not resolved_fs.is_absolute()
            or lexical.drive.startswith("\\\\")
            or resolved.drive.startswith("\\\\")
            or resolved_fs.drive.startswith("\\\\")
            or resolved_fs.anchor.startswith("\\\\")
            or str(resolved_fs).startswith("\\\\")
        ):
            raise AssertionError(
                f"Refusing non-local or non-absolute resolved SQLite URI target: {database!r}"
            )
        canonical_uri = f"{resolved_fs.as_uri()}?mode=ro"
        re_parsed = urlsplit(canonical_uri)
        re_raw = unquote(re_parsed.path or "", encoding="utf-8", errors="strict")
        if (
            len(re_raw) > 2
            and re_raw[0] == "/"
            and re_raw[1].isalpha()
            and re_raw[2] == ":"
        ):
            re_raw = re_raw[1:]
        _re_lex, re_resolved = _resolve_path_pair(re_raw)
        if (
            re_parsed.scheme != "file"
            or re_parsed.netloc != ""
            or re_parsed.fragment != ""
            or re_parsed.query != "mode=ro"
            or re_resolved != resolved
        ):
            raise AssertionError(
                f"Canonical SQLite URI mismatch for {database!r}: {canonical_uri!r}"
            )
        return lexical, resolved, canonical_uri

    if db_str.lower().startswith("file:"):
        raise AssertionError(
            f"Refusing noncanonical SQLite URI scheme casing: {database!r}"
        )
    if (
        db_str.startswith(("\\\\", "//"))
        or (
            len(db_str) >= 2
            and db_str[0].isalpha()
            and db_str[1] == ":"
            and (len(db_str) < 3 or db_str[2] not in ("/", "\\"))
        )
        or (":" in db_str and not (len(db_str) >= 2 and db_str[1] == ":" and db_str[0].isalpha()))
        or "?" in db_str
        or "#" in db_str
        or Path(db_str).drive.startswith("\\\\")
    ):
        raise AssertionError(
            f"Refusing ambiguous, UNC, or drive-relative SQLite URI target: {database!r}"
        )
    lexical, resolved = _resolve_path_pair(db_str)
    if (
        lexical.drive.startswith("\\\\")
        or resolved.drive.startswith("\\\\")
        or str(resolved).startswith("\\\\")
    ):
        raise AssertionError(f"Refusing UNC-resolved SQLite target: {database!r}")
    return lexical, resolved, None


def _is_external_file_handler(
    handler: logging.Handler, allowed_roots: tuple[Path, ...]
) -> bool:
    if isinstance(handler, logging.FileHandler):
        base_file = getattr(handler, "baseFilename", None)
        if base_file:
            try:
                lexical, resolved = _resolve_path_pair(base_file)
                return not (
                    any(lexical.is_relative_to(root) for root in allowed_roots)
                    and any(resolved.is_relative_to(root) for root in allowed_roots)
                )
            except Exception:
                return True
        return True
    return False


def _patch_func_path_defaults(
    fn,
    overrides: dict[str, object],
    saved_defaults: list[tuple[object, tuple | None, dict | None]],
) -> None:
    """Safely replace captured default path arguments while preserving all other defaults."""
    sig = inspect.signature(fn)
    orig_defs = fn.__defaults__
    orig_kwdefs = dict(fn.__kwdefaults__) if fn.__kwdefaults__ is not None else None
    saved_defaults.append((fn, orig_defs, orig_kwdefs))

    if orig_defs is not None:
        pos_params = [
            p.name
            for p in sig.parameters.values()
            if p.kind
            in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            and p.default is not inspect.Parameter.empty
        ]
        if len(pos_params) != len(orig_defs):
            raise AssertionError(f"Signature default mismatch on {fn.__name__}")
        fn.__defaults__ = tuple(
            overrides[name] if name in overrides else orig_val
            for name, orig_val in zip(pos_params, orig_defs)
        )

    if orig_kwdefs is not None:
        fn.__kwdefaults__ = {
            k: (overrides[k] if k in overrides else v)
            for k, v in orig_kwdefs.items()
        }


def _destroy_tk_children_recursive(parent) -> None:
    """Release grabs and destroy descendant Toplevels from leaves upward before destroying parent."""
    try:
        children = list(parent.winfo_children())
    except (tk.TclError, RuntimeError):
        return
    for child in children:
        _destroy_tk_children_recursive(child)
        if isinstance(child, tk.Toplevel):
            try:
                child.grab_release()
            except (tk.TclError, RuntimeError):
                pass
            try:
                if child.winfo_exists():
                    child.destroy()
            except (tk.TclError, RuntimeError):
                pass


@pytest.fixture(autouse=True)
def _isolate_investment_settings_env(tmp_path: Path, monkeypatch):
    """Isolate filesystem, SQLite, logging, Pick_of_the_day paths, defaults, sockets, and window stack."""
    tmp_lex = _normalize_lexical_path(tmp_path)
    tmp_res = _normalize_lexical_path(tmp_path.resolve())
    sys_lex = _normalize_lexical_path(tempfile.gettempdir())
    sys_res = _normalize_lexical_path(Path(tempfile.gettempdir()).resolve())
    allowed_roots = tuple(dict.fromkeys((tmp_lex, tmp_res, sys_lex, sys_res)))
    allowed_scan_roots = _build_scan_allowlist(
        allowed_roots,
        extra_dirs=(
            Path(tk.__file__).resolve().parent,
            Path(openpyxl_mod.__file__).resolve().parent,
        ),
    )

    temp_data_dir = str(tmp_path / "data")
    temp_backup_dir = str(tmp_path / "default_backups")
    temp_stock_db = str(tmp_path / "default_stocks.db")
    temp_bank_db = str(tmp_path / "default_banks.db")
    temp_excel_path = str(tmp_path / "StockMan_Portfolio.xlsx")
    temp_state_file = str(tmp_path / "startup_sync_state.json")
    temp_log_path = tmp_path / "test_investment_settings.log"

    root_logger = logging.getLogger()
    saved_logger_state: list[tuple[logging.Logger, list[logging.Handler], int, bool]] = []
    saved_logger_ids: set[int] = set()
    saved_handler_ids_by_logger: dict[int, set[int]] = {}
    temp_file_handler: logging.FileHandler | None = None
    tracked_conns: list[sqlite3.Connection] = []
    saved_defaults: list[tuple[object, tuple | None, dict | None]] = []

    orig_open = builtins.open
    orig_io_open = io.open
    orig_os_open = os.open
    orig_makedirs = os.makedirs
    orig_mkdir = os.mkdir
    orig_remove = os.remove
    orig_unlink = os.unlink
    orig_rmdir = os.rmdir
    orig_replace = os.replace
    orig_rename = os.rename
    orig_symlink = os.symlink
    orig_link = os.link
    orig_scandir = os.scandir
    orig_listdir = os.listdir
    orig_glob = glob.glob
    orig_iglob = glob.iglob
    orig_basic_config = logging.basicConfig
    orig_file_handler_init = logging.FileHandler.__init__
    orig_connect = sqlite3.connect
    sqlite_dbapi2 = getattr(sqlite3, "dbapi2", None)
    orig_dbapi2_connect = sqlite_dbapi2.connect if sqlite_dbapi2 is not None else None
    orig_getaddrinfo = socket.getaddrinfo
    orig_window_stack = list(window_manager._window_stack)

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

    permitted_fds: set[int] = set()

    def _guarded_open(file, *args, **kwargs):
        if isinstance(file, int) and file in permitted_fds:
            permitted_fds.discard(file)
            return orig_open(file, *args, **kwargs)
        open_mode = args[0] if args else kwargs.get("mode", "r")
        _assert_permitted_open_path(
            file, allowed_roots=allowed_roots, stage="runtime", mode=open_mode
        )
        return orig_open(file, *args, **kwargs)

    def _guarded_io_open(file, *args, **kwargs):
        if isinstance(file, int) and file in permitted_fds:
            permitted_fds.discard(file)
            return orig_io_open(file, *args, **kwargs)
        open_mode = args[0] if args else kwargs.get("mode", "r")
        _assert_permitted_open_path(
            file, allowed_roots=allowed_roots, stage="runtime", mode=open_mode
        )
        return orig_io_open(file, *args, **kwargs)

    def _guarded_os_open(path, flags, mode=0o777, *, dir_fd=None):
        _assert_permitted_os_open(
            path, flags, allowed_roots=allowed_roots, stage="runtime", dir_fd=dir_fd
        )
        fd = orig_os_open(path, flags, mode=mode, dir_fd=dir_fd)
        permitted_fds.add(fd)
        return fd

    def _guarded_makedirs(name, mode=0o777, exist_ok=False):
        _assert_permitted_fs_path(
            name, allowed_roots=allowed_roots, action="directory creation"
        )
        return orig_makedirs(name, mode=mode, exist_ok=exist_ok)

    def _guarded_mkdir(path, mode=0o777, *, dir_fd=None):
        _assert_permitted_fs_path(
            path, allowed_roots=allowed_roots, action="directory creation", dir_fd=dir_fd
        )
        return orig_mkdir(path, mode=mode, dir_fd=dir_fd)

    def _guarded_remove(path, *, dir_fd=None):
        _assert_permitted_fs_path(
            path, allowed_roots=allowed_roots, action="file deletion", dir_fd=dir_fd
        )
        return orig_remove(path, dir_fd=dir_fd)

    def _guarded_unlink(path, *, dir_fd=None):
        _assert_permitted_fs_path(
            path, allowed_roots=allowed_roots, action="file unlink", dir_fd=dir_fd
        )
        return orig_unlink(path, dir_fd=dir_fd)

    def _guarded_rmdir(path, *, dir_fd=None):
        _assert_permitted_fs_path(
            path, allowed_roots=allowed_roots, action="directory removal", dir_fd=dir_fd
        )
        return orig_rmdir(path, dir_fd=dir_fd)

    def _guarded_replace(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
        _assert_permitted_fs_path(
            src, allowed_roots=allowed_roots, action="file replace source", dir_fd=src_dir_fd
        )
        _assert_permitted_fs_path(
            dst, allowed_roots=allowed_roots, action="file replace target", dir_fd=dst_dir_fd
        )
        return orig_replace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    def _guarded_rename(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
        _assert_permitted_fs_path(
            src, allowed_roots=allowed_roots, action="file rename source", dir_fd=src_dir_fd
        )
        _assert_permitted_fs_path(
            dst, allowed_roots=allowed_roots, action="file rename target", dir_fd=dst_dir_fd
        )
        return orig_rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    def _guarded_symlink(src, dst, target_is_directory=False, *, dir_fd=None):
        _assert_permitted_symlink_args(
            src,
            dst,
            allowed_roots=allowed_roots,
            action="runtime symlink",
            dir_fd=dir_fd,
        )
        return orig_symlink(
            src, dst, target_is_directory=target_is_directory, dir_fd=dir_fd
        )

    def _guarded_link(
        src, dst, *, src_dir_fd=None, dst_dir_fd=None, follow_symlinks=True
    ):
        _assert_permitted_fs_path(
            src,
            allowed_roots=allowed_roots,
            action="runtime hard-link source",
            dir_fd=src_dir_fd,
        )
        _assert_permitted_fs_path(
            dst,
            allowed_roots=allowed_roots,
            action="runtime hard-link destination",
            dir_fd=dst_dir_fd,
        )
        return orig_link(
            src,
            dst,
            src_dir_fd=src_dir_fd,
            dst_dir_fd=dst_dir_fd,
            follow_symlinks=follow_symlinks,
        )

    def _assert_permitted_scan(path, fn_name: str) -> None:
        target = Path.cwd() if path is None else path
        _assert_permitted_fs_path(
            target,
            allowed_roots=allowed_scan_roots,
            action=fn_name,
            forbid_repo_root=True,
        )

    def _guarded_scandir(path=None):
        _assert_permitted_scan(path, "os.scandir")
        return orig_scandir(path)

    def _guarded_listdir(path=None):
        _assert_permitted_scan(path, "os.listdir")
        return orig_listdir(path)

    def _assert_permitted_glob(pathname, *, root_dir=None, dir_fd=None, fn_name: str) -> None:
        if dir_fd is not None:
            raise AssertionError(f"Refusing {fn_name} with dir_fd={dir_fd!r}: {pathname!r}")
        for candidate_dir in _resolve_glob_target_dirs(pathname, root_dir=root_dir):
            _assert_permitted_fs_path(
                candidate_dir,
                allowed_roots=allowed_roots,
                action=fn_name,
                forbid_repo_root=True,
            )

    def _guarded_glob(
        pathname, *, root_dir=None, dir_fd=None, recursive=False, include_hidden=False
    ):
        _assert_permitted_glob(
            pathname, root_dir=root_dir, dir_fd=dir_fd, fn_name="glob.glob"
        )
        return orig_glob(
            pathname,
            root_dir=root_dir,
            dir_fd=dir_fd,
            recursive=recursive,
            include_hidden=include_hidden,
        )

    def _guarded_iglob(
        pathname, *, root_dir=None, dir_fd=None, recursive=False, include_hidden=False
    ):
        _assert_permitted_glob(
            pathname, root_dir=root_dir, dir_fd=dir_fd, fn_name="glob.iglob"
        )
        return orig_iglob(
            pathname,
            root_dir=root_dir,
            dir_fd=dir_fd,
            recursive=recursive,
            include_hidden=include_hidden,
        )

    def _guarded_runtime_file_handler_init(
        self, filename, mode="a", encoding=None, delay=False, errors=None
    ):
        _assert_permitted_fs_path(
            filename, allowed_roots=allowed_roots, action="runtime FileHandler"
        )
        return orig_file_handler_init(
            self, filename, mode=mode, encoding=encoding, delay=delay, errors=errors
        )

    def _guarded_runtime_basic_config(**kwargs):
        _validate_basic_config_handlers(
            kwargs.get("handlers"),
            allowed_roots=allowed_roots,
            action="runtime basicConfig FileHandler",
        )
        safe_kwargs = {k: v for k, v in kwargs.items() if k != "force"}
        filename = safe_kwargs.get("filename")
        if filename:
            _assert_permitted_fs_path(
                filename, allowed_roots=allowed_roots, action="runtime basicConfig"
            )
        if kwargs.get("force") and root_logger.handlers:
            return None
        return orig_basic_config(**safe_kwargs)

    def _guarded_connect(database, *args, **kwargs):
        uri_flag = bool(kwargs.get("uri", args[6] if len(args) > 6 else False))
        if isinstance(database, str) and database == ":memory:":
            conn = orig_connect(database, *args, **kwargs)
            tracked_conns.append(conn)
            return conn
        lexical, resolved, canonical_uri = _resolve_sqlite_target(
            database, uri=uri_flag
        )
        if _is_protected_path_pair(lexical, resolved):
            raise AssertionError(
                f"Refusing protected SQLite connection: lexical={lexical}, resolved={resolved}"
            )
        if not (
            any(lexical.is_relative_to(root) for root in allowed_roots)
            and any(resolved.is_relative_to(root) for root in allowed_roots)
        ):
            raise AssertionError(
                f"Refusing non-temporary SQLite connection: lexical={lexical}, resolved={resolved}"
            )
        target_arg = canonical_uri if canonical_uri is not None else database
        if canonical_uri is not None:
            call_kwargs = dict(kwargs)
            if len(args) <= 6:
                call_kwargs["uri"] = True
            conn = orig_connect(target_arg, *args, **call_kwargs)
        else:
            conn = orig_connect(target_arg, *args, **kwargs)
        tracked_conns.append(conn)
        return conn

    try:
        orig_formatter = next(
            (
                h.formatter
                for h in root_logger.handlers
                if _is_external_file_handler(h, allowed_roots) and h.formatter is not None
            ),
            logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"),
        )
        temp_file_handler = logging.FileHandler(temp_log_path, encoding="utf-8")
        temp_file_handler.setLevel(logging.DEBUG)
        temp_file_handler.setFormatter(orig_formatter)

        all_existing_loggers = [root_logger] + [
            cand
            for cand in logging.Logger.manager.loggerDict.values()
            if isinstance(cand, logging.Logger) and cand is not root_logger
        ]

        for candidate in all_existing_loggers:
            if id(candidate) in saved_logger_ids:
                continue
            saved_logger_ids.add(id(candidate))
            saved_logger_state.append(
                (candidate, list(candidate.handlers), candidate.level, candidate.propagate)
            )
            saved_handler_ids_by_logger[id(candidate)] = {id(h) for h in candidate.handlers}

        root_logger.handlers[:] = [
            h for h in root_logger.handlers if not _is_external_file_handler(h, allowed_roots)
        ]
        root_logger.addHandler(temp_file_handler)
        root_logger.setLevel(logging.DEBUG)

        for candidate, _, _, _ in saved_logger_state:
            if candidate is root_logger:
                continue
            if any(_is_external_file_handler(h, allowed_roots) for h in candidate.handlers):
                candidate.handlers[:] = [
                    h
                    for h in candidate.handlers
                    if not _is_external_file_handler(h, allowed_roots)
                ]
            if candidate.name in _import_logger_names:
                candidate.setLevel(logging.DEBUG)
                candidate.propagate = True

        monkeypatch.setattr(shared_globals, "LOG_DIR", str(tmp_path))
        monkeypatch.setattr(shared_globals, "LOG_PATH", str(temp_log_path))
        monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", temp_stock_db)
        monkeypatch.setattr(shared_globals, "BANK_DB_PATH", temp_bank_db)
        monkeypatch.setattr(schema, "STOCK_DB_PATH", temp_stock_db)
        monkeypatch.setattr(schema, "DEFAULT_BACKUP_DIR", temp_backup_dir)
        monkeypatch.setattr(drive_sync, "PROJECT_ROOT", str(tmp_path))
        monkeypatch.setattr(drive_sync, "DATA_DIR", temp_data_dir)
        monkeypatch.setattr(drive_sync, "PORTFOLIO_EXCEL_PATH", temp_excel_path)
        monkeypatch.setattr(drive_sync, "STATE_FILE_PATH", temp_state_file)
        monkeypatch.setattr(drive_sync, "STOCK_DB_PATH", temp_stock_db)

        attr_overrides = {
            "STOCK_DB_PATH": temp_stock_db,
            "BANK_DB_PATH": temp_bank_db,
            "DEFAULT_BACKUP_DIR": temp_backup_dir,
            "PROJECT_ROOT": str(tmp_path),
            "DATA_DIR": temp_data_dir,
            "PORTFOLIO_EXCEL_PATH": temp_excel_path,
            "STATE_FILE_PATH": temp_state_file,
        }
        for mod_name, mod in list(sys.modules.items()):
            if mod is not None and (mod_name == "StockMan" or mod_name.startswith("StockMan.")):
                for attr_name, attr_val in attr_overrides.items():
                    if hasattr(mod, attr_name):
                        monkeypatch.setattr(mod, attr_name, attr_val)

        for fn, overrides in (
            (
                drive_sync.should_prompt_user_today,
                {"state_file": temp_state_file, "excel_path": temp_excel_path},
            ),
            (drive_sync.record_startup_prompt_completed, {"state_file": temp_state_file}),
            (
                drive_sync.reset_startup_cycle_to_first_run,
                {"state_file": temp_state_file, "excel_path": temp_excel_path},
            ),
            (drive_sync.build_portfolio_dataframe, {"db_path": temp_stock_db}),
            (
                drive_sync.export_and_upload_portfolio,
                {"excel_path": temp_excel_path, "db_path": temp_stock_db},
            ),
            (
                drive_sync.sync_two_way_pipeline,
                {"excel_path": temp_excel_path, "db_path": temp_stock_db},
            ),
            (drive_sync.get_local_pick_of_the_day, {"data_dir": temp_data_dir}),
            (advice_tracker.cleanup_placeholder_advices, {"db_path": temp_stock_db}),
            (advice_tracker.execute_advice_ledger_update, {"db_path": temp_stock_db}),
            (advice_tracker.get_all_advices, {"db_path": temp_stock_db}),
            (advice_tracker.get_advice_by_id, {"db_path": temp_stock_db}),
            (advice_tracker.add_advice, {"db_path": temp_stock_db}),
            (advice_tracker.update_advice, {"db_path": temp_stock_db}),
            (advice_tracker.update_advice_status, {"db_path": temp_stock_db}),
            (advice_tracker.delete_advice, {"db_path": temp_stock_db}),
            (advice_tracker.auto_update_advice_from_pick_of_the_day, {"db_path": temp_stock_db}),
            (advice_tracker.sync_all_pending_pick_of_the_day_advices, {"db_path": temp_stock_db}),
            (advice_tracker.auto_sync_trade_with_advice, {"db_path": temp_stock_db}),
            (advice_tracker.auto_sync_trades_batch_with_advice, {"db_path": temp_stock_db}),
        ):
            _patch_func_path_defaults(fn, overrides, saved_defaults)

        monkeypatch.setattr(logging, "basicConfig", _guarded_runtime_basic_config)
        monkeypatch.setattr(logging.FileHandler, "__init__", _guarded_runtime_file_handler_init)
        monkeypatch.setattr(builtins, "open", _guarded_open)
        monkeypatch.setattr(io, "open", _guarded_io_open)
        monkeypatch.setattr(os, "open", _guarded_os_open)
        monkeypatch.setattr(os, "makedirs", _guarded_makedirs)
        monkeypatch.setattr(os, "mkdir", _guarded_mkdir)
        monkeypatch.setattr(os, "remove", _guarded_remove)
        monkeypatch.setattr(os, "unlink", _guarded_unlink)
        monkeypatch.setattr(os, "rmdir", _guarded_rmdir)
        monkeypatch.setattr(os, "replace", _guarded_replace)
        monkeypatch.setattr(os, "rename", _guarded_rename)
        monkeypatch.setattr(os, "symlink", _guarded_symlink)
        monkeypatch.setattr(os, "link", _guarded_link)
        monkeypatch.setattr(os, "scandir", _guarded_scandir)
        monkeypatch.setattr(os, "listdir", _guarded_listdir)
        monkeypatch.setattr(glob, "glob", _guarded_glob)
        monkeypatch.setattr(glob, "iglob", _guarded_iglob)
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        if sqlite_dbapi2 is not None:
            monkeypatch.setattr(sqlite_dbapi2, "connect", _guarded_connect)
        monkeypatch.setattr(socket, "getaddrinfo", orig_getaddrinfo)
        if network_utils is not None:
            monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)
        if hasattr(shared_globals, "enable_ipv4_priority"):
            monkeypatch.setattr(shared_globals, "enable_ipv4_priority", lambda: True)

        yield
    except Exception:
        raise
    finally:
        for fn, orig_defs, orig_kwdefs in reversed(saved_defaults):
            try:
                fn.__defaults__ = orig_defs
                if orig_kwdefs is not None:
                    fn.__kwdefaults__ = orig_kwdefs
            except Exception:
                pass

        try:
            for win, _parent in list(window_manager._window_stack):
                if hasattr(win, "grab_release"):
                    try:
                        win.grab_release()
                    except Exception:
                        pass
            window_manager._window_stack[:] = orig_window_stack
        except Exception:
            pass

        try:
            socket.getaddrinfo = orig_getaddrinfo
            if network_utils is not None:
                if had_ipv4_flag:
                    network_utils._IPV4_PRIORITY_INSTALLED = orig_ipv4_flag
                elif hasattr(network_utils, "_IPV4_PRIORITY_INSTALLED"):
                    delattr(network_utils, "_IPV4_PRIORITY_INSTALLED")
        except Exception:
            pass

        newly_attached_handlers: list[logging.Handler] = []
        for logger_obj, orig_handlers, orig_level, orig_propagate in saved_logger_state:
            try:
                orig_ids = saved_handler_ids_by_logger.get(id(logger_obj), set())
                for h in list(logger_obj.handlers):
                    if h is not temp_file_handler and id(h) not in orig_ids:
                        newly_attached_handlers.append(h)
                logger_obj.handlers[:] = orig_handlers
                logger_obj.setLevel(orig_level)
                logger_obj.propagate = orig_propagate
            except Exception:
                pass
        for candidate in list(logging.Logger.manager.loggerDict.values()):
            if isinstance(candidate, logging.Logger) and id(candidate) not in saved_logger_ids:
                try:
                    for h in list(candidate.handlers):
                        if h is not temp_file_handler:
                            newly_attached_handlers.append(h)
                    candidate.handlers.clear()
                    candidate.setLevel(logging.NOTSET)
                    candidate.propagate = True
                except Exception:
                    pass
        for extra_handler in newly_attached_handlers:
            try:
                extra_handler.flush()
            except Exception:
                pass
            try:
                extra_handler.close()
            except Exception:
                pass
        if temp_file_handler is not None:
            try:
                temp_file_handler.flush()
            except Exception:
                pass
            try:
                temp_file_handler.close()
            except Exception:
                pass

        logging.basicConfig = orig_basic_config
        logging.FileHandler.__init__ = orig_file_handler_init
        builtins.open = orig_open
        io.open = orig_io_open
        os.open = orig_os_open
        os.makedirs = orig_makedirs
        os.mkdir = orig_mkdir
        os.remove = orig_remove
        os.unlink = orig_unlink
        os.rmdir = orig_rmdir
        os.replace = orig_replace
        os.rename = orig_rename
        os.symlink = orig_symlink
        os.link = orig_link
        os.scandir = orig_scandir
        os.listdir = orig_listdir
        glob.glob = orig_glob
        glob.iglob = orig_iglob
        sqlite3.connect = orig_connect
        if sqlite_dbapi2 is not None and orig_dbapi2_connect is not None:
            sqlite_dbapi2.connect = orig_dbapi2_connect

        for conn in tracked_conns:
            try:
                conn.close()
            except Exception:
                pass


def make_db(path):
    """Create a SQLite database file with core test tables."""
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE stocks(id_stk INTEGER PRIMARY KEY, curr_investment_amt REAL)")
    return str(path)


def setup_db(path, backup_dir=None):
    """Initialize a test database at `path` and run investment settings schema setup."""
    db = make_db(path)
    schema.ensure_investment_settings_tables(db_path=db, backup_dir=backup_dir)
    return db


_ADVICE_LOG_DDL = """
CREATE TABLE IF NOT EXISTS advice_log (
    id_advice INTEGER PRIMARY KEY AUTOINCREMENT,
    advice_date TEXT NOT NULL CHECK (
        length(advice_date) = 10 AND
        substr(advice_date, 5, 1) = '-' AND
        substr(advice_date, 8, 1) = '-' AND
        advice_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
    ),
    advice_text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Pending',
    execution_date TEXT DEFAULT NULL CHECK (
        execution_date IS NULL OR
        execution_date = '' OR (
            length(execution_date) = 10 AND
            substr(execution_date, 5, 1) = '-' AND
            substr(execution_date, 8, 1) = '-' AND
            execution_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
        )
    ),
    notes TEXT DEFAULT ''
)
"""


def make_exportable_db(path):
    """Create an isolated SQLite DB with export-required stocks, advice_log, and nullable curr_investment_amt."""
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS stocks(
                id_stk INTEGER PRIMARY KEY,
                stk_code TEXT,
                isin TEXT,
                company_name TEXT,
                curr_avg_price REAL,
                buy_qty INTEGER,
                sell_qty INTEGER,
                curr_investment_amt REAL
            )
            """
        )
        conn.execute(_ADVICE_LOG_DDL)
        conn.commit()
    finally:
        conn.close()
    return str(path)


def setup_exportable_db(path, backup_dir=None):
    """Create an export-capable isolated DB and ensure investment_settings tables exist."""
    db = make_exportable_db(path)
    schema.ensure_investment_settings_tables(db_path=db, backup_dir=backup_dir)
    return db


def make_full_stockman_db(path, monkeypatch):
    """Create an isolated full-schema StockMan DB using the production fresh initializer."""
    db_path = Path(os.fspath(path))
    db_str = str(db_path)
    if db_path.exists():
        raise FileExistsError(f"Refusing to initialize existing database path: {db_str}")

    with monkeypatch.context() as m:
        m.setattr(schema, "STOCK_DB_PATH", db_str)
        ok, msg = schema.create_stockman_database(None)

    assert ok is True, msg
    assert db_path.exists(), msg

    conn = sqlite3.connect(db_str)
    try:
        objects = dict(conn.execute("SELECT name, type FROM sqlite_master").fetchall())
        invalid = {
            name: objects.get(name)
            for name in representation_workbook.REPRESENTATION_TABLES
            if objects.get(name) != "table"
        }
        assert not invalid, f"Missing or non-table representation objects: {invalid}"
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    finally:
        conn.close()
    return db_str


def test_initial_settings_cash_independent_and_workbook_selection(tmp_path, monkeypatch):
    """Verify initial investment settings treat available cash independently and honor workbook selection."""
    db = setup_db(tmp_path / "settings.db", tmp_path / "backups")
    saved = settings.save_investment_settings(1000, 200, db_path=db)
    assert saved.appetite_amt == 1000
    assert settings.get_current_investment_settings(db_path=db).overinvestment_capacity_amt == 200
    assert settings.get_remaining_investment_capacity(db_path=db) == 1200
    from StockMan import drive_sync
    monkeypatch.setattr(drive_sync, "STATE_FILE_PATH", str(tmp_path / "absent.json"))
    assert settings.get_investment_position(db_path=db, excel_path=str(tmp_path / "missing.xlsx"), state_file=str(tmp_path / "absent.json")).max_buy_allocation_amt == 1200


def test_startup_initial_cancel_leaves_tables_empty(tmp_path, monkeypatch):
    """Verify canceling the initial startup prompt leaves investment settings tables empty."""
    from StockMan import drive_sync
    db = setup_db(tmp_path / "cancel.db", tmp_path / "backups")
    monkeypatch.setattr(drive_sync, "_STARTUP_COMPLETED", False)
    monkeypatch.setattr(drive_sync, "prompt_initial_investment_settings_dialog", lambda **kw: None)
    result = drive_sync.run_startup_sequence(interactive=True, db_path=db, excel_path=str(tmp_path / "none.xlsx"), state_file=str(tmp_path / "none.json"))
    assert result["step"] == "Cancelled Initial Settings"
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM investment_settings").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM investment_settings_history").fetchone()[0] == 0


def test_subsequent_startup_uses_cash_only_and_sqlite_appetite(tmp_path, monkeypatch):
    """Verify subsequent startup reads cash only and preserves SQLite-stored appetite settings."""
    from StockMan import drive_sync
    from StockMan.export_errors import ExportOutcome, PortfolioExportResult
    import openpyxl

    db = setup_exportable_db(tmp_path / "startup.db", tmp_path / "backups")
    settings.save_investment_settings(123456, 9876, db_path=db)
    custom_excel = str(tmp_path / "portfolio.xlsx")
    custom_state = str(tmp_path / "absent.json")
    monkeypatch.setattr(drive_sync, "_STARTUP_COMPLETED", False)
    monkeypatch.setattr(drive_sync, "prompt_initial_investment_settings_dialog", lambda **kw: pytest.fail("initial dialog should be skipped"))
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 77.25)
    monkeypatch.setattr(drive_sync, "prompt_startup_parameters_dialog", lambda **kw: pytest.fail("daily prompt must not request appetite"))
    recorded = []
    orig_record = drive_sync.record_startup_prompt_completed

    def _spy_record(appetite, cash, state_file=None, **kwargs):
        recorded.append((appetite, cash, state_file, kwargs))
        return orig_record(appetite, cash, state_file=state_file, **kwargs)

    monkeypatch.setattr(drive_sync, "record_startup_prompt_completed", _spy_record)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", False)
    writes = []

    def _fake_export(**kw):
        writes.append(kw)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Portfolio"
        ws.cell(1, 1, "Current Appetite")
        ws.cell(1, 2, kw["current_appetite"])
        ws.cell(2, 1, "Cash Available for Investment")
        ws.cell(2, 2, kw["cash_available"])
        wb.save(custom_excel)
        wb.close()
        return PortfolioExportResult(
            outcome=ExportOutcome.CANONICAL_REPLACED,
            saved_path=str(custom_excel),
            canonical_path=str(custom_excel),
            fallback_path=drive_sync._fallback_path_for(str(custom_excel)),
            canonical_replaced=True,
            fallback_saved=False,
        )

    monkeypatch.setattr(drive_sync, "export_portfolio_workbook", _fake_export)
    result = drive_sync.run_startup_sequence(force=True, db_path=db, excel_path=custom_excel, state_file=custom_state)
    assert result["appetite"] == 123456
    assert result["cash"] == 77.25
    assert result["success"] is True
    assert result["step"] == "Complete (Offline)"
    assert result["completion_status"] == "complete_offline"
    assert result["drive_state"] == "not_applicable"
    assert result["step_e_state"] == "skipped_offline"
    assert len(recorded) == 1
    assert recorded[0][:3] == (123456, 77.25, custom_state)
    assert recorded[0][3]["workbook_state"] == "canonical_replaced"
    assert any(call.get("current_appetite") == 123456 for call in writes)


def test_startup_sequence_forwards_custom_paths(tmp_path, monkeypatch):
    """Verify the startup sequence forwards custom database and workbook paths through setup calls."""
    from StockMan import drive_sync
    from StockMan.export_errors import ExportOutcome, PortfolioExportResult
    import openpyxl

    db = setup_exportable_db(tmp_path / "startup_fwd.db", tmp_path / "backups")
    settings.save_investment_settings(123456, 9876, db_path=db)
    custom_excel = str(tmp_path / "custom_portfolio.xlsx")
    custom_state = str(tmp_path / "custom_state.json")
    monkeypatch.setattr(drive_sync, "_STARTUP_COMPLETED", False)
    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", lambda **kw: 250.5)
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", False)

    def _fake_export(**kw):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Portfolio"
        ws.cell(1, 1, "Current Appetite")
        ws.cell(1, 2, kw["current_appetite"])
        ws.cell(2, 1, "Cash Available for Investment")
        ws.cell(2, 2, kw["cash_available"])
        wb.save(custom_excel)
        wb.close()
        return PortfolioExportResult(
            outcome=ExportOutcome.CANONICAL_REPLACED,
            saved_path=str(custom_excel),
            canonical_path=str(custom_excel),
            fallback_path=drive_sync._fallback_path_for(str(custom_excel)),
            canonical_replaced=True,
            fallback_saved=False,
        )

    monkeypatch.setattr(drive_sync, "export_portfolio_workbook", _fake_export)

    plan_calls = []
    orig_eval = drive_sync._evaluate_startup_cycle_plan

    def spy_eval(*args, **kwargs):
        plan_calls.append((args, kwargs))
        return orig_eval(*args, **kwargs)

    record_calls = []
    orig_record = drive_sync.record_startup_prompt_completed

    def spy_record(*args, **kwargs):
        record_calls.append((args, kwargs))
        return orig_record(*args, **kwargs)

    monkeypatch.setattr(drive_sync, "_evaluate_startup_cycle_plan", spy_eval)
    monkeypatch.setattr(drive_sync, "record_startup_prompt_completed", spy_record)

    result = drive_sync.run_startup_sequence(
        interactive=True,
        force=False,
        db_path=db,
        excel_path=custom_excel,
        state_file=custom_state,
    )
    assert result["success"] is True
    assert result["step"] == "Complete (Offline)"
    assert result["completion_status"] == "complete_offline"
    assert result["cash"] == 250.5
    assert len(plan_calls) == 1
    assert plan_calls[0][1]["state_file"] == custom_state
    assert plan_calls[0][1]["excel_path"] == custom_excel
    assert len(record_calls) == 1
    assert record_calls[0][0] == (123456, 250.5)
    assert record_calls[0][1]["state_file"] == custom_state
    assert (tmp_path / "custom_state.json").exists()
    assert not (tmp_path / "startup_sync_state.json").exists()
    assert not (tmp_path / "StockMan_Portfolio.xlsx").exists()
    assert drive_sync.should_prompt_user_today(state_file=custom_state, excel_path=custom_excel) is False


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf"), True, "nope", None])
def test_invalid_money_rejected(tmp_path, value):
    """Verify invalid monetary inputs are rejected."""
    db = setup_db(tmp_path / "invalid.db", tmp_path / "backups")
    with pytest.raises(settings.InvestmentSettingsValidationError):
        settings.save_investment_settings(value, 0, db_path=db)


def test_zero_and_large_finite_amounts(tmp_path):
    """Verify zero and large finite monetary amounts are validated and stored accurately."""
    db = setup_db(tmp_path / "amounts.db", tmp_path / "backups")
    s = settings.save_investment_settings(0, 0, db_path=db)
    assert s.appetite_amt == s.overinvestment_capacity_amt == 0
    s = settings.save_investment_settings(1e100, 2, db_path=db)
    assert s.appetite_amt == 1e100


def test_partial_updates_carry_forward_and_backdated_partial(tmp_path):
    """Verify partial updates carry forward prior fields, including for backdated partial entries."""
    db = setup_db(tmp_path / "partial.db", tmp_path / "backups")
    settings.save_investment_settings(100, 20, effective_date="2020-01-01", reason="initial historical record", db_path=db)
    settings.save_investment_settings(200, 30, effective_date="2020-02-01", reason="historical update", db_path=db)
    one = settings.save_investment_settings(appetite_amt=150, effective_date="2020-01-15", reason="historical correction", db_path=db)
    assert one.appetite_amt == 200  # returned current projection
    historical = settings.get_investment_settings_as_of("2020-01-15", db_path=db)
    assert (historical.appetite_amt, historical.overinvestment_capacity_amt) == (150, 20)
    settings.save_investment_settings(overinvestment_capacity_amt=40, effective_date="2020-01-15", reason="capacity correction", db_path=db)
    historical = settings.get_investment_settings_as_of("2020-01-15", db_path=db)
    assert (historical.appetite_amt, historical.overinvestment_capacity_amt) == (150, 40)


def test_duplicate_effective_dates_higher_id_wins(tmp_path):
    """Verify tie-breaking selects the higher row ID when multiple rows share an effective date."""
    db = setup_db(tmp_path / "duplicate.db", tmp_path / "backups")
    settings.save_investment_settings(10, 1, effective_date="2020-01-01", reason="initial historical record", db_path=db)
    settings.save_investment_settings(20, 2, effective_date="2020-01-01", reason="same-day correction", db_path=db)
    assert settings.get_investment_settings_as_of("2020-01-01", db_path=db).appetite_amt == 20
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT source_history_id FROM investment_settings").fetchone()[0] == conn.execute("SELECT MAX(id) FROM investment_settings_history").fetchone()[0]


@pytest.mark.parametrize("value", [datetime(2020, 1, 1), "2020-02-30", "2020-1-01", "2026-12-1", "2026-01-01T00:00:00"])
def test_date_and_timestamp_rejected(tmp_path, value):
    """Verify malformed date strings and timestamp values are rejected."""
    db = setup_db(tmp_path / "date.db", tmp_path / "backups")
    with pytest.raises(settings.InvestmentSettingsValidationError, match="effective_date"):
        settings.save_investment_settings(1, 2, effective_date=value, reason="valid audit reason", db_path=db)
    with pytest.raises(settings.InvestmentSettingsValidationError, match="effective_date"):
        settings.get_investment_settings_as_of(value, db_path=db)
    assert settings.get_current_investment_settings(db_path=db) is None


def test_strict_date_and_as_of_none_contract(tmp_path):
    """Verify strict date parsing and `as_of=None` query behavior."""
    db = setup_db(tmp_path / "strict_date.db", tmp_path / "backups")
    saved_str = settings.save_investment_settings(100, 10, effective_date="2020-01-01", reason="initial padded", db_path=db)
    assert saved_str.effective_date == "2020-01-01"
    assert settings.get_investment_settings_as_of("2020-01-01", db_path=db).appetite_amt == 100
    saved_date = settings.save_investment_settings(150, 15, effective_date=date(2020, 1, 2), reason="date obj", db_path=db)
    assert saved_date.effective_date == "2020-01-02"
    today_saved = settings.save_investment_settings(200, 20, effective_date=None, db_path=db)
    assert today_saved.effective_date == date.today().isoformat()
    assert settings.get_investment_settings_as_of(date.today(), db_path=db).appetite_amt == 200
    assert settings.get_investment_settings_as_of(date.today().isoformat(), db_path=db).appetite_amt == 200
    with pytest.raises(settings.InvestmentSettingsValidationError, match="effective_date"):
        settings.get_investment_settings_as_of(None, db_path=db)


def test_historical_lookup_and_backdate_reason(tmp_path):
    """Verify historical `as_of` lookups and backdate reason storage."""
    db = setup_db(tmp_path / "history.db", tmp_path / "backups")
    settings.save_investment_settings(1, 2, effective_date="2020-01-01", reason="initial", db_path=db)
    with pytest.raises(settings.InvestmentSettingsValidationError):
        settings.save_investment_settings(2, 2, effective_date="2020-01-02", db_path=db)
    assert settings.get_investment_settings_as_of("2019-12-31", db_path=db) is None
    assert settings.get_investment_settings_as_of(date(2020, 1, 1), db_path=db).appetite_amt == 1


@pytest.mark.parametrize("bad_reason", [None, "", "   ", "\t\n ", 123])
def test_backdated_reason_rejects_invalid_and_strips_valid(tmp_path, bad_reason):
    """Verify invalid backdate reasons are rejected and valid reasons are whitespace-stripped."""
    db = setup_db(tmp_path / "reason.db", tmp_path / "backups")
    baseline = settings.save_investment_settings(500, 50, db_path=db)
    assert baseline.is_backdated is False and baseline.change_reason == ""
    with pytest.raises(settings.InvestmentSettingsValidationError):
        settings.save_investment_settings(
            300, 30, effective_date="2020-01-01", reason=bad_reason, db_path=db
        )
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM investment_settings_history").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM investment_settings").fetchone()[0] == 1
    current = settings.get_current_investment_settings(db_path=db)
    assert current == baseline
    settings.save_investment_settings(
        300, 30, effective_date="2020-01-01", reason="  Audit adjustment  ", db_path=db
    )
    hist = settings.get_investment_settings_as_of("2020-01-01", db_path=db)
    assert hist.is_backdated is True and hist.change_reason == "Audit adjustment"
    non_backdated = settings.save_investment_settings(600, 60, effective_date=None, reason=None, db_path=db)
    assert non_backdated.is_backdated is False and non_backdated.change_reason == ""


def test_position_principal_signed_capacity_and_cash_allocation(tmp_path):
    """Verify position principal calculations, signed capacity, and cash allocation logic."""
    db = setup_db(tmp_path / "position.db", tmp_path / "backups")
    settings.save_investment_settings(100, 50, db_path=db)
    with sqlite3.connect(db) as conn:
        conn.executemany("INSERT INTO stocks(curr_investment_amt) VALUES(?)", [(75.25,), (100.00,)])
    assert settings.get_remaining_investment_capacity(db_path=db) == -25.25
    state = tmp_path / "state.json"
    state.write_text('{"cash": 1000}', encoding="utf-8")
    pos = settings.get_investment_position(db_path=db, excel_path=str(tmp_path / "missing.xlsx"), state_file=str(state))
    assert pos.available_cash_amt == 1000.0
    assert pos.principal_amt == 175.25 and pos.remaining_capacity_amt == -25.25 and pos.max_buy_allocation_amt == 0

    # Positive remaining capacity: cash < remaining_capacity constrains BUY allocation; cash > remaining_capacity is capped at remaining_capacity.
    settings.save_investment_settings(500, 100, db_path=db)
    state.write_text('{"cash": 250}', encoding="utf-8")
    pos_cash_capped = settings.get_investment_position(db_path=db, excel_path=str(tmp_path / "missing.xlsx"), state_file=str(state))
    assert pos_cash_capped.available_cash_amt == 250.0
    assert pos_cash_capped.remaining_capacity_amt == 424.75
    assert pos_cash_capped.max_buy_allocation_amt == 250.0

    state.write_text('{"cash": 1000}', encoding="utf-8")
    pos_cap_capped = settings.get_investment_position(db_path=db, excel_path=str(tmp_path / "missing.xlsx"), state_file=str(state))
    assert pos_cap_capped.available_cash_amt == 1000.0
    assert pos_cap_capped.remaining_capacity_amt == 424.75
    assert pos_cap_capped.max_buy_allocation_amt == 424.75


def test_read_investment_parameters_missing_excel_uses_state_json_and_partial_fallback(tmp_path):
    """Verify reading investment parameters falls back to state JSON and partial values when Excel is missing."""
    from StockMan import drive_sync
    import openpyxl

    missing_excel = tmp_path / "absent_portfolio.xlsx"
    state = tmp_path / "state.json"
    state_payload = '{"appetite": 222000, "cash": 4321.5}'
    state.write_text(state_payload, encoding="utf-8")

    got_missing_excel = drive_sync.read_investment_parameters(
        str(missing_excel), promote_fallback=False, state_file=str(state)
    )
    assert got_missing_excel == (222000.0, 4321.5)
    assert not missing_excel.exists()
    assert state.read_text(encoding="utf-8") == state_payload

    partial_excel = tmp_path / "partial_portfolio.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Portfolio"
    ws.cell(1, 1, "Current Appetite")
    ws.cell(1, 2, 333000.0)
    ws.cell(2, 1, "Cash Available for Investment")
    ws.cell(2, 2, None)
    wb.save(partial_excel)
    wb.close()

    got_partial = drive_sync.read_investment_parameters(
        str(partial_excel), promote_fallback=False, state_file=str(state)
    )
    assert got_partial == (333000.0, 4321.5)
    assert drive_sync.read_investment_parameters(
        str(missing_excel), promote_fallback=False, state_file=str(tmp_path / "no_state.json")
    ) == (drive_sync.DEFAULT_APPETITE, drive_sync.DEFAULT_CASH)


def test_save_investment_settings_savepoint_error_not_masked_and_midwrite_rollback(tmp_path):
    """Verify savepoint errors are not masked and mid-write failures roll back cleanly."""
    db = setup_db(tmp_path / "savepoint.db", tmp_path / "backups")

    class FailingSavepointConn(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            if "SAVEPOINT " in sql and "ROLLBACK" not in sql and "RELEASE" not in sql:
                raise sqlite3.OperationalError("savepoint_init_failed")
            return super().execute(sql, parameters)

    bad_sp = sqlite3.connect(db, factory=FailingSavepointConn)
    try:
        with pytest.raises(sqlite3.OperationalError, match="savepoint_init_failed"):
            settings.save_investment_settings(100, 20, conn=bad_sp)
    finally:
        bad_sp.close()

    with sqlite3.connect(db) as caller:
        caller.execute("PRAGMA foreign_keys=ON")
        caller.execute("BEGIN")
        caller.execute("INSERT INTO stocks(curr_investment_amt) VALUES(99.5)")
        caller.execute(
            "CREATE TEMP TRIGGER fail_hist_insert AFTER INSERT ON investment_settings_history BEGIN SELECT RAISE(ABORT, 'mid_write_boom'); END;"
        )
        with pytest.raises(sqlite3.IntegrityError, match="mid_write_boom"):
            settings.save_investment_settings(100, 20, conn=caller)
        assert caller.in_transaction
        caller.commit()
    with sqlite3.connect(db) as check:
        assert check.execute("SELECT COUNT(*) FROM investment_settings_history").fetchone()[0] == 0
        assert check.execute("SELECT COUNT(*) FROM investment_settings").fetchone()[0] == 0
        assert check.execute("SELECT curr_investment_amt FROM stocks").fetchall() == [(99.5,)]

    owned_db = setup_db(tmp_path / "owned_rollback.db", tmp_path / "backups")
    with sqlite3.connect(owned_db) as seed:
        seed.execute(
            "CREATE TRIGGER fail_proj_insert BEFORE INSERT ON investment_settings BEGIN SELECT RAISE(ABORT, 'owned_mid_write_boom'); END;"
        )
    with pytest.raises(sqlite3.IntegrityError, match="owned_mid_write_boom"):
        settings.save_investment_settings(100, 20, db_path=owned_db)
    with sqlite3.connect(owned_db) as check:
        assert check.execute("SELECT COUNT(*) FROM investment_settings_history").fetchone()[0] == 0
        assert check.execute("SELECT COUNT(*) FROM investment_settings").fetchone()[0] == 0


def test_missing_settings_distinct_from_sqlite_error(tmp_path):
    """Verify missing settings behavior is distinct from SQLite operational errors."""
    db = setup_db(tmp_path / "empty.db", tmp_path / "backups")
    assert settings.get_current_investment_settings(db_path=db) is None
    with pytest.raises(settings.InvestmentSettingsNotFoundError):
        settings.get_remaining_investment_capacity(db_path=db)
    without_stocks = tmp_path / "no_stocks.db"
    schema.ensure_investment_settings_tables(db_path=str(without_stocks), backup_dir=str(tmp_path / "backups"))
    settings.save_investment_settings(1, 1, db_path=str(without_stocks))
    with pytest.raises(sqlite3.Error):
        settings.get_remaining_investment_capacity(db_path=str(without_stocks))


def test_projection_fk_rollback_and_append_only_triggers(tmp_path):
    """Verify projection foreign-key rollback and append-only database trigger enforcement."""
    db = setup_db(tmp_path / "projection.db", tmp_path / "backups")
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("BEGIN")
    conn.execute("INSERT INTO stocks(curr_investment_amt) VALUES(5)")
    settings.save_investment_settings(10, 2, conn=conn)
    assert conn.in_transaction
    conn.rollback()
    with sqlite3.connect(db) as check:
        assert check.execute("SELECT COUNT(*) FROM investment_settings_history").fetchone()[0] == 0
    settings.save_investment_settings(10, 2, db_path=db)
    with sqlite3.connect(db) as check:
        with pytest.raises(sqlite3.IntegrityError):
            check.execute("UPDATE investment_settings_history SET appetite_amt=20")
        with pytest.raises(sqlite3.IntegrityError):
            check.execute("DELETE FROM investment_settings_history")
        with pytest.raises(sqlite3.IntegrityError):
            check.execute("INSERT INTO investment_settings(id,source_history_id,appetite_amt,overinvestment_capacity_amt,effective_date,created_at,updated_at) SELECT 2,id,1,1,'2020-01-01',created_at,created_at FROM investment_settings_history")
    bad = sqlite3.connect(db)
    bad.execute("PRAGMA foreign_keys=OFF")
    bad.execute("BEGIN")
    with pytest.raises(RuntimeError):
        settings.save_investment_settings(20, 2, conn=bad)
    bad.rollback()
    bad.close()
    conn.close()


def test_backup_gate_both_entry_points_and_empty_database(tmp_path, monkeypatch):
    """Verify the migration backup gate runs across both schema entry points including empty databases."""
    for name, entry in [("run", schema.run_schema_migrations), ("ensure", schema.ensure_investment_settings_tables)]:
        db = make_db(tmp_path / f"{name}.db")
        backups = tmp_path / f"{name}_backup"
        entry(db_path=db, backup_dir=str(backups))
        assert list(backups.glob("*.bak"))
        with sqlite3.connect(next(backups.glob("*.bak"))) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    new_db = tmp_path / "new.db"
    new_backup = tmp_path / "empty_backup"
    schema.ensure_investment_settings_tables(db_path=str(new_db), backup_dir=str(new_backup))
    assert not new_backup.exists()


def test_failed_backup_aborts_before_ddl(tmp_path, monkeypatch):
    """Verify a failed pre-migration backup aborts before any DDL executes."""
    for entry in (schema.run_schema_migrations, schema.ensure_investment_settings_tables):
        db = make_db(tmp_path / f"fail_{entry.__name__}.db")
        before = sqlite3.connect(db).execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        monkeypatch.setattr(schema, "backup_database_before_migration", lambda *a, **kw: (_ for _ in ()).throw(OSError("backup denied")))
        with pytest.raises(OSError):
            entry(db_path=db, backup_dir=str(tmp_path / "backup_failure"))
        after = sqlite3.connect(db).execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        assert before == after
        monkeypatch.undo()


def test_db_path_consolidation_and_workbook_read_is_non_mutating(tmp_path, monkeypatch):
    """Verify DB path consolidation and that workbook reads are non-mutating."""
    from StockMan import drive_sync
    from Shared import globals as shared_globals
    expected = str(tmp_path / "central.db")
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", expected)
    assert drive_sync.shared_globals.STOCK_DB_PATH == expected
    original = tmp_path / "portfolio.xlsx"
    newer = tmp_path / "portfolio_auto_updated.xlsx"
    import openpyxl
    for path, appetite in ((original, 10), (newer, 20)):
        wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Portfolio"
        ws.cell(1, 1, "Current Appetite"); ws.cell(1, 2, appetite)
        ws.cell(2, 1, "Cash Available for Investment"); ws.cell(2, 2, 5)
        wb.save(path)
    newer.touch()
    newer_mtime = newer.stat().st_mtime
    got = drive_sync.read_investment_parameters(str(original), promote_fallback=False, state_file=str(tmp_path / "missing.json"))
    assert got == (20.0, 5.0) and original.exists() and newer.exists() and newer.stat().st_mtime == newer_mtime


def test_backup_target_resolution_memory_and_conflict(tmp_path):
    """Verify backup target resolution handles in-memory databases and path conflicts."""
    actual_db = tmp_path / "actual.db"
    other_db = make_db(tmp_path / "other.db")
    with sqlite3.connect(actual_db) as seed:
        seed.execute("CREATE TABLE stocks(id_stk INTEGER PRIMARY KEY, curr_investment_amt REAL)")
        seed.execute("INSERT INTO stocks VALUES(1, 500.0)")

    backups = tmp_path / "backups"
    with sqlite3.connect(actual_db) as conn:
        with pytest.raises(ValueError, match="Conflicting db_path"):
            schema.ensure_investment_settings_tables(conn=conn, db_path=str(other_db), backup_dir=str(backups))
        assert not backups.exists()
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='investment_settings'").fetchone() is None

        schema.ensure_investment_settings_tables(conn=conn, backup_dir=str(backups))
        bak_files = list(backups.glob("actual.db.*.bak"))
        assert len(bak_files) == 1
        with sqlite3.connect(bak_files[0]) as bak:
            assert bak.execute("SELECT curr_investment_amt FROM stocks WHERE id_stk=1").fetchone() == (500.0,)

        # Conflict check still rejects even after settings tables already exist.
        with pytest.raises(ValueError, match="Conflicting db_path"):
            schema.ensure_investment_settings_tables(conn=conn, db_path=str(other_db), backup_dir=str(backups))

    mem_backups = tmp_path / "mem_backups"
    with sqlite3.connect(":memory:") as mem:
        mem.execute("CREATE TABLE stocks(id_stk INTEGER PRIMARY KEY, curr_investment_amt REAL)")
        with pytest.raises(ValueError, match="Conflicting db_path"):
            schema.ensure_investment_settings_tables(conn=mem, db_path=str(other_db), backup_dir=str(mem_backups))
        mem.execute("PRAGMA foreign_keys=ON")
        mem.execute("BEGIN")
        mem.execute("INSERT INTO stocks VALUES(1, 250.0)")
        saved = settings.save_investment_settings(1000, 100, conn=mem, backup_dir=str(mem_backups))
        assert mem.in_transaction
        assert saved.appetite_amt == 1000
        assert settings.get_remaining_investment_capacity(conn=mem) == 850.0
        assert not mem_backups.exists()


def test_atomic_schema_creation_owned_and_caller_savepoint(tmp_path, monkeypatch):
    """Verify atomic schema creation works with both owned transactions and caller savepoints."""
    real_exec = schema._execute_sql_script

    def fail_mid_script(conn, script):
        conn.execute("CREATE TABLE IF NOT EXISTS investment_settings_history(id INTEGER PRIMARY KEY)")
        raise sqlite3.OperationalError("simulated ddl failure")

    # 1. Owned connection rolls back all DDL statements cleanly.
    owned_db = make_db(tmp_path / "owned_fail.db")
    monkeypatch.setattr(schema, "_execute_sql_script", fail_mid_script)
    with pytest.raises(sqlite3.OperationalError):
        schema.ensure_investment_settings_tables(db_path=owned_db, backup_dir=str(tmp_path / "owned_backups"))
    with sqlite3.connect(owned_db) as check:
        assert check.execute("SELECT name FROM sqlite_master WHERE name LIKE 'investment_settings%' OR name LIKE '%inv_settings%'").fetchall() == []

    # 2. Caller-supplied connection inside outer transaction uses savepoint and preserves caller work.
    mem = sqlite3.connect(":memory:")
    mem.execute("CREATE TABLE caller_work(val INTEGER)")
    mem.execute("BEGIN")
    mem.execute("INSERT INTO caller_work VALUES(42)")
    with pytest.raises(sqlite3.OperationalError):
        schema.ensure_investment_settings_tables(conn=mem)
    assert mem.in_transaction
    assert mem.execute("SELECT val FROM caller_work").fetchall() == [(42,)]
    assert mem.execute("SELECT name FROM sqlite_master WHERE name LIKE 'investment_settings%'").fetchall() == []
    mem.commit()
    assert mem.execute("SELECT val FROM caller_work").fetchall() == [(42,)]
    mem.close()

    # 3. Caller-supplied idle connection (no outer tx) leaves no partial schema on failure.
    idle_db = tmp_path / "idle.db"
    idle_conn = sqlite3.connect(idle_db)
    with pytest.raises(sqlite3.OperationalError):
        schema.ensure_investment_settings_tables(conn=idle_conn)
    assert not idle_conn.in_transaction
    assert idle_conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'investment_settings%'").fetchall() == []
    idle_conn.close()

    monkeypatch.setattr(schema, "_execute_sql_script", real_exec)


def test_dialog_window_stack_cleanup(monkeypatch):
    """Verify modal dialog helpers clean up window manager stack entries on close or error."""
    import tkinter as tk
    from StockMan import drive_sync
    from Shared import window_manager

    def iter_widgets(container):
        for child in container.winfo_children():
            yield child
            yield from iter_widgets(child)

    root: tk.Tk | None = None
    saved_stack: list | None = None
    scheduled_callbacks: list[tuple[tk.Misc, str]] = []
    orig_after = tk.Misc.after
    orig_after_idle = tk.Misc.after_idle
    orig_push = window_manager.push_window
    orig_pop = window_manager.pop_window
    orig_grab_release = tk.Toplevel.grab_release
    orig_destroy = tk.Toplevel.destroy
    orig_wait_window = tk.Toplevel.wait_window

    def _tracked_after(self, ms, func=None, *args):
        cb_id = orig_after(self, ms, func, *args)
        if func is not None and cb_id:
            scheduled_callbacks.append((self, cb_id))
        return cb_id

    def _tracked_after_idle(self, func, *args):
        cb_id = orig_after_idle(self, func, *args)
        if cb_id:
            scheduled_callbacks.append((self, cb_id))
        return cb_id

    try:
        monkeypatch.setattr(tk.Misc, "after", _tracked_after)
        monkeypatch.setattr(tk.Misc, "after_idle", _tracked_after_idle)

        try:
            root = tk.Tk()
        except tk.TclError:
            pytest.skip("Tkinter not available")

        root.withdraw()
        saved_stack = list(window_manager._window_stack)
        sentinel = ("sentinel_window", root)
        window_manager._window_stack.clear()
        window_manager._window_stack.append(sentinel)

        pop_calls = []
        grabs = []
        destroys = []

        def spy_grab_release(self):
            grabs.append(self)
            return orig_grab_release(self)

        def spy_destroy(self):
            destroys.append(self)
            return orig_destroy(self)

        # Case A: push_window fails -> pop_window must NOT be called; grab_release & destroy still run.
        monkeypatch.setattr(window_manager, "push_window", lambda win, parent: (_ for _ in ()).throw(RuntimeError("push failed")))
        monkeypatch.setattr(window_manager, "pop_window", lambda: pop_calls.append(True))
        monkeypatch.setattr(tk.Toplevel, "grab_release", spy_grab_release)
        monkeypatch.setattr(tk.Toplevel, "destroy", spy_destroy)

        def cancel_on_wait(self):
            for widget in iter_widgets(self):
                if isinstance(widget, tk.Button) and widget.cget("text") == "Cancel":
                    widget.invoke()
                    return

        monkeypatch.setattr(tk.Toplevel, "wait_window", cancel_on_wait)

        assert drive_sync.prompt_initial_investment_settings_dialog(parent=root, default_appetite=500.0) is None
        assert drive_sync.prompt_startup_cash_dialog(parent=root, default_cash=100.0) is None
        assert pop_calls == []
        assert len(grabs) == 2 and len(destroys) == 2
        assert window_manager._window_stack == [sentinel]

        # Case B: push_window succeeds, pop_window raises -> confirm still returns value and dialog is torn down.
        monkeypatch.setattr(window_manager, "push_window", orig_push)
        pop_attempts = []
        grabs.clear()
        destroys.clear()

        def failing_pop():
            pop_attempts.append(True)
            raise RuntimeError("pop failed")

        monkeypatch.setattr(window_manager, "pop_window", failing_pop)

        def confirm_on_wait(self):
            entries = [w for w in iter_widgets(self) if isinstance(w, tk.Entry)]
            if len(entries) == 2:
                entries[1].delete(0, tk.END)
                entries[1].insert(0, "2500")
            else:
                entries[0].delete(0, tk.END)
                entries[0].insert(0, "750")
            for w in iter_widgets(self):
                if isinstance(w, tk.Button) and w.cget("text") in ("Save Settings", "Save Cash"):
                    w.invoke()
                    return

        monkeypatch.setattr(tk.Toplevel, "wait_window", confirm_on_wait)

        init_res = drive_sync.prompt_initial_investment_settings_dialog(parent=root, default_appetite=1000.0, effective_date="2026-11-29")
        cash_res = drive_sync.prompt_startup_cash_dialog(parent=root, default_cash=100.0)
        assert init_res == (1000.0, 2500.0, "2026-11-29")
        assert cash_res == 750.0
        assert len(pop_attempts) == 2 and len(grabs) == 2 and len(destroys) == 2

        # Case C: normal push/pop round-trip with Cancel / Escape binding restores stack and grab cleanly.
        window_manager._window_stack.clear()
        window_manager._window_stack.append(sentinel)
        monkeypatch.setattr(window_manager, "pop_window", orig_pop)
        stack_depths_in_modal = []

        def cancel_roundtrip_on_wait(self):
            stack_depths_in_modal.append(len(window_manager._window_stack))
            assert self.bind("<Escape>")
            for widget in iter_widgets(self):
                if isinstance(widget, tk.Button) and widget.cget("text") == "Cancel":
                    widget.invoke()
                    return

        monkeypatch.setattr(tk.Toplevel, "wait_window", cancel_roundtrip_on_wait)
        assert drive_sync.prompt_initial_investment_settings_dialog(parent=root, default_appetite=500.0) is None
        assert drive_sync.prompt_startup_cash_dialog(parent=root, default_cash=100.0) is None
        assert stack_depths_in_modal == [2, 2]
        assert window_manager._window_stack == [sentinel]
    finally:
        tk.Misc.after = orig_after
        tk.Misc.after_idle = orig_after_idle
        tk.Toplevel.grab_release = orig_grab_release
        tk.Toplevel.destroy = orig_destroy
        tk.Toplevel.wait_window = orig_wait_window
        window_manager.push_window = orig_push
        window_manager.pop_window = orig_pop

        if root is not None:
            for widget, cb_id in reversed(scheduled_callbacks):
                try:
                    if widget.winfo_exists():
                        widget.after_cancel(cb_id)
                except (tk.TclError, RuntimeError, AttributeError):
                    pass
            try:
                if root.winfo_exists():
                    for cb_id in root.tk.call("after", "info"):
                        try:
                            root.after_cancel(cb_id)
                        except (tk.TclError, RuntimeError):
                            pass
            except (tk.TclError, RuntimeError):
                pass

            _destroy_tk_children_recursive(root)

            try:
                if root.winfo_exists():
                    for cb_id in root.tk.call("after", "info"):
                        try:
                            root.after_cancel(cb_id)
                        except (tk.TclError, RuntimeError):
                            pass
            except (tk.TclError, RuntimeError):
                pass

            try:
                if root.winfo_exists():
                    root.grab_release()
            except (tk.TclError, RuntimeError):
                pass
            try:
                if root.winfo_exists():
                    root.destroy()
            except (tk.TclError, RuntimeError):
                pass

        if saved_stack is not None:
            window_manager._window_stack[:] = saved_stack


def test_sql_check_rejects_impossible_calendar_dates_in_both_tables(tmp_path):
    """Verify SQL CHECK constraints reject impossible calendar dates in both settings tables."""
    db = setup_db(tmp_path / "calendar_sql.db", tmp_path / "backups")
    ts_ok = "2024-02-29T10:15:30.123456+05:30"
    with sqlite3.connect(db) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        # Valid leap-year date accepted in both tables.
        conn.execute(
            "INSERT INTO investment_settings_history(appetite_amt,overinvestment_capacity_amt,effective_date,created_at,is_backdated,change_reason,source) VALUES(100,20,'2024-02-29',?,0,'','user')",
            (ts_ok,),
        )
        hid = conn.execute("SELECT id FROM investment_settings_history").fetchone()[0]
        conn.execute(
            "INSERT INTO investment_settings(id,source_history_id,appetite_amt,overinvestment_capacity_amt,effective_date,created_at,updated_at) VALUES(1,?,100,20,'2000-02-29',?,?)",
            (hid, ts_ok, ts_ok),
        )

        invalid_dates = ["2026-02-29", "1900-02-29", "2026-02-30", "2026-04-31", "2026-13-01", "0000-01-01"]
        for bad_date in invalid_dates:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO investment_settings_history(appetite_amt,overinvestment_capacity_amt,effective_date,created_at,is_backdated,change_reason,source) VALUES(100,20,?,?,0,'','user')",
                    (bad_date, ts_ok),
                )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "UPDATE investment_settings SET effective_date=? WHERE id=1",
                    (bad_date,),
                )

        bad_timestamps = [
            "2026-02-30T10:00:00.000000+05:30",
            "2026-04-31T10:00:00.000000+05:30",
            "2026-11-29T10:00:00.000000+05:60",
        ]
        for bad_ts in bad_timestamps:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO investment_settings_history(appetite_amt,overinvestment_capacity_amt,effective_date,created_at,is_backdated,change_reason,source) VALUES(100,20,'2024-02-29',?,0,'','user')",
                    (bad_ts,),
                )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("UPDATE investment_settings SET created_at=? WHERE id=1", (bad_ts,))
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("UPDATE investment_settings SET updated_at=? WHERE id=1", (bad_ts,))


@pytest.mark.parametrize("bad_db_path", ["", "   ", "\t "])
def test_empty_and_whitespace_db_path_rejected_before_schema_or_connect(tmp_path, monkeypatch, bad_db_path):
    """Verify empty or whitespace database paths fail validation before connecting or running schema DDL."""
    from Shared import globals as shared_globals

    cwd_dir = tmp_path / "cwd_sandbox"
    cwd_dir.mkdir()
    monkeypatch.chdir(cwd_dir)

    sentinel_db = setup_db(tmp_path / "sentinel_default.db", tmp_path / "backups")
    settings.save_investment_settings(777, 88, db_path=sentinel_db)
    sentinel_bytes_before = Path(sentinel_db).read_bytes()
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", sentinel_db)
    monkeypatch.setattr(schema, "STOCK_DB_PATH", sentinel_db)

    ensure_calls = []
    connect_calls = []
    orig_connect = sqlite3.connect

    def spy_ensure(*args, **kwargs):
        ensure_calls.append((args, kwargs))
        raise AssertionError("ensure_investment_settings_tables should not be invoked")

    def spy_connect(*args, **kwargs):
        connect_calls.append((args, kwargs))
        return orig_connect(*args, **kwargs)

    monkeypatch.setattr(settings, "ensure_investment_settings_tables", spy_ensure)
    monkeypatch.setattr(sqlite3, "connect", spy_connect)

    missing_xlsx = str(tmp_path / "missing.xlsx")
    missing_state = str(tmp_path / "missing.json")

    with pytest.raises(settings.InvestmentSettingsValidationError, match="db_path"):
        settings.get_current_investment_settings(db_path=bad_db_path)
    with pytest.raises(settings.InvestmentSettingsValidationError, match="db_path"):
        settings.get_investment_settings_as_of("2020-01-01", db_path=bad_db_path)
    with pytest.raises(settings.InvestmentSettingsValidationError, match="db_path"):
        settings.save_investment_settings(100, 20, db_path=bad_db_path)
    with pytest.raises(settings.InvestmentSettingsValidationError, match="db_path"):
        settings.get_remaining_investment_capacity(db_path=bad_db_path)
    with pytest.raises(settings.InvestmentSettingsValidationError, match="db_path"):
        settings.get_investment_position(
            db_path=bad_db_path, excel_path=missing_xlsx, state_file=missing_state
        )

    assert ensure_calls == []
    assert connect_calls == []
    assert list(cwd_dir.iterdir()) == []
    assert Path(sentinel_db).read_bytes() == sentinel_bytes_before


def test_db_path_positive_controls_and_conn_empty_path_rejected(tmp_path, monkeypatch):
    """Verify valid DB path controls succeed while empty connection paths are rejected."""
    from Shared import globals as shared_globals

    # 1. db_path=None continues to resolve to the configured temporary default path.
    default_db = make_db(tmp_path / "default_ctrl.db")
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", default_db)
    monkeypatch.setattr(schema, "STOCK_DB_PATH", default_db)
    saved_default = settings.save_investment_settings(1000, 250, db_path=None)
    assert saved_default.appetite_amt == 1000.0
    assert settings.get_current_investment_settings(db_path=None).overinvestment_capacity_amt == 250.0
    assert settings.get_investment_settings_as_of(date.today(), db_path=None).appetite_amt == 1000.0
    assert settings.get_remaining_investment_capacity(db_path=None) == 1250.0
    pos_default = settings.get_investment_position(
        db_path=None,
        excel_path=str(tmp_path / "missing.xlsx"),
        state_file=str(tmp_path / "missing.json"),
    )
    assert pos_default.settings.appetite_amt == 1000.0 and pos_default.remaining_capacity_amt == 1250.0

    # 2. Valid explicit temporary database path (str and Path) works normally.
    explicit_db = tmp_path / "explicit_ctrl.db"
    make_db(explicit_db)
    saved_explicit = settings.save_investment_settings(2000, 300, db_path=explicit_db)
    assert saved_explicit.appetite_amt == 2000.0
    assert settings.get_current_investment_settings(db_path=str(explicit_db)).appetite_amt == 2000.0
    assert settings.get_remaining_investment_capacity(db_path=str(explicit_db)) == 2300.0

    # 3. Caller-supplied SQLite connection with db_path=None works inside outer transaction.
    conn_db = setup_db(tmp_path / "caller_ctrl.db", tmp_path / "backups")
    with sqlite3.connect(conn_db) as caller:
        caller.execute("PRAGMA foreign_keys=ON")
        caller.execute("BEGIN")
        saved_conn = settings.save_investment_settings(3000, 400, conn=caller, db_path=None)
        assert caller.in_transaction
        assert saved_conn.appetite_amt == 3000.0
        assert settings.get_current_investment_settings(conn=caller, db_path=None).appetite_amt == 3000.0
        assert settings.get_remaining_investment_capacity(conn=caller, db_path=None) == 3400.0

        # 4. Caller-supplied connection combined with empty explicit db_path is rejected before schema init.
        ensure_calls = []
        monkeypatch.setattr(
            settings,
            "ensure_investment_settings_tables",
            lambda *a, **kw: ensure_calls.append((a, kw)),
        )
        for bad_path in ("", "   "):
            with pytest.raises(settings.InvestmentSettingsValidationError, match="db_path"):
                settings.get_current_investment_settings(conn=caller, db_path=bad_path)
            with pytest.raises(settings.InvestmentSettingsValidationError, match="db_path"):
                settings.get_investment_settings_as_of("2020-01-01", conn=caller, db_path=bad_path)
            with pytest.raises(settings.InvestmentSettingsValidationError, match="db_path"):
                settings.save_investment_settings(10, 5, conn=caller, db_path=bad_path)
            with pytest.raises(settings.InvestmentSettingsValidationError, match="db_path"):
                settings.get_remaining_investment_capacity(conn=caller, db_path=bad_path)
            with pytest.raises(settings.InvestmentSettingsValidationError, match="db_path"):
                settings.get_investment_position(
                    conn=caller,
                    db_path=bad_path,
                    excel_path=str(tmp_path / "missing.xlsx"),
                    state_file=str(tmp_path / "missing.json"),
                )
        assert ensure_calls == []
        caller.commit()


def test_create_stockman_database_fresh_includes_investment_settings_schema(tmp_path, monkeypatch):
    """Verify fresh StockMan database creation includes the investment settings schema."""
    from Shared import globals as shared_globals

    fresh_db = tmp_path / "fresh_stockman.db"
    backups = tmp_path / "fresh_backups"
    monkeypatch.setattr(schema, "STOCK_DB_PATH", str(fresh_db))
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", str(fresh_db))
    monkeypatch.setattr(schema, "DEFAULT_BACKUP_DIR", str(backups))

    ok, msg = schema.create_stockman_database(None)
    assert ok is True, msg
    assert fresh_db.exists()
    assert not backups.exists()

    with sqlite3.connect(fresh_db) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        views = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='view'")}
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        triggers = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}

    assert {
        "investment_settings",
        "investment_settings_history",
        "contracts",
        "stocks",
        "transactions",
        "dividends",
        "advice_log",
    }.issubset(tables)
    assert "view_gross_summary" in views
    assert "idx_inv_settings_hist_effective" in indexes
    assert {"trg_inv_settings_hist_no_update", "trg_inv_settings_hist_no_delete"}.issubset(triggers)

    gate_calls = []
    ddl_calls = []
    monkeypatch.setattr(schema, "_ensure_backup_gate_before_ddl", lambda *a, **kw: gate_calls.append((a, kw)))
    monkeypatch.setattr(schema, "_execute_sql_script", lambda *a, **kw: ddl_calls.append((a, kw)))

    assert settings.get_current_investment_settings() is None
    saved = settings.save_investment_settings(1000, 200)
    assert (saved.appetite_amt, saved.overinvestment_capacity_amt) == (1000.0, 200.0)
    assert gate_calls == []
    assert ddl_calls == []
    assert not backups.exists()


def test_create_stockman_database_failure_and_existing_migration_gate(tmp_path, monkeypatch):
    """Verify database creation error handling and existing-DB migration gating."""
    from Shared import globals as shared_globals

    # 1. Fresh-DB failure during Investment Settings DDL must fail cleanly and leave no partial DB.
    fail_db = tmp_path / "fresh_fail.db"
    monkeypatch.setattr(schema, "STOCK_DB_PATH", str(fail_db))
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", str(fail_db))

    real_exec_script = schema._execute_sql_script

    def boom_script(conn, script):
        raise sqlite3.OperationalError("simulated_settings_ddl_fail")

    monkeypatch.setattr(schema, "_execute_sql_script", boom_script)
    ok_fail, msg_fail = schema.create_stockman_database(None)
    assert ok_fail is False
    assert "simulated_settings_ddl_fail" in msg_fail
    assert not fail_db.exists()

    # 2. Existing-DB workflow continues delegating to run_schema_migrations() and backup gate.
    monkeypatch.setattr(schema, "_execute_sql_script", real_exec_script)
    existing_db = make_db(tmp_path / "existing_legacy.db")
    backups = tmp_path / "existing_backups"
    monkeypatch.setattr(schema, "STOCK_DB_PATH", existing_db)
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", existing_db)
    monkeypatch.setattr(schema, "DEFAULT_BACKUP_DIR", str(backups))

    mig_calls = []
    real_mig = schema.run_schema_migrations

    def spy_mig(*args, **kwargs):
        mig_calls.append((args, kwargs))
        return real_mig(*args, **kwargs)

    monkeypatch.setattr(schema, "run_schema_migrations", spy_mig)
    ok_existing, msg_existing = schema.create_stockman_database(None)
    assert ok_existing is True, msg_existing
    assert len(mig_calls) == 1
    assert len(list(backups.glob("existing_legacy.db.*.bak"))) == 1
    assert settings.get_current_investment_settings(db_path=existing_db) is None


def test_parse_investment_parameter_finite_and_overflow_handling():
    """Verify investment parameter parsing rejects non-finite values and handles numeric overflow."""
    from StockMan import drive_sync

    assert drive_sync.parse_investment_parameter("50000") == 50000.0
    assert drive_sync.parse_investment_parameter("₹ 1,25,000.50") == 125000.5
    assert drive_sync.parse_investment_parameter("0") == 0.0
    assert drive_sync.parse_investment_parameter("1" + "0" * 20) == 1e20
    assert drive_sync.parse_investment_parameter("-50,000.75", allow_negative=True) == -50000.75
    assert drive_sync.parse_investment_parameter("(₹ 1,200.50)", allow_negative=True) == -1200.5
    assert drive_sync.parse_investment_parameter("-50000", allow_negative=False) is None
    assert drive_sync.parse_investment_parameter("(50,000)", allow_negative=False) is None

    assert drive_sync.parse_investment_parameter("9" * 400) is None
    assert drive_sync.parse_investment_parameter("9" * 400, allow_negative=True) is None
    assert drive_sync.parse_investment_parameter("-" + "9" * 400, allow_negative=True) is None
    for bad in ("NaN", "nan", "Inf", "-Inf", "Infinity", "", "   ", "abc", "--100"):
        assert drive_sync.parse_investment_parameter(bad, allow_negative=True) is None


@pytest.mark.parametrize(
    "bad_cash_json",
    [
        "NaN",
        "Infinity",
        "-Infinity",
        f'"{"9" * 400}"',
        "true",
        "false",
        "1" + "0" * 400,
    ],
)
def test_read_investment_parameters_rejects_non_finite_and_boolean_values(tmp_path, bad_cash_json):
    """Verify reading investment parameters rejects boolean and non-finite JSON values."""
    from StockMan import drive_sync
    import openpyxl

    missing_excel = tmp_path / "missing.xlsx"
    state = tmp_path / "state.json"
    state_payload = f'{{"appetite": 222000, "cash": {bad_cash_json}}}'
    state.write_text(state_payload, encoding="utf-8")

    got_missing = drive_sync.read_investment_parameters(
        str(missing_excel), promote_fallback=False, state_file=str(state)
    )
    assert got_missing == (222000.0, drive_sync.DEFAULT_CASH)
    assert state.read_text(encoding="utf-8") == state_payload

    partial_excel = tmp_path / "partial.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Portfolio"
    ws.cell(1, 1, "Current Appetite")
    ws.cell(1, 2, 333000.0)
    ws.cell(2, 1, "Cash Available for Investment")
    ws.cell(2, 2, None)
    wb.save(partial_excel)
    wb.close()
    excel_mtime_before = partial_excel.stat().st_mtime_ns

    got_partial = drive_sync.read_investment_parameters(
        str(partial_excel), promote_fallback=False, state_file=str(state)
    )
    assert got_partial == (333000.0, drive_sync.DEFAULT_CASH)
    assert partial_excel.stat().st_mtime_ns == excel_mtime_before
    assert state.read_text(encoding="utf-8") == state_payload

    # Non-finite Excel cash falls back to valid JSON cash; negative finite cash is preserved.
    bad_excel = tmp_path / "bad_excel_cash.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "Portfolio"
    ws2.cell(1, 1, "Current Appetite")
    ws2.cell(1, 2, 333000.0)
    ws2.cell(2, 1, "Cash Available for Investment")
    ws2.cell(2, 2, "9" * 400)
    wb2.save(bad_excel)
    wb2.close()
    state.write_text('{"appetite": 222000, "cash": -250.75}', encoding="utf-8")
    assert drive_sync.read_investment_parameters(
        str(bad_excel), promote_fallback=False, state_file=str(state)
    ) == (333000.0, -250.75)


def test_get_investment_position_defensive_non_finite_and_cash_bounds(tmp_path, monkeypatch):
    """Verify `get_investment_position` defensively rejects non-finite values and enforces cash bounds."""
    from StockMan import drive_sync

    db = setup_db(tmp_path / "pos_bounds.db", tmp_path / "backups")
    settings.save_investment_settings(400, 100, db_path=db)
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO stocks(curr_investment_amt) VALUES(100.0)")
    # M = 500.0, P = 100.0 -> R = 400.0

    # Defensive rejection if read_investment_parameters returns non-finite/bool/None.
    for bad_cash in (float("nan"), float("inf"), float("-inf"), True, None):
        with monkeypatch.context() as m:
            m.setattr(
                drive_sync,
                "read_investment_parameters",
                lambda *a, _c=bad_cash, **kw: (400.0, _c),
            )
            with pytest.raises(settings.InvestmentSettingsValidationError, match="available_cash_amt"):
                settings.get_investment_position(db_path=db)

    state = tmp_path / "state.json"
    missing_excel = str(tmp_path / "missing.xlsx")

    # 1. Cash < positive remaining capacity (and rounded to 2 decimals before min/return).
    state.write_text('{"cash": 150.256}', encoding="utf-8")
    pos_lt = settings.get_investment_position(db_path=db, excel_path=missing_excel, state_file=str(state))
    assert pos_lt.available_cash_amt == 150.26
    assert pos_lt.remaining_capacity_amt == 400.0
    assert pos_lt.max_buy_allocation_amt == 150.26

    # 2. Cash > positive remaining capacity.
    state.write_text('{"cash": 1000.0}', encoding="utf-8")
    pos_gt = settings.get_investment_position(db_path=db, excel_path=missing_excel, state_file=str(state))
    assert pos_gt.available_cash_amt == 1000.0
    assert pos_gt.remaining_capacity_amt == 400.0
    assert pos_gt.max_buy_allocation_amt == 400.0

    # 3. Zero cash.
    state.write_text('{"cash": 0.0}', encoding="utf-8")
    pos_zero_cash = settings.get_investment_position(db_path=db, excel_path=missing_excel, state_file=str(state))
    assert pos_zero_cash.available_cash_amt == 0.0
    assert pos_zero_cash.max_buy_allocation_amt == 0.0

    # 4. Negative cash: available_cash_amt preserved; BUY allocation clamped to 0.
    state.write_text('{"cash": -250.75}', encoding="utf-8")
    pos_neg_cash = settings.get_investment_position(db_path=db, excel_path=missing_excel, state_file=str(state))
    assert pos_neg_cash.available_cash_amt == -250.75
    assert pos_neg_cash.remaining_capacity_amt == 400.0
    assert pos_neg_cash.max_buy_allocation_amt == 0.0

    # 5. Zero remaining capacity (M = 100, P = 100 -> R = 0.0).
    settings.save_investment_settings(100, 0, db_path=db)
    state.write_text('{"cash": 500.0}', encoding="utf-8")
    pos_zero_r = settings.get_investment_position(db_path=db, excel_path=missing_excel, state_file=str(state))
    assert pos_zero_r.available_cash_amt == 500.0
    assert pos_zero_r.remaining_capacity_amt == 0.0
    assert pos_zero_r.max_buy_allocation_amt == 0.0

    # 6. Negative remaining capacity (M = 50, P = 100 -> R = -50.0).
    settings.save_investment_settings(50, 0, db_path=db)
    pos_neg_r = settings.get_investment_position(db_path=db, excel_path=missing_excel, state_file=str(state))
    assert pos_neg_r.available_cash_amt == 500.0
    assert pos_neg_r.remaining_capacity_amt == -50.0
    assert pos_neg_r.max_buy_allocation_amt == 0.0


def test_validation_exception_hierarchy_mapping_and_chaining(tmp_path):
    """Verify investment validation exception hierarchy, mapping, and cause chaining."""
    from StockMan import validation_utils

    assert issubclass(settings.InvestmentSettingsValidationError, validation_utils.ValidationError)
    assert issubclass(settings.InvestmentSettingsValidationError, ValueError)
    assert settings.InvestmentSettingsValidationError.__bases__ == (validation_utils.ValidationError,)

    db = setup_db(tmp_path / "exc_hierarchy.db", tmp_path / "backups")

    # Actual validation failure is caught by ValidationError, ValueError, and maps cleanly without generic fallback.
    caught_via_base = None
    try:
        settings.save_investment_settings(
            100, 20, effective_date="2020-02-30", reason="audit", db_path=db
        )
    except validation_utils.ValidationError as exc:
        caught_via_base = exc

    assert isinstance(caught_via_base, settings.InvestmentSettingsValidationError)
    assert isinstance(caught_via_base, ValueError)
    assert isinstance(caught_via_base.__cause__, ValueError)
    mapped = validation_utils.map_validation_exception(caught_via_base)
    assert mapped == str(caught_via_base)
    assert "effective_date" in mapped and "2020-02-30" in mapped
    assert mapped != "Invalid input. Please check your entries and try again."

    # Also verify except ValueError catches InvestmentSettingsValidationError and numeric chaining is preserved.
    with pytest.raises(ValueError) as val_exc:
        settings.save_investment_settings("not_a_number", 20, db_path=db)
    assert isinstance(val_exc.value, settings.InvestmentSettingsValidationError)
    assert isinstance(val_exc.value, validation_utils.ValidationError)
    assert isinstance(val_exc.value.__cause__, ValueError)
    assert validation_utils.map_validation_exception(val_exc.value) == str(val_exc.value)


def test_drive_sync_dynamic_stock_db_path_resolution_f11b(tmp_path, monkeypatch):
    """Verify `drive_sync` resolves dynamic `STOCK_DB_PATH` updates at runtime."""
    from Shared import globals as shared_globals
    from StockMan import drive_sync
    import openpyxl

    def _seed_db(path, stk_code, appetite_val):
        db = make_full_stockman_db(path, monkeypatch)
        conn = sqlite3.connect(db)
        try:
            conn.execute(
                """
                INSERT INTO stocks(
                    stk_code, isin, company_name, short_name, ticker,
                    curr_avg_price, buy_qty, sell_qty, total_investment_amt
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    stk_code,
                    f"INE{stk_code[:6]:0<6}010",
                    f"{stk_code} Test Ltd",
                    stk_code,
                    stk_code,
                    100.0,
                    1,
                    0,
                    100.0,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        settings.save_investment_settings(appetite_val, 50.0, db_path=db)
        return db

    stale_db = _seed_db(tmp_path / "stale_decoy.db", "STALE", 999999.0)
    canon_db = _seed_db(tmp_path / "canonical.db", "CANON", 450000.0)
    explicit_db = _seed_db(tmp_path / "explicit.db", "EXPLICIT", 777000.0)

    monkeypatch.setattr(drive_sync, "fetch_multiple_cmp", lambda tickers: {})
    monkeypatch.setattr(drive_sync, "STOCK_DB_PATH", stale_db)
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", canon_db)

    out1 = tmp_path / "out_canon.xlsx"
    _, _, seq1 = drive_sync._read_investment_parameters_with_seq(str(out1))
    drive_sync.update_portfolio_excel(excel_path=str(out1), cash_available=2500.0, expected_seq=seq1)
    assert drive_sync.read_investment_parameters(str(out1), promote_fallback=False) == (450000.0, 2500.0)
    wb = openpyxl.load_workbook(out1, data_only=True)
    assert wb["Portfolio"].cell(4, 2).value == "CANON"
    wb.close()

    new_cash, app, _ = drive_sync.adjust_cash_for_trades(
        [{"trade_type_trd": "BUY", "net_amt_trd": 500.0}],
        excel_path=str(out1),
        trigger_drive_upload=False,
    )
    assert (new_cash, app) == (2000.0, 450000.0)
    assert drive_sync.read_investment_parameters(str(out1), promote_fallback=False) == (450000.0, 2000.0)

    # Verify runtime default resolution (unpatched None default) reflects post-import shared_globals changes.
    with monkeypatch.context() as m:
        m.setattr(drive_sync.build_portfolio_dataframe, "__defaults__", (None,))
        df_canon = drive_sync.build_portfolio_dataframe()
        assert list(df_canon["stk_code"]) == ["CANON"]
        m.setattr(shared_globals, "STOCK_DB_PATH", explicit_db)
        df_explicit = drive_sync.build_portfolio_dataframe()
        assert list(df_explicit["stk_code"]) == ["EXPLICIT"]

    # Explicit db_path takes precedence over shared_globals.STOCK_DB_PATH.
    out2 = tmp_path / "out_explicit.xlsx"
    _, _, seq2 = drive_sync._read_investment_parameters_with_seq(str(out2))
    drive_sync.update_portfolio_excel(
        excel_path=str(out2),
        cash_available=100.0,
        db_path=explicit_db,
        expected_seq=seq2,
    )
    assert drive_sync.read_investment_parameters(str(out2), promote_fallback=False) == (777000.0, 100.0)
    assert list(drive_sync.build_portfolio_dataframe(db_path=explicit_db)["stk_code"]) == ["EXPLICIT"]


def test_adjust_cash_and_update_available_cash_propagates_db_path_and_zero_appetite_f11d(tmp_path, monkeypatch):
    """Verify `adjust_cash` and `update_available_cash` propagate custom `db_path` and zero appetite values."""
    from Shared import globals as shared_globals
    from StockMan import drive_sync
    import openpyxl

    global_db = make_full_stockman_db(tmp_path / "global_prod.db", monkeypatch)
    settings.save_investment_settings(888000.0, 100.0, db_path=global_db)
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", global_db)
    monkeypatch.setattr(drive_sync, "STOCK_DB_PATH", global_db)
    monkeypatch.setattr(drive_sync, "fetch_multiple_cmp", lambda tickers: {})

    zero_db = make_full_stockman_db(tmp_path / "zero_appetite.db", monkeypatch)
    settings.save_investment_settings(0.0, 500.0, db_path=zero_db)

    pos_db = make_full_stockman_db(tmp_path / "pos_appetite.db", monkeypatch)
    settings.save_investment_settings(345000.0, 50.0, db_path=pos_db)

    unconfigured_db = make_full_stockman_db(
        tmp_path / "unconfigured.db", monkeypatch
    )

    # 1. Zero appetite is preserved as 0.0 (not coerced to DEFAULT_APPETITE) when Excel is absent.
    missing_zero_xlsx = tmp_path / "missing_zero.xlsx"
    _, _, seq_zero = drive_sync._read_investment_parameters_with_seq(str(missing_zero_xlsx))
    assert (
        drive_sync.update_available_cash_in_excel(
            new_cash=1234.5,
            current_appetite=None,
            excel_path=str(missing_zero_xlsx),
            db_path=zero_db,
            expected_seq=seq_zero,
        )
        is True
    )
    assert drive_sync.read_investment_parameters(str(missing_zero_xlsx), promote_fallback=False) == (0.0, 1234.5)

    # 2. None appetite with unconfigured DB still invokes DEFAULT_APPETITE.
    missing_default_xlsx = tmp_path / "missing_default.xlsx"
    _, _, seq_def = drive_sync._read_investment_parameters_with_seq(str(missing_default_xlsx))
    assert (
        drive_sync.update_available_cash_in_excel(
            new_cash=500.0,
            current_appetite=None,
            excel_path=str(missing_default_xlsx),
            db_path=unconfigured_db,
            expected_seq=seq_def,
        )
        is True
    )
    assert drive_sync.read_investment_parameters(str(missing_default_xlsx), promote_fallback=False) == (
        drive_sync.DEFAULT_APPETITE,
        500.0,
    )

    # 3. adjust_cash_for_trades uses single export_portfolio_workbook path (O-01 D6) and forwards db_path + expected_seq.
    trade_xlsx = tmp_path / "trade.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Portfolio"
    ws.cell(1, 1, "Current Appetite")
    ws.cell(1, 2, 99999.0)
    ws.cell(2, 1, "Cash Available for Investment")
    ws.cell(2, 2, 5000.0)
    wb.save(trade_xlsx)
    wb.close()

    forwarded_db_paths = []
    forwarded_seqs = []
    fast_update_calls = []
    orig_export = drive_sync.export_portfolio_workbook
    orig_fast_update = drive_sync.update_available_cash_in_excel

    def spy_export(*args, **kwargs):
        forwarded_db_paths.append(kwargs.get("db_path"))
        forwarded_seqs.append(kwargs.get("expected_seq"))
        return orig_export(*args, **kwargs)

    def spy_fast_update(*args, **kwargs):
        fast_update_calls.append((args, kwargs))
        return orig_fast_update(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(drive_sync, "export_portfolio_workbook", spy_export)
        m.setattr(drive_sync, "update_available_cash_in_excel", spy_fast_update)
        c1, a1, _ = drive_sync.adjust_cash_for_trades(
            [{"trade_type_trd": "BUY", "net_amt_trd": 1000.0}],
            excel_path=str(trade_xlsx),
            db_path=zero_db,
            trigger_drive_upload=False,
        )
        assert (c1, a1) == (4000.0, 0.0)
        assert drive_sync.read_investment_parameters(str(trade_xlsx), promote_fallback=False) == (0.0, 4000.0)

        c2, a2, _ = drive_sync.adjust_cash_for_trades(
            [{"trade_type_trd": "BUY", "net_amt_trd": 1000.0}],
            excel_path=str(trade_xlsx),
            db_path=pos_db,
            trigger_drive_upload=False,
        )
        assert (c2, a2) == (3000.0, 345000.0)
        assert drive_sync.read_investment_parameters(str(trade_xlsx), promote_fallback=False) == (345000.0, 3000.0)

    assert fast_update_calls == []
    assert forwarded_db_paths == [zero_db, pos_db]
    assert len(forwarded_seqs) == 2
    assert all(isinstance(s, int) and not isinstance(s, bool) and s >= 0 for s in forwarded_seqs)
    assert forwarded_seqs[1] > forwarded_seqs[0]

    # 4. Omitting db_path continues using canonical shared_globals.STOCK_DB_PATH.
    _, _, seq_trade = drive_sync._read_investment_parameters_with_seq(str(trade_xlsx))
    assert (
        drive_sync.update_available_cash_in_excel(
            new_cash=7500.0,
            excel_path=str(trade_xlsx),
            expected_seq=seq_trade,
        )
        is True
    )
    assert drive_sync.read_investment_parameters(str(trade_xlsx), promote_fallback=False) == (888000.0, 7500.0)


def test_t24a_25_startup_confirmation_followed_by_concurrent_trade_preserves_trade_cash(tmp_path, monkeypatch):
    """T-24A-25: Startup Step A token becomes stale during Step B; Step C rejects and preserves concurrent trade cash."""
    from StockMan import drive_sync
    from StockMan.export_errors import MissingSequenceTokenError
    import openpyxl

    db = make_full_stockman_db(tmp_path / "startup_cas.db", monkeypatch)
    settings.save_investment_settings(1000000.0, 50.0, db_path=db)

    excel_path = tmp_path / "StockMan_Portfolio.xlsx"
    state_path = tmp_path / "startup_sync_state.json"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Portfolio"
    ws.cell(1, 1, "Current Appetite")
    ws.cell(1, 2, 1000000.0)
    ws.cell(2, 1, "Cash Available for Investment")
    ws.cell(2, 2, 100000.0)
    wb.save(excel_path)
    wb.close()

    monkeypatch.setattr(drive_sync, "_STARTUP_COMPLETED", False)
    monkeypatch.setattr(drive_sync, "fetch_multiple_cmp", lambda tickers: {})
    monkeypatch.setattr(drive_sync, "GOOGLE_DRIVE_AVAILABLE", False)

    # Also verify unmodified missing-token explicit-cash export is rejected under M1.
    with pytest.raises(MissingSequenceTokenError):
        drive_sync.export_portfolio_workbook(
            excel_path=str(excel_path),
            current_appetite=1000000.0,
            cash_available=100000.0,
            db_path=db,
        )

    trade_committed = []
    prompt_defaults = []
    in_startup_step_c = {"active": False}

    def _step_b_dialog_with_concurrent_trade(*, parent=None, default_cash=None):
        prompt_defaults.append(default_cash)
        if len(prompt_defaults) == 1:
            assert default_cash == 100000.0
            # Concurrent trade commits BUY 10,000 -> 90,000 and advances _WORKBOOK_MUTATION_SEQ
            new_cash, _, _ = drive_sync.adjust_cash_for_trades(
                [{"trade_type_trd": "BUY", "net_amt_trd": 10000.0}],
                excel_path=str(excel_path),
                db_path=db,
                trigger_drive_upload=False,
            )
            trade_committed.append(new_cash)
            in_startup_step_c["active"] = True
            return 100000.0
        assert default_cash == 90000.0
        in_startup_step_c["active"] = True
        return default_cash

    orig_export = drive_sync.export_portfolio_workbook
    export_attempts = []

    def _export_with_second_conflict(**kw):
        if in_startup_step_c["active"]:
            export_attempts.append(kw.get("cash_available"))
            if len(export_attempts) == 2:
                raise drive_sync.ConcurrencyConflictError("Simulated second conflict")
        return orig_export(**kw)

    monkeypatch.setattr(drive_sync, "prompt_startup_cash_dialog", _step_b_dialog_with_concurrent_trade)
    monkeypatch.setattr(drive_sync, "export_portfolio_workbook", _export_with_second_conflict)

    result = drive_sync.run_startup_sequence(
        interactive=True,
        force=True,
        db_path=db,
        excel_path=str(excel_path),
        state_file=str(state_path),
    )

    assert trade_committed == [90000.0]
    assert prompt_defaults == [100000.0, 90000.0]
    assert export_attempts == [100000.0, 90000.0]
    assert result["success"] is False
    assert result["completion_status"] == "conflict_aborted"
    assert result["error"] is not None
    # Concurrent trade's 90,000 balance is preserved in Excel, never overwritten with stale 100,000.
    assert drive_sync.read_investment_parameters(str(excel_path), promote_fallback=False) == (1000000.0, 90000.0)
    assert list(tmp_path.glob(".stockman_export_*.tmp.xlsx")) == []
