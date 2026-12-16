# -*- coding: utf-8 -*-
# tests/test_stock_aggregate_triggers.py
"""
Integration Tests for Stock Holding Aggregate Triggers.

This test suite validates automated database triggers that maintain aggregated holding
quantities and investment/sales balances upon trade inserts, updates, and deletions.

Key Scenarios Tested:
    • Live recalculation of cumulative buy/sell share balances and amounts on stock change.
    • Trigger updates to `stocks.buy_qty`, `stocks.sell_qty`, `stocks.current_qty`,
      `stocks.total_investment_amt`, `stocks.curr_investment_amt`, and `stocks.sell_amt`
      across INSERT, UPDATE, and DELETE operations.
"""

import importlib
import logging
import os
import sqlite3
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest

tests_dir = Path(__file__).resolve().parent
project_root = tests_dir.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

_LIVE_LOG_TARGET = os.path.normcase(
    str((project_root / "log" / "stock_portfolio.log").resolve())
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
def isolated_stock_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Initialize an isolated StockMan DB in tmp_path with guarded connections and logging."""
    db_path = tmp_path / "trigger_test.sqlite"
    backup_dir = tmp_path / "Backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    temp_log_path = tmp_path / "test_stock_aggregate_triggers.log"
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
        _redirect_stockman_paths(db_path, backup_dir, monkeypatch)

        init_start_idx = len(opened_conns)
        ok, msg = db_setup.create_stockman_database(None)
        assert ok, msg
        for init_conn in opened_conns[init_start_idx:]:
            init_conn.close()

        yield str(db_path)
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


def _open_guarded_connection(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _insert_stock(cur: sqlite3.Cursor, stk_code: str, company_name: str) -> int:
    cur.execute(
        """
        INSERT INTO stocks (stk_code, isin, company_name, short_name)
        VALUES (?, ?, ?, ?)
        """,
        (
            stk_code,
            f"IN{stk_code:0<10}",
            company_name,
            stk_code,
        ),
    )
    return cur.lastrowid


def _insert_contract(cur: sqlite3.Cursor, cont_no: str, trd_dt: str) -> None:
    cur.execute(
        """
        INSERT INTO contracts (cont_no, trd_dt, settle_no, settle_dt, no_of_trades)
        VALUES (?, ?, ?, ?, ?)
        """,
        (cont_no, trd_dt, 1, trd_dt, 1),
    )


def _insert_transaction(
    cur: sqlite3.Cursor,
    *,
    id_stk: int,
    cont_no: str,
    trd_dt: str,
    company_name: str,
    trade_type: str,
    qty: int,
    net_amt: float,
) -> int:
    """Insert a synthetic `transactions` row and return its generated `id_trd`."""
    cur.execute(
        """
        INSERT INTO transactions (
            id_stk, cont_no, trd_dt, company_name, trade_type_trd,
            exchange, qty_trd, wap_unit_trd, brok_unit_trd,
            price_lot_trd, brok_lot_trd, etc_trd, sebi_trd,
            sell_chrg_trd, gst_trd, stamp_trd, stt_trd, igst_trd,
            net_amt_trd
        )
        VALUES (?, ?, ?, ?, ?, 'NSE', ?, 10.0, 0.0, ?, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, ?)
        """,
        (
            id_stk,
            cont_no,
            trd_dt,
            company_name,
            trade_type,
            qty,
            net_amt,
            net_amt,
        ),
    )
    return cur.lastrowid


def test_buy_triggers_move_quantities_and_investment_on_stock_change(isolated_stock_db):
    """Verify updating a BUY transaction's `id_stk` transfers qty and investment totals."""
    conn = _open_guarded_connection(isolated_stock_db)
    try:
        cur = conn.cursor()
        alpha_id = _insert_stock(cur, "ALPHA", "Alpha Ltd")
        beta_id = _insert_stock(cur, "BETA", "Beta Ltd")
        _insert_contract(cur, "CNT-1", "2025-01-01")
        tx_id = _insert_transaction(
            cur,
            id_stk=alpha_id,
            cont_no="CNT-1",
            trd_dt="2025-01-01",
            company_name="Alpha Ltd",
            trade_type="BUY",
            qty=10,
            net_amt=1000.0,
        )
        conn.commit()

        cur.execute(
            "SELECT buy_qty, current_qty, total_investment_amt, curr_investment_amt "
            "FROM stocks WHERE id_stk = ?",
            (alpha_id,),
        )
        assert cur.fetchone() == (10, 10, 1000.0, 1000.0)

        cur.execute(
            """
            UPDATE transactions
            SET id_stk = ?, company_name = ?
            WHERE id_trd = ?
            """,
            (beta_id, "Beta Ltd", tx_id),
        )
        conn.commit()

        cur.execute(
            "SELECT buy_qty, current_qty, total_investment_amt, curr_investment_amt "
            "FROM stocks WHERE id_stk = ?",
            (alpha_id,),
        )
        assert cur.fetchone() == (0, 0, 0.0, 0.0)

        cur.execute(
            "SELECT buy_qty, current_qty, total_investment_amt, curr_investment_amt "
            "FROM stocks WHERE id_stk = ?",
            (beta_id,),
        )
        assert cur.fetchone() == (10, 10, 1000.0, 1000.0)
    finally:
        conn.close()


def test_sell_triggers_move_quantities_and_amounts_on_stock_change(isolated_stock_db):
    """Verify updating a SELL transaction's `id_stk` transfers sell qty and sell amount."""
    conn = _open_guarded_connection(isolated_stock_db)
    try:
        cur = conn.cursor()
        alpha_id = _insert_stock(cur, "ALPHA", "Alpha Ltd")
        beta_id = _insert_stock(cur, "BETA", "Beta Ltd")
        _insert_contract(cur, "CNT-2", "2025-01-01")
        tx_id = _insert_transaction(
            cur,
            id_stk=alpha_id,
            cont_no="CNT-2",
            trd_dt="2025-01-01",
            company_name="Alpha Ltd",
            trade_type="SELL",
            qty=4,
            net_amt=400.0,
        )
        conn.commit()

        cur.execute(
            "SELECT sell_qty, current_qty, sell_amt FROM stocks WHERE id_stk = ?",
            (alpha_id,),
        )
        assert cur.fetchone() == (4, -4, 400.0)

        cur.execute(
            """
            UPDATE transactions
            SET id_stk = ?, company_name = ?
            WHERE id_trd = ?
            """,
            (beta_id, "Beta Ltd", tx_id),
        )
        conn.commit()

        cur.execute(
            "SELECT sell_qty, current_qty, sell_amt FROM stocks WHERE id_stk = ?",
            (alpha_id,),
        )
        assert cur.fetchone() == (0, 0, 0.0)

        cur.execute(
            "SELECT sell_qty, current_qty, sell_amt FROM stocks WHERE id_stk = ?",
            (beta_id,),
        )
        assert cur.fetchone() == (4, -4, 400.0)
    finally:
        conn.close()


def test_buy_and_sell_triggers_recalculate_on_update_and_delete(isolated_stock_db):
    """Verify `stocks` aggregate quantities and amounts update across BUY/SELL edits and deletes."""
    conn = _open_guarded_connection(isolated_stock_db)
    try:
        cur = conn.cursor()
        gamma_id = _insert_stock(cur, "GAMMA", "Gamma Ltd")
        _insert_contract(cur, "CNT-3", "2025-02-01")
        _insert_contract(cur, "CNT-4", "2025-02-05")

        buy_id = _insert_transaction(
            cur,
            id_stk=gamma_id,
            cont_no="CNT-3",
            trd_dt="2025-02-01",
            company_name="Gamma Ltd",
            trade_type="BUY",
            qty=10,
            net_amt=1000.0,
        )
        sell_id = _insert_transaction(
            cur,
            id_stk=gamma_id,
            cont_no="CNT-4",
            trd_dt="2025-02-05",
            company_name="Gamma Ltd",
            trade_type="SELL",
            qty=3,
            net_amt=450.0,
        )
        conn.commit()

        cur.execute(
            """
            SELECT buy_qty, sell_qty, current_qty, total_investment_amt,
                   curr_investment_amt, sell_amt
            FROM stocks WHERE id_stk = ?
            """,
            (gamma_id,),
        )
        assert cur.fetchone() == (10, 3, 7, 1000.0, 1000.0, 450.0)

        cur.execute(
            "UPDATE transactions SET qty_trd = ?, net_amt_trd = ? WHERE id_trd = ?",
            (15, 1500.0, buy_id),
        )
        cur.execute(
            "UPDATE transactions SET qty_trd = ?, net_amt_trd = ? WHERE id_trd = ?",
            (5, 750.0, sell_id),
        )
        conn.commit()

        cur.execute(
            """
            SELECT buy_qty, sell_qty, current_qty, total_investment_amt,
                   curr_investment_amt, sell_amt
            FROM stocks WHERE id_stk = ?
            """,
            (gamma_id,),
        )
        assert cur.fetchone() == (15, 5, 10, 1500.0, 1500.0, 750.0)

        cur.execute("DELETE FROM transactions WHERE id_trd = ?", (sell_id,))
        conn.commit()
        cur.execute(
            """
            SELECT buy_qty, sell_qty, current_qty, total_investment_amt,
                   curr_investment_amt, sell_amt
            FROM stocks WHERE id_stk = ?
            """,
            (gamma_id,),
        )
        assert cur.fetchone() == (15, 0, 15, 1500.0, 1500.0, 0.0)

        cur.execute("DELETE FROM transactions WHERE id_trd = ?", (buy_id,))
        conn.commit()
        cur.execute(
            """
            SELECT buy_qty, sell_qty, current_qty, total_investment_amt,
                   curr_investment_amt, sell_amt
            FROM stocks WHERE id_stk = ?
            """,
            (gamma_id,),
        )
        assert cur.fetchone() == (0, 0, 0, 0.0, 0.0, 0.0)
    finally:
        conn.close()
