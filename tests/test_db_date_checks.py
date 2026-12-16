# -*- coding: utf-8 -*-
# tests/test_db_date_checks.py
"""
Database Schema Check Constraint Tests for ISO Date Formats.

This test suite validates that SQLite table CHECK constraints in StockMan
enforce 10-character `YYYY-MM-DD` textual formatting via the schema's GLOB
constraint and reject malformed date formats.

Schema Limitation Note:
    The existing `transactions.trd_dt` CHECK constraint validates textual format
    (`length(trd_dt) = 10`, `-` separators at positions 5 and 8, and
    `trd_dt GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'`). It does NOT
    validate true calendar dates (for example, `'2025-02-30'` matches the GLOB
    pattern and is not rejected by the current schema).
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

    db_setup = importlib.import_module("StockMan.stock_database_setup")
    globals_mod = importlib.import_module("Shared.globals")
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

    for mod_name, mod in list(sys.modules.items()):
        if mod is not None and mod_name.startswith("StockMan.") and hasattr(mod, "STOCK_DB_PATH"):
            monkeypatch.setattr(mod, "STOCK_DB_PATH", db_str)


@pytest.fixture(autouse=True)
def isolated_db_date_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Initialize an isolated StockMan DB in tmp_path with guarded connections and logging."""
    db_path = tmp_path / "test_db_date_checks.sqlite"
    backup_dir = tmp_path / "Backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    temp_log_path = tmp_path / "test_db_date_checks.log"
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
        ok, msg = db_setup.create_database(None)
        assert ok is True, msg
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


def test_db_rejects_malformed_trd_dt(isolated_db_date_checks):
    """Verify transactions.trd_dt CHECK constraint rejects malformed date formats."""
    conn = sqlite3.connect(isolated_db_date_checks)
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        cur = conn.cursor()

        # Insert mandatory parent rows (stocks and contracts) so FK and NOT NULL
        # constraints are satisfied before testing the trd_dt CHECK constraint.
        cur.execute(
            """
            INSERT INTO stocks (company_name, stk_code, short_name, isin)
            VALUES (?, ?, ?, ?)
            """,
            ("Test Co", "TST", "TST", "IN0000000000"),
        )
        id_stk = cur.lastrowid

        cur.execute(
            """
            INSERT INTO contracts (cont_no, trd_dt, settle_no, settle_dt, no_of_trades)
            VALUES (?, ?, ?, ?, ?)
            """,
            ("CNT-DATE-1", "2025-02-01", 1, "2025-02-01", 1),
        )
        conn.commit()

        # Note: transactions.trd_dt enforces textual YYYY-MM-DD formatting via
        # length/substr/GLOB('[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]');
        # it does not enforce calendar validity (e.g., 2025-02-30 matches GLOB).
        malformed_dates = [
            "2025/02/01",   # Wrong separator
            "01-02-2025",   # DD-MM-YYYY order
            "2025-2-1",     # Unpadded month/day (length < 10)
            "2025-20-01",   # Month first digit outside [0-1]
            "2025-02-40",   # Day first digit outside [0-3]
            "invalid-dt",   # Non-numeric text
        ]
        for bad_date in malformed_dates:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                cur.execute(
                    """
                    INSERT INTO transactions (
                        id_stk, cont_no, trd_dt, company_name,
                        trade_type_trd, qty_trd, net_amt_trd
                    )
                    VALUES (?, ?, ?, ?, 'BUY', ?, ?)
                    """,
                    (id_stk, "CNT-DATE-1", bad_date, "Test Co", 10, 100.0),
                )
            conn.rollback()

        # Valid YYYY-MM-DD date succeeds once FK and NOT NULL fields are supplied.
        cur.execute(
            """
            INSERT INTO transactions (
                id_stk, cont_no, trd_dt, company_name,
                trade_type_trd, qty_trd, net_amt_trd
            )
            VALUES (?, ?, ?, ?, 'BUY', ?, ?)
            """,
            (id_stk, "CNT-DATE-1", "2025-02-01", "Test Co", 10, 100.0),
        )
        conn.commit()
        assert (
            cur.execute(
                "SELECT COUNT(*) FROM transactions WHERE cont_no = ?",
                ("CNT-DATE-1",),
            ).fetchone()[0]
            == 1
        )
    finally:
        conn.close()
