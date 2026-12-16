# -*- coding: utf-8 -*-
# StockMan/export_errors.py

"""
Shared dependency-free error and result contracts for StockMan portfolio export.

This leaf module uses Python standard-library imports only so both
`StockMan.drive_sync` and `StockMan.advice_tracker` can import shared export
exceptions and result types without introducing module-initialisation cycles.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Optional


class PortfolioExportError(RuntimeError):
    """Base exception for all StockMan portfolio export and sync failures."""


class DatabaseUnavailableError(PortfolioExportError):
    """Database path is missing, non-file, empty, or not a valid SQLite file."""


class SchemaValidationError(PortfolioExportError):
    """Valid SQLite database is missing required StockMan tables or columns."""


class DatabaseReadError(PortfolioExportError):
    """Base error for SQLite connection, lock, corruption, or query failures."""


class DatabaseConnectionError(DatabaseReadError):
    """Failed to open a read-only SQLite snapshot connection."""


class DatabaseLockError(DatabaseReadError):
    """SQLite read failed because the database remained locked or busy."""


class DatabaseCorruptionError(DatabaseReadError):
    """SQLite reported database corruption or a disk I/O error."""


class DatabaseQueryError(DatabaseReadError):
    """SQLite query execution or result parsing failed."""


class AdviceSyncError(PortfolioExportError):
    """Pick-of-the-Day advice parsing, validation, or SQLite persistence failed."""


class WorkbookConstructionError(PortfolioExportError):
    """In-memory openpyxl portfolio workbook construction failed."""


class WorkbookSaveError(PortfolioExportError):
    """Base error for temporary save, verification, or replacement failures."""


class TemporaryWorkbookError(WorkbookSaveError):
    """Temporary workbook save or reopen-verification failed."""


class FallbackSaveFailedError(WorkbookSaveError):
    """Canonical replacement and fallback workbook save both failed."""

    def __init__(self, message: str, *, retained_temp_path: Optional[str] = None):
        super().__init__(message)
        self.retained_temp_path = retained_temp_path


class ConcurrencyConflictError(WorkbookSaveError):
    """Workbook mutation sequence changed before replacement or CAS retries exhausted."""


class MissingSequenceTokenError(ConcurrencyConflictError):
    """Explicit-cash write attempted without a valid source sequence token."""


class ExportOutcome(str, Enum):
    """Structured outcome classification for `export_portfolio_workbook()`."""

    CANONICAL_REPLACED = "canonical_replaced"
    FALLBACK_SAVED = "fallback_saved"
    FAILED = "failed"


@dataclass(frozen=True)
class PortfolioExportResult:
    """Structured result returned by `export_portfolio_workbook()`."""

    outcome: ExportOutcome
    saved_path: str
    canonical_path: str
    fallback_path: str
    canonical_replaced: bool
    fallback_saved: bool
    cleanup_attempted: bool = False
    cleanup_succeeded: Optional[bool] = None
    cleanup_error: Optional[str] = None
    portfolio_rows: int = 0
    advice_rows: int = 0
    state_sync_attempted: bool = False
    state_sync_succeeded: Optional[bool] = None
    state_sync_error: Optional[str] = None


__all__ = [
    "PortfolioExportError",
    "DatabaseUnavailableError",
    "SchemaValidationError",
    "DatabaseReadError",
    "DatabaseConnectionError",
    "DatabaseLockError",
    "DatabaseCorruptionError",
    "DatabaseQueryError",
    "AdviceSyncError",
    "WorkbookConstructionError",
    "WorkbookSaveError",
    "TemporaryWorkbookError",
    "FallbackSaveFailedError",
    "ConcurrencyConflictError",
    "MissingSequenceTokenError",
    "ExportOutcome",
    "PortfolioExportResult",
]
