# -*- coding: utf-8 -*-
# StockMan/stock_database_setup.py

"""
StockMan Database Schema Definition, Migrations, Triggers, & Constraints.

This module defines the SQLite relational database schema for StockMan, including
master tables, transaction logs, corporate action records, indexes, triggers, and
schema-migration/backup utilities.

Key Responsibilities:
    • Schema Creation: Creates and initializes StockMan tables including:
        - `stocks`: Master registry of listed companies, tickers, ISINs, and position totals.
        - `contracts` & `transactions`: Contract notes and individual trade ledger rows.
        - `demerger_events` & `demerger_allotments`: Corporate demerger events and allotments.
        - `advice_log`: Recommendation tracking table for Google Gemini AI advice.
        - `computed_bank` & `actual_bank`: Computed obligations and actual broker bank ledger rows.
        - `investment_settings` & `investment_settings_history`: Appetite/overinvestment settings.
    • Database Triggers & Indexes: Implements SQLite triggers and indexes for portfolio
      aggregates, dividend date checks, and immutable settings-history auditing.
    • Migrations & Backups: Provides `run_schema_migrations`, `ensure_investment_settings_tables`,
      and `backup_database_before_migration`.

Key Functions:
    • `create_stockman_database(_parent)` (aliased as `create_database`): Creates a
      fresh StockMan database or migrates/verifies an existing database.
"""

import os
import sqlite3
from contextlib import closing
from datetime import datetime
from urllib.parse import quote
from typing import Tuple

# Import using relative package structure
from Shared.globals import STOCK_DB_PATH, logger

DEFAULT_BACKUP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "Backup")


def _execute_sql_script(conn: sqlite3.Connection, script: str) -> None:
    pending = ""
    for char in script:
        pending += char
        if char == ";" and sqlite3.complete_statement(pending):
            if pending.strip():
                conn.execute(pending)
            pending = ""
    if pending.strip():
        conn.execute(pending)


def _database_user_table_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchone()[0]


def _connection_database_path(conn: sqlite3.Connection) -> str:
    row = next((r for r in conn.execute("PRAGMA database_list") if r[1] == "main"), None)
    return (row[2] if row and row[2] else ":memory:")


def _db_paths_match(conn_path: str, explicit_path: str) -> bool:
    if explicit_path == "":
        return False
    if conn_path == ":memory:" or explicit_path == ":memory:":
        return conn_path == explicit_path
    return os.path.normcase(os.path.realpath(conn_path)) == os.path.normcase(os.path.realpath(explicit_path))


def _resolve_settings_target(conn: sqlite3.Connection | None, db_path: str | os.PathLike[str] | None) -> str:
    if conn is not None:
        conn_path = _connection_database_path(conn)
        if db_path is not None:
            explicit = os.fspath(db_path)
            if not _db_paths_match(conn_path, explicit):
                raise ValueError(
                    f"Conflicting db_path ({explicit!r}) for supplied connection targeting {conn_path!r}"
                )
        return conn_path
    return os.fspath(db_path) if db_path is not None else STOCK_DB_PATH


def backup_database_before_migration(db_path: str | os.PathLike[str], backup_dir: str | os.PathLike[str] | None = None) -> str:
    """Create and integrity-check an online backup from a read-only source DB."""
    db_path = os.fspath(db_path)
    if db_path == ":memory:" or not os.path.isfile(db_path) or os.path.getsize(db_path) == 0:
        raise ValueError("A migration backup requires an existing non-empty database file")
    destination_dir = os.fspath(backup_dir) if backup_dir is not None else DEFAULT_BACKUP_DIR
    os.makedirs(destination_dir, exist_ok=True)
    stamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f")
    destination = os.path.join(destination_dir, f"{os.path.basename(db_path)}.{stamp}.bak")
    source_uri = "file:" + quote(os.path.abspath(db_path).replace("\\", "/"), safe="/:" ) + "?mode=ro"
    try:
        with closing(sqlite3.connect(source_uri, uri=True)) as source:
            with closing(sqlite3.connect(destination)) as backup:
                source.backup(backup)
        with closing(sqlite3.connect(destination)) as verification:
            result = [row[0] for row in verification.execute("PRAGMA integrity_check")]
        if result != ["ok"]:
            raise sqlite3.DatabaseError(f"Backup integrity check failed: {result!r}")
        return destination
    except Exception:
        try:
            if os.path.exists(destination):
                os.remove(destination)
        except OSError:
            pass
        raise


def _ensure_backup_gate_before_ddl(target_db_path, conn, backup_dir=None):
    if target_db_path == ":memory:":
        return
    if conn is None:
        if not os.path.isfile(target_db_path) or os.path.getsize(target_db_path) == 0:
            return
        with closing(sqlite3.connect(f"file:{quote(os.path.abspath(target_db_path).replace(chr(92), '/'), safe='/:')}?mode=ro", uri=True)) as probe:
            tables = _database_user_table_count(probe)
    else:
        tables = _database_user_table_count(conn)
    if tables == 0:
        return
    if conn is not None and conn.in_transaction:
        raise RuntimeError("Cannot safely back up an existing database while the supplied connection is in a transaction")
    backup_database_before_migration(target_db_path, backup_dir=backup_dir)


def _money_check_sql(col: str) -> str:
    return (
        f"typeof({col}) IN ('real','integer') AND {col}>=0 "
        f"AND IFNULL(ABS({col}-ROUND({col},2))<1e-9,0)"
    )


def _calendar_date_check_sql(expr: str) -> str:
    return (
        f"substr({expr},1,4) BETWEEN '0001' AND '9999' "
        f"AND substr({expr},6,2) BETWEEN '01' AND '12' "
        f"AND substr({expr},9,2) BETWEEN '01' AND '31' "
        f"AND ("
        f"substr({expr},6,2) IN ('01','03','05','07','08','10','12') "
        f"OR (substr({expr},6,2) IN ('04','06','09','11') AND substr({expr},9,2)<='30') "
        f"OR (substr({expr},6,2)='02' AND ("
        f"substr({expr},9,2)<='28' "
        f"OR (substr({expr},9,2)='29' AND ("
        f"(CAST(substr({expr},1,4) AS INTEGER)%4=0 AND CAST(substr({expr},1,4) AS INTEGER)%100!=0) "
        f"OR CAST(substr({expr},1,4) AS INTEGER)%400=0"
        f"))"
        f"))"
        f")"
    )


def _date_check_sql(col: str) -> str:
    return (
        f"length({col})=10 "
        f"AND {col} GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' "
        f"AND {_calendar_date_check_sql(col)}"
    )


def _timestamp_check_sql(col: str) -> str:
    return (
        f"length({col})=32 "
        f"AND {col} GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9][+-][0-9][0-9]:[0-9][0-9]' "
        f"AND {_calendar_date_check_sql(f'substr({col},1,10)')} "
        f"AND substr({col},12,2) BETWEEN '00' AND '23' "
        f"AND substr({col},15,2) BETWEEN '00' AND '59' "
        f"AND substr({col},18,2) BETWEEN '00' AND '59' "
        f"AND substr({col},28,2) BETWEEN '00' AND '14' "
        f"AND substr({col},31,2) BETWEEN '00' AND '59' "
        f"AND ((substr({col},27,1)='+' AND substr({col},28,5)<='14:00') "
        f"OR (substr({col},27,1)='-' AND substr({col},28,5)<='12:00'))"
    )


INVESTMENT_SETTINGS_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS investment_settings_history (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 appetite_amt REAL NOT NULL CHECK({_money_check_sql('appetite_amt')}),
 overinvestment_capacity_amt REAL NOT NULL CHECK({_money_check_sql('overinvestment_capacity_amt')}),
 effective_date TEXT NOT NULL CHECK({_date_check_sql('effective_date')}),
 created_at TEXT NOT NULL CHECK({_timestamp_check_sql('created_at')}),
 is_backdated INTEGER NOT NULL DEFAULT 0 CHECK(is_backdated IN (0,1)),
 change_reason TEXT NOT NULL DEFAULT '' CHECK(is_backdated=0 OR length(trim(change_reason))>0),
 source TEXT NOT NULL DEFAULT 'user' CHECK(source IN ('migration','user','system'))
);
CREATE INDEX IF NOT EXISTS idx_inv_settings_hist_effective ON investment_settings_history(effective_date DESC,id DESC);
CREATE TRIGGER IF NOT EXISTS trg_inv_settings_hist_no_update BEFORE UPDATE ON investment_settings_history BEGIN SELECT RAISE(ABORT,'investment_settings_history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_inv_settings_hist_no_delete BEFORE DELETE ON investment_settings_history BEGIN SELECT RAISE(ABORT,'investment_settings_history is append-only'); END;
CREATE TABLE IF NOT EXISTS investment_settings (
 id INTEGER PRIMARY KEY CHECK(id=1),
 source_history_id INTEGER NOT NULL REFERENCES investment_settings_history(id) ON DELETE RESTRICT,
 appetite_amt REAL NOT NULL CHECK({_money_check_sql('appetite_amt')}),
 overinvestment_capacity_amt REAL NOT NULL CHECK({_money_check_sql('overinvestment_capacity_amt')}),
 effective_date TEXT NOT NULL CHECK({_date_check_sql('effective_date')}),
 created_at TEXT NOT NULL CHECK({_timestamp_check_sql('created_at')}),
 updated_at TEXT NOT NULL CHECK({_timestamp_check_sql('updated_at')})
);
"""


def ensure_investment_settings_tables(conn: sqlite3.Connection | None = None, db_path: str | None = None, backup_dir: str | None = None) -> None:
    """Create `investment_settings` and `investment_settings_history` tables/triggers if absent."""
    target = _resolve_settings_target(conn, db_path)
    owned = conn is None
    if owned:
        if target != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        conn = sqlite3.connect(target)
    assert conn is not None
    try:
        required = {"investment_settings_history", "investment_settings"}
        existing = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        objects = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE name IN ('idx_inv_settings_hist_effective','trg_inv_settings_hist_no_update','trg_inv_settings_hist_no_delete')")}
        if required.issubset(existing) and len(objects) == 3:
            return
        _ensure_backup_gate_before_ddl(target, conn, backup_dir)
        if not conn.in_transaction:
            conn.execute("PRAGMA foreign_keys=ON")
        if owned:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _execute_sql_script(conn, INVESTMENT_SETTINGS_SCHEMA)
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        else:
            savepoint = "sp_ensure_inv_settings"
            conn.execute(f"SAVEPOINT {savepoint}")
            try:
                _execute_sql_script(conn, INVESTMENT_SETTINGS_SCHEMA)
                conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            except Exception:
                try:
                    conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                finally:
                    conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
    finally:
        if owned:
            conn.close()


def _table_exists(cursor: sqlite3.Cursor, table_name: str) -> bool:
    cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    )
    return cursor.fetchone() is not None


def _column_exists(
    cursor: sqlite3.Cursor, table_name: str, column_name: str
) -> bool:
    if not _table_exists(cursor, table_name):
        return False
    cursor.execute(f"PRAGMA table_info({table_name})")
    return any(row[1] == column_name for row in cursor.fetchall())


def _repair_linkages(cursor: sqlite3.Cursor) -> dict[str, int]:
    """Backfill deterministic foreign-key linkage columns across corporate-action and offer tables."""
    repairs: dict[str, int] = {}

    def run_repair(name: str, sql: str) -> None:
        cursor.execute(sql)
        repairs[name] = max(cursor.rowcount, 0)

    if _column_exists(cursor, "offer_allotments", "tx_id"):
        run_repair(
            "offer_allotments.tx_id",
            """
            UPDATE offer_allotments
            SET tx_id = (
                SELECT t.id_trd
                FROM transactions t
                WHERE t.cont_no = offer_allotments.cont_no
                  AND t.id_stk = offer_allotments.id_stk
                  AND t.trade_type_trd = 'BUY'
                ORDER BY t.id_trd
                LIMIT 1
            )
            WHERE cont_no IS NOT NULL
              AND tx_id IS NULL
            """,
        )

    if _column_exists(cursor, "offer_allotments", "id_comp_bt"):
        run_repair(
            "offer_allotments.id_comp_bt",
            """
            UPDATE offer_allotments
            SET id_comp_bt = (
                SELECT cb.id_comp_bt
                FROM computed_bank cb
                WHERE cb.cont_no = offer_allotments.cont_no
                ORDER BY cb.id_comp_bt
                LIMIT 1
            )
            WHERE cont_no IS NOT NULL
              AND id_comp_bt IS NULL
            """,
        )

    if _column_exists(cursor, "dividends", "id_comp_bt"):
        run_repair(
            "dividends.id_comp_bt",
            """
            UPDATE dividends
            SET id_comp_bt = (
                SELECT cb.id_comp_bt
                FROM computed_bank cb
                WHERE cb.cont_no = 'DIV_' || dividends.id_div
                ORDER BY cb.id_comp_bt
                LIMIT 1
            )
            WHERE id_comp_bt IS NULL
            """,
        )

    if _column_exists(cursor, "splits", "id_trd"):
        run_repair(
            "splits.id_trd",
            """
            UPDATE splits
            SET id_trd = (
                SELECT t.id_trd
                FROM transactions t
                WHERE t.cont_no = 'SPLIT_' || splits.id_split
                  AND t.id_stk = splits.id_stk
                  AND t.trade_type_trd = 'BUY'
                ORDER BY t.id_trd
                LIMIT 1
            )
            WHERE id_trd IS NULL
            """,
        )

    if _column_exists(cursor, "bonus_issues", "id_trd"):
        run_repair(
            "bonus_issues.id_trd",
            """
            UPDATE bonus_issues
            SET id_trd = COALESCE(
                (
                    SELECT t.id_trd
                    FROM transactions t
                    WHERE t.cont_no = 'BONUS_' || bonus_issues.id_bonus
                      AND t.id_stk = bonus_issues.id_stk
                      AND t.trade_type_trd = 'BUY'
                    ORDER BY t.id_trd
                    LIMIT 1
                ),
                (
                    SELECT t.id_trd
                    FROM transactions t
                    WHERE t.cont_no = 'BONUS_' || bonus_issues.id_act
                      AND t.id_stk = bonus_issues.id_stk
                      AND t.trade_type_trd = 'BUY'
                    ORDER BY t.id_trd
                    LIMIT 1
                                ),
                                (
                                        SELECT t.id_trd
                                        FROM transactions t
                                        JOIN corp_acts c
                                            ON c.id_act = bonus_issues.id_act
                                        WHERE t.id_stk = bonus_issues.id_stk
                                            AND t.trade_type_trd = 'BUY'
                                            AND t.qty_trd =
                                                    bonus_issues.bonus_qty
                                            AND t.cont_no LIKE 'BONUS_%'
                                            AND t.note_trd =
                                                    'Bonus Shares Allocation (' ||
                                                    c.details_act || ')'
                                        ORDER BY t.id_trd
                                        LIMIT 1
                )
            )
                        WHERE id_trd IS NULL
                            AND EXISTS (
                                    SELECT 1
                                    FROM transactions t
                                    WHERE (
                                            t.cont_no =
                                                    'BONUS_' || bonus_issues.id_bonus
                                            OR t.cont_no =
                                                    'BONUS_' || bonus_issues.id_act
                                    )
                                        AND t.id_stk = bonus_issues.id_stk
                                        AND t.trade_type_trd = 'BUY'
                                    UNION
                                    SELECT 1
                                    FROM transactions t
                                    JOIN corp_acts c
                                        ON c.id_act = bonus_issues.id_act
                                    WHERE t.id_stk = bonus_issues.id_stk
                                        AND t.trade_type_trd = 'BUY'
                                        AND t.qty_trd = bonus_issues.bonus_qty
                                        AND t.cont_no LIKE 'BONUS_%'
                                        AND t.note_trd =
                                                'Bonus Shares Allocation (' ||
                                                c.details_act || ')'
                            )
            """,
        )

    if _column_exists(cursor, "merger", "id_extinguish_trd"):
        run_repair(
            "merger.id_extinguish_trd",
            """
            UPDATE merger
            SET id_extinguish_trd = (
                SELECT t.id_trd
                FROM transactions t
                WHERE t.cont_no = merger.cont_no
                  AND t.id_stk = merger.id_stk_existing
                  AND t.trade_type_trd = 'SELL'
                ORDER BY t.id_trd
                LIMIT 1
            )
            WHERE cont_no IS NOT NULL
              AND id_extinguish_trd IS NULL
            """,
        )

    if _column_exists(cursor, "merger", "id_allotment_trd"):
        run_repair(
            "merger.id_allotment_trd",
            """
            UPDATE merger
            SET id_allotment_trd = (
                SELECT t.id_trd
                FROM transactions t
                WHERE t.cont_no = merger.cont_no
                  AND t.id_stk = merger.id_stk_new
                  AND t.trade_type_trd = 'BUY'
                ORDER BY t.id_trd
                LIMIT 1
            )
            WHERE cont_no IS NOT NULL
              AND id_allotment_trd IS NULL
            """,
        )

    if _column_exists(cursor, "merger", "id_trd"):
        run_repair(
            "merger.id_trd",
            """
            UPDATE merger
            SET id_trd = COALESCE(
                id_allotment_trd,
                (
                    SELECT t.id_trd
                    FROM transactions t
                    WHERE t.cont_no = merger.cont_no
                      AND t.id_stk = merger.id_stk_new
                      AND t.trade_type_trd = 'BUY'
                    ORDER BY t.id_trd
                    LIMIT 1
                )
            )
            WHERE cont_no IS NOT NULL
              AND id_trd IS NULL
            """,
        )

    if _column_exists(cursor, "merger", "id_comp_bt"):
        run_repair(
            "merger.id_comp_bt",
            """
            UPDATE merger
            SET id_comp_bt = (
                SELECT cb.id_comp_bt
                FROM computed_bank cb
                WHERE cb.cont_no = merger.cont_no
                ORDER BY cb.id_comp_bt
                LIMIT 1
            )
            WHERE cont_no IS NOT NULL
              AND id_comp_bt IS NULL
            """,
        )

    if _column_exists(cursor, "demerger_events", "parent_adjustment_trd_id"):
        run_repair(
            "demerger_events.parent_adjustment_trd_id",
            """
            UPDATE demerger_events
            SET parent_adjustment_trd_id = (
                SELECT t.id_trd
                FROM transactions t
                WHERE t.cont_no = 'DEM_DED_' || demerger_events.id_demerger
                  AND t.id_stk = demerger_events.id_stk_parent
                ORDER BY t.id_trd
                LIMIT 1
            )
            WHERE parent_adjustment_trd_id IS NULL
            """,
        )

    if _column_exists(cursor, "demerger_allotments", "id_trd"):
        run_repair(
            "demerger_allotments.id_trd",
            """
            UPDATE demerger_allotments
            SET id_trd = (
                SELECT t.id_trd
                FROM transactions t
                WHERE t.cont_no = (
                    'DEM_ALT_' || demerger_allotments.id_demerger || '_' ||
                    (
                        SELECT COUNT(*) - 1
                        FROM demerger_allotments da2
                        WHERE da2.id_demerger = demerger_allotments.id_demerger
                          AND da2.id_allotment <= demerger_allotments.id_allotment
                    )
                )
                  AND t.id_stk = demerger_allotments.id_stk_child
                  AND t.trade_type_trd = 'BUY'
                ORDER BY t.id_trd
                LIMIT 1
            )
            WHERE id_trd IS NULL
            """,
        )

    if _column_exists(cursor, "demerger_allotments", "id_comp_bt"):
        run_repair(
            "demerger_allotments.id_comp_bt",
            """
            UPDATE demerger_allotments
            SET id_comp_bt = (
                SELECT cb.id_comp_bt
                FROM computed_bank cb
                WHERE cb.cont_no = (
                    'DEM_ALT_' || demerger_allotments.id_demerger || '_' ||
                    (
                        SELECT COUNT(*) - 1
                        FROM demerger_allotments da2
                        WHERE da2.id_demerger = demerger_allotments.id_demerger
                          AND da2.id_allotment <= demerger_allotments.id_allotment
                    )
                )
                ORDER BY cb.id_comp_bt
                LIMIT 1
            )
            WHERE refund_amt > 0
              AND id_comp_bt IS NULL
              AND EXISTS (
                  SELECT 1
                  FROM computed_bank cb
                  WHERE cb.cont_no = (
                      'DEM_ALT_' || demerger_allotments.id_demerger || '_' ||
                      (
                          SELECT COUNT(*) - 1
                          FROM demerger_allotments da2
                                                    WHERE
                                                            da2.id_demerger =
                                                            demerger_allotments.id_demerger
                                                        AND da2.id_allotment <=
                                                            demerger_allotments.id_allotment
                      )
                  )
              )
            """,
        )

    return repairs


def _verify_linkages(cursor: sqlite3.Cursor) -> dict[str, int]:
    """Count remaining unresolved linkage references across offer and corporate-action tables."""
    unresolved: dict[str, int] = {}

    def record_check(name: str, sql: str) -> None:
        cursor.execute(sql)
        row = cursor.fetchone()
        unresolved[name] = row[0] if row else 0

    if _column_exists(cursor, "offer_allotments", "tx_id"):
        record_check(
            "offer_allotments.tx_id",
            """
            SELECT COUNT(*)
            FROM offer_allotments
            WHERE cont_no IS NOT NULL
              AND tx_id IS NULL
            """,
        )

    if _column_exists(cursor, "offer_allotments", "id_comp_bt"):
        record_check(
            "offer_allotments.id_comp_bt",
            """
            SELECT COUNT(*)
            FROM offer_allotments
            WHERE cont_no IS NOT NULL
              AND id_comp_bt IS NULL
            """,
        )

    if _column_exists(cursor, "dividends", "id_comp_bt"):
        record_check(
            "dividends.id_comp_bt",
            """
            SELECT COUNT(*)
            FROM dividends
            WHERE net_amt > 0
              AND id_comp_bt IS NULL
            """,
        )

    if _column_exists(cursor, "splits", "id_trd"):
        record_check(
            "splits.id_trd",
            """
            SELECT COUNT(*)
            FROM splits
            WHERE id_trd IS NULL
            """,
        )

    if _column_exists(cursor, "bonus_issues", "id_trd"):
        record_check(
            "bonus_issues.id_trd",
            """
            SELECT COUNT(*)
            FROM bonus_issues
            WHERE id_trd IS NULL
            """,
        )

    if _column_exists(cursor, "merger", "id_extinguish_trd"):
        record_check(
            "merger.id_extinguish_trd",
            """
            SELECT COUNT(*)
            FROM merger
            WHERE cont_no IS NOT NULL
              AND id_extinguish_trd IS NULL
            """,
        )

    if _column_exists(cursor, "merger", "id_allotment_trd"):
        record_check(
            "merger.id_allotment_trd",
            """
            SELECT COUNT(*)
            FROM merger
            WHERE cont_no IS NOT NULL
              AND id_allotment_trd IS NULL
            """,
        )

    if _column_exists(cursor, "merger", "id_trd"):
        record_check(
            "merger.id_trd",
            """
            SELECT COUNT(*)
            FROM merger
            WHERE cont_no IS NOT NULL
              AND id_trd IS NULL
            """,
        )

    if _column_exists(cursor, "merger", "id_comp_bt"):
        record_check(
            "merger.id_comp_bt",
            """
            SELECT COUNT(*)
            FROM merger
            WHERE refund_amt > 0
              AND id_comp_bt IS NULL
            """,
        )

    if _column_exists(cursor, "demerger_events", "parent_adjustment_trd_id"):
        record_check(
            "demerger_events.parent_adjustment_trd_id",
            """
            SELECT COUNT(*)
            FROM demerger_events d
            WHERE d.parent_adjustment_trd_id IS NULL
              AND EXISTS (
                  SELECT 1
                  FROM transactions t
                  WHERE t.cont_no = 'DEM_DED_' || d.id_demerger
                    AND t.id_stk = d.id_stk_parent
              )
            """,
        )

    if _column_exists(cursor, "demerger_allotments", "id_trd"):
        record_check(
            "demerger_allotments.id_trd",
            """
            SELECT COUNT(*)
            FROM demerger_allotments
            WHERE id_trd IS NULL
              AND (allotted_qty > 0 OR transferred_cost > refund_amt)
            """,
        )

    if _column_exists(cursor, "demerger_allotments", "id_comp_bt"):
        record_check(
            "demerger_allotments.id_comp_bt",
            """
            SELECT COUNT(*)
            FROM demerger_allotments
            WHERE refund_amt > 0
              AND id_comp_bt IS NULL
            """,
        )

    return unresolved


def repair_existing_links(db_path: str | None = None) -> dict[str, int]:
    """Backfill deterministic foreign-key-style links in an existing DB."""
    target_path = db_path or STOCK_DB_PATH
    if not os.path.exists(target_path):
        return {}

    conn = None
    try:
        conn = sqlite3.connect(target_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        repairs = _repair_linkages(cursor)
        conn.commit()

        repaired = {
            name: count for name, count in repairs.items() if count > 0
        }
        if repaired:
            logger.info(
                "Link repair updates applied: %s",
                ", ".join(
                    f"{name}={count}" for name, count in repaired.items()
                ),
            )
        else:
            logger.info("No link repair updates were needed.")
        return repairs
    except sqlite3.Error as e:
        if conn:
            conn.rollback()
        logger.error("Link repair failed: %s", e, exc_info=True)
        raise
    finally:
        if conn:
            conn.close()


def verify_existing_links(db_path: str | None = None) -> dict[str, int]:
    """Verify whether deterministic link fields remain unresolved."""
    target_path = db_path or STOCK_DB_PATH
    if not os.path.exists(target_path):
        return {}

    conn = None
    try:
        conn = sqlite3.connect(target_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        unresolved = _verify_linkages(cursor)
        remaining = {
            name: count for name, count in unresolved.items() if count > 0
        }
        if remaining:
            logger.warning(
                "Link verification found unresolved rows: %s",
                ", ".join(
                    f"{name}={count}" for name, count in remaining.items()
                ),
            )
        else:
            logger.info("Link verification passed with no unresolved rows.")
        return unresolved
    except sqlite3.Error as e:
        logger.error("Link verification failed: %s", e, exc_info=True)
        raise
    finally:
        if conn:
            conn.close()


def _format_maintenance_summary(result: dict) -> str:
    """Format migration and linkage repair/verification counts into a concise summary string."""
    migrations = result.get("migrations", [])
    repaired = result.get("repaired", {})
    unresolved = result.get("unresolved", {})

    repaired_total = sum(count for count in repaired.values() if count > 0)
    unresolved_total = sum(count for count in unresolved.values() if count > 0)

    summary_lines = [
        f"Migrations applied: {len(migrations)}",
        f"Links repaired: {repaired_total}",
        f"Unresolved links: {unresolved_total}",
    ]

    top_repairs = [
        f"{name}={count}" for name, count in repaired.items() if count > 0
    ][:5]
    top_unresolved = [
        f"{name}={count}" for name, count in unresolved.items() if count > 0
    ][:5]

    if top_repairs:
        summary_lines.append("Repaired: " + ", ".join(top_repairs))
    if top_unresolved:
        summary_lines.append("Unresolved: " + ", ".join(top_unresolved))

    return "\n".join(summary_lines)


def run_schema_migrations(db_path: str | None = None, backup_dir: str | None = None):
    """
    Checks for and applies any missing schema updates to an existing database,
    then repairs deterministic links that older rows may be missing.
    """
    target_path = db_path or STOCK_DB_PATH
    if not os.path.exists(target_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(target_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        _ensure_backup_gate_before_ddl(target_path, conn, backup_dir)

        migrations_applied = []

        if _table_exists(cursor, "offer_allotments") and not _column_exists(cursor, "offer_allotments", "id_comp_bt"):
            cursor.execute(
                "ALTER TABLE offer_allotments "
                "ADD COLUMN id_comp_bt INTEGER DEFAULT NULL "
                "REFERENCES computed_bank(id_comp_bt) ON DELETE SET NULL"
            )
            migrations_applied.append("offer_allotments.id_comp_bt")

        if _table_exists(cursor, "merger") and not _column_exists(cursor, "merger", "id_extinguish_trd"):
            cursor.execute(
                "ALTER TABLE merger "
                "ADD COLUMN id_extinguish_trd INTEGER DEFAULT NULL "
                "REFERENCES transactions(id_trd) ON DELETE SET NULL"
            )
            migrations_applied.append("merger.id_extinguish_trd")

        if _table_exists(cursor, "merger") and not _column_exists(cursor, "merger", "id_allotment_trd"):
            cursor.execute(
                "ALTER TABLE merger "
                "ADD COLUMN id_allotment_trd INTEGER DEFAULT NULL "
                "REFERENCES transactions(id_trd) ON DELETE SET NULL"
            )
            migrations_applied.append("merger.id_allotment_trd")

        if _table_exists(cursor, "demerger_events") and not _column_exists(
            cursor, "demerger_events", "parent_adjustment_trd_id"
        ):
            cursor.execute(
                "ALTER TABLE demerger_events "
                "ADD COLUMN parent_adjustment_trd_id INTEGER DEFAULT NULL "
                "REFERENCES transactions(id_trd) ON DELETE SET NULL"
            )
            migrations_applied.append(
                "demerger_events.parent_adjustment_trd_id"
            )

        if not _table_exists(cursor, "watchlist"):
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS watchlist (
                    id_watch INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_stk INTEGER NOT NULL UNIQUE,
                    target_buy_price REAL DEFAULT 0.0,
                    target_sell_price REAL DEFAULT 0.0,
                    notes TEXT DEFAULT '',
                    FOREIGN KEY (id_stk) REFERENCES stocks(id_stk) ON DELETE CASCADE
                );
                """)
            migrations_applied.append("watchlist_table_created")

        if not _table_exists(cursor, "advice_log"):
            cursor.execute("""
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
                );
            """)
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_advice_log_date "
                "ON advice_log(advice_date);"
            )
            migrations_applied.append("advice_log_table_created")

        for table, index, column in (
            ("offer_allotments", "idx_offer_allot_id_comp_bt", "id_comp_bt"),
            ("merger", "idx_merger_id_extinguish_trd", "id_extinguish_trd"),
            ("merger", "idx_merger_id_allotment_trd", "id_allotment_trd"),
            ("demerger_events", "idx_demerger_parent_adjustment_trd", "parent_adjustment_trd_id"),
        ):
            if _column_exists(cursor, table, column):
                cursor.execute(f"CREATE INDEX IF NOT EXISTS {index} ON {table}({column})")

        # Create the settings objects within this migration transaction after the
        # shared pre-DDL gate has made a verified backup.
        _execute_sql_script(conn, INVESTMENT_SETTINGS_SCHEMA)

        repaired_links = _repair_linkages(cursor)
        unresolved_links = _verify_linkages(cursor)

        conn.commit()

        if migrations_applied:
            logger.info(
                "Schema migrations applied: %s",
                ", ".join(migrations_applied),
            )
        else:
            logger.info("No schema migrations were needed.")

        repaired = {
            name: count for name, count in repaired_links.items() if count > 0
        }
        if repaired:
            logger.info(
                "Link repair updates applied during migration: %s",
                ", ".join(
                    f"{name}={count}" for name, count in repaired.items()
                ),
            )
        else:
            logger.info("No link repair updates were needed during migration.")
        remaining = {
            name: count
            for name, count in unresolved_links.items()
            if count > 0
        }
        if remaining:
            logger.warning(
                "Link verification found unresolved rows during migration: %s",
                ", ".join(
                    f"{name}={count}" for name, count in remaining.items()
                ),
            )
        else:
            logger.info(
                "Link verification passed during migration with no "
                "unresolved rows."
            )
        return {
            "migrations": migrations_applied,
            "repaired": repaired_links,
            "unresolved": unresolved_links,
        }
    except sqlite3.Error as e:
        if conn:
            conn.rollback()
        logger.error("Schema migration failed: %s", e, exc_info=True)
        raise
    finally:
        if conn:
            conn.close()


def ensure_advice_log_table(conn: sqlite3.Connection | None = None, db_path: str | None = None) -> None:
    """Ensures the advice_log table and its index exist in the database, with support for extended status vocabulary."""
    target_path = db_path or STOCK_DB_PATH
    should_close = False
    if conn is None:
        if not os.path.exists(target_path):
            return
        conn = sqlite3.connect(target_path)
        should_close = True

    try:
        cursor = conn.cursor()
        cursor.execute("""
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
            );
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_advice_log_date ON advice_log(advice_date);"
        )

        # Check if existing table has old restrictive CHECK constraint and migrate if needed
        cursor.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'advice_log'")
        row = cursor.fetchone()
        if row and row[0] and ("CHECK(status IN" in row[0] or "CHECK (status IN" in row[0]):
            cursor.execute("PRAGMA foreign_keys = OFF;")
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS advice_log_new (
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
                );
            """)
            cursor.execute("""
                INSERT INTO advice_log_new (id_advice, advice_date, advice_text, status, execution_date, notes)
                SELECT id_advice, advice_date, advice_text, status, execution_date, notes
                FROM advice_log;
            """)
            cursor.execute("DROP TABLE advice_log;")
            cursor.execute("ALTER TABLE advice_log_new RENAME TO advice_log;")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_advice_log_date ON advice_log(advice_date);")
            cursor.execute("PRAGMA foreign_keys = ON;")

        # Automatically remove placeholder lines like "Daily Pick of the Day Recommendation"
        cursor.execute("""
            DELETE FROM advice_log
            WHERE advice_text LIKE '%Daily Pick of the Day Recommendation%'
        """)

        conn.commit()
    finally:
        if should_close and conn:
            conn.close()


def _verify_existing_database_readonly(db_path: str) -> tuple[bool, str]:
    """Perform a read-only SQLite integrity and essential-schema check on an existing DB."""
    if not os.path.isfile(db_path):
        return False, "Database path is not a regular file."
    try:
        if os.path.getsize(db_path) == 0:
            return False, "Database file is empty (0 bytes)."
        with open(db_path, "rb") as fh:
            if fh.read(16) != b"SQLite format 3\x00":
                return False, "File is not a valid SQLite 3 database."
    except OSError as exc:
        return False, f"Unable to read database file: {exc}"

    abs_db = os.path.abspath(db_path).replace("\\", "/")
    uri = f"file:{quote(abs_db, safe='/:')}?mode=ro"
    conn = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.execute("PRAGMA query_only = ON;")
        integrity_rows = [
            row[0] for row in conn.execute("PRAGMA integrity_check").fetchall()
        ]
        if integrity_rows != ["ok"]:
            return False, f"SQLite integrity check failed: {integrity_rows!r}"
        stocks_row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'stocks'"
        ).fetchone()
        if not stocks_row:
            return False, "Essential StockMan table 'stocks' is missing."
        cols = {row[1] for row in conn.execute('PRAGMA table_info("stocks")').fetchall()}
        if "id_stk" not in cols:
            return False, "Essential StockMan table 'stocks' is missing column 'id_stk'."
        return True, "ok"
    except sqlite3.Error as exc:
        return False, str(exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def create_stockman_database(_parent) -> Tuple[bool, str]:
    """
    Creates the database if it doesn't exist and initializes tables.
    If the database already exists, it applies schema migrations and
    repairs deterministic missing links.

    This function sets up the entire database schema including tables for:
    - contracts: Stores contract information for trades
    - stocks: Stores stock details and current positions
    - transactions: Records individual trade transactions
    - corp_acts: Tracks corporate actions (bonus, splits, dividends)
    - primary_offers: Tracks IPOs, FPOs, and Rights Issues
    - offer_allotments: Tracks the application and allotment of primary offers
    - exchange_orders: Maintains exchange order details

    Returns:
        Tuple[bool, str]: A tuple containing:
            - bool: True if database (and initial workbook on new install, or
                   maintenance on existing DB) completed successfully,
                   False on failure or halted partial outcome
            - str: Success/error message describing the outcome
    """
    if os.path.exists(STOCK_DB_PATH):
        ready, diag = _verify_existing_database_readonly(STOCK_DB_PATH)
        if not ready:
            logger.error(
                "Existing StockMan database '%s' failed readiness check: %s",
                STOCK_DB_PATH,
                diag,
            )
            return (
                False,
                f"Existing database at '{STOCK_DB_PATH}' is corrupt or incomplete "
                f"and was preserved untouched: {diag}",
            )
        try:
            result = run_schema_migrations()
        except Exception as exc:
            logger.error("Existing database maintenance failed: %s", exc, exc_info=True)
            return False, f"Existing database maintenance failed: {exc}"
        unresolved = {
            name: count
            for name, count in result.get("unresolved", {}).items()
            if count > 0
        }
        summary = _format_maintenance_summary(result)
        if unresolved:
            return (
                True,
                "Database already exists. Schema migrations and link "
                "repairs applied, but verification found unresolved links. "
                "Please check the log for details.\n\n" + summary,
            )
        return (
            True,
            "Database already exists. Schema migrations, link repairs, "
            "and verification completed successfully!\n\n" + summary,
        )

    conn = None
    try:
        # Use the STOCK_DB_PATH from this module so tests can override
        # database_setup.STOCK_DB_PATH prior to calling create_database.
        if STOCK_DB_PATH != ":memory:":
            db_parent = os.path.dirname(os.path.abspath(STOCK_DB_PATH))
            if db_parent:
                os.makedirs(db_parent, exist_ok=True)
        conn = sqlite3.connect(STOCK_DB_PATH)
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")

        # ------------------- Table: contracts -------------------
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS contracts (
            id_cont INTEGER PRIMARY KEY AUTOINCREMENT,
            cont_no TEXT UNIQUE NOT NULL,
            trd_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                length(trd_dt) = 10 AND
                substr(trd_dt, 5, 1) = '-' AND
                substr(trd_dt, 8, 1) = '-' AND
                trd_dt GLOB
                '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
            ),
            settle_no INTEGER DEFAULT 0,
            settle_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                length(settle_dt) = 10 AND
                substr(settle_dt, 5, 1) = '-' AND
                substr(settle_dt, 8, 1) = '-' AND
                settle_dt GLOB
                '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
            ),
            -- number of trades in this contract
            no_of_trades INTEGER DEFAULT 1,
            brok_cont REAL DEFAULT 0.0,
            etc_cont REAL DEFAULT 0.0,
            sebi_cont REAL DEFAULT 0.0,
            gst_cont REAL DEFAULT 0.0,
            stamp_cont REAL DEFAULT 0.0,
            stt_cont REAL DEFAULT 0.0,
            igst_cont REAL DEFAULT 0.0,
            sell_chrg_cont REAL DEFAULT 0.0,
            net_amt_cont REAL DEFAULT 0.0,
            -- Applicable (Theoretical) Values
            etc_cont_applicable REAL DEFAULT 0.0,
            gst_cont_applicable REAL DEFAULT 0.0,
            stt_cont_applicable REAL DEFAULT 0.0,
            net_amt_cont_applicable REAL DEFAULT 0.0,
            tax_cont REAL GENERATED ALWAYS AS (
                gst_cont + stamp_cont + stt_cont + igst_cont
            ) STORED,
            chrg_cont REAL GENERATED ALWAYS AS (
                brok_cont + etc_cont + sebi_cont + sell_chrg_cont
            ) STORED,
            difference_cont REAL GENERATED ALWAYS AS (
                net_amt_cont - net_amt_cont_applicable
            ) STORED,
            note_cont TEXT DEFAULT ''
        );
        """)

        # ------------------- Table: stocks -------------------
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS stocks (
                    id_stk INTEGER PRIMARY KEY AUTOINCREMENT,
                    stk_code TEXT UNIQUE NOT NULL,
                    isin TEXT UNIQUE NOT NULL CHECK(
                        length(isin) = 12 AND substr(isin, 1, 2) = 'IN'
                    ),
                    company_name TEXT UNIQUE NOT NULL,
                    short_name TEXT UNIQUE NOT NULL,
                    ticker TEXT DEFAULT '', -- <--- NEW COLUMN ADDED HERE
                    sector TEXT DEFAULT '',
                    face_value REAL DEFAULT 10.0 CHECK(face_value >= 0),
                    tick REAL DEFAULT 0.01,
                    is_active INTEGER DEFAULT 1 CHECK(is_active IN (0, 1)),
                    is_etf INTEGER DEFAULT 0 CHECK(is_etf IN (0, 1)),
                    curr_avg_price REAL DEFAULT 0.0 CHECK(curr_avg_price >= 0),
                    buy_qty INTEGER DEFAULT 0,
                    sell_qty INTEGER DEFAULT 0,
                    current_qty INTEGER GENERATED ALWAYS AS (
                        buy_qty - sell_qty
                    ) STORED,
                    total_investment_amt REAL DEFAULT 0.0,
                    -- total sell amount from sells
                    sell_amt REAL DEFAULT 0.0,
                    -- total buy amount of sold qty
                    disinvestment_amt REAL DEFAULT 0.0,
                    -- total realized P&L from sells
                    rpnl_amt REAL DEFAULT 0,
                    curr_investment_amt REAL GENERATED ALWAYS AS (
                        total_investment_amt - disinvestment_amt
                    ) STORED,
                    div_amt REAL DEFAULT 0,
                    no_of_div INTEGER DEFAULT 0,
                    note_stk TEXT DEFAULT ''
                );
            """)

        # ------------------- Table: primary_offers -------------------
        # Unified table replacing 'ipos' and 'rights_issues'
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS primary_offers (
                    id_offer INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_stk INTEGER NOT NULL,
                    offer_type TEXT NOT NULL CHECK(
                        offer_type IN ('IPO', 'FPO', 'SME IPO', 'RIGHTS', 'OFS')
                    ),
                    offer_name TEXT DEFAULT '',
                    ann_dt TEXT DEFAULT '1900-01-01',
                    record_dt TEXT DEFAULT '1900-01-01',
                    open_dt TEXT DEFAULT '1900-01-01',
                    close_dt TEXT DEFAULT '1900-01-01',
                    allotment_dt TEXT DEFAULT '1900-01-01',
                    listing_dt TEXT DEFAULT '1900-01-01',
                    issue_price REAL DEFAULT 0.0,
                    ratio TEXT DEFAULT '',
                    FOREIGN KEY (id_stk)
                        REFERENCES stocks(id_stk) ON DELETE CASCADE
                );
            """)

        # ------------------- Table: transactions -------------------
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS transactions (
                    id_trd INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_stk INTEGER NOT NULL,
                    cont_no TEXT NOT NULL,
                    trd_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(trd_dt) = 10 AND
                        substr(trd_dt, 5, 1) = '-' AND
                        substr(trd_dt, 8, 1) = '-' AND
                        trd_dt GLOB
                        '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    company_name TEXT NOT NULL,
                    trade_type_trd TEXT NOT NULL CHECK(
                        trade_type_trd IN ('BUY', 'SELL')
                    ),
                    exchange TEXT DEFAULT 'NSE',
                    qty_trd INTEGER DEFAULT 0 CHECK(qty_trd >= 0),
                    -- weighted average price per unit
                    wap_unit_trd REAL DEFAULT 0.0,
                    -- brokerage per unit
                    brok_unit_trd REAL DEFAULT 0.0,
                    price_lot_trd REAL DEFAULT NULL, -- price per lot
                    -- total brokerage for the lot
                    brok_lot_trd REAL DEFAULT 0.0,
                    etc_trd REAL DEFAULT 0.0,
                    sebi_trd REAL DEFAULT 0.0,
                    sell_chrg_trd REAL DEFAULT 0.0,
                    gst_trd REAL DEFAULT 0.0,
                    stamp_trd REAL DEFAULT 0.0,
                    stt_trd INTEGER DEFAULT 0,
                    igst_trd REAL DEFAULT 0.0,
                    net_amt_trd REAL DEFAULT 0.0,
                    -- Applicable (Theoretical) Values
                    etc_trd_applicable REAL DEFAULT 0.0,
                    gst_trd_applicable REAL DEFAULT 0.0,
                    stt_trd_applicable REAL DEFAULT 0.0,
                    net_amt_trd_applicable REAL DEFAULT 0.0,
                    tax_trd REAL GENERATED ALWAYS AS (
                        gst_trd + stamp_trd + stt_trd + igst_trd
                    ) STORED,
                    chrg_trd REAL GENERATED ALWAYS AS (
                        brok_lot_trd + etc_trd + sebi_trd + sell_chrg_trd
                    ) STORED,
                    error REAL GENERATED ALWAYS AS (
                        CASE
                            WHEN trade_type_trd = 'BUY' THEN
                                net_amt_trd - price_lot_trd -
                                tax_trd - chrg_trd
                            WHEN trade_type_trd = 'SELL' THEN
                                net_amt_trd - price_lot_trd +
                                tax_trd + chrg_trd
                            ELSE NULL
                        END
                    ) STORED,
                    difference_trd REAL GENERATED ALWAYS AS (
                        net_amt_trd - net_amt_trd_applicable
                    ) STORED,
                    -- on FIFO basis
                    sold_qty INTEGER DEFAULT 0,
                    note_trd TEXT DEFAULT '',
                    FOREIGN KEY (id_stk)
                        REFERENCES stocks(id_stk) ON DELETE CASCADE,
                    FOREIGN KEY (cont_no)
                        REFERENCES contracts(cont_no) ON DELETE NO ACTION,
                    FOREIGN KEY (company_name)
                        REFERENCES stocks(company_name) ON DELETE NO ACTION
                );
            """)

        # ------------------- Table: exchange_orders -------------------
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS exchange_orders (
                    id_eo INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_trd INTEGER NOT NULL,
                    exchange_eo TEXT DEFAULT 'NSE',
                    ord_no INTEGER DEFAULT 0,
                    ord_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(ord_dt) = 10 AND
                        substr(ord_dt, 5, 1) = '-' AND
                        substr(ord_dt, 8, 1) = '-' AND
                        ord_dt GLOB
                        '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    trd_no INTEGER DEFAULT 0,
                    qty_eo INTEGER DEFAULT 0,
                    rate_eo REAL DEFAULT 0.0,
                    brok_unit_eo REAL DEFAULT 0.0,
                    net_rate_eo REAL DEFAULT 0.0,
                    net_total_eo REAL DEFAULT 0.0,
                    note_eo TEXT DEFAULT '',
                    FOREIGN KEY (id_trd)
                        REFERENCES transactions(id_trd) ON DELETE CASCADE
                );
            """)

        # ------------------- Table: sell_records -------------------
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS sell_records (
                    id_sell INTEGER PRIMARY KEY AUTOINCREMENT,
                    -- id_trd of sell transaction
                    sell_id_trd INTEGER NOT NULL,
                    -- id_trd of matched buy transaction
                    buy_id_trd INTEGER NOT NULL,
                    -- stock being sold
                    id_stk INTEGER NOT NULL,
                    -- quantity sold from this buy lot
                    sell_qty INTEGER NOT NULL CHECK(sell_qty > 0),
                    -- buy date
                    buy_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(buy_dt) = 10 AND
                        substr(buy_dt, 5, 1) = '-' AND
                        substr(buy_dt, 8, 1) = '-' AND
                        buy_dt GLOB
                        '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    -- total buy value for sell_qty
                    buy_value REAL NOT NULL,
                    -- sell date
                    sell_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(sell_dt) = 10 AND
                        substr(sell_dt, 5, 1) = '-' AND
                        substr(sell_dt, 8, 1) = '-' AND
                        sell_dt GLOB
                        '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    -- total sell value for sell_qty
                    sell_value REAL NOT NULL,
                    pnl_amt REAL GENERATED ALWAYS AS (
                        sell_value - buy_value
                    ) STORED,
                    holding_days INTEGER GENERATED ALWAYS AS (
                        julianday(sell_dt) - julianday(buy_dt)
                    ) STORED,
                    annual_return_percent REAL GENERATED ALWAYS AS (
                        CASE
                            WHEN (julianday(sell_dt) - julianday(buy_dt)) > 0
                            THEN (
                                ((sell_value - buy_value) * 365.0 /
                                 buy_value) /
                                (julianday(sell_dt) - julianday(buy_dt)) *
                                100
                            )
                            ELSE NULL
                        END
                    ) STORED,
                    FOREIGN KEY (sell_id_trd)
                        REFERENCES transactions(id_trd) ON DELETE CASCADE,
                    FOREIGN KEY (buy_id_trd)
                        REFERENCES transactions(id_trd) ON DELETE CASCADE,
                    FOREIGN KEY (id_stk)
                        REFERENCES stocks(id_stk) ON DELETE CASCADE
                );
            """)

        # ------------------- Table: computed_bank_trans -------------------

        cursor.execute("""
                CREATE TABLE IF NOT EXISTS computed_bank (
                    id_comp_bt INTEGER PRIMARY KEY AUTOINCREMENT,
                    cont_no TEXT DEFAULT '',
                    -- computed bank transaction date
                    comp_bt_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(comp_bt_dt) = 10 AND
                        substr(comp_bt_dt, 5, 1) = '-' AND
                        substr(comp_bt_dt, 8, 1) = '-' AND
                        comp_bt_dt GLOB
                        '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    comp_bt_type TEXT NOT NULL CHECK(
                        comp_bt_type IN ('CREDIT', 'DEBIT')
                    ),
                    -- comp_bt actual amount
                    comp_bt_amt REAL NOT NULL,
                    -- comp_bt applicable (theoretical) amount
                    comp_bt_amt_applicable REAL DEFAULT 0.0,
                    -- comp_bt description
                    comp_bt_desc TEXT DEFAULT '',
                    difference_bt REAL GENERATED ALWAYS AS (
                        comp_bt_amt - comp_bt_amt_applicable
                    ) STORED
                );
            """)

        # ------------------- Table: actual_bank_trans -------------------

        cursor.execute("""
                CREATE TABLE IF NOT EXISTS actual_bank (
                    id_actu_bt INTEGER PRIMARY KEY AUTOINCREMENT,
                    -- actual bank transaction date
                    actu_bt_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(actu_bt_dt) = 10 AND
                        substr(actu_bt_dt, 5, 1) = '-' AND
                        substr(actu_bt_dt, 8, 1) = '-' AND
                        actu_bt_dt GLOB
                        '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    actu_bt_type TEXT NOT NULL CHECK(
                        actu_bt_type IN ('CREDIT', 'DEBIT')
                    ),
                    -- actu_bt amount
                    actu_bt_amt REAL NOT NULL,
                    -- actu_bt description
                    actu_bt_desc TEXT DEFAULT ''
                );
            """)

        # ------------------- Table: corp_acts -------------------
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS corp_acts (
                    id_act INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_stk INTEGER NOT NULL,
                    act_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(act_dt) = 10 AND
                        substr(act_dt, 5, 1) = '-' AND
                        substr(act_dt, 8, 1) = '-' AND
                        act_dt GLOB
                        '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    -- activity type, e.g. DIVIDEND, BONUS, SPLIT, etc.
                    type_act TEXT NOT NULL,
                    -- details like '10% Dividend' or '1:2 Bonus'
                    details_act TEXT DEFAULT '',
                    -- for dividends
                    div_percent_act REAL DEFAULT 0.0,
                    div_amount_act REAL DEFAULT 0.0,
                    -- ratio for entitlement adjustments
                    ratio_old INTEGER DEFAULT 1,
                    ratio_new INTEGER DEFAULT 1,
                    note_act TEXT DEFAULT '',
                    FOREIGN KEY (id_stk)
                        REFERENCES stocks(id_stk) ON DELETE CASCADE
                );
            """)

        # ------------------- Table: dividends -------------------
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS dividends (
                    id_div INTEGER PRIMARY KEY AUTOINCREMENT,
                    -- Link to stock master; cascade deletes keep data consistent per stock
                    id_stk INTEGER NOT NULL,
                    -- Optional link to a corporate action announcement, if tracked
                    id_act INTEGER DEFAULT NULL,
                    id_comp_bt INTEGER DEFAULT NULL,
                    -- EX-DATE: trade ON/AFTER this date ⇒ buyer will NOT receive the dividend
                    ex_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(ex_dt)=10 AND substr(ex_dt,5,1)='-' AND substr(ex_dt,8,1)='-' AND
                        ex_dt GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    -- RECORD DATE: company snapshot for entitlement
                    -- (legal register)
                    record_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(record_dt)=10 AND substr(record_dt,5,1)='-' AND substr(record_dt,8,1)='-' AND
                        record_dt GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),

                    -- CREDIT DATE: when money actually lands in bank
                    credit_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(credit_dt)=10 AND substr(credit_dt,5,1)='-' AND substr(credit_dt,8,1)='-' AND
                        credit_dt GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    div_type TEXT DEFAULT 'FINAL',
                    div_percent REAL NOT NULL DEFAULT 0.0,
                    -- Immutable entitlement snapshot (prevents distortions after later splits/bonus)
                    entitled_qty INTEGER NOT NULL CHECK (entitled_qty >= 0),
                    per_share_amt REAL NOT NULL DEFAULT 0.0 CHECK (per_share_amt >= 0),
                    gross_amt REAL GENERATED ALWAYS AS (entitled_qty * per_share_amt) STORED,
                    -- Tax and reconciliation
                    tds_amt REAL NOT NULL DEFAULT 0.0 CHECK (tds_amt >= 0),
                    net_amt REAL GENERATED ALWAYS AS (gross_amt - tds_amt) STORED,
                    -- Labels/notes
                    fy_label TEXT DEFAULT '',      -- e.g., 'FY2025', 'Q3 FY25'
                    note_div TEXT DEFAULT '',
                    FOREIGN KEY (id_stk) REFERENCES stocks(id_stk) ON DELETE CASCADE,
                    FOREIGN KEY (id_act) REFERENCES corp_acts(id_act) ON DELETE SET NULL,
                    FOREIGN KEY (id_comp_bt) REFERENCES computed_bank(id_comp_bt) ON DELETE SET NULL
                );
            """)

        # ------------------- Table: offer_allotments -------------------
        # Updated to link to primary_offers and removed acct_holder
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS offer_allotments (
                    id_allot INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_stk INTEGER NOT NULL,
                    id_offer INTEGER NOT NULL,
                    tx_id INTEGER DEFAULT NULL,
                    id_comp_bt INTEGER DEFAULT NULL,
                    exchange TEXT DEFAULT 'NSE',
                    record_qty INTEGER DEFAULT 0,
                    entitlement_qty INTEGER DEFAULT 0,
                    applied_qty INTEGER DEFAULT 0,
                    allotted_qty INTEGER DEFAULT 0,
                    allotment_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(allotment_dt) = 10 AND
                        substr(allotment_dt, 5, 1) = '-' AND
                        substr(allotment_dt, 8, 1) = '-' AND
                        allotment_dt GLOB
                        '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    renounced_qty INTEGER DEFAULT 0,
                    allotted_amt REAL DEFAULT 0.0,
                    status TEXT DEFAULT '',
                    cont_no TEXT DEFAULT NULL,
                    note_allot TEXT DEFAULT '',
                    FOREIGN KEY (id_stk)
                        REFERENCES stocks(id_stk) ON DELETE CASCADE,
                    FOREIGN KEY (id_offer)
                        REFERENCES primary_offers(id_offer) ON DELETE CASCADE,
                    FOREIGN KEY (cont_no)
                        REFERENCES contracts(cont_no) ON DELETE NO ACTION,
                    FOREIGN KEY (id_comp_bt)
                        REFERENCES computed_bank(id_comp_bt) ON DELETE SET NULL,
                    FOREIGN KEY (tx_id)
                        REFERENCES transactions(id_trd) ON DELETE SET NULL
                );
            """)

        # ------------------- Table: merger -------------------
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS merger (
                    id_merger INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_act INTEGER,
                    -- id of old stock that will be taken away
                    id_stk_existing INTEGER NOT NULL,
                    -- id of new stock that will be given
                    id_stk_new INTEGER NOT NULL,
                    id_trd INTEGER DEFAULT NULL,
                    id_extinguish_trd INTEGER DEFAULT NULL,
                    id_allotment_trd INTEGER DEFAULT NULL,
                    id_comp_bt INTEGER DEFAULT NULL,
                    name TEXT DEFAULT '',
                    -- These many shares of old company will vanish
                    ratio_old INTEGER DEFAULT 1 CHECK(ratio_old > 0),
                    -- These many shares of new company will be given
                    ratio_new INTEGER DEFAULT 1 CHECK(ratio_new > 0),
                    -- These many shares of old company are held
                    held_qty INTEGER DEFAULT 0,
                    newly_allotted_qty INTEGER DEFAULT 0,
                    allotment_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(allotment_dt) = 10 AND
                        substr(allotment_dt, 5, 1) = '-' AND
                        substr(allotment_dt, 8, 1) = '-' AND
                        allotment_dt GLOB
                        '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    invested_amt REAL DEFAULT 0.0 CHECK(invested_amt >= 0),
                    -- Refund amount for fractional shares
                    refund_amt REAL DEFAULT 0.0 CHECK(refund_amt >= 0),
                    cont_no TEXT DEFAULT NULL,
                    note_allot TEXT DEFAULT '',
                    FOREIGN KEY (id_act) REFERENCES corp_acts(id_act) ON DELETE CASCADE,
                    FOREIGN KEY (id_stk_existing) REFERENCES stocks(id_stk) ON DELETE CASCADE,
                    FOREIGN KEY (id_stk_new) REFERENCES stocks(id_stk) ON DELETE CASCADE,
                    FOREIGN KEY (cont_no) REFERENCES contracts(cont_no) ON DELETE NO ACTION,
                    FOREIGN KEY (id_trd) REFERENCES transactions(id_trd) ON DELETE SET NULL,
                    FOREIGN KEY (id_extinguish_trd) REFERENCES transactions(id_trd) ON DELETE SET NULL,
                    FOREIGN KEY (id_allotment_trd) REFERENCES transactions(id_trd) ON DELETE SET NULL,
                    FOREIGN KEY (id_comp_bt) REFERENCES computed_bank(id_comp_bt) ON DELETE SET NULL
                );
            """)

        # ------------------- Table: splits -------------------
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS splits (
                    id_split INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_act INTEGER,
                    id_stk INTEGER NOT NULL,
                    id_trd INTEGER DEFAULT NULL,
                    ex_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(ex_dt) = 10 AND
                        substr(ex_dt, 5, 1) = '-' AND
                        substr(ex_dt, 8, 1) = '-' AND
                        ex_dt GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    record_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(record_dt) = 10 AND
                        substr(record_dt, 5, 1) = '-' AND
                        substr(record_dt, 8, 1) = '-' AND
                        record_dt GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    old_fv REAL NOT NULL CHECK(old_fv > 0),
                    new_fv REAL NOT NULL CHECK(new_fv > 0),
                    old_qty INTEGER NOT NULL CHECK(old_qty >= 0),
                    new_allotted_qty INTEGER NOT NULL CHECK(new_allotted_qty >= 0),
                    note_split TEXT DEFAULT '',
                    FOREIGN KEY (id_act) REFERENCES corp_acts(id_act) ON DELETE CASCADE,
                    FOREIGN KEY (id_stk) REFERENCES stocks(id_stk) ON DELETE CASCADE,
                    FOREIGN KEY (id_trd) REFERENCES transactions(id_trd) ON DELETE SET NULL
                );
            """)

        # ------------------- Table: bonus_issues -------------------
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS bonus_issues (
                    id_bonus INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_act INTEGER,
                    id_stk INTEGER NOT NULL,
                    id_trd INTEGER DEFAULT NULL,
                    ex_dt TEXT NOT NULL DEFAULT '1900-01-01',
                    record_dt TEXT NOT NULL DEFAULT '1900-01-01',
                    ratio_old INTEGER NOT NULL CHECK(ratio_old > 0),
                    ratio_new INTEGER NOT NULL CHECK(ratio_new > 0),
                    held_qty INTEGER NOT NULL CHECK(held_qty >= 0),
                    bonus_qty INTEGER NOT NULL CHECK(bonus_qty >= 0),
                    note_bonus TEXT DEFAULT '',
                    FOREIGN KEY (id_act) REFERENCES corp_acts(id_act) ON DELETE CASCADE,
                    FOREIGN KEY (id_stk) REFERENCES stocks(id_stk) ON DELETE CASCADE,
                    FOREIGN KEY (id_trd) REFERENCES transactions(id_trd) ON DELETE SET NULL
                );
            """)

        # ------------------- Table: demerger_events -------------------
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS demerger_events (
                    id_demerger INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_act INTEGER,
                    id_stk_parent INTEGER NOT NULL,
                    parent_adjustment_trd_id INTEGER DEFAULT NULL,
                    ex_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(ex_dt) = 10 AND
                        substr(ex_dt, 5, 1) = '-' AND
                        substr(ex_dt, 8, 1) = '-' AND
                        ex_dt GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    record_dt TEXT NOT NULL DEFAULT '1900-01-01' CHECK (
                        length(record_dt) = 10 AND
                        substr(record_dt, 5, 1) = '-' AND
                        substr(record_dt, 8, 1) = '-' AND
                        record_dt GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
                    ),
                    total_held_qty INTEGER DEFAULT 0,
                    total_invested_amt REAL DEFAULT 0.0,
                    note_demerger TEXT DEFAULT '',
                    FOREIGN KEY (id_act) REFERENCES corp_acts(id_act) ON DELETE CASCADE,
                    FOREIGN KEY (parent_adjustment_trd_id) REFERENCES transactions(id_trd) ON DELETE SET NULL,
                    FOREIGN KEY (id_stk_parent) REFERENCES stocks(id_stk) ON DELETE CASCADE
                );
            """)

        # ------------------- Table: demerger_allotments (Children) -------------------
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS demerger_allotments (
                    id_allotment INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_demerger INTEGER NOT NULL,
                    id_stk_child INTEGER NOT NULL,
                    id_trd INTEGER DEFAULT NULL,
                    id_comp_bt INTEGER DEFAULT NULL,
                    ratio_parent INTEGER DEFAULT 1 CHECK(ratio_parent > 0),
                    ratio_child INTEGER DEFAULT 1 CHECK(ratio_child > 0),
                    coa_percent REAL NOT NULL CHECK(coa_percent >= 0 AND coa_percent <= 100),
                    allotted_qty INTEGER DEFAULT 0,
                    transferred_cost REAL DEFAULT 0.0,
                    refund_amt REAL DEFAULT 0.0,
                    FOREIGN KEY (id_demerger) REFERENCES demerger_events(id_demerger) ON DELETE CASCADE,
                    FOREIGN KEY (id_stk_child) REFERENCES stocks(id_stk) ON DELETE CASCADE,
                    FOREIGN KEY (id_trd) REFERENCES transactions(id_trd) ON DELETE SET NULL,
                    FOREIGN KEY (id_comp_bt) REFERENCES computed_bank(id_comp_bt) ON DELETE SET NULL
                );
            """)

        # ------------------- Table: watchlist -------------------
        cursor.execute("""
                CREATE TABLE IF NOT EXISTS watchlist (
                    id_watch INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_stk INTEGER NOT NULL UNIQUE,
                    target_buy_price REAL DEFAULT 0.0,
                    target_sell_price REAL DEFAULT 0.0,
                    notes TEXT DEFAULT '',
                    FOREIGN KEY (id_stk) REFERENCES stocks(id_stk) ON DELETE CASCADE
                );
            """)

        # ------------------- Table: advice_log -------------------
        cursor.execute("""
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
                );
            """)

        # ------------------- Indexes  ---
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_transactions_id_stk ON "
            "transactions(id_stk);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_transactions_cont_no ON "
            "transactions(cont_no);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_offer_allot_id_stk ON "
            "offer_allotments(id_stk);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_offer_allot_id_offer ON "
            "offer_allotments(id_offer);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_offer_allot_id_comp_bt ON "
            "offer_allotments(id_comp_bt);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_merger_id_stk_existing ON "
            "merger(id_stk_existing);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_merger_id_stk_new ON "
            "merger(id_stk_new);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_merger_id_extinguish_trd ON "
            "merger(id_extinguish_trd);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_merger_id_allotment_trd ON "
            "merger(id_allotment_trd);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_demerger_parent_adjustment_trd ON "
            "demerger_events(parent_adjustment_trd_id);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_dividends_id_stk ON dividends(id_stk);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_dividends_ex_dt ON dividends(ex_dt);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_dividends_record_dt ON dividends(record_dt);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_dividends_credit_dt ON dividends(credit_dt);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_advice_log_date ON advice_log(advice_date);"
        )

        # ------------------- View: buy_lots -------------------
        cursor.execute("""
                CREATE VIEW IF NOT EXISTS buy_lots AS
                SELECT
                    id_trd,
                    id_stk,
                    trd_dt,
                    qty_trd,
                    sold_qty,
                    qty_trd - sold_qty AS qty_open
                FROM transactions
                WHERE trade_type_trd = 'BUY';
            """)

        # ------------------- View: gross -------------------
        cursor.execute("""
                CREATE VIEW IF NOT EXISTS view_gross_summary AS
                SELECT
                    SUM(buy_amt) AS buy_amt_gross,
                    SUM(sell_amt) AS sell_amt_gross,
                    SUM(brok_amt) AS brok_gross,
                    SUM(tax_amt) AS taxes_gross,
                    SUM(chrg_amt) AS chrg_gross,
                    SUM(total_investment_amt) AS investment_gross,
                    SUM(curr_investment_amt) AS invest_curr_gross,
                    SUM(rpnl_amt) AS real_pl_gross,
                    SUM(disinvestment_amt) AS disinvestment_gross
                FROM (
                    SELECT
                        SUM(CASE WHEN trade_type_trd = 'BUY'
                            THEN price_lot_trd ELSE 0 END) AS buy_amt,
                        SUM(CASE WHEN trade_type_trd = 'SELL'
                            THEN price_lot_trd ELSE 0 END) AS sell_amt,
                        SUM(brok_lot_trd) AS brok_amt,
                        SUM(tax_trd) AS tax_amt,
                        SUM(chrg_trd) AS chrg_amt,
                        0 AS total_investment_amt,
                        0 AS curr_investment_amt,
                        0 AS rpnl_amt,
                        0 AS disinvestment_amt
                    FROM transactions

                    UNION ALL

                    SELECT
                        0 AS buy_amt,
                        0 AS sell_amt,
                        0 AS brok_amt,
                        0 AS tax_amt,
                        0 AS chrg_amt,
                        SUM(total_investment_amt),
                        SUM(curr_investment_amt),
                        SUM(rpnl_amt),
                        SUM(disinvestment_amt)
                    FROM stocks
                );
            """)

        # ------------------- Triggers -------------------
        cursor.executescript("""
                CREATE TRIGGER IF NOT EXISTS update_stock_buy_qty_insert
                AFTER INSERT ON transactions
                WHEN NEW.trade_type_trd = 'BUY'
                BEGIN
                    UPDATE stocks
                    SET buy_qty = (
                        SELECT COALESCE(SUM(qty_trd), 0)
                        FROM transactions
                        WHERE transactions.id_stk = NEW.id_stk
                        AND transactions.trade_type_trd = 'BUY'
                    )
                    WHERE id_stk = NEW.id_stk;
                END;

                CREATE TRIGGER IF NOT EXISTS update_stock_buy_qty_update
                AFTER UPDATE OF qty_trd, trade_type_trd, id_stk ON transactions
                BEGIN
                    UPDATE stocks
                    SET buy_qty = (
                        SELECT COALESCE(SUM(qty_trd), 0)
                        FROM transactions
                        WHERE transactions.id_stk = OLD.id_stk
                        AND transactions.trade_type_trd = 'BUY'
                    )
                    WHERE id_stk = OLD.id_stk;

                    UPDATE stocks
                    SET buy_qty = (
                        SELECT COALESCE(SUM(qty_trd), 0)
                        FROM transactions
                        WHERE transactions.id_stk = NEW.id_stk
                        AND transactions.trade_type_trd = 'BUY'
                    )
                    WHERE id_stk = NEW.id_stk;
                END;

                CREATE TRIGGER IF NOT EXISTS update_stock_buy_qty_delete
                AFTER DELETE ON transactions
                WHEN OLD.trade_type_trd = 'BUY'
                BEGIN
                    UPDATE stocks
                    SET buy_qty = (
                        SELECT COALESCE(SUM(qty_trd), 0)
                        FROM transactions
                        WHERE transactions.id_stk = OLD.id_stk
                        AND transactions.trade_type_trd = 'BUY'
                    )
                    WHERE id_stk = OLD.id_stk;
                END;

                CREATE TRIGGER IF NOT EXISTS update_stock_sell_qty_insert
                AFTER INSERT ON transactions
                WHEN NEW.trade_type_trd = 'SELL'
                BEGIN
                    UPDATE stocks
                    SET sell_qty = (
                        SELECT COALESCE(SUM(qty_trd), 0)
                        FROM transactions
                        WHERE transactions.id_stk = NEW.id_stk
                        AND transactions.trade_type_trd = 'SELL'
                    )
                    WHERE id_stk = NEW.id_stk;
                END;

                CREATE TRIGGER IF NOT EXISTS update_stock_sell_qty_update
                AFTER UPDATE OF qty_trd, trade_type_trd, id_stk ON transactions
                BEGIN
                    UPDATE stocks
                    SET sell_qty = (
                        SELECT COALESCE(SUM(qty_trd), 0)
                        FROM transactions
                        WHERE transactions.id_stk = OLD.id_stk
                        AND transactions.trade_type_trd = 'SELL'
                    )
                    WHERE id_stk = OLD.id_stk;

                    UPDATE stocks
                    SET sell_qty = (
                        SELECT COALESCE(SUM(qty_trd), 0)
                        FROM transactions
                        WHERE transactions.id_stk = NEW.id_stk
                        AND transactions.trade_type_trd = 'SELL'
                    )
                    WHERE id_stk = NEW.id_stk;
                END;

                CREATE TRIGGER IF NOT EXISTS update_stock_sell_qty_delete
                AFTER DELETE ON transactions
                WHEN OLD.trade_type_trd = 'SELL'
                BEGIN
                    UPDATE stocks
                    SET sell_qty = (
                        SELECT COALESCE(SUM(qty_trd), 0)
                        FROM transactions
                        WHERE transactions.id_stk = OLD.id_stk
                        AND transactions.trade_type_trd = 'SELL'
                    )
                    WHERE id_stk = OLD.id_stk;
                END;

                CREATE TRIGGER IF NOT EXISTS update_investment_amt_insert
                AFTER INSERT ON transactions
                WHEN NEW.trade_type_trd = 'BUY'
                BEGIN
                    UPDATE stocks
                    SET total_investment_amt = (
                        SELECT COALESCE(SUM(net_amt_trd), 0)
                        FROM transactions
                        WHERE id_stk = NEW.id_stk
                        AND trade_type_trd = 'BUY'
                    )
                    WHERE id_stk = NEW.id_stk;
                END;

                CREATE TRIGGER IF NOT EXISTS update_investment_amt_update
                AFTER UPDATE OF net_amt_trd, trade_type_trd, id_stk ON
                transactions
                BEGIN
                    UPDATE stocks
                    SET total_investment_amt = (
                        SELECT COALESCE(SUM(net_amt_trd), 0)
                        FROM transactions
                        WHERE id_stk = OLD.id_stk
                        AND trade_type_trd = 'BUY'
                    )
                    WHERE id_stk = OLD.id_stk;

                    UPDATE stocks
                    SET total_investment_amt = (
                        SELECT COALESCE(SUM(net_amt_trd), 0)
                        FROM transactions
                        WHERE id_stk = NEW.id_stk
                        AND trade_type_trd = 'BUY'
                    )
                    WHERE id_stk = NEW.id_stk;
                END;

                CREATE TRIGGER IF NOT EXISTS update_investment_amt_delete
                AFTER DELETE ON transactions
                WHEN OLD.trade_type_trd = 'BUY'
                BEGIN
                    UPDATE stocks
                    SET total_investment_amt = (
                        SELECT COALESCE(SUM(net_amt_trd), 0)
                        FROM transactions
                        WHERE id_stk = OLD.id_stk
                        AND trade_type_trd = 'BUY'
                    )
                    WHERE id_stk = OLD.id_stk;
                END;

                CREATE TRIGGER IF NOT EXISTS update_sell_amt_insert
                AFTER INSERT ON transactions
                WHEN NEW.trade_type_trd = 'SELL'
                BEGIN
                    UPDATE stocks
                    SET sell_amt = (
                        SELECT COALESCE(SUM(net_amt_trd), 0)
                        FROM transactions
                        WHERE id_stk = NEW.id_stk
                        AND trade_type_trd = 'SELL'
                    )
                    WHERE id_stk = NEW.id_stk;
                END;

                CREATE TRIGGER IF NOT EXISTS update_sell_amt_update
                AFTER UPDATE OF net_amt_trd, trade_type_trd, id_stk ON
                transactions
                BEGIN
                    UPDATE stocks
                    SET sell_amt = (
                        SELECT COALESCE(SUM(net_amt_trd), 0)
                        FROM transactions
                        WHERE id_stk = OLD.id_stk
                        AND trade_type_trd = 'SELL'
                    )
                    WHERE id_stk = OLD.id_stk;

                    UPDATE stocks
                    SET sell_amt = (
                        SELECT COALESCE(SUM(net_amt_trd), 0)
                        FROM transactions
                        WHERE id_stk = NEW.id_stk
                        AND trade_type_trd = 'SELL'
                    )
                    WHERE id_stk = NEW.id_stk;
                END;

                CREATE TRIGGER IF NOT EXISTS update_sell_amt_delete
                AFTER DELETE ON transactions
                WHEN OLD.trade_type_trd = 'SELL'
                BEGIN
                    UPDATE stocks
                    SET sell_amt = (
                        SELECT COALESCE(SUM(net_amt_trd), 0)
                        FROM transactions
                        WHERE id_stk = OLD.id_stk
                        AND trade_type_trd = 'SELL'
                    )
                    WHERE id_stk = OLD.id_stk;
                END;



                -- Sanity triggers: ensure ex_dt is not after record_dt (cannot encode business days here)
                CREATE TRIGGER IF NOT EXISTS trg_dividends_ex_le_record
                BEFORE INSERT ON dividends
                FOR EACH ROW
                WHEN julianday(NEW.ex_dt) > julianday(NEW.record_dt)
                BEGIN
                    SELECT RAISE(ABORT, 'ex_dt cannot be after record_dt');
                END;

                CREATE TRIGGER IF NOT EXISTS trg_dividends_ex_le_record_upd
                BEFORE UPDATE OF ex_dt, record_dt ON dividends
                FOR EACH ROW
                WHEN julianday(NEW.ex_dt) > julianday(NEW.record_dt)
                BEGIN
                    SELECT RAISE(ABORT, 'ex_dt cannot be after record_dt (update)');
                END;

                """)

        conn.execute("BEGIN")
        _execute_sql_script(conn, INVESTMENT_SETTINGS_SCHEMA)
        conn.commit()
        conn.close()
        conn = None
        logger.info("Database created successfully at '%s'", STOCK_DB_PATH)
    except sqlite3.Error as e:
        if conn is not None:
            try:
                if conn.in_transaction:
                    conn.rollback()
            except sqlite3.Error:
                pass
            try:
                conn.close()
            except sqlite3.Error:
                pass
            conn = None
        try:
            if os.path.exists(STOCK_DB_PATH):
                os.remove(STOCK_DB_PATH)
        except OSError:
            pass
        logger.error("Database creation failed: %s", e, exc_info=True)
        return False, f"Database creation failed: {str(e)}"
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    # Export canonical FinanceManager_Data.xlsx beside the newly committed DB.
    db_dir = os.path.dirname(os.path.abspath(STOCK_DB_PATH))
    from StockMan import drive_sync
    from StockMan.export_errors import ExportOutcome
    from StockMan.workbook_config import (
        LEGACY_PORTFOLIO_WORKBOOK_PATH,
        PORTFOLIO_WORKBOOK_PATH,
    )

    excel_path = os.path.join(db_dir, os.path.basename(PORTFOLIO_WORKBOOK_PATH))
    legacy_excel_path = os.path.join(
        db_dir, os.path.basename(LEGACY_PORTFOLIO_WORKBOOK_PATH)
    )

    if os.path.exists(excel_path):
        logger.info(
            "Database created at '%s'; existing central workbook '%s' preserved untouched.",
            STOCK_DB_PATH,
            excel_path,
        )
        return (
            True,
            f"Database created successfully at '{STOCK_DB_PATH}'. "
            f"Existing portfolio workbook '{excel_path}' was preserved untouched.",
        )

    if os.path.isfile(legacy_excel_path):
        logger.warning(
            "Database created at '%s', but automatic workbook creation was halted because legacy workbook '%s' exists and '%s' does not.",
            STOCK_DB_PATH,
            legacy_excel_path,
            excel_path,
        )
        return (
            False,
            f"Database created successfully at '{STOCK_DB_PATH}', but workbook creation was halted "
            f"because legacy workbook '{legacy_excel_path}' exists and '{excel_path}' does not. "
            "The legacy workbook was preserved untouched to prevent overwriting managed-sheet data.",
        )

    try:
        with drive_sync._WORKBOOK_IO_LOCK:
            current_seq = drive_sync._WORKBOOK_MUTATION_SEQ
        export_res = drive_sync.export_portfolio_workbook(
            excel_path=excel_path,
            current_appetite=drive_sync.DEFAULT_APPETITE,
            cash_available=drive_sync.DEFAULT_CASH,
            db_path=STOCK_DB_PATH,
            sync_advice=False,
            expected_seq=current_seq,
        )
        if (
            export_res is None
            or export_res.outcome != ExportOutcome.CANONICAL_REPLACED
            or not export_res.canonical_replaced
            or not os.path.isfile(excel_path)
        ):
            outcome_label = (
                export_res.outcome.value if export_res is not None else "unknown"
            )
            saved_info = (
                f" (saved_path='{export_res.saved_path}')"
                if export_res is not None and export_res.saved_path
                else ""
            )
            diag = f"exporter returned outcome '{outcome_label}'{saved_info}"
            logger.error(
                "Database created at '%s', but canonical workbook '%s' was not confirmed: %s",
                STOCK_DB_PATH,
                excel_path,
                diag,
            )
            return (
                False,
                f"Database created successfully at '{STOCK_DB_PATH}', "
                f"but FinanceManager_Data.xlsx could not be created at '{excel_path}': {diag}. "
                "The database has been retained; restart StockMan or run export to create the workbook.",
            )
    except Exception as exc:
        logger.error(
            "Database created at '%s', but FinanceManager_Data.xlsx export failed: %s",
            STOCK_DB_PATH,
            exc,
            exc_info=True,
        )
        return (
            False,
            f"Database created successfully at '{STOCK_DB_PATH}', "
            f"but FinanceManager_Data.xlsx could not be created at '{excel_path}': {exc}. "
            "The database has been retained; restart StockMan or run export to create the workbook.",
        )

    logger.info(
        "First-installation setup completed: database='%s', workbook='%s'",
        STOCK_DB_PATH,
        excel_path,
    )
    return (
        True,
        f"Database and portfolio workbook created successfully!\n\n"
        f"Database: {STOCK_DB_PATH}\nWorkbook: {excel_path}",
    )


create_database = create_stockman_database
