# -*- coding: utf-8 -*-
# Shared/google_drive_sync.py

"""
Google Drive Cloud Synchronization & Portfolio Workbook Facade.

This module provides a cross-module re-export facade over `StockMan.drive_sync`
for startup synchronization, investment-parameter reading/prompting, Central Excel
Workbook export/updates, and Google Drive upload/download operations.

Key Re-exports & Exports (`__all__`):
    • Startup & Cycle State: `run_startup_sequence`, `should_prompt_user_today`,
      `record_startup_prompt_completed`, `get_current_day_cycle_start`, `STATE_FILE_PATH`.
    • Investment Parameters & Workbook Export: `read_investment_parameters`,
      `parse_investment_parameter`, `prompt_startup_parameters_dialog`,
      `update_portfolio_excel`, `export_portfolio_workbook`, `PortfolioExportResult`,
      `ExportOutcome`, `PortfolioExportError` (and error subclasses), `PORTFOLIO_EXCEL_PATH`.
    • Google Drive & Pipeline Sync: `get_drive_service`, `upload_portfolio_to_drive`,
      `download_latest_pick_of_the_day`, `sync_two_way_pipeline`,
      `get_local_pick_of_the_day`, `DATA_DIR`, `SCOPES`.
"""

from StockMan.drive_sync import (
    read_investment_parameters,
    parse_investment_parameter,
    prompt_startup_parameters_dialog,
    update_portfolio_excel,
    export_portfolio_workbook,
    PortfolioExportResult,
    ExportOutcome,
    PortfolioExportError,
    DatabaseUnavailableError,
    SchemaValidationError,
    DatabaseReadError,
    DatabaseConnectionError,
    DatabaseLockError,
    DatabaseCorruptionError,
    DatabaseQueryError,
    AdviceSyncError,
    WorkbookConstructionError,
    WorkbookSaveError,
    TemporaryWorkbookError,
    FallbackSaveFailedError,
    ConcurrencyConflictError,
    MissingSequenceTokenError,
    get_drive_service,
    upload_portfolio_to_drive,
    download_latest_pick_of_the_day,
    sync_two_way_pipeline,
    get_local_pick_of_the_day,
    run_startup_sequence,
    should_prompt_user_today,
    record_startup_prompt_completed,
    get_current_day_cycle_start,
    PORTFOLIO_EXCEL_PATH,
    DATA_DIR,
    SCOPES,
    STATE_FILE_PATH,
)

__all__ = [
    "read_investment_parameters",
    "parse_investment_parameter",
    "prompt_startup_parameters_dialog",
    "update_portfolio_excel",
    "export_portfolio_workbook",
    "PortfolioExportResult",
    "ExportOutcome",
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
    "get_drive_service",
    "upload_portfolio_to_drive",
    "download_latest_pick_of_the_day",
    "sync_two_way_pipeline",
    "get_local_pick_of_the_day",
    "run_startup_sequence",
    "should_prompt_user_today",
    "record_startup_prompt_completed",
    "get_current_day_cycle_start",
    "PORTFOLIO_EXCEL_PATH",
    "DATA_DIR",
    "SCOPES",
    "STATE_FILE_PATH",
]
