# -*- coding: utf-8 -*-
# tests/test_integration_triggers.py
"""
Integration Tests for Relational Triggers & Cascade Constraints.

This test suite verifies that SQLite triggers, link repairs, and foreign-key constraints
maintain strict relational parity across dependent tables upon inserts and updates.

Key Scenarios Tested:
    • Primary offer allotment linkage repair (`tx_id` and `id_comp_bt`).
    • Dividend `ex_dt` vs `record_dt` BEFORE INSERT / BEFORE UPDATE trigger validation.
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
def tmp_db_path_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Create an isolated temporary StockMan DB with guarded connections and logging."""
    tmp_db = tmp_path / "test_stockman.db"
    tmp_backup_dir = tmp_path / "Backup"
    tmp_backup_dir.mkdir(parents=True, exist_ok=True)
    temp_log_path = tmp_path / "test_integration_triggers.log"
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
        # create_stockman_database() opens a connection without closing it; close any
        # leaked initialization connections immediately while keeping them tracked.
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


def test_offer_allotment_link_repair_primary_offer(tmp_db_path_fixture):
    """Verify `repair_existing_links` restores `offer_allotments.tx_id` and `id_comp_bt`."""
    conn = sqlite3.connect(tmp_db_path_fixture)
    try:
        cur = conn.cursor()
        cur.execute("PRAGMA foreign_keys = ON;")

        cur.execute(
            """
            INSERT INTO stocks (stk_code, isin, company_name, short_name)
            VALUES (?, ?, ?, ?)
            """,
            ("ABC", "IN0000000001", "ABC Ltd", "ABC"),
        )
        id_stk = cur.lastrowid

        cur.execute(
            """
            INSERT INTO primary_offers (
                id_stk, offer_type, offer_name, ann_dt, record_dt,
                open_dt, close_dt, allotment_dt, listing_dt, issue_price
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                id_stk,
                "IPO",
                "ABC IPO",
                "2025-04-01",
                "2025-04-05",
                "2025-04-10",
                "2025-04-12",
                "2025-04-20",
                "2025-04-25",
                20.0,
            ),
        )
        id_offer = cur.lastrowid

        cur.execute(
            """
            INSERT INTO contracts (
                cont_no, trd_dt, settle_no, settle_dt, no_of_trades
            ) VALUES (?, ?, ?, ?, ?)
            """,
            ("IPO1", "2025-04-20", 1111, "2025-04-20", 1),
        )

        cur.execute(
            """
            INSERT INTO transactions (
                id_stk, cont_no, trd_dt, company_name, trade_type_trd,
                exchange, qty_trd, wap_unit_trd, brok_unit_trd,
                price_lot_trd, brok_lot_trd, etc_trd, sebi_trd,
                sell_chrg_trd, gst_trd, stamp_trd, stt_trd, igst_trd,
                net_amt_trd, note_trd
            ) VALUES (?, ?, ?, ?, 'BUY', 'NSE', ?, ?, 0.0, ?, 0.0, 0.0,
                      0.0, 0.0, 0.0, 0.0, 0.0, 0.0, ?, ?)
            """,
            (
                id_stk,
                "IPO1",
                "2025-04-20",
                "ABC Ltd",
                5,
                20.0,
                100.0,
                100.0,
                "Allotment from offer",
            ),
        )
        id_trd = cur.lastrowid

        cur.execute(
            """
            INSERT INTO computed_bank (
                cont_no, comp_bt_dt, comp_bt_type, comp_bt_amt,
                comp_bt_amt_applicable, comp_bt_desc
            ) VALUES (?, ?, 'DEBIT', ?, ?, ?)
            """,
            (
                "IPO1",
                "2025-04-20",
                100.0,
                100.0,
                "IPO allotment debit",
            ),
        )
        id_comp_bt = cur.lastrowid

        cur.execute(
            """
            INSERT INTO offer_allotments (
                id_stk, id_offer, record_qty, entitlement_qty,
                applied_qty, allotted_qty, allotment_dt, allotted_amt,
                status, cont_no
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                id_stk,
                id_offer,
                0,
                0,
                5,
                5,
                "2025-04-20",
                100.0,
                "ALLOTTED",
                "IPO1",
            ),
        )
        id_allot = cur.lastrowid
        conn.commit()

        repairs = db_setup.repair_existing_links(tmp_db_path_fixture)
        unresolved = db_setup.verify_existing_links(tmp_db_path_fixture)

        assert repairs["offer_allotments.tx_id"] >= 1
        assert repairs["offer_allotments.id_comp_bt"] >= 1
        assert unresolved["offer_allotments.tx_id"] == 0
        assert unresolved["offer_allotments.id_comp_bt"] == 0

        cur.execute(
            "SELECT tx_id, id_comp_bt FROM offer_allotments WHERE id_allot = ?",
            (id_allot,),
        )
        tx_id, linked_comp_bt = cur.fetchone()
        assert tx_id == id_trd
        assert linked_comp_bt == id_comp_bt
    finally:
        conn.close()


def test_dividend_triggers_reject_invalid_ex_record_dates(tmp_db_path_fixture):
    """Verify `dividends` INSERT/UPDATE triggers reject `ex_dt > record_dt`."""
    conn = sqlite3.connect(tmp_db_path_fixture)
    try:
        cur = conn.cursor()
        cur.execute("PRAGMA foreign_keys = ON;")

        cur.execute(
            """
            INSERT INTO stocks (stk_code, isin, company_name, short_name)
            VALUES (?, ?, ?, ?)
            """,
            ("DIV", "IN0000000002", "Dividend Ltd", "DIV"),
        )
        id_stk = cur.lastrowid
        conn.commit()

        with pytest.raises(
            sqlite3.IntegrityError,
            match="ex_dt cannot be after record_dt",
        ):
            cur.execute(
                """
                INSERT INTO dividends (
                    id_stk, ex_dt, record_dt, credit_dt, div_type,
                    div_percent, entitled_qty, per_share_amt, tds_amt
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    id_stk,
                    "2025-05-02",
                    "2025-05-01",
                    "2025-05-10",
                    "FINAL",
                    10.0,
                    100,
                    2.0,
                    0.0,
                ),
            )

        cur.execute(
            """
            INSERT INTO dividends (
                id_stk, ex_dt, record_dt, credit_dt, div_type,
                div_percent, entitled_qty, per_share_amt, tds_amt
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                id_stk,
                "2025-05-01",
                "2025-05-01",
                "2025-05-10",
                "FINAL",
                10.0,
                100,
                2.0,
                0.0,
            ),
        )
        id_div = cur.lastrowid
        conn.commit()

        with pytest.raises(
            sqlite3.IntegrityError,
            match=r"ex_dt cannot be after record_dt \(update\)",
        ):
            cur.execute(
                "UPDATE dividends SET ex_dt = ?, record_dt = ? WHERE id_div = ?",
                ("2025-05-03", "2025-05-01", id_div),
            )
        conn.rollback()

        cur.execute(
            "SELECT ex_dt, record_dt FROM dividends WHERE id_div = ?",
            (id_div,),
        )
        assert cur.fetchone() == ("2025-05-01", "2025-05-01")
    finally:
        conn.close()
