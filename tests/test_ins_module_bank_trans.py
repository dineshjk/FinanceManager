# -*- coding: utf-8 -*-
# tests/test_ins_module_bank_trans.py
"""
Unit & Integration Tests for Insurance Module Selection in Bank Transactions.

Tests verify that:
    1. get_active_ins_masters() retrieves premium_amount.
    2. Insurance policy labels in Bank Transaction Add & Edit include premium amount formatted as 'Prem: ₹...'.
    3. The initial label for an existing INS bank transaction matches the reconstructed combobox options.
    4. get_all_ins_masters_for_display() includes premium amount.
    5. In Add Bank Transaction UI, selecting 'INS' displays the combobox with policy details and premium.
    6. In Edit Bank Transaction UI, an INS transaction preselects the policy with premium amount included.
"""

from contextlib import closing
import logging
import os
from pathlib import Path
import sqlite3
import sys
import time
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
    import BankMan.bank_transaction_edit as bank_transaction_edit
    from BankMan.bank_db_utils import (
        get_active_ins_masters,
        get_all_ins_masters_for_display,
    )
    from BankMan.bank_transactions_add import add_bank_transaction_main
    from BankMan.bank_transaction_edit import edit_bank_transaction
    from Shared.globals import BANK_DB_PATH, get_db_connection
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
    monkeypatch.setattr(bank_transactions_add, "BANK_DB_PATH", bank_str)
    monkeypatch.setattr(bank_transaction_edit, "BANK_DB_PATH", bank_str)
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
def _isolate_ins_bank_trans_env(tmp_path: Path, monkeypatch):
    """Isolate BankMan DB paths, SQLite connections, logging handlers, and UI globals."""
    temp_bank_db = tmp_path / "test_ins_module_bank_trans.db"
    unused_stock_db = tmp_path / "unused_stocks.db"
    temp_log_path = tmp_path / "test_ins_module_bank_trans.log"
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
            conn.execute(
                "INSERT INTO banks (b_id, name, branch, IFSC) VALUES (?, ?, ?, ?)",
                (1, "Synthetic Ins Bank", "Synthetic Branch", "SYNB0000001"),
            )
            conn.execute(
                """
                INSERT INTO accounts (
                    ac_id, b_id, open_dt, ac_number, type, curr_balance, curr_balance_dt
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (1, 1, "2020-01-01", "SYNTH-INS-AC-001", "SAVINGS", 50000.0, "2020-01-01"),
            )
            conn.executemany(
                """
                INSERT INTO ins_master (
                    ins_master_id, account_id, company_name, ins_category, policy_number,
                    plan_name, proposer_name, assured_item, sum_assured, premium_amount,
                    start_dt, maturity_dt, is_active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        1,
                        1,
                        "Synthetic Life Insurance",
                        "LIFE_TERM",
                        "SYNTH-POL-001",
                        "Term Shield",
                        "Synthetic Proposer",
                        "Synthetic Self",
                        1000000.0,
                        12500.0,
                        "2020-01-01",
                        None,
                        1,
                    ),
                    (
                        2,
                        1,
                        "Synthetic Health Insurance",
                        "HEALTH",
                        "SYNTH-POL-002",
                        "Health Shield",
                        "Synthetic Proposer",
                        "Synthetic Family",
                        500000.0,
                        8500.5,
                        "2021-01-01",
                        None,
                        1,
                    ),
                ],
            )
            conn.execute(
                """
                INSERT INTO ins_transactions (
                    ins_trans_id, ins_master_id, account_id, ins_trans_dt,
                    ins_description, premium_paid, payout_received
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (1, 1, 1, "2026-01-15", "Annual Premium", 12500.0, 0.0),
            )
            conn.execute(
                """
                INSERT INTO bank_transactions (
                    trans_id, account_id, serial_no, value_date, trans_date,
                    cheque_no, bank_desc, user_desc, withdrawal_amount, deposit_amount,
                    balance_after, pair_id, bh_id, module_type, module_ref_id, entry_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    1,
                    1,
                    1,
                    "2026-01-15",
                    "2026-01-15",
                    None,
                    "SYNTH INS PREMIUM",
                    "Annual Term Shield Premium",
                    12500.0,
                    0.0,
                    37500.0,
                    None,
                    None,
                    "INS",
                    1,
                    "EXPENSE",
                ),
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
    """Create a withdrawn Tkinter root window and cancel callbacks on teardown."""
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
    """Stub modal parent-disabling helpers and `wait_window` calls for UI tests."""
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


def test_get_active_ins_masters_includes_premium():
    """Verify that get_active_ins_masters returns at least 8 elements per row, with premium_amount at index 7."""
    rows = get_active_ins_masters()
    assert isinstance(rows, list)
    assert len(rows) > 0, "Expected at least one active ins_master row in database"
    for r in rows:
        assert len(r) >= 8, f"Row must have at least 8 columns: {r}"
        # Index 0: id, 1: company, 2: category, 3: policy, 4: plan, 5: proposer, 6: assured, 7: premium_amount
        assert r[0] is not None
        assert isinstance(r[1], str)
        assert isinstance(r[3], str)
        assert isinstance(r[6], str)
        assert r[7] is not None
        assert isinstance(r[7], (int, float))


def test_ins_combo_label_formatting():
    """Verify that the generated combo labels include Company, Category, Policy, Assured, and Prem."""
    rows = get_active_ins_masters()
    ins_map = {
        f"{r[1]} ({r[2]}) | Pol: {r[3]} | Assured: {r[6]} | Prem: ₹{float(r[7] or 0):,.2f}": r[0]
        for r in rows
    }
    assert len(ins_map) == len(rows)
    for label, master_id in ins_map.items():
        assert " | Pol: " in label
        assert " | Assured: " in label
        assert " | Prem: ₹" in label
        assert master_id is not None


def test_get_all_ins_masters_for_display_includes_premium():
    """Verify that get_all_ins_masters_for_display includes Prem in display_label."""
    masters = get_all_ins_masters_for_display()
    assert isinstance(masters, list)
    assert len(masters) > 0
    for m in masters:
        assert "display_label" in m
        assert " [Pol: " in m["display_label"]
        assert " | Prem: ₹" in m["display_label"]


def test_bank_transaction_edit_initial_ins_label_matches():
    """Verify that initial_ins_label generated for an existing INS bank transaction matches the combo values."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT trans_id, module_ref_id FROM bank_transactions WHERE module_type = 'INS' AND module_ref_id IS NOT NULL LIMIT 1"
        )
        row = cursor.fetchone()
        assert row is not None, "Synthetic INS bank transaction must exist"

        trans_id, module_ref_id = row

        cursor.execute(
            "SELECT im.company_name, im.ins_category, im.policy_number, im.assured_item, im.premium_amount "
            "FROM ins_transactions it JOIN ins_master im ON it.ins_master_id = im.ins_master_id "
            "WHERE it.ins_trans_id = ?",
            (module_ref_id,),
        )
        r = cursor.fetchone()
        assert r is not None, f"Could not find linked ins_transactions/ins_master for ins_trans_id {module_ref_id}"

        initial_ins_label = (
            f"{r[0]} ({r[1]}) | Pol: {r[2]} | Assured: {r[3]} | Prem: ₹{float(r[4] or 0):,.2f}"
        )

        rows = get_active_ins_masters()
        combo_labels = [
            f"{row_m[1]} ({row_m[2]}) | Pol: {row_m[3]} | Assured: {row_m[6]} | Prem: ₹{float(row_m[7] or 0):,.2f}"
            for row_m in rows
        ]
        assert initial_ins_label in combo_labels, (
            f"initial_ins_label '{initial_ins_label}' not found in combo labels: {combo_labels}"
        )


def test_add_bank_transaction_ins_module_ui(tk_root):
    """Verify that selecting INS module in Add Bank Transaction populates ins_combo with premium amounts."""
    add_bank_transaction_main(tk_root)
    win = tk_root.winfo_children()[-1]
    try:
        win.update()
        # Find radio buttons and click 'INS'
        radios = _find_all(win, tk.Radiobutton)
        ins_radio = [r for r in radios if r.cget("text") == "INS"]
        assert len(ins_radio) == 1, "INS radio button not found"
        ins_radio[0].invoke()
        win.update()

        # Find comboboxes and verify one has insurance policies with 'Prem: ₹'
        combos = _find_all(win, ttk.Combobox)
        ins_combos = [c for c in combos if any(" | Prem: ₹" in str(v) for v in c["values"])]
        assert len(ins_combos) >= 1, "Insurance combobox with 'Prem: ₹' not found"

        ins_combo = ins_combos[0]
        assert len(ins_combo["values"]) > 0
        for val in ins_combo["values"]:
            assert " | Pol: " in val
            assert " | Assured: " in val
            assert " | Prem: ₹" in val

        # Verify current selected item also has premium
        assert " | Prem: ₹" in ins_combo.get()
    finally:
        _cancel_tk_after_callbacks(win)
        try:
            win.destroy()
        except Exception:
            pass
        _cancel_tk_after_callbacks(tk_root)


def test_edit_bank_transaction_ins_module_ui(tk_root):
    """Verify that editing an INS bank transaction opens with policy preselected including premium amount."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT trans_id FROM bank_transactions WHERE module_type = 'INS' AND module_ref_id IS NOT NULL LIMIT 1"
        )
        row = cursor.fetchone()
        assert row is not None, "Synthetic INS bank transaction must exist"

        trans_id = row[0]

    edit_bank_transaction(tk_root, trans_id)
    win = tk_root.winfo_children()[-1]
    try:
        ins_combos = []
        for _ in range(30):
            win.update()
            combos = _find_all(win, ttk.Combobox)
            ins_combos = [c for c in combos if any(" | Prem: ₹" in str(v) for v in c["values"])]
            if ins_combos:
                break
            time.sleep(0.01)

        assert len(ins_combos) >= 1, "Insurance combobox with 'Prem: ₹' not found in Edit window"

        ins_combo = ins_combos[0]
        selected_val = ins_combo.get()
        assert selected_val != ""
        assert " | Pol: " in selected_val
        assert " | Assured: " in selected_val
        assert " | Prem: ₹" in selected_val
    finally:
        _cancel_tk_after_callbacks(win)
        try:
            win.destroy()
        except Exception:
            pass
        _cancel_tk_after_callbacks(tk_root)
