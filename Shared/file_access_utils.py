# -*- coding: utf-8 -*-
# Shared/file_access_utils.py

"""
Minimal GUI-independent file-access retry helpers.

This module provides narrowly scoped retry orchestration for caller-supplied
safe file operations (such as replacing a destination file with an already
verified temporary file, or safely re-reading an input file) when a recoverable
file-lock or sharing-violation failure occurs.

It intentionally has zero Tkinter or GUI dependencies: any interactive
Retry/Cancel decision must be supplied via an injected `retry_decider` callback.
When `retry_decider` is omitted (`None`), recoverable access failures default
to cancellation without blocking.
"""

from dataclasses import dataclass
import errno
import os
from typing import Callable, Generic, Optional, TypeVar

T = TypeVar("T")

RetryDecider = Callable[[str, str, BaseException], bool]

_RECOVERABLE_WINERRORS = frozenset({32, 33})
_RECOVERABLE_ERRNOS = frozenset({errno.EACCES, errno.EPERM})


@dataclass(frozen=True)
class FileOperationResult(Generic[T]):
    """Structured outcome of a single file-access operation attempt sequence."""

    succeeded: bool
    value: Optional[T] = None
    cancelled: bool = False
    attempts: int = 0
    error: Optional[BaseException] = None
    recoverable: bool = False


def is_recoverable_file_access_error(exc: BaseException) -> bool:
    """
    Return True for recoverable file-locking or sharing-violation errors.

    Recognises `PermissionError`, Windows sharing/lock violations (`winerror`
    32 and 33), and POSIX `EACCES`/`EPERM` `OSError` instances. Non-lock errors
    (such as `FileNotFoundError`, `IsADirectoryError`, invalid-name errors, or
    parse/format failures) return False so they are never retried as locks.
    """
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        if getattr(exc, "winerror", None) in _RECOVERABLE_WINERRORS:
            return True
        if getattr(exc, "errno", None) in _RECOVERABLE_ERRNOS:
            return True
    return False


def execute_file_operation_with_retry(
    operation: Callable[[], T],
    *,
    target_path: str,
    operation_description: str = "access file",
    retry_decider: Optional[RetryDecider] = None,
) -> FileOperationResult[T]:
    """
    Execute `operation()` once and repeat only when a recoverable access failure
    occurs and `retry_decider(target_path, operation_description, exc)` returns
    True. Non-recoverable errors are never retried.
    """
    attempts = 0
    while True:
        attempts += 1
        try:
            value = operation()
            return FileOperationResult(
                succeeded=True,
                value=value,
                cancelled=False,
                attempts=attempts,
                error=None,
                recoverable=False,
            )
        except Exception as exc:
            recoverable = is_recoverable_file_access_error(exc)
            if not recoverable:
                return FileOperationResult(
                    succeeded=False,
                    value=None,
                    cancelled=False,
                    attempts=attempts,
                    error=exc,
                    recoverable=False,
                )
            should_retry = bool(retry_decider(target_path, operation_description, exc)) if retry_decider is not None else False
            if not should_retry:
                return FileOperationResult(
                    succeeded=False,
                    value=None,
                    cancelled=True,
                    attempts=attempts,
                    error=exc,
                    recoverable=True,
                )


def replace_file_with_retry(
    src_path: str,
    dst_path: str,
    *,
    retry_decider: Optional[RetryDecider] = None,
    operation_description: str = "replace file",
) -> FileOperationResult[None]:
    """Atomically replace `dst_path` with `src_path`, retrying only `os.replace`."""
    return execute_file_operation_with_retry(
        lambda: os.replace(src_path, dst_path),
        target_path=dst_path,
        operation_description=operation_description,
        retry_decider=retry_decider,
    )


def read_file_with_retry(
    reader: Callable[[], T],
    target_path: str,
    *,
    retry_decider: Optional[RetryDecider] = None,
    operation_description: str = "read file",
) -> FileOperationResult[T]:
    """Run a caller-supplied read operation, retrying only on recoverable access locks."""
    return execute_file_operation_with_retry(
        reader,
        target_path=target_path,
        operation_description=operation_description,
        retry_decider=retry_decider,
    )


__all__ = [
    "FileOperationResult",
    "RetryDecider",
    "is_recoverable_file_access_error",
    "execute_file_operation_with_retry",
    "replace_file_with_retry",
    "read_file_with_retry",
]
