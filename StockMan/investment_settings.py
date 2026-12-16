# -*- coding: utf-8 -*-
# StockMan/investment_settings.py

"""
Effective-Dated Investment Appetite & Capacity Settings for StockMan.

This module manages persisted investment appetite and over-investment capacity
thresholds in SQLite (`investment_settings` and `investment_settings_history`),
supporting effective-dated lookups, backdated change auditing, and remaining
investment capacity calculations.

Key Classes & Functions:
    • `InvestmentSettings`: Immutable snapshot of effective-dated appetite and capacity.
    • `InvestmentPosition`: Aggregated view of settings, principal, cash, and capacity.
    • `get_current_investment_settings(...)`: Fetches the active investment settings row.
    • `get_investment_settings_as_of(...)`: Resolves settings effective on a given date.
    • `save_investment_settings(...)`: Persists a new history entry and updates active state.
    • `get_remaining_investment_capacity(...)`: Computes remaining permitted investment.
    • `get_investment_position(...)`: Combines DB settings, principal, and workbook cash.
"""

from __future__ import annotations

import math
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from Shared import globals as shared_globals
from StockMan.stock_database_setup import ensure_investment_settings_tables
from StockMan.date_utils import validate_iso_date_or_raise
from StockMan.validation_utils import ValidationError


class InvestmentSettingsNotFoundError(LookupError):
    """Settings are not configured yet."""


class InvestmentSettingsValidationError(ValidationError):
    """A setting or effective date is invalid."""


@dataclass(frozen=True)
class InvestmentSettings:
    """Immutable snapshot of an effective-dated investment settings record."""

    history_id: int
    appetite_amt: float
    overinvestment_capacity_amt: float
    effective_date: str
    created_at: str
    updated_at: str | None
    is_backdated: bool
    change_reason: str
    source: str

    @property
    def id(self):
        """Compatibility alias for the represented history row ID."""
        return self.history_id


@dataclass(frozen=True)
class InvestmentPosition:
    """Computed investment position combining appetite, capacity, principal, and cash."""

    settings: InvestmentSettings
    appetite_amt: float
    overinvestment_capacity_amt: float
    max_permitted_investment_amt: float
    principal_amt: float
    remaining_capacity_amt: float
    remaining_appetite_amt: float
    available_cash_amt: float
    max_buy_allocation_amt: float

    @property
    def maximum_permitted_investment_amt(self):
        """Compatibility alias for `max_permitted_investment_amt`."""
        return self.max_permitted_investment_amt


def _validate_db_path(db_path):
    """Validate an explicit database path; return None when omitted."""
    if db_path is None:
        return None
    if isinstance(db_path, bool) or not isinstance(db_path, (str, os.PathLike)):
        raise InvestmentSettingsValidationError(
            f"db_path must be a non-empty path string or Path; got: {db_path!r}"
        )
    raw = os.fspath(db_path)
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    if not raw.strip():
        raise InvestmentSettingsValidationError("db_path must not be empty or whitespace-only")
    return db_path


def _path(db_path):
    validated = _validate_db_path(db_path)
    return validated if validated is not None else shared_globals.STOCK_DB_PATH


_STRICT_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _date(value, *, allow_none: bool = True):
    if value is None:
        if not allow_none:
            raise InvestmentSettingsValidationError("effective_date must not be None")
        return date.today().isoformat()
    if isinstance(value, datetime):
        raise InvestmentSettingsValidationError("effective_date must be a date, not datetime")
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str) or len(value) != 10 or not _STRICT_DATE_RE.fullmatch(value):
        raise InvestmentSettingsValidationError(
            f"effective_date must be YYYY-MM-DD (valid date); got: {value!r}"
        )
    try:
        return validate_iso_date_or_raise(value, "effective_date")
    except (ValueError, TypeError) as exc:
        raise InvestmentSettingsValidationError(str(exc)) from exc


def _money(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise InvestmentSettingsValidationError(f"{name} must be a finite non-negative number")
    try:
        amount = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise InvestmentSettingsValidationError(f"{name} must be a finite non-negative number") from exc
    if not math.isfinite(amount) or amount < 0:
        raise InvestmentSettingsValidationError(f"{name} must be a finite non-negative number")
    amount = round(amount, 2)
    if not math.isfinite(amount):
        raise InvestmentSettingsValidationError(f"{name} is outside the supported numeric range")
    return amount


def _row(row):
    return InvestmentSettings(row[9], round(row[1], 2), round(row[2], 2), row[3], row[4], row[5], bool(row[6]), row[7], row[8])


_CURRENT = """SELECT s.id,s.appetite_amt,s.overinvestment_capacity_amt,s.effective_date,s.created_at,s.updated_at,h.is_backdated,h.change_reason,h.source,s.source_history_id FROM investment_settings s JOIN investment_settings_history h ON h.id=s.source_history_id WHERE s.id=1"""
_HISTORY = """SELECT id,appetite_amt,overinvestment_capacity_amt,effective_date,created_at,created_at,is_backdated,change_reason,source,id FROM investment_settings_history WHERE effective_date<=? ORDER BY effective_date DESC,id DESC LIMIT 1"""


def _prepare(conn, db_path, backup_dir):
    validated_db_path = _validate_db_path(db_path)
    if conn is not None:
        if conn.in_transaction and conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise RuntimeError("Caller connection is in a transaction with foreign keys disabled")
        if not conn.in_transaction:
            conn.execute("PRAGMA foreign_keys=ON")
    ensure_investment_settings_tables(conn=conn, db_path=validated_db_path, backup_dir=backup_dir)


def get_current_investment_settings(*, db_path=None, conn=None, backup_dir=None):
    """Return the active `InvestmentSettings` record, or `None` if unconfigured."""
    _prepare(conn, db_path, backup_dir)
    if conn is not None:
        row = conn.execute(_CURRENT).fetchone()
        return _row(row) if row else None
    with closing(sqlite3.connect(_path(db_path))) as db:
        row = db.execute(_CURRENT).fetchone()
        return _row(row) if row else None


def get_investment_settings_as_of(effective_date, *, db_path=None, conn=None, backup_dir=None):
    """Return the latest `InvestmentSettings` effective on or before `effective_date`."""
    eff = _date(effective_date, allow_none=False)
    _prepare(conn, db_path, backup_dir)
    if conn is not None:
        row = conn.execute(_HISTORY, (eff,)).fetchone()
    else:
        with closing(sqlite3.connect(_path(db_path))) as db:
            row = db.execute(_HISTORY, (eff,)).fetchone()
    return _row(row) if row else None


def save_investment_settings(appetite_amt=None, overinvestment_capacity_amt=None, *, effective_date=None, reason="", source="user", db_path=None, conn=None, backup_dir=None):
    """Persist an effective-dated investment appetite/capacity update and return active settings."""
    if appetite_amt is None and overinvestment_capacity_amt is None:
        raise InvestmentSettingsValidationError("At least one setting must be provided")
    eff = _date(effective_date)
    if reason is not None and not isinstance(reason, str):
        raise InvestmentSettingsValidationError("change_reason must be a string")
    clean_reason = "" if reason is None else reason.strip()
    if source not in {"migration", "user", "system"}:
        raise InvestmentSettingsValidationError("source must be migration, user, or system")
    _prepare(conn, db_path, backup_dir)
    owned = conn is None
    db = sqlite3.connect(_path(db_path)) if owned else conn
    savepoint = "sp_save_inv_settings"
    tx_active = False
    savepoint_active = False
    try:
        if owned:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            tx_active = True
        else:
            db.execute(f"SAVEPOINT {savepoint}")
            savepoint_active = True
        baseline = db.execute("SELECT appetite_amt,overinvestment_capacity_amt FROM investment_settings_history WHERE effective_date<=? ORDER BY effective_date DESC,id DESC LIMIT 1", (eff,)).fetchone()
        if appetite_amt is None or overinvestment_capacity_amt is None:
            if baseline is None:
                raise InvestmentSettingsValidationError("Partial update requires an existing setting effective on that date")
        appetite = _money(appetite_amt if appetite_amt is not None else baseline[0], "appetite_amt")
        capacity = _money(overinvestment_capacity_amt if overinvestment_capacity_amt is not None else baseline[1], "overinvestment_capacity_amt")
        latest = db.execute("SELECT MAX(effective_date) FROM investment_settings_history").fetchone()[0]
        backdated = eff < date.today().isoformat() or (latest is not None and eff < latest)
        if backdated and not clean_reason:
            raise InvestmentSettingsValidationError("A non-empty reason is required for backdated settings")
        now = datetime.now().astimezone().isoformat(timespec="microseconds")
        cur = db.execute("INSERT INTO investment_settings_history(appetite_amt,overinvestment_capacity_amt,effective_date,created_at,is_backdated,change_reason,source) VALUES(?,?,?,?,?,?,?)", (appetite, capacity, eff, now, int(backdated), clean_reason, source))
        winning = db.execute("SELECT id,appetite_amt,overinvestment_capacity_amt,effective_date,created_at FROM investment_settings_history ORDER BY effective_date DESC,id DESC LIMIT 1").fetchone()
        db.execute("INSERT INTO investment_settings(id,source_history_id,appetite_amt,overinvestment_capacity_amt,effective_date,created_at,updated_at) VALUES(1,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET source_history_id=excluded.source_history_id,appetite_amt=excluded.appetite_amt,overinvestment_capacity_amt=excluded.overinvestment_capacity_amt,effective_date=excluded.effective_date,created_at=excluded.created_at,updated_at=excluded.updated_at", (winning[0], winning[1], winning[2], winning[3], winning[4], now))
        if owned:
            db.commit()
            tx_active = False
        else:
            db.execute(f"RELEASE SAVEPOINT {savepoint}")
            savepoint_active = False
        return get_current_investment_settings(db_path=db_path, conn=db, backup_dir=backup_dir)
    except Exception:
        if owned:
            if tx_active:
                try:
                    db.rollback()
                except sqlite3.Error:
                    pass
        elif savepoint_active:
            try:
                db.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                db.execute(f"RELEASE SAVEPOINT {savepoint}")
            except sqlite3.Error:
                pass
        raise
    finally:
        if owned:
            db.close()


def _settings_and_principal(db_path=None, conn=None, backup_dir=None):
    settings = get_current_investment_settings(db_path=db_path, conn=conn, backup_dir=backup_dir)
    if settings is None:
        raise InvestmentSettingsNotFoundError("Investment appetite and capacity have not been configured")
    if conn is not None:
        principal = conn.execute("SELECT ROUND(COALESCE(SUM(curr_investment_amt),0.0),2) FROM stocks").fetchone()[0]
    else:
        with closing(sqlite3.connect(_path(db_path))) as db:
            principal = db.execute("SELECT ROUND(COALESCE(SUM(curr_investment_amt),0.0),2) FROM stocks").fetchone()[0]
    return settings, round(float(principal or 0), 2)


def get_remaining_investment_capacity(*, db_path=None, conn=None, backup_dir=None):
    """Return remaining permitted investment amount after subtracting active principal."""
    settings, principal = _settings_and_principal(db_path, conn, backup_dir)
    return round(settings.appetite_amt + settings.overinvestment_capacity_amt - principal, 2)


def get_investment_position(*, db_path=None, conn=None, backup_dir=None, excel_path=None, state_file=None):
    """Compute the full `InvestmentPosition` from DB settings, principal, and available cash."""
    settings, principal = _settings_and_principal(db_path, conn, backup_dir)
    from StockMan import drive_sync
    _, raw_cash = drive_sync.read_investment_parameters(excel_path, promote_fallback=False, state_file=state_file)
    if isinstance(raw_cash, bool) or not isinstance(raw_cash, (int, float, str)):
        raise InvestmentSettingsValidationError("available_cash_amt must be a finite number")
    try:
        cash = float(raw_cash)
    except (ValueError, TypeError, OverflowError) as exc:
        raise InvestmentSettingsValidationError("available_cash_amt must be a finite number") from exc
    if not math.isfinite(cash):
        raise InvestmentSettingsValidationError("available_cash_amt must be a finite number")
    cash = round(cash, 2)
    if not math.isfinite(cash):
        raise InvestmentSettingsValidationError("available_cash_amt is outside the supported numeric range")
    max_invest = round(settings.appetite_amt + settings.overinvestment_capacity_amt, 2)
    remaining = round(max_invest - principal, 2)
    return InvestmentPosition(
        settings,
        settings.appetite_amt,
        settings.overinvestment_capacity_amt,
        max_invest,
        principal,
        remaining,
        round(settings.appetite_amt - principal, 2),
        cash,
        round(max(0.0, min(cash, remaining)), 2),
    )


def ensure_initial_investment_settings(*, db_path=None, backup_dir=None):
    """Ensure settings tables exist and return the current `InvestmentSettings`, if any."""
    return get_current_investment_settings(db_path=db_path, backup_dir=backup_dir)
