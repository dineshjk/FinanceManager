# -*- coding: utf-8 -*-
# tests/test_sell_management.py
"""
Unit & Integration Tests for FIFO Sell Allocation Rebuild & Oversell Guards.

This test suite verifies `StockMan.trade_utils.rebuild_sell_allocations`,
`StockMan.trade_utils.enforce_no_oversell_for_stock`, and
`StockMan.rollback_manager.delete_trade` against an isolated temporary StockMan DB.

Key Scenarios Tested:
    • FIFO `sell_records` allocation and `sold_qty` tracking across multiple buy lots.
    • Reallocation when an intermediate buy lot is deleted and idempotent rebuilds.
    • Atomic rollback on over-sell risk in `delete_trade` and `enforce_no_oversell_for_stock`.
"""

import builtins
import importlib
import logging
import os
import socket
import sqlite3
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_LIVE_LOG_TARGET = os.path.normcase(str((_REPO_ROOT / "log" / "stock_portfolio.log").resolve()))
_PROTECTED_ROOTS = (
    (_REPO_ROOT / "data").resolve(),
    (_REPO_ROOT / "docs").resolve(),
    (_REPO_ROOT / "log").resolve(),
)
_PROTECTED_FILES = ((_REPO_ROOT / "api_key.txt").resolve(),)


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


_project_root = str(_REPO_ROOT)
_added_project_root = False
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)
    _added_project_root = True

_import_root_logger = logging.getLogger()
_orig_import_handlers = list(_import_root_logger.handlers)
_orig_import_level = _import_root_logger.level
_import_null_handler: logging.NullHandler | None = None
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
try:
    _import_root_logger.handlers[:] = [
        h for h in _import_root_logger.handlers if not _is_live_portfolio_log_handler(h)
    ]
    if not _import_root_logger.handlers:
        _import_null_handler = logging.NullHandler()
        _import_root_logger.addHandler(_import_null_handler)

    globals_mod = importlib.import_module("Shared.globals")
    network_utils = importlib.import_module("Shared.network_utils")
    db_setup = importlib.import_module("StockMan.stock_database_setup")
    trade_utils = importlib.import_module("StockMan.trade_utils")
    rollback_manager = importlib.import_module("StockMan.rollback_manager")
finally:
    if _import_null_handler is not None:
        _import_root_logger.removeHandler(_import_null_handler)
    _import_root_logger.handlers[:] = _orig_import_handlers
    _import_root_logger.setLevel(_orig_import_level)
    socket.getaddrinfo = _pre_import_getaddrinfo
    _imported_network_utils = sys.modules.get("Shared.network_utils")
    if _existing_network_utils is not None:
        if _pre_import_had_ipv4_flag:
            _existing_network_utils._IPV4_PRIORITY_INSTALLED = _pre_import_ipv4_flag
        elif hasattr(_existing_network_utils, "_IPV4_PRIORITY_INSTALLED"):
            delattr(_existing_network_utils, "_IPV4_PRIORITY_INSTALLED")
    elif _imported_network_utils is not None and hasattr(
        _imported_network_utils, "_IPV4_PRIORITY_INSTALLED"
    ):
        # Match restored unpatched socket.getaddrinfo when network_utils was newly loaded.
        _imported_network_utils._IPV4_PRIORITY_INSTALLED = False
    if _added_project_root and _project_root in sys.path:
        sys.path.remove(_project_root)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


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

    for mod_name, mod in list(sys.modules.items()):
        if mod is not None and mod_name.startswith("StockMan.") and hasattr(mod, "STOCK_DB_PATH"):
            monkeypatch.setattr(mod, "STOCK_DB_PATH", db_str)


@pytest.fixture(autouse=True)
def isolated_sell_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate DB paths, backups, logging, sockets, dialogs, and SQLite connections."""
    db_path = tmp_path / "sm_test.sqlite"
    backup_dir = tmp_path / "Backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    temp_log_path = tmp_path / "test_sell_management.log"
    tmp_root = tmp_path.resolve()

    root_logger = logging.getLogger()
    orig_root_level = root_logger.level
    saved_logger_handlers: list[tuple[logging.Logger, list[logging.Handler]]] = []
    temp_file_handler: logging.FileHandler | None = None
    opened_conns: list[sqlite3.Connection] = []

    orig_connect = sqlite3.connect
    orig_open = builtins.open
    orig_getaddrinfo = socket.getaddrinfo
    had_ipv4_flag = hasattr(network_utils, "_IPV4_PRIORITY_INSTALLED")
    orig_ipv4_flag = getattr(network_utils, "_IPV4_PRIORITY_INSTALLED", None)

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

    def _guarded_open(file, *args, **kwargs):
        if isinstance(file, (str, bytes, os.PathLike)):
            resolved = Path(os.fsdecode(os.fspath(file))).resolve()
            if not resolved.is_relative_to(tmp_root):
                if resolved in _PROTECTED_FILES or any(
                    resolved.is_relative_to(root) for root in _PROTECTED_ROOTS
                ):
                    raise AssertionError(f"Refusing live project file access: {resolved}")
        return orig_open(file, *args, **kwargs)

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
        monkeypatch.setattr(builtins, "open", _guarded_open)
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        monkeypatch.setattr(socket, "getaddrinfo", orig_getaddrinfo)
        monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)
        monkeypatch.setattr(trade_utils, "show_colorful_info", lambda *args, **kwargs: None)
        monkeypatch.setattr(trade_utils, "show_colorful_error", lambda *args, **kwargs: None)
        _redirect_stockman_paths(db_path, backup_dir, monkeypatch)

        init_start_idx = len(opened_conns)
        ok, msg = db_setup.create_database(None)
        assert ok, msg
        for init_conn in opened_conns[init_start_idx:]:
            init_conn.close()

        yield str(db_path)
    except BaseException:
        test_failed = True
        raise
    finally:
        socket.getaddrinfo = orig_getaddrinfo
        if had_ipv4_flag:
            network_utils._IPV4_PRIORITY_INSTALLED = orig_ipv4_flag
        elif hasattr(network_utils, "_IPV4_PRIORITY_INSTALLED"):
            delattr(network_utils, "_IPV4_PRIORITY_INSTALLED")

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


def _init_db(tmp_path: Path) -> sqlite3.Connection:
    db_path = tmp_path / "sm_test.sqlite"
    assert globals_mod.STOCK_DB_PATH == str(db_path)
    assert db_setup.STOCK_DB_PATH == str(db_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _stock(cur: sqlite3.Cursor, code: str, name: str) -> int:
    cur.execute(
        "INSERT INTO stocks (stk_code, isin, company_name, short_name) VALUES (?,?,?,?)",
        (code, f"IN{code:0<10}", name, code),
    )
    return cur.lastrowid


def _contract(cur: sqlite3.Cursor, cont_no: str, trd_dt: str) -> None:
    cur.execute(
        "INSERT INTO contracts (cont_no, trd_dt, settle_no, settle_dt, no_of_trades) VALUES (?,?,?,?,?)",
        (cont_no, trd_dt, 1, trd_dt, 1),
    )


def _trade(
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
        VALUES (?,?,?,?,?,'NSE',?,10.0,0.0,?,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,?)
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


def _sold_qty(conn: sqlite3.Connection, id_trd: int) -> int:
    row = conn.execute(
        "SELECT sold_qty FROM transactions WHERE id_trd = ?", (id_trd,)
    ).fetchone()
    return row[0] if row else 0


def _sell_records_for_sell(conn: sqlite3.Connection, sell_id_trd: int) -> list:
    return conn.execute(
        "SELECT buy_id_trd, sell_qty FROM sell_records WHERE sell_id_trd = ? ORDER BY buy_id_trd",
        (sell_id_trd,),
    ).fetchall()


# ---------------------------------------------------------------------------
# Test 1: Normal FIFO – 3 buys, 1 sell covering the first two lots
# ---------------------------------------------------------------------------


def test_normal_fifo_three_buys_one_sell(tmp_path):
    """Verify `rebuild_sell_allocations` matches one SELL across two earliest BUY lots."""
    conn = _init_db(tmp_path)
    cur = conn.cursor()

    sid = _stock(cur, "AAAA", "Alpha Ltd")
    for cont, dt in [
        ("C1", "2025-01-01"),
        ("C2", "2025-01-03"),
        ("C3", "2025-01-05"),
        ("C4", "2025-01-07"),
    ]:
        _contract(cur, cont, dt)

    buy1 = _trade(
        cur,
        id_stk=sid,
        cont_no="C1",
        trd_dt="2025-01-01",
        company_name="Alpha Ltd",
        trade_type="BUY",
        qty=10,
        net_amt=1000.0,
    )
    buy2 = _trade(
        cur,
        id_stk=sid,
        cont_no="C2",
        trd_dt="2025-01-03",
        company_name="Alpha Ltd",
        trade_type="BUY",
        qty=10,
        net_amt=1100.0,
    )
    buy3 = _trade(
        cur,
        id_stk=sid,
        cont_no="C3",
        trd_dt="2025-01-05",
        company_name="Alpha Ltd",
        trade_type="BUY",
        qty=10,
        net_amt=1200.0,
    )
    sell1 = _trade(
        cur,
        id_stk=sid,
        cont_no="C4",
        trd_dt="2025-01-07",
        company_name="Alpha Ltd",
        trade_type="SELL",
        qty=15,
        net_amt=1800.0,
    )
    conn.commit()

    result = trade_utils.rebuild_sell_allocations([sid])
    assert len(result["failed"]) == 0
    assert len(result["processed"]) == 1
    assert result["processed"][0]["sells_rebuilt"] == 1

    # Reload connection state (rebuild uses its own connection)
    assert _sold_qty(conn, buy1) == 10  # fully consumed
    assert _sold_qty(conn, buy2) == 5  # 5 taken from this lot
    assert _sold_qty(conn, buy3) == 0  # untouched

    records = _sell_records_for_sell(conn, sell1)
    assert len(records) == 2
    assert records[0] == (buy1, 10)
    assert records[1] == (buy2, 5)


# ---------------------------------------------------------------------------
# Test 2: Your exact scenario – delete 3-1 buy, then rebuild
# ---------------------------------------------------------------------------


def test_buy_deleted_then_rebuild_reallocates_to_next_lot(tmp_path):
    """
    1-1-2025: BUY 10  (buy1)
    3-1-2025: BUY 10  (buy2)  ← will be deleted
    5-1-2025: BUY 10  (buy3)
    7-1-2025: SELL 15 (sell1)

    Initial FIFO allocation: buy1 fully matched (10) + buy2 partially (5).
    After deleting buy2 and running rebuild:
      sell1 should be matched to buy1 (10) + buy3 (5).
    """
    conn = _init_db(tmp_path)
    cur = conn.cursor()

    sid = _stock(cur, "BBBB", "Beta Corp")
    for cont, dt in [
        ("D1", "2025-01-01"),
        ("D2", "2025-01-03"),
        ("D3", "2025-01-05"),
        ("D4", "2025-01-07"),
    ]:
        _contract(cur, cont, dt)

    buy1 = _trade(
        cur,
        id_stk=sid,
        cont_no="D1",
        trd_dt="2025-01-01",
        company_name="Beta Corp",
        trade_type="BUY",
        qty=10,
        net_amt=1000.0,
    )
    buy2 = _trade(
        cur,
        id_stk=sid,
        cont_no="D2",
        trd_dt="2025-01-03",
        company_name="Beta Corp",
        trade_type="BUY",
        qty=10,
        net_amt=1100.0,
    )
    buy3 = _trade(
        cur,
        id_stk=sid,
        cont_no="D3",
        trd_dt="2025-01-05",
        company_name="Beta Corp",
        trade_type="BUY",
        qty=10,
        net_amt=1200.0,
    )
    sell1 = _trade(
        cur,
        id_stk=sid,
        cont_no="D4",
        trd_dt="2025-01-07",
        company_name="Beta Corp",
        trade_type="SELL",
        qty=15,
        net_amt=1800.0,
    )
    conn.commit()

    # First rebuild to set baseline allocations (buy1:10 + buy2:5)
    trade_utils.rebuild_sell_allocations([sid])
    assert _sold_qty(conn, buy2) == 5

    # Simulate deleting the 3-1-2025 BUY trade (buy2)
    # Must delete sell_records referencing buy2 first (FK cascade handles it if FK ON)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("DELETE FROM transactions WHERE id_trd = ?", (buy2,))
    conn.commit()

    # Central sell management re-runs
    result = trade_utils.rebuild_sell_allocations([sid])
    assert len(result["failed"]) == 0

    # buy1 fully consumed, buy3 picks up the remaining 5
    assert _sold_qty(conn, buy1) == 10
    assert _sold_qty(conn, buy3) == 5

    records = _sell_records_for_sell(conn, sell1)
    buy_ids = [r[0] for r in records]
    assert buy1 in buy_ids
    assert buy3 in buy_ids
    assert buy2 not in buy_ids

    qtys = {r[0]: r[1] for r in records}
    assert qtys[buy1] == 10
    assert qtys[buy3] == 5


# ---------------------------------------------------------------------------
# Test 3: Sell exceeds available – rebuild fails gracefully for that stock
# ---------------------------------------------------------------------------


def test_rebuild_fails_gracefully_when_sell_exceeds_buys(tmp_path):
    """Verify `rebuild_sell_allocations` reports failure when SELL qty exceeds BUY qty."""
    conn = _init_db(tmp_path)
    cur = conn.cursor()

    sid = _stock(cur, "CCCC", "Gamma PLC")
    _contract(cur, "E1", "2025-02-01")
    _contract(cur, "E2", "2025-02-05")

    _trade(
        cur,
        id_stk=sid,
        cont_no="E1",
        trd_dt="2025-02-01",
        company_name="Gamma PLC",
        trade_type="BUY",
        qty=5,
        net_amt=500.0,
    )
    _trade(
        cur,
        id_stk=sid,
        cont_no="E2",
        trd_dt="2025-02-05",
        company_name="Gamma PLC",
        trade_type="SELL",
        qty=10,
        net_amt=1200.0,
    )
    conn.commit()

    result = trade_utils.rebuild_sell_allocations([sid])
    assert len(result["failed"]) == 1
    assert result["failed"][0]["id_stk"] == sid
    assert (
        "available" in result["failed"][0]["error"]
        or "unmatched" in result["failed"][0]["error"]
    )


# ---------------------------------------------------------------------------
# Test 4: All-stocks mode processes multiple stocks independently
# ---------------------------------------------------------------------------


def test_all_stocks_mode_processes_each_stock(tmp_path):
    """Verify `rebuild_sell_allocations()` with no filter processes all stocks independently."""
    conn = _init_db(tmp_path)
    cur = conn.cursor()

    s1 = _stock(cur, "S001", "Stock One")
    s2 = _stock(cur, "S002", "Stock Two")
    for cont, dt in [
        ("F1", "2025-03-01"),
        ("F2", "2025-03-10"),
        ("F3", "2025-03-01"),
        ("F4", "2025-03-10"),
    ]:
        _contract(cur, cont, dt)

    _trade(
        cur,
        id_stk=s1,
        cont_no="F1",
        trd_dt="2025-03-01",
        company_name="Stock One",
        trade_type="BUY",
        qty=10,
        net_amt=1000.0,
    )
    _trade(
        cur,
        id_stk=s1,
        cont_no="F2",
        trd_dt="2025-03-10",
        company_name="Stock One",
        trade_type="SELL",
        qty=10,
        net_amt=1100.0,
    )

    _trade(
        cur,
        id_stk=s2,
        cont_no="F3",
        trd_dt="2025-03-01",
        company_name="Stock Two",
        trade_type="BUY",
        qty=20,
        net_amt=2000.0,
    )
    _trade(
        cur,
        id_stk=s2,
        cont_no="F4",
        trd_dt="2025-03-10",
        company_name="Stock Two",
        trade_type="SELL",
        qty=20,
        net_amt=2200.0,
    )
    conn.commit()

    result = trade_utils.rebuild_sell_allocations()  # None → all stocks
    assert len(result["failed"]) == 0
    assert len(result["processed"]) == 2
    processed_ids = {p["id_stk"] for p in result["processed"]}
    assert s1 in processed_ids
    assert s2 in processed_ids


# ---------------------------------------------------------------------------
# Test 5: Stock with only buys (no sells) is skipped gracefully
# ---------------------------------------------------------------------------


def test_stock_with_no_sells_is_skipped(tmp_path):
    """Verify `rebuild_sell_allocations` skips stocks with only BUY trades cleanly."""
    conn = _init_db(tmp_path)
    cur = conn.cursor()

    sid = _stock(cur, "G001", "HoldOnly Corp")
    _contract(cur, "G1", "2025-04-01")
    _trade(
        cur,
        id_stk=sid,
        cont_no="G1",
        trd_dt="2025-04-01",
        company_name="HoldOnly Corp",
        trade_type="BUY",
        qty=10,
        net_amt=1000.0,
    )
    conn.commit()

    result = trade_utils.rebuild_sell_allocations([sid])
    # Should succeed (nothing to do) or produce 0 processed (stock not returned
    # by query because it has no SELL trades) – either is acceptable.
    assert len(result["failed"]) == 0


# ---------------------------------------------------------------------------
# Test 6: sell_records are idempotent – running rebuild twice gives same result
# ---------------------------------------------------------------------------


def test_rebuild_is_idempotent(tmp_path):
    """Verify repeated `rebuild_sell_allocations` calls yield identical `sell_records`."""
    conn = _init_db(tmp_path)
    cur = conn.cursor()

    sid = _stock(cur, "H001", "Idem Corp")
    for cont, dt in [
        ("H1", "2025-05-01"),
        ("H2", "2025-05-05"),
        ("H3", "2025-05-10"),
    ]:
        _contract(cur, cont, dt)

    buy1 = _trade(
        cur,
        id_stk=sid,
        cont_no="H1",
        trd_dt="2025-05-01",
        company_name="Idem Corp",
        trade_type="BUY",
        qty=10,
        net_amt=1000.0,
    )
    buy2 = _trade(
        cur,
        id_stk=sid,
        cont_no="H2",
        trd_dt="2025-05-05",
        company_name="Idem Corp",
        trade_type="BUY",
        qty=10,
        net_amt=1100.0,
    )
    sell1 = _trade(
        cur,
        id_stk=sid,
        cont_no="H3",
        trd_dt="2025-05-10",
        company_name="Idem Corp",
        trade_type="SELL",
        qty=15,
        net_amt=1800.0,
    )
    conn.commit()

    trade_utils.rebuild_sell_allocations([sid])
    records_after_first = _sell_records_for_sell(conn, sell1)

    trade_utils.rebuild_sell_allocations([sid])
    records_after_second = _sell_records_for_sell(conn, sell1)

    assert records_after_first == records_after_second
    assert _sold_qty(conn, buy1) == 10
    assert _sold_qty(conn, buy2) == 5


# ---------------------------------------------------------------------------
# Test 7: _perform_trade_removal rolls back BUY deletion on over-sell risk
#
# Simulates the company-correction workflow:
#   1. Enter BUY + SELL for wrong company (sid_wrong).
#   2. Delete the BUY via _perform_trade_removal.
#   3. Assert delete is rejected and transaction is rolled back so no
#      over-sell state is persisted.
# ---------------------------------------------------------------------------


def test_buy_removal_rolls_back_when_it_would_oversell(tmp_path):
    """
    delete_trade on a BUY should fail atomically if removal would
    leave SELL trades unmatched.
    """
    conn = _init_db(tmp_path)
    cur = conn.cursor()

    sid = _stock(cur, "ZZZ1", "Wrong Corp")
    _contract(cur, "Z1", "2025-06-01")
    _contract(cur, "Z2", "2025-06-10")

    buy_id = _trade(
        cur,
        id_stk=sid,
        cont_no="Z1",
        trd_dt="2025-06-01",
        company_name="Wrong Corp",
        trade_type="BUY",
        qty=10,
        net_amt=1000.0,
    )
    sell_id = _trade(
        cur,
        id_stk=sid,
        cont_no="Z2",
        trd_dt="2025-06-10",
        company_name="Wrong Corp",
        trade_type="SELL",
        qty=10,
        net_amt=1200.0,
    )
    conn.commit()

    # Establish initial FIFO allocation
    trade_utils.rebuild_sell_allocations([sid])
    assert len(_sell_records_for_sell(conn, sell_id)) == 1
    assert _sold_qty(conn, buy_id) == 10

    # Now remove the BUY trade (simulates deleting wrong-company trade).
    # This must fail because the remaining SELL can no longer be allocated.
    ok, _ = rollback_manager.delete_trade(buy_id)
    assert not ok, "delete_trade should rollback on over-sell"

    # Existing allocation must remain untouched after rollback.
    remaining = conn.execute(
        "SELECT COUNT(*) FROM sell_records WHERE id_stk = ?", (sid,)
    ).fetchone()[0]
    assert remaining == 1

    # BUY row must still exist because removal was rolled back.
    gone = conn.execute(
        "SELECT COUNT(*) FROM transactions WHERE id_trd = ?", (buy_id,)
    ).fetchone()[0]
    assert gone == 1

    assert _sold_qty(conn, buy_id) == 10


# ---------------------------------------------------------------------------
# Test 8: in-transaction enforcement failure is rollback-safe
# ---------------------------------------------------------------------------


def test_enforcement_failure_rollback_restores_prechange_state(tmp_path):
    """Verify rolling back after `enforce_no_oversell_for_stock` preserves prior state."""
    conn = _init_db(tmp_path)
    cur = conn.cursor()

    sid = _stock(cur, "ZZZ2", "Rollback Corp")
    _contract(cur, "R1", "2025-07-01")
    _contract(cur, "R2", "2025-07-05")

    buy_id = _trade(
        cur,
        id_stk=sid,
        cont_no="R1",
        trd_dt="2025-07-01",
        company_name="Rollback Corp",
        trade_type="BUY",
        qty=10,
        net_amt=1000.0,
    )
    sell_id = _trade(
        cur,
        id_stk=sid,
        cont_no="R2",
        trd_dt="2025-07-05",
        company_name="Rollback Corp",
        trade_type="SELL",
        qty=10,
        net_amt=1200.0,
    )
    conn.commit()

    trade_utils.rebuild_sell_allocations([sid])
    assert _sold_qty(conn, buy_id) == 10
    assert len(_sell_records_for_sell(conn, sell_id)) == 1

    # Simulate an in-flight update that would create over-sell.
    conn.execute("BEGIN")
    conn.execute("UPDATE transactions SET qty_trd = 5 WHERE id_trd = ?", (buy_id,))
    with pytest.raises(ValueError):
        trade_utils.enforce_no_oversell_for_stock(conn.cursor(), sid)
    conn.rollback()

    qty_after = conn.execute(
        "SELECT qty_trd FROM transactions WHERE id_trd = ?", (buy_id,)
    ).fetchone()[0]
    assert qty_after == 10
    assert _sold_qty(conn, buy_id) == 10
    assert len(_sell_records_for_sell(conn, sell_id)) == 1
