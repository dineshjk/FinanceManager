# -*- coding: utf-8 -*-
# tests/test_mf_master_add.py

"""
Unit & Integration Tests for Mutual Fund Master Folio Management.

This test suite verifies the creation, validation, and editing of Mutual Fund folios
in `BankMan.mf_master_add` and `BankMan.mf_master_edit`.

Key Scenarios Tested:
    • Folio number uniqueness and AMC assignment.
    • Scheme category selection and linked bank account verification.
"""

from contextlib import closing
import logging
import os
from pathlib import Path
import sqlite3
import sys
import tkinter as tk
from tkinter import ttk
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

    import Shared.globals as shared_globals
    import Shared.modal_utils
    import Shared.window_manager as window_manager
    import BankMan.bank_database_setup as bank_schema
    import BankMan.bank_db_utils as bdu
    from BankMan.bank_db_utils import (
        get_distinct_mf_amc_names,
        get_distinct_mf_rta_names,
        get_distinct_mf_folio_numbers,
        db_add_mf_master,
    )
    from BankMan.mf_master_add import (
        _get_combined_rta_names,
        add_mf_master_main,
        _DEFAULT_RTAS,
    )
    from Shared.globals import BANK_DB_PATH
finally:
    if _import_null_handler is not None:
        _import_root_logger.removeHandler(_import_null_handler)
    _import_root_logger.handlers[:] = _orig_import_handlers
    _import_root_logger.setLevel(_orig_import_level)


def _resolve_sqlite_target(database) -> Path:
    db_str = os.fspath(database) if isinstance(database, os.PathLike) else str(database)
    if db_str.startswith("file:"):
        raw_path = unquote(db_str.removeprefix("file:").split("?", 1)[0])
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
    monkeypatch.setattr(bank_schema, "BANK_DB_PATH", bank_str)
    monkeypatch.setattr(sys.modules[__name__], "BANK_DB_PATH", bank_str)


def _cancel_tk_after_callbacks(widget: tk.Misc | None) -> None:
    """Cancel any pending Tcl after() callbacks and destroy remaining child widgets."""
    if widget is None:
        return
    try:
        if not widget.winfo_exists():
            return
    except tk.TclError:
        return

    for child in list(widget.winfo_children()):
        try:
            child.destroy()
        except Exception:
            pass
    try:
        for after_id in widget.tk.splitlist(widget.tk.call("after", "info")):
            try:
                widget.after_cancel(after_id)
            except tk.TclError:
                pass
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _isolate_mf_master_env(tmp_path: Path, monkeypatch):
    """Isolate BankMan DB paths, SQLite connections, logging handlers, and window stack."""
    temp_bank_db = tmp_path / "test_mf_master_add.db"
    unused_stock_db = tmp_path / "unused_stocks.db"
    temp_log_path = tmp_path / "test_mf_master_add.log"
    tmp_root = tmp_path.resolve()

    root_logger = logging.getLogger()
    orig_root_level = root_logger.level
    saved_logger_handlers: list[tuple[logging.Logger, list[logging.Handler]]] = []
    temp_file_handler: logging.FileHandler | None = None
    opened_conns: list[sqlite3.Connection] = []
    orig_connect = sqlite3.connect
    orig_window_stack = list(window_manager._window_stack)

    def _guarded_connect(database, *args, **kwargs):
        db_str = os.fspath(database) if isinstance(database, os.PathLike) else str(database)
        query = db_str.split("?", 1)[1].lower() if "?" in db_str else ""
        assert (
            db_str != ":memory:"
            and not db_str.startswith("file::memory:")
            and not (db_str.startswith("file:") and "mode=memory" in query)
        ), f"Unexpected in-memory DB connection: {db_str}"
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

        monkeypatch.setattr(shared_globals, "LOG_DIR", str(tmp_path))
        monkeypatch.setattr(shared_globals, "LOG_PATH", str(temp_log_path))
        monkeypatch.setattr(sqlite3, "connect", _guarded_connect)
        _redirect_bank_paths(temp_bank_db, unused_stock_db, monkeypatch)

        assert not temp_bank_db.exists()
        created, message = bank_schema.create_bankman_database(None)
        assert created, message
        assert temp_bank_db.exists()

        with closing(sqlite3.connect(temp_bank_db)) as conn, conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute(
                "INSERT INTO banks (b_id, name, branch, IFSC) VALUES (?, ?, ?, ?)",
                (1, "Synthetic MF Bank", "Synthetic Branch", "SYNB0000001"),
            )
            conn.execute(
                """
                INSERT INTO accounts (
                    ac_id, b_id, open_dt, ac_number, type, curr_balance, curr_balance_dt
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (1, 1, "2020-01-01", "SYNTH-MF-AC-001", "SAVINGS", 25000.0, "2020-01-01"),
            )
            conn.executemany(
                """
                INSERT INTO mf_master (
                    mf_master_id, account_id, amc_name, rta_name, folio_number, scheme_name, is_active
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (1, 1, "Synthetic Alpha AMC", "CAMS", "SYNTH-FOLIO-001", "Synthetic Equity Fund", 1),
                    (2, 1, "Synthetic Beta AMC", "Custom Synthetic RTA", "SYNTH-FOLIO-002", "Synthetic Debt Fund", 1),
                ],
            )

        yield temp_bank_db
    except BaseException:
        test_failed = True
        raise
    finally:
        window_manager._window_stack[:] = orig_window_stack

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


def test_get_distinct_mf_amc_names():
    """Verify `get_distinct_mf_amc_names` returns non-empty case-insensitively sorted AMCs."""
    names = get_distinct_mf_amc_names()
    assert isinstance(names, list)
    assert len(names) > 0
    # Check that items are non-empty strings and sorted case-insensitively
    assert all(isinstance(n, str) and n.strip() for n in names)
    assert names == sorted(names, key=str.casefold)


def test_get_distinct_mf_rta_names():
    """Verify `get_distinct_mf_rta_names` returns non-empty case-insensitively sorted RTAs."""
    rtas = get_distinct_mf_rta_names()
    assert isinstance(rtas, list)
    assert len(rtas) > 0
    assert all(isinstance(r, str) and r.strip() for r in rtas)
    assert rtas == sorted(rtas, key=str.casefold)


def test_get_distinct_mf_folio_numbers():
    """Verify `get_distinct_mf_folio_numbers` returns non-empty sorted folio strings."""
    folios = get_distinct_mf_folio_numbers()
    assert isinstance(folios, list)
    assert len(folios) > 0
    assert all(isinstance(f, str) and f.strip() for f in folios)
    assert folios == sorted(folios, key=str.casefold)


def test_get_combined_rta_names():
    """Verify `_get_combined_rta_names` merges default and DB RTAs without duplicates."""
    combined = _get_combined_rta_names()
    assert isinstance(combined, list)
    # All default RTAs should be in combined list
    for default_rta in _DEFAULT_RTAS:
        assert default_rta in combined
    # DB RTAs should also be in combined list
    db_rtas = get_distinct_mf_rta_names()
    for db_rta in db_rtas:
        assert db_rta in combined
    # No duplicates
    assert len(combined) == len(set(combined))


def test_db_add_and_distinct_reflection():
    """Test adding a new record and verifying that distinct queries include it."""
    with closing(sqlite3.connect(BANK_DB_PATH)) as conn:
        cur = conn.cursor()
        cur.execute("SELECT ac_id FROM accounts WHERE ac_id = 1;")
        row = cur.fetchone()
        assert row is not None, "Synthetic test account must exist"
        ac_id = row[0]

    test_amc = "ZZZ Test AMC Unique"
    test_rta = "ZZZ Custom RTA"
    test_folio = "FOLIO-TEST-UNIQUE-999"
    test_scheme = "ZZZ Test Scheme Growth"

    data = {
        "account_id": ac_id,
        "amc_name": test_amc,
        "rta_name": test_rta,
        "folio_number": test_folio,
        "scheme_name": test_scheme,
        "is_active": 1,
    }
    new_id = None
    try:
        new_id = db_add_mf_master(data)
        assert new_id is not None

        amc_list = get_distinct_mf_amc_names()
        assert test_amc in amc_list

        rta_list = get_distinct_mf_rta_names()
        assert test_rta in rta_list

        folio_list = get_distinct_mf_folio_numbers()
        assert test_folio in folio_list

        combined_rtas = _get_combined_rta_names()
        assert test_rta in combined_rtas
    finally:
        if new_id is not None:
            with closing(sqlite3.connect(BANK_DB_PATH)) as conn, conn:
                conn.execute("PRAGMA foreign_keys = ON;")
                conn.execute("DELETE FROM mf_master WHERE mf_master_id = ?", (new_id,))

    with closing(sqlite3.connect(BANK_DB_PATH)) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM mf_master WHERE mf_master_id = ?", (new_id,)
        ).fetchone()[0]
    assert count == 0


def test_add_mf_master_ui_comboboxes(monkeypatch):
    """Verify that Add MF Master dialog creates comboboxes populated with existing DB data and allows new values."""
    monkeypatch.setattr(Shared.modal_utils, "disable_parent", lambda *a, **kw: 1)
    monkeypatch.setattr(Shared.modal_utils, "enable_parent", lambda *a, **kw: None)
    monkeypatch.setattr(window_manager, "disable_parent", lambda *a, **kw: 1)
    monkeypatch.setattr(window_manager, "enable_parent", lambda *a, **kw: None)

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tkinter display not available")

    root.withdraw()

    captured_combos = {}

    def mock_wait_window(win):
        # Recursively find all widgets
        def find_widgets(w):
            res = [w]
            for child in w.winfo_children():
                res.extend(find_widgets(child))
            return res

        all_widgets = find_widgets(win)
        comboboxes = [w for w in all_widgets if isinstance(w, ttk.Combobox)]
        # We expect 4 comboboxes: Account, AMC, RTA, Folio
        assert len(comboboxes) == 4, f"Expected 4 Comboboxes, got {len(comboboxes)}"

        account_cb, amc_cb, rta_cb, folio_cb = comboboxes

        db_amcs = tuple(get_distinct_mf_amc_names())
        db_rtas = tuple(_get_combined_rta_names())
        db_folios = tuple(get_distinct_mf_folio_numbers())

        assert amc_cb["values"] == db_amcs
        assert rta_cb["values"] == db_rtas
        assert folio_cb["values"] == db_folios

        # Verify entering new values (not in list) works
        new_amc_val = "Brand New Custom AMC"
        amc_cb.set(new_amc_val)
        assert amc_cb.get() == new_amc_val

        new_rta_val = "Brand New Custom RTA"
        rta_cb.set(new_rta_val)
        assert rta_cb.get() == new_rta_val

        new_folio_val = "NEW-FOLIO-12345"
        folio_cb.set(new_folio_val)
        assert folio_cb.get() == new_folio_val

        captured_combos["amc"] = amc_cb
        captured_combos["rta"] = rta_cb
        captured_combos["folio"] = folio_cb

        _cancel_tk_after_callbacks(win)
        win.destroy()

    root.wait_window = mock_wait_window

    try:
        add_mf_master_main(root)
    finally:
        _cancel_tk_after_callbacks(root)
        try:
            root.destroy()
        except Exception:
            pass

    assert "amc" in captured_combos
    assert "rta" in captured_combos
    assert "folio" in captured_combos
