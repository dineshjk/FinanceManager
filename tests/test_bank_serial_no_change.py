# -*- coding: utf-8 -*-
# tests/test_bank_serial_no_change.py
"""
Unit Tests for Bank Transaction Serial Number Auto-Advancement.

This test suite verifies `BankMan.bank_db_utils.get_last_serial_no` and the serial
number auto-update behavior of `BankMan.bank_transactions_add.add_bank_transaction_main`
when switching accounts or prefilling serial numbers.

Key Scenarios Tested:
    • `get_last_serial_no` returning the latest integer serial or None for empty accounts.
    • Auto-advancing the serial Spinbox on Combobox selection, `<Return>`, and `<FocusOut>`,
      while preserving manual serial edits when the account does not change.
    • Preserving an explicit `prefill_serial` value without callback overwrite.
"""

from contextlib import closing
import logging
import os
from pathlib import Path
import sqlite3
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
    import BankMan.bank_transactions_add as bank_transactions_add
    from BankMan.bank_db_utils import get_last_serial_no
    from BankMan.bank_transactions_add import add_bank_transaction_main
finally:
    if _import_null_handler is not None:
        _import_root_logger.removeHandler(_import_null_handler)
    _import_root_logger.handlers[:] = _orig_import_handlers
    _import_root_logger.setLevel(_orig_import_level)


SYNTH_BANK_ALPHA_ID = 11
SYNTH_BANK_BETA_ID = 12
SYNTH_BANK_CASH_ID = 13
SYNTH_BANK_EMPTY_ID = 14

SYNTH_AC_ALPHA_ID = 101
SYNTH_AC_BETA_ID = 102
SYNTH_AC_CASH_ID = 103
SYNTH_AC_EMPTY_ID = 104

SYNTH_ALPHA_LABEL = "Synthetic Alpha Bank : [SYNTH-ALPHA-001]"
SYNTH_BETA_LABEL = "Synthetic Beta Bank : [SYNTH-BETA-002]"
SYNTH_CASH_LABEL = "Synthetic Cash Account : [SYNTH-CASH-003]"
SYNTH_EMPTY_LABEL = "Synthetic Empty Bank : [SYNTH-EMPTY-004]"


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
    monkeypatch.setattr(bank_transactions_add, "BANK_DB_PATH", bank_str)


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
def _isolate_serial_no_env(tmp_path: Path, monkeypatch):
    """Isolate BankMan DB paths, SQLite connections, logging handlers, and UI globals."""
    temp_bank_db = tmp_path / "test_bank_serial_no_change.db"
    unused_stock_db = tmp_path / "unused_stocks.db"
    temp_log_path = tmp_path / "test_bank_serial_no_change.log"
    tmp_root = tmp_path.resolve()

    root_logger = logging.getLogger()
    orig_root_level = root_logger.level
    saved_logger_handlers: list[tuple[logging.Logger, list[logging.Handler]]] = []
    temp_file_handler: logging.FileHandler | None = None
    opened_conns: list[sqlite3.Connection] = []
    orig_connect = sqlite3.connect
    orig_window_stack = list(window_manager._window_stack)
    orig_last_used_account = bank_transactions_add._last_used_account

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
        monkeypatch.setattr(bank_transactions_add, "_last_used_account", None)

        assert not temp_bank_db.exists()
        created, message = bank_schema.create_bankman_database(None)
        assert created, message
        assert temp_bank_db.exists()

        with closing(sqlite3.connect(temp_bank_db)) as conn, conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.executemany(
                "INSERT INTO banks (b_id, name, branch, IFSC) VALUES (?, ?, ?, ?)",
                [
                    (SYNTH_BANK_ALPHA_ID, "Synthetic Alpha Bank", "Alpha Branch", "SYNB0000011"),
                    (SYNTH_BANK_BETA_ID, "Synthetic Beta Bank", "Beta Branch", "SYNB0000012"),
                    (SYNTH_BANK_CASH_ID, "Synthetic Cash Account", "Cash Branch", "SYNB0000013"),
                    (SYNTH_BANK_EMPTY_ID, "Synthetic Empty Bank", "Empty Branch", "SYNB0000014"),
                ],
            )
            conn.executemany(
                """
                INSERT INTO accounts (
                    ac_id, b_id, open_dt, ac_number, type, curr_balance, curr_balance_dt
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (SYNTH_AC_ALPHA_ID, SYNTH_BANK_ALPHA_ID, "2024-01-01", "SYNTH-ALPHA-001", "SAVINGS", 10000.0, "2024-01-01"),
                    (SYNTH_AC_BETA_ID, SYNTH_BANK_BETA_ID, "2024-01-01", "SYNTH-BETA-002", "SAVINGS", 5000.0, "2024-01-01"),
                    (SYNTH_AC_CASH_ID, SYNTH_BANK_CASH_ID, "2024-01-01", "SYNTH-CASH-003", "CURRENT", 2000.0, "2024-01-01"),
                    (SYNTH_AC_EMPTY_ID, SYNTH_BANK_EMPTY_ID, "2024-01-01", "SYNTH-EMPTY-004", "SAVINGS", 1000.0, "2024-01-01"),
                ],
            )
            conn.executemany(
                """
                INSERT INTO bank_transactions (
                    account_id, serial_no, value_date, trans_date, bank_desc,
                    withdrawal_amount, deposit_amount, balance_after, module_type, entry_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (SYNTH_AC_ALPHA_ID, 10, "2026-01-05", "2026-01-05", "SYNTH ALPHA 10", 0.0, 500.0, 10500.0, "NONE", "INCOME"),
                    (SYNTH_AC_ALPHA_ID, 15, "2026-01-10", "2026-01-10", "SYNTH ALPHA 15", 0.0, 500.0, 11000.0, "NONE", "INCOME"),
                    (SYNTH_AC_BETA_ID, 42, "2026-01-12", "2026-01-12", "SYNTH BETA 42", 100.0, 0.0, 4900.0, "NONE", "EXPENSE"),
                    (SYNTH_AC_CASH_ID, 7, "2026-01-14", "2026-01-14", "SYNTH CASH 7", 50.0, 0.0, 1950.0, "NONE", "EXPENSE"),
                ],
            )

        yield temp_bank_db
    except BaseException:
        test_failed = True
        raise
    finally:
        window_manager._window_stack[:] = orig_window_stack
        bank_transactions_add._last_used_account = orig_last_used_account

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


@pytest.fixture(scope="function")
def tk_root():
    """Provide a hidden Tkinter root window and cancel pending callbacks on teardown."""
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tkinter not available")
    root.withdraw()
    try:
        yield root
    finally:
        _cancel_tk_after_callbacks(root)
        try:
            root.destroy()
        except Exception:
            pass


@pytest.fixture(autouse=True)
def mock_modal_and_tk(monkeypatch):
    """Stub modal parent-disabling helpers and `wait_window` calls for headless UI tests."""
    monkeypatch.setattr(Shared.modal_utils, "disable_parent", lambda *a, **kw: 1)
    monkeypatch.setattr(Shared.modal_utils, "enable_parent", lambda *a, **kw: None)
    monkeypatch.setattr(window_manager, "disable_parent", lambda *a, **kw: 1)
    monkeypatch.setattr(window_manager, "enable_parent", lambda *a, **kw: None)
    monkeypatch.setattr(tk.Tk, "wait_window", lambda self, w=None: None)
    monkeypatch.setattr(tk.Toplevel, "wait_window", lambda self, w=None: None)


def _find_all(w, cls):
    res = []
    for c in w.winfo_children():
        if isinstance(c, cls):
            res.append(c)
        res.extend(_find_all(c, cls))
    return res


def test_get_last_serial_no_values():
    """Verify get_last_serial_no returns integer or None."""
    # Synthetic Alpha account should have a valid int serial > 0 (15)
    s1 = get_last_serial_no(SYNTH_AC_ALPHA_ID)
    assert s1 is not None and isinstance(s1, int) and s1 == 15

    # Synthetic Empty account has no transactions in DB
    s3 = get_last_serial_no(SYNTH_AC_EMPTY_ID)
    assert s3 is None


def test_account_change_updates_serial_no(tk_root):
    """Verify that changing Account via Combobox, typing/Return, and FocusOut auto-advances Serial No."""
    add_bank_transaction_main(tk_root)
    win = tk_root.winfo_children()[-1]
    try:
        win.update()

        account_combo = _find_all(win, ttk.Combobox)[0]
        serial_entry = _find_all(win, tk.Spinbox)[0]

        # Verify initial serial is populated
        initial_serial = serial_entry.get()
        assert initial_serial != ""

        # 1. Change to Synthetic Beta Bank via Return
        expected_beta = str((get_last_serial_no(SYNTH_AC_BETA_ID) or 0) + 1)
        account_combo.delete(0, tk.END)
        account_combo.insert(0, SYNTH_BETA_LABEL)
        account_combo.event_generate("<Return>")
        win.update()
        assert serial_entry.get() == expected_beta

        # 2. Change to Synthetic Cash Account via FocusOut
        expected_cash = str((get_last_serial_no(SYNTH_AC_CASH_ID) or 0) + 1)
        account_combo.delete(0, tk.END)
        account_combo.insert(0, SYNTH_CASH_LABEL)
        account_combo.event_generate("<FocusOut>")
        win.update()
        assert serial_entry.get() == expected_cash

        # 3. Change to Synthetic Empty Bank (no txns -> expected 1) via <<ComboboxSelected>>
        empty_val = [v for v in account_combo["values"] if "SYNTH-EMPTY-004" in v][0]
        account_combo.set(empty_val)
        account_combo.event_generate("<<ComboboxSelected>>")
        win.update()
        assert serial_entry.get() == "1"

        # 4. Change back to Synthetic Alpha via <<ComboboxSelected>>
        alpha_val = [v for v in account_combo["values"] if "SYNTH-ALPHA-001" in v][0]
        account_combo.set(alpha_val)
        account_combo.event_generate("<<ComboboxSelected>>")
        win.update()
        last_alpha = get_last_serial_no(SYNTH_AC_ALPHA_ID)
        assert serial_entry.get() == str(last_alpha + 1)

        # 5. User manually edits serial; focus out without changing account should preserve edit
        serial_entry.delete(0, tk.END)
        serial_entry.insert(0, "9999")
        account_combo.event_generate("<FocusOut>")
        win.update()
        assert serial_entry.get() == "9999"
    finally:
        _cancel_tk_after_callbacks(win)
        try:
            win.destroy()
        except Exception:
            pass
        _cancel_tk_after_callbacks(tk_root)


def test_prefill_serial_preserved(tk_root):
    """Verify that when prefill_serial is passed, it is not overwritten by initial callbacks."""
    add_bank_transaction_main(tk_root, prefill_serial=1234)
    win = tk_root.winfo_children()[-1]
    try:
        serial_entry = _find_all(win, tk.Spinbox)[0]
        win.update()
        assert serial_entry.get() == "1234"
    finally:
        _cancel_tk_after_callbacks(win)
        try:
            win.destroy()
        except Exception:
            pass
        _cancel_tk_after_callbacks(tk_root)
