# -*- coding: utf-8 -*-
# tests/test_bank_pairing.py
"""
Unit Tests for Bank Transaction Pairing Queries, Reciprocal Linking, & Modal UI.

This test suite verifies `BankMan.bank_db_utils.get_transactions_for_pairing`,
bidirectional `pair_id` linking in `add_bank_transaction_v2`, and the
`BankMan.bank_transactions_add.show_pair_select_modal` selection dialog inside an
isolated temporary database.

Key Scenarios Tested:
    • Pairing query filters (`SAME`, `OTHER`, `ALL`, and `exclude_trans_id`).
    • Reciprocal and multi-step `pair_id` linking in `add_bank_transaction_v2`.
    • `show_pair_select_modal` Tkinter Treeview display and selection callback.
"""

import builtins
from contextlib import closing
import importlib
import io
import logging
import os
from pathlib import Path
import socket
import sqlite3
import sys
from urllib.parse import unquote, urlsplit

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_LIVE_LOG_DIR = (_REPO_ROOT / "log").resolve()
_LIVE_LOG_TARGET = os.path.normcase(str((_LIVE_LOG_DIR / "stock_portfolio.log").resolve()))
_PROTECTED_ROOTS = (
    (_REPO_ROOT / "data").resolve(),
    (_REPO_ROOT / "docs").resolve(),
    _LIVE_LOG_DIR,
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


def _is_protected_path(resolved: Path) -> bool:
    return (
        resolved in _PROTECTED_FILES
        or any(resolved.is_relative_to(root) for root in _PROTECTED_ROOTS)
        or (
            resolved.parent == _REPO_ROOT.resolve()
            and resolved.name.startswith("Pick_of_the_day_")
        )
    )


def _assert_permitted_open_path(
    file, *, allowed_root: Path | None = None, stage: str = "import"
) -> None:
    if isinstance(file, (str, bytes, os.PathLike)):
        resolved = Path(os.fsdecode(os.fspath(file))).resolve()
        if (
            allowed_root is None or not resolved.is_relative_to(allowed_root)
        ) and _is_protected_path(resolved):
            raise AssertionError(f"Refusing protected file access during {stage}: {resolved}")


_import_root_logger = logging.getLogger()
_orig_import_sys_path = list(sys.path)
_import_logger_names = (
    "BankMan",
    "StockMan",
    "StockMan.Network",
    "Shared.modal_utils",
    "Shared.window_manager",
)
_import_saved_loggers: list[tuple[logging.Logger, list[logging.Handler], int, bool]] = []
_seen_import_loggers: set[int] = set()
for _lobj in (
    [_import_root_logger]
    + [
        _cand
        for _cand in logging.Logger.manager.loggerDict.values()
        if isinstance(_cand, logging.Logger)
    ]
    + [logging.getLogger(_lname) for _lname in _import_logger_names]
):
    if id(_lobj) not in _seen_import_loggers:
        _seen_import_loggers.add(id(_lobj))
        _import_saved_loggers.append(
            (_lobj, list(_lobj.handlers), _lobj.level, _lobj.propagate)
        )
_import_saved_logger_ids = set(_seen_import_loggers)

_import_null_handler: logging.NullHandler | None = None
_orig_import_basic_config = logging.basicConfig
_orig_import_makedirs = os.makedirs
_orig_import_open = builtins.open
_orig_import_io_open = io.open
_orig_import_connect = sqlite3.connect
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
    resolved = Path(os.fsdecode(os.fspath(name))).resolve()
    if resolved == _LIVE_LOG_DIR and exist_ok:
        return None
    if _is_protected_path(resolved):
        raise AssertionError(f"Refusing protected directory creation during import: {resolved}")
    return _orig_import_makedirs(name, mode=mode, exist_ok=exist_ok)


def _guarded_import_open(file, *args, **kwargs):
    _assert_permitted_open_path(file, stage="import")
    return _orig_import_open(file, *args, **kwargs)


def _guarded_import_io_open(file, *args, **kwargs):
    _assert_permitted_open_path(file, stage="import")
    return _orig_import_io_open(file, *args, **kwargs)


def _guarded_import_connect(database, *args, **kwargs):
    raise AssertionError(f"Refusing SQLite connection during import: {database!r}")


def _guarded_import_basic_config(**kwargs):
    filename = kwargs.get("filename")
    if filename:
        resolved = Path(os.fsdecode(os.fspath(filename))).resolve()
        if _is_protected_path(resolved) or os.path.normcase(str(resolved)) == _LIVE_LOG_TARGET:
            safe_kwargs = {k: v for k, v in kwargs.items() if k not in ("filename", "filemode")}
            if (
                not _import_root_logger.handlers
                and "handlers" not in safe_kwargs
                and "stream" not in safe_kwargs
            ):
                safe_kwargs["handlers"] = [logging.NullHandler()]
            return _orig_import_basic_config(**safe_kwargs)
    return _orig_import_basic_config(**kwargs)


try:
    for _lobj, _, _, _ in _import_saved_loggers:
        _lobj.handlers[:] = [
            h for h in _lobj.handlers if not _is_live_portfolio_log_handler(h)
        ]
    if not _import_root_logger.handlers:
        _import_null_handler = logging.NullHandler()
        _import_root_logger.addHandler(_import_null_handler)

    logging.basicConfig = _guarded_import_basic_config
    os.makedirs = _guarded_import_makedirs
    builtins.open = _guarded_import_open
    io.open = _guarded_import_io_open
    sqlite3.connect = _guarded_import_connect

    shared_globals = importlib.import_module("Shared.globals")
    bank_db_setup = importlib.import_module("BankMan.bank_database_setup")
    bdu = importlib.import_module("BankMan.bank_db_utils")
    bank_transactions_add = importlib.import_module("BankMan.bank_transactions_add")
finally:
    logging.basicConfig = _orig_import_basic_config
    os.makedirs = _orig_import_makedirs
    builtins.open = _orig_import_open
    io.open = _orig_import_io_open
    sqlite3.connect = _orig_import_connect
    if _import_null_handler is not None:
        _import_root_logger.removeHandler(_import_null_handler)
    for _lobj, _orig_h, _orig_lvl, _orig_prop in _import_saved_loggers:
        _lobj.handlers[:] = _orig_h
        _lobj.setLevel(_orig_lvl)
        _lobj.propagate = _orig_prop
    for _cand in list(logging.Logger.manager.loggerDict.values()):
        if isinstance(_cand, logging.Logger) and id(_cand) not in _import_saved_logger_ids:
            _cand.handlers.clear()
    sys.path[:] = _orig_import_sys_path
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
        _imported_network_utils._IPV4_PRIORITY_INSTALLED = False

get_transactions_for_pairing = bdu.get_transactions_for_pairing
add_bank_transaction_v2 = bdu.add_bank_transaction_v2
get_db_connection = bdu.get_db_connection
BANK_DB_PATH = bdu.BANK_DB_PATH

SYNTH_PRIMARY_ID = 1001
SYNTH_PAIRED_ID = 1002
SYNTH_UNPAIRED_ID = 1003
SYNTH_OTHER_ACCOUNT_ID = 2001
SYNTH_CHAIN_SEED_ID = 5001


def _resolve_sqlite_target(database) -> Path:
    """Resolve a SQLite path or local `file:` URI into an absolute `Path`, rejecting memory DBs."""
    if isinstance(database, bytes):
        db_str = os.fsdecode(database)
    elif isinstance(database, os.PathLike):
        raw_path = os.fspath(database)
        db_str = os.fsdecode(raw_path) if isinstance(raw_path, bytes) else raw_path
    else:
        db_str = str(database)
    if db_str == "" or db_str == ":memory:" or db_str.startswith("file::memory:"):
        raise AssertionError(f"Unexpected in-memory or empty DB connection: {database!r}")
    if db_str.startswith("file:"):
        parsed = urlsplit(db_str)
        raw_path = unquote(parsed.path or "")
        query_lower = parsed.query.lower()
        if not raw_path or raw_path == ":memory:" or "mode=memory" in query_lower:
            raise AssertionError(f"Unexpected in-memory or empty SQLite URI: {database!r}")
        if raw_path.startswith("/") and len(raw_path) > 2 and raw_path[2] == ":":
            raw_path = raw_path[1:]
        return Path(raw_path).resolve()
    return Path(db_str).resolve()


def _redirect_bank_paths(
    target_bank_db: Path,
    unused_stock_db: Path,
    monkeypatch,
) -> None:
    """Redirect every relevant BankMan/StockMan DB path alias into tmp_path."""
    bank_str = str(target_bank_db)
    stock_str = str(unused_stock_db)
    monkeypatch.setattr(shared_globals, "BANK_DB_PATH", bank_str)
    monkeypatch.setattr(shared_globals, "STOCK_DB_PATH", stock_str)
    monkeypatch.setattr(bdu, "BANK_DB_PATH", bank_str)
    monkeypatch.setattr(bdu, "STOCK_DB_PATH", stock_str)
    monkeypatch.setattr(bank_db_setup, "BANK_DB_PATH", bank_str)
    monkeypatch.setattr(bank_transactions_add, "BANK_DB_PATH", bank_str)
    monkeypatch.setattr(sys.modules[__name__], "BANK_DB_PATH", bank_str)


def _seed_synthetic_banks_and_accounts(conn: sqlite3.Connection) -> None:
    """Insert deterministic synthetic banks and accounts respecting all constraints."""
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute(
        "INSERT INTO banks (b_id, name, branch, IFSC) VALUES (?, ?, ?, ?)",
        (1, "Synthetic Bank Alpha", "Synthetic Branch 1", "SYNB0000001"),
    )
    conn.execute(
        "INSERT INTO banks (b_id, name, branch, IFSC) VALUES (?, ?, ?, ?)",
        (2, "Synthetic Bank Beta", "Synthetic Branch 2", "SYNB0000002"),
    )
    conn.execute(
        """
        INSERT INTO accounts (
            ac_id, b_id, open_dt, ac_number, type, curr_balance, is_joint, is_active
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (1, 1, "2025-01-01", "SYNTH-AC-001", "SAVINGS", 1500.0, 0, 1),
    )
    conn.execute(
        """
        INSERT INTO accounts (
            ac_id, b_id, open_dt, ac_number, type, curr_balance, is_joint, is_active
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (2, 2, "2025-01-01", "SYNTH-AC-002", "SAVINGS", 2000.0, 0, 1),
    )


def _seed_synthetic_pairing_dataset(db_path: Path) -> None:
    """Seed synthetic accounts and transactions covering all pairing query scenarios."""
    with closing(sqlite3.connect(str(db_path))) as conn:
        _seed_synthetic_banks_and_accounts(conn)
        rows = [
            (
                SYNTH_PRIMARY_ID,
                1,
                1,
                "2026-01-10",
                "2026-01-10",
                "SYNTHETIC DEPOSIT 450",
                0.0,
                450.0,
                1450.0,
                SYNTH_PAIRED_ID,
                "NONE",
                "INCOME",
            ),
            (
                SYNTH_PAIRED_ID,
                1,
                2,
                "2026-01-11",
                "2026-01-11",
                "SYNTHETIC PAIRED CHARGE 50",
                50.0,
                0.0,
                1400.0,
                SYNTH_PRIMARY_ID,
                "NONE",
                "EXPENSE",
            ),
            (
                SYNTH_UNPAIRED_ID,
                1,
                3,
                "2026-01-12",
                "2026-01-12",
                "SYNTHETIC UNPAIRED CREDIT 100",
                0.0,
                100.0,
                1500.0,
                None,
                "NONE",
                "INCOME",
            ),
            (
                SYNTH_OTHER_ACCOUNT_ID,
                2,
                1,
                "2026-01-10",
                "2026-01-10",
                "SYNTHETIC OTHER ACCOUNT DEBIT 200",
                200.0,
                0.0,
                1800.0,
                None,
                "NONE",
                "EXPENSE",
            ),
        ]
        conn.executemany(
            """
            INSERT INTO bank_transactions (
                trans_id, account_id, serial_no, value_date, trans_date, bank_desc,
                withdrawal_amount, deposit_amount, balance_after, pair_id, module_type, entry_type
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.commit()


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


@pytest.fixture(autouse=True)
def _isolate_bank_pairing_db(tmp_path: Path, monkeypatch):
    """Isolate DB paths, SQLite connections, filesystem, sockets, and logging into tmp_path."""
    temp_bank_db = tmp_path / "test_bank_pairing.db"
    unused_stock_db = tmp_path / "unused_stocks.db"
    temp_log_path = tmp_path / "test_bank_pairing.log"
    tmp_root = tmp_path.resolve()

    root_logger = logging.getLogger()
    saved_logger_state: list[tuple[logging.Logger, list[logging.Handler], int, bool]] = []
    temp_file_handler: logging.FileHandler | None = None
    opened_conns: list[sqlite3.Connection] = []

    orig_open = builtins.open
    orig_io_open = io.open
    orig_makedirs = os.makedirs
    orig_connect = sqlite3.connect
    orig_getaddrinfo = socket.getaddrinfo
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

    def _guarded_open(file, *args, **kwargs):
        _assert_permitted_open_path(file, allowed_root=tmp_root, stage="runtime")
        return orig_open(file, *args, **kwargs)

    def _guarded_io_open(file, *args, **kwargs):
        _assert_permitted_open_path(file, allowed_root=tmp_root, stage="runtime")
        return orig_io_open(file, *args, **kwargs)

    def _guarded_makedirs(name, mode=0o777, exist_ok=False):
        resolved = Path(os.fsdecode(os.fspath(name))).resolve()
        if not resolved.is_relative_to(tmp_root) and _is_protected_path(resolved):
            raise AssertionError(f"Refusing live directory creation: {resolved}")
        return orig_makedirs(name, mode=mode, exist_ok=exist_ok)

    def _guarded_connect(database, *args, **kwargs):
        db_str = (
            os.fsdecode(os.fspath(database))
            if isinstance(database, (bytes, os.PathLike))
            else str(database)
        )
        assert db_str != ":memory:" and not db_str.startswith("file::memory:"), (
            f"Unexpected in-memory DB connection: {db_str}"
        )
        resolved = _resolve_sqlite_target(database)
        assert resolved.is_relative_to(tmp_root), (
            f"Refusing non-temporary DB connection: {resolved}"
        )
        conn = orig_connect(database, *args, **kwargs)
        opened_conns.append(conn)
        return conn

    test_failed = False
    try:
        # Redirect logging away from any pre-existing external FileHandler (e.g. live
        # log/stock_portfolio.log) inside try/finally without closing shared handlers.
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

        saved_logger_state.append(
            (root_logger, list(root_logger.handlers), root_logger.level, root_logger.propagate)
        )
        root_logger.handlers[:] = [
            h for h in root_logger.handlers if not _is_external_file_handler(h, tmp_root)
        ]
        root_logger.addHandler(temp_file_handler)
        root_logger.setLevel(logging.DEBUG)

        for candidate in list(logging.Logger.manager.loggerDict.values()):
            if isinstance(candidate, logging.Logger) and candidate is not root_logger:
                has_ext = any(_is_external_file_handler(h, tmp_root) for h in candidate.handlers)
                if has_ext or candidate.name in _import_logger_names:
                    saved_logger_state.append(
                        (candidate, list(candidate.handlers), candidate.level, candidate.propagate)
                    )
                    if has_ext:
                        candidate.handlers[:] = [
                            h for h in candidate.handlers if not _is_external_file_handler(h, tmp_root)
                        ]
                    if candidate.name in _import_logger_names:
                        candidate.setLevel(logging.DEBUG)
                        candidate.propagate = True

        monkeypatch.setattr(shared_globals, "LOG_DIR", str(tmp_path))
        monkeypatch.setattr(shared_globals, "LOG_PATH", str(temp_log_path))
        monkeypatch.setattr(builtins, "open", _guarded_open)
        monkeypatch.setattr(io, "open", _guarded_io_open)
        monkeypatch.setattr(os, "makedirs", _guarded_makedirs)
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        monkeypatch.setattr(socket, "getaddrinfo", orig_getaddrinfo)
        if network_utils is not None:
            monkeypatch.setattr(network_utils, "enable_ipv4_priority", lambda: True)
        if hasattr(shared_globals, "enable_ipv4_priority"):
            monkeypatch.setattr(shared_globals, "enable_ipv4_priority", lambda: True)

        _redirect_bank_paths(temp_bank_db, unused_stock_db, monkeypatch)

        ok, msg = bank_db_setup.create_bankman_database(None)
        assert ok, msg
        _seed_synthetic_pairing_dataset(temp_bank_db)

        yield temp_bank_db
    except BaseException:
        test_failed = True
        raise
    finally:
        socket.getaddrinfo = orig_getaddrinfo
        if network_utils is not None:
            if had_ipv4_flag:
                network_utils._IPV4_PRIORITY_INSTALLED = orig_ipv4_flag
            elif hasattr(network_utils, "_IPV4_PRIORITY_INSTALLED"):
                delattr(network_utils, "_IPV4_PRIORITY_INSTALLED")

        # Restore original logger handler lists, levels, and propagation before closing
        # our temporary handler so no pre-existing shared FileHandler is ever closed.
        for logger_obj, orig_handlers, orig_level, orig_propagate in saved_logger_state:
            logger_obj.handlers[:] = orig_handlers
            logger_obj.setLevel(orig_level)
            logger_obj.propagate = orig_propagate
        if temp_file_handler is not None:
            try:
                temp_file_handler.flush()
            except Exception:
                pass
            try:
                temp_file_handler.close()
            except Exception:
                pass

        builtins.open = orig_open
        io.open = orig_io_open
        os.makedirs = orig_makedirs
        sqlite3.connect = orig_connect

        close_errors: list[Exception] = []
        for conn in opened_conns:
            try:
                conn.close()
            except Exception as exc:
                close_errors.append(exc)
        if not test_failed:
            assert not close_errors, f"Failed closing SQLite connections: {close_errors}"
            for conn in opened_conns:
                with pytest.raises(sqlite3.ProgrammingError):
                    conn.execute("SELECT 1")


def test_get_transactions_for_pairing_includes_row_96():
    """Verify that the primary synthetic income row is returned in eligible pairing list for account 1."""
    rows = get_transactions_for_pairing(account_id=1, account_filter_mode="ALL")
    trans_ids = [r[0] for r in rows]
    assert SYNTH_PRIMARY_ID in trans_ids

    # Check primary synthetic income row data
    row_primary = next(r for r in rows if r[0] == SYNTH_PRIMARY_ID)
    assert row_primary[0] == SYNTH_PRIMARY_ID  # trans_id
    assert row_primary[7] == "INCOME"  # entry_type
    assert row_primary[6] == 450.0  # deposit_amount


def test_get_transactions_for_pairing_same_account_filter():
    """Verify SAME account filter includes synthetic account 1 rows and excludes account 2."""
    rows = get_transactions_for_pairing(account_id=1, account_filter_mode="SAME")
    trans_ids = [r[0] for r in rows]
    assert SYNTH_PRIMARY_ID in trans_ids
    assert SYNTH_OTHER_ACCOUNT_ID not in trans_ids
    # All returned rows must have account_id == 1 (index 9)
    for r in rows:
        assert r[9] == 1


def test_get_transactions_for_pairing_other_account_filter():
    """Verify OTHER account filter excludes account 1 rows and includes account 2 rows."""
    rows = get_transactions_for_pairing(account_id=1, account_filter_mode="OTHER")
    trans_ids = [r[0] for r in rows]
    assert SYNTH_PRIMARY_ID not in trans_ids
    assert SYNTH_OTHER_ACCOUNT_ID in trans_ids
    for r in rows:
        assert r[9] != 1


def test_get_transactions_for_pairing_exclude_self():
    """Verify that exclude_trans_id prevents self-pairing."""
    rows = get_transactions_for_pairing(account_id=1, exclude_trans_id=SYNTH_PRIMARY_ID)
    trans_ids = [r[0] for r in rows]
    assert SYNTH_PRIMARY_ID not in trans_ids
    assert SYNTH_UNPAIRED_ID in trans_ids


def test_get_transactions_for_pairing_includes_already_paired_116_and_96():
    """Verify that already-paired synthetic rows are present in 'ALL' pair status filter."""
    rows = get_transactions_for_pairing(account_id=1, pair_status_filter="ALL")
    trans_ids = [r[0] for r in rows]
    assert SYNTH_PRIMARY_ID in trans_ids
    assert SYNTH_PAIRED_ID in trans_ids

    # Find paired row and verify its pair_id column (index 8) points to SYNTH_PRIMARY_ID
    row_paired = next(r for r in rows if r[0] == SYNTH_PAIRED_ID)
    assert row_paired[8] == SYNTH_PRIMARY_ID

    # Find primary row and verify its pair_id column (index 8) points to SYNTH_PAIRED_ID
    row_primary = next(r for r in rows if r[0] == SYNTH_PRIMARY_ID)
    assert row_primary[8] == SYNTH_PAIRED_ID


def test_add_bank_transaction_reciprocal_linking(tmp_path: Path, monkeypatch):
    """Verify add_bank_transaction_v2 bidirectionally links pair_id on an isolated DB."""
    test_db = tmp_path / "test_bank.db"
    _redirect_bank_paths(test_db, tmp_path / "unused_stocks_recip.db", monkeypatch)
    ok, msg = bank_db_setup.create_bankman_database(None)
    assert ok, msg

    with closing(sqlite3.connect(str(test_db))) as conn:
        _seed_synthetic_banks_and_accounts(conn)
        # Insert target transaction (e.g. trans_id 10)
        conn.execute(
            """
            INSERT INTO bank_transactions (
                trans_id, account_id, value_date, trans_date, bank_desc,
                withdrawal_amount, deposit_amount, balance_after, pair_id, module_type, entry_type
            ) VALUES (10, 1, '2026-01-01', '2026-01-01', 'SYNTHETIC CHEQUE DEPOSIT', 0.0, 500.0, 500.0, NULL, 'NONE', 'INCOME')
            """
        )
        conn.commit()

    data = {
        "account_id": 1,
        "serial_no": 1,
        "value_date": "2026-01-01",
        "trans_date": "2026-01-01",
        "withdrawal_amount": 25.0,
        "deposit_amount": 0.0,
        "balance_after": 475.0,
        "pair_id": 10,
        "entry_type": "EXPENSE",
        "bank_desc": "SYNTHETIC COLLECTION FEE",
    }
    new_id = add_bank_transaction_v2(data)

    # Check that new transaction has pair_id = 10
    with closing(sqlite3.connect(str(test_db))) as conn:
        cur = conn.cursor()
        cur.execute("SELECT pair_id FROM bank_transactions WHERE trans_id = ?", (new_id,))
        assert cur.fetchone()[0] == 10

        # Check reciprocal linking: trans_id 10 must now have pair_id = new_id!
        cur.execute("SELECT pair_id FROM bank_transactions WHERE trans_id = 10")
        assert cur.fetchone()[0] == new_id


def test_chain_and_multi_pairing(tmp_path: Path, monkeypatch):
    """Verify that multiple transactions (n_2 -> n_1 and n_3 -> n_2) maintain their pairings."""
    test_db = tmp_path / "test_chain.db"
    _redirect_bank_paths(test_db, tmp_path / "unused_stocks_chain.db", monkeypatch)
    ok, msg = bank_db_setup.create_bankman_database(None)
    assert ok, msg

    with closing(sqlite3.connect(str(test_db))) as conn:
        _seed_synthetic_banks_and_accounts(conn)
        # n_1: Synthetic deposit seed
        conn.execute(
            """
            INSERT INTO bank_transactions (
                trans_id, account_id, value_date, trans_date, bank_desc,
                withdrawal_amount, deposit_amount, balance_after, pair_id, module_type, entry_type
            ) VALUES (?, 1, '2026-01-01', '2026-01-01', 'SYNTHETIC REALISED DEPOSIT', 0.0, 450.0, 450.0, NULL, 'NONE', 'INCOME')
            """,
            (SYNTH_CHAIN_SEED_ID,),
        )
        conn.commit()

    # Step 1: Add n_2 (collection charges) paired to SYNTH_CHAIN_SEED_ID
    data_n2 = {
        "account_id": 1,
        "value_date": "2026-01-01",
        "trans_date": "2026-01-01",
        "withdrawal_amount": 56.0,
        "deposit_amount": 0.0,
        "balance_after": 394.0,
        "pair_id": SYNTH_CHAIN_SEED_ID,
        "entry_type": "EXPENSE",
        "bank_desc": "SYNTHETIC COLLECTION CHARGE",
    }
    id_n2 = add_bank_transaction_v2(data_n2)

    # SYNTH_CHAIN_SEED_ID and n2 are now reciprocally paired
    with closing(sqlite3.connect(str(test_db))) as conn:
        cur = conn.cursor()
        cur.execute("SELECT pair_id FROM bank_transactions WHERE trans_id = ?", (id_n2,))
        assert cur.fetchone()[0] == SYNTH_CHAIN_SEED_ID
        cur.execute("SELECT pair_id FROM bank_transactions WHERE trans_id = ?", (SYNTH_CHAIN_SEED_ID,))
        assert cur.fetchone()[0] == id_n2

    # Step 2: Add n_3 (tax reversal) paired to n_2 (id_n2)
    data_n3 = {
        "account_id": 1,
        "value_date": "2026-01-02",
        "trans_date": "2026-01-02",
        "withdrawal_amount": 0.0,
        "deposit_amount": 1.03,
        "balance_after": 395.03,
        "pair_id": id_n2,
        "entry_type": "INCOME",
        "bank_desc": "SYNTHETIC TAX REVERSAL",
    }
    id_n3 = add_bank_transaction_v2(data_n3)

    # n_3 points to n_2, while n_2's link to SYNTH_CHAIN_SEED_ID is NOT overwritten!
    with closing(sqlite3.connect(str(test_db))) as conn:
        cur = conn.cursor()
        cur.execute("SELECT pair_id FROM bank_transactions WHERE trans_id = ?", (id_n3,))
        assert cur.fetchone()[0] == id_n2

        cur.execute("SELECT pair_id FROM bank_transactions WHERE trans_id = ?", (id_n2,))
        assert cur.fetchone()[0] == SYNTH_CHAIN_SEED_ID  # Still points to seed!

        cur.execute("SELECT pair_id FROM bank_transactions WHERE trans_id = ?", (SYNTH_CHAIN_SEED_ID,))
        assert cur.fetchone()[0] == id_n2  # Still points to n_2!

    # Step 3: Add n_4 paired directly to SYNTH_CHAIN_SEED_ID
    data_n4 = {
        "account_id": 1,
        "value_date": "2026-01-03",
        "trans_date": "2026-01-03",
        "withdrawal_amount": 0.0,
        "deposit_amount": 5.0,
        "balance_after": 400.03,
        "pair_id": SYNTH_CHAIN_SEED_ID,
        "entry_type": "INCOME",
        "bank_desc": "SYNTHETIC BONUS CREDIT",
    }
    id_n4 = add_bank_transaction_v2(data_n4)

    with closing(sqlite3.connect(str(test_db))) as conn:
        cur = conn.cursor()
        cur.execute("SELECT pair_id FROM bank_transactions WHERE trans_id = ?", (id_n4,))
        assert cur.fetchone()[0] == SYNTH_CHAIN_SEED_ID

        # SYNTH_CHAIN_SEED_ID still points to n2
        cur.execute("SELECT pair_id FROM bank_transactions WHERE trans_id = ?", (SYNTH_CHAIN_SEED_ID,))
        assert cur.fetchone()[0] == id_n2


def test_show_pair_select_modal_ui(monkeypatch):
    """Verify show_pair_select_modal launches, displays synthetic rows, and selects correctly."""
    import tkinter as tk
    from tkinter import ttk
    from BankMan.bank_transactions_add import show_pair_select_modal
    import Shared.window_manager as window_manager

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tkinter display not available")

    orig_window_stack = list(window_manager._window_stack)
    initial_after_ids: set[str] = set()
    owned_toplevels: list[tk.Toplevel] = []
    scheduled_after_ids: list[str] = []

    orig_toplevel_init = tk.Toplevel.__init__
    orig_misc_after = tk.Misc.after
    orig_misc_after_idle = tk.Misc.after_idle

    def _belongs_to_root(widget) -> bool:
        try:
            return widget.tk is root.tk
        except Exception:
            return False

    def _tracked_toplevel_init(self, master=None, *args, **kwargs):
        orig_toplevel_init(self, master, *args, **kwargs)
        if _belongs_to_root(self) and self not in owned_toplevels:
            owned_toplevels.append(self)

    def _tracked_after(self, ms, func=None, *args):
        cb_id = orig_misc_after(self, ms, func, *args)
        if func is not None and cb_id and _belongs_to_root(self):
            scheduled_after_ids.append(cb_id)
        return cb_id

    def _tracked_after_idle(self, func, *args):
        cb_id = orig_misc_after_idle(self, func, *args)
        if cb_id and _belongs_to_root(self):
            scheduled_after_ids.append(cb_id)
        return cb_id

    try:
        root.withdraw()
        initial_after_ids = set(root.tk.splitlist(root.tk.call("after", "info")))
        monkeypatch.setattr(tk.Toplevel, "__init__", _tracked_toplevel_init)
        monkeypatch.setattr(tk.Misc, "after", _tracked_after)
        monkeypatch.setattr(tk.Misc, "after_idle", _tracked_after_idle)

        pair_id_var = tk.StringVar(value="")
        dummy_btn = tk.Button(root, text="Submit")

        show_pair_select_modal(
            win=root,
            account_id=1,
            pair_id_var=pair_id_var,
            on_escape=lambda e: None,
            submit_button=dummy_btn,
            exclude_trans_id=None,
            current_pair_id=None,
        )

        # Find the opened modal
        toplevels = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
        assert len(toplevels) == 1
        modal = toplevels[0]

        # Look inside frames for Treeview
        tree = None
        for frame in modal.winfo_children():
            for child in frame.winfo_children():
                if isinstance(child, ttk.Treeview):
                    tree = child
                    break
            if tree:
                break

        assert tree is not None
        children = tree.get_children()
        assert len(children) > 0

        # Verify synthetic primary row is present in the tree
        found_primary = False
        for item in children:
            vals = tree.item(item, "values")
            if vals and str(vals[0]) == str(SYNTH_PRIMARY_ID):
                found_primary = True
                tree.selection_set(item)
                break

        assert found_primary, f"Trans ID {SYNTH_PRIMARY_ID} should be present in the modal treeview"

        # Find Select button and invoke it
        select_btn = None
        for frame in modal.winfo_children():
            for child in frame.winfo_children():
                if isinstance(child, tk.Button) and "Select" in child.cget("text"):
                    select_btn = child
                    break
            if select_btn:
                break

        assert select_btn is not None
        select_btn.invoke()

        # Verify pair_id_var has been set to synthetic primary ID
        assert pair_id_var.get() == str(SYNTH_PRIMARY_ID)
    finally:
        # 1. Cancel pending Tcl after()/after_idle() callbacks owned by this root before teardown
        try:
            current_after_ids = (
                set(root.tk.splitlist(root.tk.call("after", "info"))) - initial_after_ids
            )
        except tk.TclError:
            current_after_ids = set()
        for cb_id in list(dict.fromkeys([*scheduled_after_ids, *current_after_ids])):
            try:
                root.after_cancel(cb_id)
            except tk.TclError:
                pass

        # 2. Release active grab from whichever widget owns it, then any remaining windows
        try:
            grab_win = root.grab_current()
        except tk.TclError:
            grab_win = None
        if grab_win is not None and (
            grab_win is root
            or grab_win in owned_toplevels
            or str(grab_win).startswith(str(root))
        ):
            try:
                grab_win.grab_release()
            except tk.TclError:
                pass

        child_toplevels: list[tk.Toplevel] = []
        try:
            child_toplevels = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
        except tk.TclError:
            pass
        all_toplevels = list(dict.fromkeys([*reversed(owned_toplevels), *reversed(child_toplevels)]))
        for win in [*all_toplevels, root]:
            try:
                if win.winfo_exists():
                    win.grab_release()
            except tk.TclError:
                pass

        # 3. Destroy modal and child Toplevels safely
        for child in all_toplevels:
            try:
                if child.winfo_exists():
                    child.destroy()
            except tk.TclError:
                pass

        # 4. Destroy root safely
        try:
            if root.winfo_exists():
                root.destroy()
        except tk.TclError:
            pass

        # 5. Restore Shared.window_manager._window_stack in place, retaining original list object
        window_manager._window_stack[:] = orig_window_stack

