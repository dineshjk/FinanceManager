# -*- coding: utf-8 -*-
# tests/test_triggers.py
"""
Pytest Suite for Primary Offer Allotments & Production Database Triggers.

Historical Architecture Note:
    Earlier versions of StockMan stored IPOs and Rights Issues in separate `ipos` and
    `rights_issues` tables and relied on an inline SQLite trigger (`trg_allotment_create_tx`)
    to create `contracts` and `transactions` rows when `offer_allotments` transitioned to
    `status = 'ALLOTTED'` with `allotted_qty > 0` and `tx_id IS NULL`.

    In the current production schema (`StockMan/stock_database_setup.py`):
        • `ipos` and `rights_issues` were superseded by the unified `primary_offers` table
          (`offer_type IN ('IPO', 'FPO', 'SME IPO', 'RIGHTS', 'OFS')`), referenced by
          `offer_allotments(id_offer)` with `ON DELETE CASCADE`.
        • `trg_allotment_create_tx` was removed from SQLite triggers and replaced by
          application-layer orchestration (`StockMan.trade_utils.process_allotment`, invoked by
          `StockMan.offers.add_offer_allotment` and `StockMan.ipo`), which creates the
          `contracts` (`PO_<id_allot>`), `BUY` `transactions`, and `computed_bank` (`DEBIT`)
          records and links `tx_id`, `cont_no`, and `id_comp_bt` on `offer_allotments`.
        • Inserting the `BUY` trade in `transactions` fires the actual production SQLite
          triggers (`update_stock_buy_qty_insert`, `update_investment_amt_insert`) to update
          `stocks.buy_qty`, `stocks.current_qty`, `stocks.total_investment_amt`, and
          `stocks.curr_investment_amt`.

Key Scenarios Tested:
    • Production schema structure, indexes, CHECK constraints, and installed SQLite triggers.
    • Preservation of the original Rights allotment transition (`APPLIED` -> `ALLOTTED`),
      guarding zero-quantity and idempotent (`tx_id IS NOT NULL`) states.
    • Primary offer creation & allotment via `StockMan.offers` plus duplicate contract and
      foreign-key constraint enforcement.
    • Foreign-key enforced cleanup ordering (`primary_offers` cascade, `transactions` delete
      triggers, `computed_bank`, and `contracts`) leaving zero orphaned records.
"""

import importlib
import logging
import os
import sqlite3
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest

_LIVE_LOG_TARGET = os.path.normcase(
    str((Path(__file__).resolve().parent.parent / "log" / "stock_portfolio.log").resolve())
)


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
try:
    _import_root_logger.handlers[:] = [
        h for h in _import_root_logger.handlers if not _is_live_portfolio_log_handler(h)
    ]
    if not _import_root_logger.handlers:
        _import_null_handler = logging.NullHandler()
        _import_root_logger.addHandler(_import_null_handler)

    globals_mod = importlib.import_module("Shared.globals")
    db_setup = importlib.import_module("StockMan.stock_database_setup")
    offers_mod = importlib.import_module("StockMan.offers")
    trade_utils_mod = importlib.import_module("StockMan.trade_utils")
    from Shared.globals import STOCK_DB_PATH
finally:
    if _import_null_handler is not None:
        _import_root_logger.removeHandler(_import_null_handler)
    _import_root_logger.handlers[:] = _orig_import_handlers
    _import_root_logger.setLevel(_orig_import_level)


def _resolve_sqlite_target(database) -> Path:
    """Resolve a SQLite path or local `file:` URI into an absolute `Path`."""
    db_str = (
        os.fsdecode(os.fspath(database))
        if isinstance(database, (os.PathLike, bytes))
        else str(database)
    )
    if db_str.startswith("file:"):
        uri_body = db_str[5:].split("?", 1)[0].split("#", 1)[0]
        if uri_body.startswith("//"):
            if uri_body.startswith("///"):
                raw_path = uri_body[2:]
            elif uri_body.lower().startswith("//localhost/"):
                raw_path = uri_body[len("//localhost") :]
            else:
                raise AssertionError(f"Refusing non-local SQLite URI: {db_str}")
        else:
            raw_path = uri_body
        raw_path = unquote(raw_path)
        if not raw_path:
            raise AssertionError(f"Refusing empty SQLite URI path: {db_str}")
        if raw_path.startswith("/") and len(raw_path) > 2 and raw_path[2] == ":":
            raw_path = raw_path[1:]
        return Path(raw_path).resolve()
    return Path(db_str).resolve()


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


def _redirect_stockman_paths(
    target_db: Path,
    backup_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Redirect every relevant StockMan DB and backup path alias into tmp_path."""
    db_str = str(target_db)
    backup_str = str(backup_dir)
    monkeypatch.setattr(globals_mod, "STOCK_DB_PATH", db_str)
    monkeypatch.setattr(db_setup, "STOCK_DB_PATH", db_str)
    monkeypatch.setattr(db_setup, "DEFAULT_BACKUP_DIR", backup_str)
    monkeypatch.setattr(sys.modules[__name__], "STOCK_DB_PATH", db_str)

    for mod_name, mod in list(sys.modules.items()):
        if mod is not None and mod_name.startswith("StockMan.") and hasattr(mod, "STOCK_DB_PATH"):
            monkeypatch.setattr(mod, "STOCK_DB_PATH", db_str)


@pytest.fixture(autouse=True)
def isolated_triggers_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Initialize an isolated production StockMan DB with guarded connections and logging."""
    tmp_db = tmp_path / "test_triggers.db"
    tmp_backup_dir = tmp_path / "Backup"
    tmp_backup_dir.mkdir(parents=True, exist_ok=True)
    temp_log_path = tmp_path / "test_triggers.log"
    tmp_root = tmp_path.resolve()

    root_logger = logging.getLogger()
    orig_root_level = root_logger.level
    saved_logger_handlers: list[tuple[logging.Logger, list[logging.Handler]]] = []
    temp_file_handler: logging.FileHandler | None = None
    opened_conns: list[sqlite3.Connection] = []
    orig_connect = sqlite3.connect

    def _guarded_connect(database, *args, **kwargs):
        db_str = (
            os.fsdecode(os.fspath(database))
            if isinstance(database, (os.PathLike, bytes))
            else str(database)
        )
        query = db_str.split("?", 1)[1].lower() if "?" in db_str else ""
        assert (
            db_str.strip() != ""
            and db_str != ":memory:"
            and not db_str.lower().startswith("file::memory:")
            and not (db_str.startswith("file:") and "mode=memory" in query)
        ), f"Unexpected in-memory or empty DB connection: {db_str!r}"
        resolved = _resolve_sqlite_target(database)
        assert resolved.is_relative_to(tmp_root), (
            f"Refusing non-temporary DB connection: {resolved}"
        )
        conn = orig_connect(database, *args, **kwargs)
        opened_conns.append(conn)
        return conn

    test_failed = False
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
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        _redirect_stockman_paths(tmp_db, tmp_backup_dir, monkeypatch)

        init_start_idx = len(opened_conns)
        ok, msg = db_setup.create_stockman_database(None)
        assert ok is True, msg
        for init_conn in opened_conns[init_start_idx:]:
            init_conn.close()

        yield str(tmp_db)
    except BaseException:
        test_failed = True
        raise
    finally:
        close_errors: list[Exception] = []
        for conn in opened_conns:
            try:
                conn.close()
            except Exception as exc:
                close_errors.append(exc)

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

        if not test_failed:
            assert not close_errors, f"Failed closing SQLite connections: {close_errors}"
            for conn in opened_conns:
                with pytest.raises(sqlite3.ProgrammingError):
                    conn.execute("SELECT 1")


def _open_fk_connection(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _insert_synthetic_stock(
    cur: sqlite3.Cursor,
    stk_code: str,
    isin: str,
    company_name: str,
) -> int:
    cur.execute(
        """
        INSERT INTO stocks (stk_code, isin, company_name, short_name)
        VALUES (?, ?, ?, ?)
        """,
        (stk_code, isin, company_name, stk_code),
    )
    return cur.lastrowid


def test_production_schema_replaces_legacy_allotment_trigger_and_tables(isolated_triggers_db):
    """Verify production schema tables, indexes, triggers, and `offer_type` CHECK constraint."""
    conn = _open_fk_connection(isolated_triggers_db)
    try:
        cur = conn.cursor()

        cur.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        tables = {row[0] for row in cur.fetchall()}
        assert "primary_offers" in tables
        assert "offer_allotments" in tables
        assert "contracts" in tables
        assert "transactions" in tables
        assert "computed_bank" in tables
        # Obsolete tables must not exist in current production schema.
        assert "rights_issues" not in tables
        assert "ipos" not in tables

        cur.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        indexes = {row[0] for row in cur.fetchall()}
        assert {
            "idx_offer_allot_id_stk",
            "idx_offer_allot_id_offer",
            "idx_offer_allot_id_comp_bt",
            "idx_transactions_id_stk",
            "idx_transactions_cont_no",
        }.issubset(indexes)

        cur.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        triggers = {row[0] for row in cur.fetchall()}
        expected_production_triggers = {
            "update_stock_buy_qty_insert",
            "update_stock_buy_qty_update",
            "update_stock_buy_qty_delete",
            "update_stock_sell_qty_insert",
            "update_stock_sell_qty_update",
            "update_stock_sell_qty_delete",
            "update_investment_amt_insert",
            "update_investment_amt_update",
            "update_investment_amt_delete",
            "update_sell_amt_insert",
            "update_sell_amt_update",
            "update_sell_amt_delete",
            "trg_dividends_ex_le_record",
            "trg_dividends_ex_le_record_upd",
        }
        assert expected_production_triggers.issubset(triggers)
        # Historical trigger was superseded by trade_utils.process_allotment().
        assert "trg_allotment_create_tx" not in triggers

        id_stk = _insert_synthetic_stock(cur, "SCHEMA1", "IN0000000101", "Schema Test Co")
        with pytest.raises(sqlite3.IntegrityError):
            cur.execute(
                """
                INSERT INTO primary_offers (id_stk, offer_type, offer_name)
                VALUES (?, ?, ?)
                """,
                (id_stk, "INVALID_TYPE", "Bad Offer"),
            )
        conn.rollback()
    finally:
        conn.close()


def test_rights_allotment_transition_creates_contract_trade_bank_and_fires_stock_triggers(
    isolated_triggers_db,
):
    """Verify `process_allotment` handles APPLIED->ALLOTTED transition, stock triggers, and idempotency."""
    conn = _open_fk_connection(isolated_triggers_db)
    try:
        cur = conn.cursor()
        id_stk = _insert_synthetic_stock(
            cur, "TESTCO", "IN0000000102", "Test Company Pvt Ltd"
        )

        cur.execute(
            """
            INSERT INTO primary_offers (
                id_stk, offer_type, offer_name, allotment_dt, issue_price, ratio
            )
            VALUES (?, 'RIGHTS', ?, ?, ?, ?)
            """,
            (id_stk, "Test Rights Issue", "2025-04-20", 10.0, "1:5"),
        )
        id_offer = cur.lastrowid

        cur.execute(
            """
            INSERT INTO offer_allotments (
                id_stk, id_offer, applied_qty, allotted_qty,
                allotted_amt, status, allotment_dt
            )
            VALUES (?, ?, ?, ?, ?, 'APPLIED', ?)
            """,
            (id_stk, id_offer, 50, 0, 0.0, "2025-04-20"),
        )
        id_allot = cur.lastrowid
        conn.commit()

        # Zero-allotment state must not create settlement records.
        trade_utils_mod.process_allotment(id_allot, cursor=cur)
        conn.commit()
        assert cur.execute("SELECT COUNT(*) FROM contracts").fetchone()[0] == 0
        assert cur.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0
        assert cur.execute("SELECT COUNT(*) FROM computed_bank").fetchone()[0] == 0
        assert (
            cur.execute(
                "SELECT tx_id FROM offer_allotments WHERE id_allot = ?", (id_allot,)
            ).fetchone()[0]
            is None
        )

        # Transition to ALLOTTED with positive quantity and amount.
        cur.execute(
            """
            UPDATE offer_allotments
            SET allotted_qty = ?, allotted_amt = ?, status = 'ALLOTTED'
            WHERE id_allot = ?
            """,
            (50, 500.0, id_allot),
        )
        # Raw SQL update alone no longer creates rows via DB trigger; production code
        # executes process_allotment() within the transaction.
        assert cur.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0

        trade_utils_mod.process_allotment(id_allot, cursor=cur)
        conn.commit()

        expected_cont_no = f"PO_{id_allot}"
        expected_settle_no = int(f"111{id_allot}")

        cur.execute(
            """
            SELECT cont_no, trd_dt, settle_no, settle_dt, no_of_trades, net_amt_cont
            FROM contracts
            """
        )
        contracts = cur.fetchall()
        assert contracts == [
            (expected_cont_no, "2025-04-20", expected_settle_no, "2025-04-20", 1, 500.0)
        ]

        cur.execute(
            """
            SELECT id_trd, id_stk, cont_no, trd_dt, company_name, trade_type_trd,
                   qty_trd, wap_unit_trd, price_lot_trd, net_amt_trd, note_trd
            FROM transactions
            """
        )
        transactions = cur.fetchall()
        assert len(transactions) == 1
        id_trd = transactions[0][0]
        assert transactions[0][1:] == (
            id_stk,
            expected_cont_no,
            "2025-04-20",
            "Test Company Pvt Ltd",
            "BUY",
            50,
            10.0,
            500.0,
            500.0,
            "Primary Offer Allotment",
        )

        cur.execute(
            """
            SELECT id_comp_bt, cont_no, comp_bt_dt, comp_bt_type,
                   comp_bt_amt, comp_bt_desc
            FROM computed_bank
            """
        )
        bank_rows = cur.fetchall()
        assert len(bank_rows) == 1
        id_comp_bt = bank_rows[0][0]
        assert bank_rows[0][1:] == (
            expected_cont_no,
            "2025-04-20",
            "DEBIT",
            500.0,
            "Primary Offer Allotment",
        )

        cur.execute(
            "SELECT tx_id, cont_no, id_comp_bt FROM offer_allotments WHERE id_allot = ?",
            (id_allot,),
        )
        assert cur.fetchone() == (id_trd, expected_cont_no, id_comp_bt)

        # Verify actual production SQLite triggers updated stock aggregates.
        cur.execute(
            """
            SELECT buy_qty, current_qty, total_investment_amt, curr_investment_amt
            FROM stocks WHERE id_stk = ?
            """,
            (id_stk,),
        )
        assert cur.fetchone() == (50, 50, 500.0, 500.0)

        # Idempotency: re-running process_allotment once tx_id is populated creates no duplicates.
        trade_utils_mod.process_allotment(id_allot, cursor=cur)
        conn.commit()
        assert cur.execute("SELECT COUNT(*) FROM contracts").fetchone()[0] == 1
        assert cur.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
        assert cur.execute("SELECT COUNT(*) FROM computed_bank").fetchone()[0] == 1
    finally:
        conn.close()


def test_ipo_offer_allotment_via_offers_module_and_constraints(isolated_triggers_db):
    """Verify `add_ipo`/`add_offer_allotment` linkage and UNIQUE/FK constraints."""
    conn = _open_fk_connection(isolated_triggers_db)
    try:
        cur = conn.cursor()
        id_stk = _insert_synthetic_stock(cur, "IPOCO", "IN0000000103", "IPO Test Ltd")
        conn.commit()
    finally:
        conn.close()

    id_offer = offers_mod.add_ipo(
        id_stk=id_stk,
        offer_name="IPO Test Offer",
        ann_dt="2025-05-01",
        open_dt="2025-05-05",
        close_dt="2025-05-07",
        allotment_dt="2025-05-12",
        listing_dt="2025-05-15",
        issue_price=125.0,
    )
    assert id_offer > 0

    offers_mod.add_offer_allotment(
        id_stk=id_stk,
        id_offer=id_offer,
        exchange="NSE",
        applied_qty=20,
        allotted_qty=12,
        allotted_amt=1500.0,
        status="ALLOTTED",
        allotment_dt="2025-05-12",
    )

    verify_conn = _open_fk_connection(isolated_triggers_db)
    try:
        cur = verify_conn.cursor()
        cur.execute(
            """
            SELECT id_allot, tx_id, cont_no, id_comp_bt
            FROM offer_allotments
            WHERE id_offer = ?
            """,
            (id_offer,),
        )
        row = cur.fetchone()
        assert row is not None
        id_allot, tx_id, cont_no, id_comp_bt = row
        assert cont_no == f"PO_{id_allot}"
        assert tx_id is not None
        assert id_comp_bt is not None

        cur.execute(
            "SELECT buy_qty, total_investment_amt FROM stocks WHERE id_stk = ?",
            (id_stk,),
        )
        assert cur.fetchone() == (12, 1500.0)

        # Duplicate contract numbers must be rejected by contracts.cont_no UNIQUE constraint.
        with pytest.raises(sqlite3.IntegrityError):
            cur.execute(
                """
                INSERT INTO contracts (cont_no, trd_dt, settle_no, settle_dt, no_of_trades)
                VALUES (?, ?, ?, ?, ?)
                """,
                (cont_no, "2025-05-12", 1, "2025-05-12", 1),
            )
        verify_conn.rollback()

        # Foreign key must reject allotment referencing non-existent primary offer.
        with pytest.raises(sqlite3.IntegrityError):
            cur.execute(
                """
                INSERT INTO offer_allotments (
                    id_stk, id_offer, allotted_qty, allotted_amt, status, allotment_dt
                )
                VALUES (?, ?, ?, ?, 'ALLOTTED', ?)
                """,
                (id_stk, 999999, 1, 100.0, "2025-05-12"),
            )
        verify_conn.rollback()
    finally:
        verify_conn.close()


def test_allotment_foreign_key_cleanup_order_and_trigger_reset(isolated_triggers_db):
    """Verify FK delete protection and dependency-ordered cleanup resetting stock aggregates."""
    conn = _open_fk_connection(isolated_triggers_db)
    try:
        cur = conn.cursor()
        id_stk = _insert_synthetic_stock(cur, "CLNCO", "IN0000000104", "Cleanup Co Ltd")
        cur.execute(
            """
            INSERT INTO primary_offers (id_stk, offer_type, offer_name, allotment_dt, issue_price)
            VALUES (?, 'IPO', 'Cleanup IPO', '2025-06-01', 50.0)
            """,
            (id_stk,),
        )
        id_offer = cur.lastrowid

        cur.execute(
            """
            INSERT INTO offer_allotments (
                id_stk, id_offer, applied_qty, allotted_qty, allotted_amt, status, allotment_dt
            )
            VALUES (?, ?, 10, 10, 500.0, 'ALLOTTED', '2025-06-01')
            """,
            (id_stk, id_offer),
        )
        id_allot = cur.lastrowid
        trade_utils_mod.process_allotment(id_allot, cursor=cur)
        conn.commit()

        cur.execute(
            "SELECT tx_id, cont_no, id_comp_bt FROM offer_allotments WHERE id_allot = ?",
            (id_allot,),
        )
        tx_id, cont_no, id_comp_bt = cur.fetchone()

        # Deleting contracts before dependent rows must fail under PRAGMA foreign_keys = ON.
        with pytest.raises(sqlite3.IntegrityError):
            cur.execute("DELETE FROM contracts WHERE cont_no = ?", (cont_no,))
        conn.rollback()

        # Clean up in production dependency order:
        # 1. Deleting primary_offers cascades to offer_allotments.
        cur.execute("DELETE FROM primary_offers WHERE id_offer = ?", (id_offer,))
        # 2. Deleting the BUY transaction triggers stock aggregate recalculation back to 0.
        cur.execute("DELETE FROM transactions WHERE id_trd = ?", (tx_id,))
        # 3. Deleting computed_bank and contracts leaves no orphans.
        cur.execute("DELETE FROM computed_bank WHERE id_comp_bt = ?", (id_comp_bt,))
        cur.execute("DELETE FROM contracts WHERE cont_no = ?", (cont_no,))
        conn.commit()

        assert cur.execute("SELECT COUNT(*) FROM primary_offers").fetchone()[0] == 0
        assert cur.execute("SELECT COUNT(*) FROM offer_allotments").fetchone()[0] == 0
        assert cur.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0
        assert cur.execute("SELECT COUNT(*) FROM computed_bank").fetchone()[0] == 0
        assert cur.execute("SELECT COUNT(*) FROM contracts").fetchone()[0] == 0

        cur.execute(
            """
            SELECT buy_qty, current_qty, total_investment_amt, curr_investment_amt
            FROM stocks WHERE id_stk = ?
            """,
            (id_stk,),
        )
        assert cur.fetchone() == (0, 0, 0.0, 0.0)
    finally:
        conn.close()
