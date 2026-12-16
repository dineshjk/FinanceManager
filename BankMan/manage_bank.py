# -*- coding: utf-8 -*-
# BankMan/manage_bank.py

"""
Bank Master & Passbook Transaction Management Windows.

This module provides interactive Treeview manager windows for viewing, editing,
and safely deleting records in `banks` and `bank_transactions`.

Key Responsibilities:
    • Bank Master Manager (`show_bank_manager`): Lists `banks` records with sortable
      columns, Edit Selected (`edit_bank`), and Delete Selected (blocked while linked
      `accounts` exist).
    • Bank Transactions Manager (`show_bank_transactions_manager`): Lists `bank_transactions`
      with sortable columns, Edit Selected (`edit_bank_transaction`), Delete Selected
      (with pair/sub-ledger unlinking), and Recalculate Balances (`recalculate_account_balances`).

Key Functions:
    • `show_bank_manager(parent, calling_button=None)`: Opens the Bank Master Manager.
    • `show_bank_transactions_manager(parent, calling_button=None)`: Opens the Bank Transactions Manager.
"""

import tkinter as tk
from tkinter import ttk
import sqlite3
from typing import Union

from Shared.globals import get_db_connection, logger, UI_THEME, BANK_DB_PATH
from Shared.dialog_utils import (
    show_colorful_yesno,
    show_colorful_info,
    show_colorful_error,
)
from Shared.modal_utils import disable_parent
from Shared.window_manager import push_window, safe_close_modal
from Shared.gui_utils import apply_button_animations, universal_tree_sort
from .bank_edit import edit_bank
from .bank_transaction_edit import edit_bank_transaction
from .bank_db_utils import recalculate_account_balances
from Shared.help_utils import show_standard_help


def show_bank_manager(
    parent: Union[tk.Toplevel, tk.Tk],
    calling_button: tk.Widget | None = None,
) -> None:
    """Open a modal window showing all banks (master records).

    Provides sortable columns and a Delete action that checks if any accounts
    are linked to the bank before allowing removal.
    """
    # ------------------------------------------------------------------
    # Modal setup — disable parent so the user cannot interact behind us
    # ------------------------------------------------------------------
    disable_parent(parent, calling_button=calling_button)

    mgr_win = tk.Toplevel(parent)
    mgr_win.title("Bank Master Manager — Manage / View / Remove")
    mgr_win.geometry("1000x560")
    mgr_win.configure(bg=UI_THEME["bg_input"])
    mgr_win.transient(parent)
    mgr_win.grab_set()
    mgr_win.focus_set()
    push_window(mgr_win, parent)

    def _show_help(_e=None):
        guide_lines = [
            "This screen lists all the Bank Master records in your database.",
            "",
            "• Sort: Click any column heading (e.g., Name, Branch, IFSC) to sort the list.",
            "• Edit: Select a bank and click 'Edit Selected' to modify its name, branch, IFSC, MICR, or Customer ID.",
            "• Delete: Select a bank and click 'Delete Selected'. Note: The system will block the deletion if any accounts are currently linked to this bank. You must delete or reassign the accounts first.",
        ]
        show_standard_help(
            parent=mgr_win,
            title="Bank Master Manager Help",
            guide_lines=guide_lines,
            faq_data=[]
        )
    mgr_win.bind("<F1>", lambda e: None if getattr(e, "state", 0) & 0x0004 else _show_help(e))

    # ------------------------------------------------------------------
    # Header banner
    # ------------------------------------------------------------------
    tk.Label(
        mgr_win,
        text="🏦  BANK MASTER MANAGER — MANAGE / VIEW / REMOVE",
        font=UI_THEME.get("font_bold", ("Helvetica", 14, "bold")),
        bg=UI_THEME.get("bg_header", "#1e293b"),
        fg=UI_THEME.get("fg_header", "#ffffff"),
        pady=10,
    ).pack(fill="x")

    # ------------------------------------------------------------------
    # Treeview style — distinct name so it won't clash with other managers
    # ------------------------------------------------------------------
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    style.configure(
        "BankMgr.Treeview",
        background=UI_THEME.get("charcoal", "#334155"),
        foreground="white",
        fieldbackground=UI_THEME.get("charcoal", "#334155"),
        bordercolor=UI_THEME.get("slate_light", "#475569"),
        rowheight=30,
        font=UI_THEME.get("font_main", ("Helvetica", 12)),
    )
    style.configure(
        "BankMgr.Treeview.Heading",
        background=UI_THEME.get("dark_slate", "#1e293b"),
        foreground=UI_THEME.get("gold", "#FFD700"),
        font=UI_THEME.get("font_bold", ("Helvetica", 12, "bold")),
    )

    # ------------------------------------------------------------------
    # Treeview and scrollbar
    # ------------------------------------------------------------------
    tree_frame = tk.Frame(mgr_win, bg=UI_THEME["bg_input"], bd=1, relief="ridge")
    tree_frame.pack(fill="both", expand=True, padx=15, pady=15)

    tree_scroll = ttk.Scrollbar(tree_frame)
    tree_scroll.pack(side="right", fill="y")

    cols = (
        "ID",
        "Name",
        "Branch",
        "IFSC",
        "MICR",
        "Cust ID",
    )
    tree = ttk.Treeview(
        tree_frame,
        columns=cols,
        show="headings",
        yscrollcommand=tree_scroll.set,
        style="BankMgr.Treeview",
    )
    tree_scroll.config(command=tree.yview)

    columns_setup = {
        "ID": "ID",
        "Name": "Bank Name",
        "Branch": "Branch",
        "IFSC": "IFSC",
        "MICR": "MICR",
        "Cust ID": "Cust ID",
    }
    for col, heading_text in columns_setup.items():
        tree.heading(
            col,
            text=heading_text,
            command=lambda c=col: universal_tree_sort(tree, c, False),
        )

    # Column layout — ID is hidden (zero width)
    tree.column("ID", width=0, stretch=tk.NO)
    tree.column("Name", width=250, anchor="w")
    tree.column("Branch", width=250, anchor="w")
    tree.column("IFSC", width=150, anchor="center")
    tree.column("MICR", width=150, anchor="center")
    tree.column("Cust ID", width=150, anchor="center")

    tree.pack(fill="both", expand=True)

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------
    def load_data() -> None:
        """Clear the treeview and repopulate from banks table."""
        for item in tree.get_children():
            tree.delete(item)
        try:
            with get_db_connection(BANK_DB_PATH) as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    SELECT  b_id,
                            name,
                            COALESCE(branch, ''),
                            COALESCE(IFSC, ''),
                            COALESCE(MICR, ''),
                            COALESCE(cust_id, '')
                    FROM    banks
                    ORDER BY name
                """)
                for row in cursor.fetchall():
                    tree.insert(
                        "",
                        "end",
                        values=(
                            row[0],  # b_id
                            row[1],  # name
                            row[2],  # branch
                            row[3],  # IFSC
                            row[4],  # MICR
                            row[5],  # cust_id
                        ),
                    )
        except sqlite3.Error as e:
            logger.error("Failed to load banks: %s", e)

    load_data()

    # ------------------------------------------------------------------
    # Selection helper
    # ------------------------------------------------------------------
    def _get_selected() -> tuple:
        """Return (b_id, bank_name) or (None, None)."""
        selected = tree.selection()
        if not selected:
            show_colorful_error(
                mgr_win,
                "Selection Error",
                "Please select a bank from the list first.",
            )
            return None, None
        values = tree.item(selected[0])["values"]
        return values[0], values[1]

    # ------------------------------------------------------------------
    # Edit action — opens the bank master editor
    # ------------------------------------------------------------------
    def _on_edit() -> None:
        edit_bank(mgr_win)
        load_data()

    # ------------------------------------------------------------------
    # Delete action
    # ------------------------------------------------------------------
    def _on_delete() -> None:
        b_id, bank_name = _get_selected()
        if b_id is None:
            return

        # Count linked accounts so we can warn/block the user up-front.
        ac_count = 0
        try:
            with get_db_connection(BANK_DB_PATH) as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT COUNT(*) FROM accounts WHERE b_id = ?",
                    (b_id,),
                )
                row = cur.fetchone()
                if row:
                    ac_count = row[0]
        except sqlite3.Error as e:
            show_colorful_error(
                mgr_win, "Error", f"Could not check linked accounts: {e}"
            )
            return

        if ac_count > 0:
            show_colorful_error(
                mgr_win,
                "Cannot Delete",
                f"Bank '{bank_name}' has {ac_count} linked account(s).\n\n"
                f"Delete or reassign all accounts for this bank "
                f"before removing the bank record.",
            )
            return

        confirm = show_colorful_yesno(
            mgr_win,
            "Confirm Delete",
            f"Are you sure you want to permanently delete the bank record:\n\n"
            f"  {bank_name}\n\n"
            f"This action cannot be undone.",
        )
        if not confirm:
            return

        try:
            with get_db_connection(BANK_DB_PATH) as conn:
                cur = conn.cursor()
                cur.execute("PRAGMA foreign_keys = ON;")
                cur.execute(
                    "DELETE FROM banks WHERE b_id = ?",
                    (b_id,),
                )
                conn.commit()

            show_colorful_info(
                mgr_win,
                "Delete Successful",
                f"The bank '{bank_name}' has been permanently deleted.",
            )
            load_data()

        except sqlite3.IntegrityError as e:
            show_colorful_error(
                mgr_win,
                "Delete Blocked",
                f"Could not delete '{bank_name}' — it is still referenced in the database.\n\n"
                f"Detail: {e}",
            )
        except sqlite3.Error as e:
            show_colorful_error(mgr_win, "Delete Failed", f"Database error: {e}")

    # ------------------------------------------------------------------
    # Close helper
    # ------------------------------------------------------------------
    def close_manager() -> None:
        safe_close_modal(mgr_win, parent, calling_button)

    # ------------------------------------------------------------------
    # Footer buttons — same layout as trade_manager.py
    # ------------------------------------------------------------------
    btn_frame = tk.Frame(mgr_win, bg=UI_THEME["bg_input"])
    btn_frame.pack(fill="x", padx=15, pady=(0, 15))

    edit_btn = tk.Button(
        btn_frame,
        text="✏️ Edit Selected",
        command=_on_edit,
        bg=UI_THEME.get("bg_header", "#1e293b"),
        fg="#60a5fa",
        font=UI_THEME.get("font_bold", ("Helvetica", 14, "bold")),
        width=20,
        cursor="hand2",
        relief="flat",
    )
    edit_btn.pack(side="left")

    del_btn = tk.Button(
        btn_frame,
        text="🗑️ Delete Selected",
        command=_on_delete,
        bg=UI_THEME.get("bg_header", "#1e293b"),
        fg="#ef4444",
        font=UI_THEME.get("font_bold", ("Helvetica", 14, "bold")),
        width=20,
        cursor="hand2",
        relief="flat",
    )
    del_btn.pack(side="left", padx=(10, 0))

    close_btn = tk.Button(
        btn_frame,
        text="Close",
        command=close_manager,
        bg=UI_THEME.get("bg_header", "#1e293b"),
        fg=UI_THEME.get("fg_header", "#ffffff"),
        font=UI_THEME.get("font_bold", ("Helvetica", 14, "bold")),
        width=15,
        cursor="hand2",
        relief="flat",
    )
    close_btn.pack(side="right")

    _hdr = UI_THEME["bg_header"]
    _foc = UI_THEME["bg_focus"]
    apply_button_animations(edit_btn, _hdr, _foc)
    apply_button_animations(del_btn, _hdr, _foc)
    apply_button_animations(close_btn, _hdr, _foc)

    # ------------------------------------------------------------------
    # Keyboard and window-close bindings
    # ------------------------------------------------------------------
    def on_esc(_event=None):
        close_manager()
        return "break"

    mgr_win.bind("<Escape>", on_esc)
    mgr_win.protocol("WM_DELETE_WINDOW", close_manager)

    parent.wait_window(mgr_win)

    # CRITICAL: Restore grab to the caller so it doesn't fall out of focus.
    try:
        if parent.winfo_exists():
            try:
                parent.grab_set()
            except Exception:
                pass
    except tk.TclError:
        pass


# ---------------------------------------------------------------------------
# Bank Transactions Manager
# ---------------------------------------------------------------------------


def show_bank_transactions_manager(
    parent: Union[tk.Toplevel, tk.Tk],
    calling_button: tk.Widget | None = None,
) -> None:
    """Open a modal window showing all bank_transactions rows.

    Full feature parity with StockMan/trade_manager.show_trade_manager:
      • Sortable columns (click any heading to toggle asc/desc).
      • Colour-coded rows: INCOME green, EXPENSE red, TRANSFER amber.
      • Hidden primary-key column used by Edit/Delete without showing the ID.
      • Edit Selected — informs the user editing is not yet implemented.
      • Delete Selected —
          1. Removes the linked sub-ledger row (FD / CC / LOAN / PPF).
          2. Nulls out pair_id on every row that referenced the deleted
             trans_id (either as a direct pointer or as a shared group id).
          3. Recalculates balance_after for every subsequent transaction
             in the same account so the running total stays correct.
      • Escape key and window-close button both call the safe-close helper.
      • grab_set restored on parent after the modal closes.
    """
    # ------------------------------------------------------------------
    # Modal setup
    # ------------------------------------------------------------------
    disable_parent(parent, calling_button=calling_button)

    mgr_win = tk.Toplevel(parent)
    mgr_win.title("Bank Transactions Manager — Manage / Edit / Remove")
    mgr_win.geometry("1150x640")
    mgr_win.configure(bg=UI_THEME["bg_input"])
    mgr_win.transient(parent)
    mgr_win.grab_set()
    mgr_win.focus_set()
    def _show_help(_e=None):
        guide = [
            "This screen is your master bank passbook ledger, listing all transactions.",
            "• Sort: Click any column heading to sort.",
            "• Color Codes: Green = INCOME, Red = EXPENSE, Amber = TRANSFER.",
            "• Delete: Safely removes the row, deletes linked sub-ledger entries (FD/CC/Loan), clears transfer pair references, and recalculates all subsequent running balances for this account."
        ]
        show_standard_help(mgr_win, "Bank Transactions Manager Help", guide, [])
    mgr_win.bind("<F1>", lambda e: None if getattr(e, "state", 0) & 0x0004 else _show_help(e))
    push_window(mgr_win, parent)

    # ------------------------------------------------------------------
    # Header banner
    # ------------------------------------------------------------------
    tk.Label(
        mgr_win,
        text="🏦  BANK TRANSACTIONS MANAGER — MANAGE / EDIT / REMOVE",
        font=UI_THEME.get("font_bold", ("Helvetica", 14, "bold")),
        bg=UI_THEME.get("bg_header", "#1e293b"),
        fg=UI_THEME.get("fg_header", "#ffffff"),
        pady=10,
    ).pack(fill="x")

    # ------------------------------------------------------------------
    # Treeview theming (distinct style name so it won't clash with
    # BankMgr.Treeview defined in show_bank_manager above).
    # ------------------------------------------------------------------
    style = ttk.Style()
    if "clam" not in style.theme_names():
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

    style.configure(
        "BankTxMgr.Treeview",
        background=UI_THEME.get("charcoal", "#334155"),
        foreground="white",
        fieldbackground=UI_THEME.get("charcoal", "#334155"),
        bordercolor=UI_THEME.get("slate_light", "#475569"),
        rowheight=30,
        font=UI_THEME.get("font_main", ("Helvetica", 12)),
    )
    style.configure(
        "BankTxMgr.Treeview.Heading",
        background=UI_THEME.get("dark_slate", "#1e293b"),
        foreground=UI_THEME.get("gold", "#FFD700"),
        font=UI_THEME.get("font_bold", ("Helvetica", 12, "bold")),
    )



    # ------------------------------------------------------------------
    # Treeview + scrollbar
    # ------------------------------------------------------------------
    tree_frame = tk.Frame(mgr_win, bg=UI_THEME["bg_input"], bd=1, relief="ridge")
    tree_frame.pack(fill="both", expand=True, padx=15, pady=15)

    tree_scroll = ttk.Scrollbar(tree_frame)
    tree_scroll.pack(side="right", fill="y")

    cols = (
        "ID",
        "Date",
        "Account",
        "Description",
        "DR",
        "CR",
        "Balance",
        "Type",
    )
    tree = ttk.Treeview(
        tree_frame,
        columns=cols,
        show="headings",
        yscrollcommand=tree_scroll.set,
        style="BankTxMgr.Treeview",
    )
    tree_scroll.config(command=tree.yview)

    columns_setup = {
        "ID": "ID",
        "Date": "Trans Date",
        "Account": "Account",
        "Description": "Description / Narration",
        "DR": "Withdrawal (DR)",
        "CR": "Deposit (CR)",
        "Balance": "Balance After",
        "Type": "Type",
    }
    for col, heading_text in columns_setup.items():
        tree.heading(
            col,
            text=heading_text,
            command=lambda c=col: universal_tree_sort(tree, c, False),
        )

    # Row colour tags — same palette as trade_manager
    tree.tag_configure("income_row", foreground="#4ade80")  # green
    tree.tag_configure("expense_row", foreground="#f87171")  # red
    tree.tag_configure("transfer_row", foreground="#fbbf24")  # amber

    # Column widths — ID hidden
    tree.column("ID", width=0, stretch=tk.NO)
    tree.column("Date", width=110, anchor="center")
    tree.column("Account", width=235, anchor="w")
    tree.column("Description", width=255, anchor="w")
    tree.column("DR", width=125, anchor="e")
    tree.column("CR", width=125, anchor="e")
    tree.column("Balance", width=130, anchor="e")
    tree.column("Type", width=90, anchor="center")

    tree.pack(fill="both", expand=True)

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------
    def load_data() -> None:
        """Clear the treeview and repopulate from bank_transactions."""
        for item in tree.get_children():
            tree.delete(item)
        try:
            with get_db_connection(BANK_DB_PATH) as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    SELECT  bt.trans_id,
                            bt.trans_date,
                            b.name || '  —  ' || a.ac_number,
                            CASE 
                                WHEN bt.module_type != 'NONE' THEN 
                                    COALESCE(bt.bank_desc, bt.user_desc, '') || ' [' || bt.module_type || ']'
                                ELSE 
                                    COALESCE(bt.bank_desc, bt.user_desc, '')
                            END,
                            bt.withdrawal_amount,
                            bt.deposit_amount,
                            bt.balance_after,
                            bt.entry_type
                    FROM    bank_transactions bt
                    JOIN    accounts a ON bt.account_id = a.ac_id
                    JOIN    banks    b ON a.b_id = b.b_id
                    ORDER BY bt.trans_date DESC, bt.trans_id DESC
                """)
                for row in cursor.fetchall():
                    entry_type = row[7]
                    if entry_type == "INCOME":
                        row_tag = "income_row"
                    elif entry_type == "EXPENSE":
                        row_tag = "expense_row"
                    else:
                        row_tag = "transfer_row"

                    dr = row[4] or 0.0
                    cr = row[5] or 0.0
                    bal = row[6] or 0.0

                    tree.insert(
                        "",
                        "end",
                        values=(
                            row[0],
                            row[1],
                            row[2],
                            row[3],
                            f"₹ {dr:,.2f}" if dr else "",
                            f"₹ {cr:,.2f}" if cr else "",
                            f"₹ {bal:,.2f}",
                            entry_type,
                        ),
                        tags=(row_tag,),
                    )
        except sqlite3.Error as e:
            logger.error("Failed to load bank transactions: %s", e)

    load_data()

    # ------------------------------------------------------------------
    # Selection helper — mirrors _get_selected_trd_id in trade_manager
    # ------------------------------------------------------------------
    def _get_selected() -> tuple:
        """Return (trans_id, account_label, entry_type) or (None, None, None)."""
        selected = tree.selection()
        if not selected:
            show_colorful_error(
                mgr_win,
                "Selection Error",
                "Please select a transaction from the list first.",
            )
            return None, None, None
        values = tree.item(selected[0])["values"]
        return values[0], values[2], values[7]

    # ------------------------------------------------------------------
    # Edit action
    # ------------------------------------------------------------------
    def _on_edit() -> None:
        trans_id, _, _ = _get_selected()
        if trans_id is None:
            return
        edit_bank_transaction(mgr_win, trans_id)
        load_data()  # refresh treeview after the edit modal closes

    # ------------------------------------------------------------------
    # Recalculate Balances action
    # ------------------------------------------------------------------
    def _on_recalculate() -> None:
        trans_id, account_label, _ = _get_selected()
        if trans_id is None:
            return

        with get_db_connection(BANK_DB_PATH) as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT account_id FROM bank_transactions WHERE trans_id = ?",
                (trans_id,),
            )
            row = cur.fetchone()
            if not row:
                return
            account_id = row[0]

        confirmed = show_colorful_yesno(
            mgr_win,
            "Recalculate Balances",
            f"Recalculate running balances for\n{account_label}?\n\n"
            f"This will recompute running balances from the account opening balance "
            f"in chronological order to ensure all following balances are accurate.",
        )
        if not confirmed:
            return

        try:
            res = recalculate_account_balances(account_id)
            load_data()
            show_colorful_info(
                mgr_win,
                "Recalculation Complete",
                f"Balances recalculated for:\n{account_label}\n\n"
                f"• Total Transactions: {res['total_rows']}\n"
                f"• Balances Adjusted: {res['rows_updated']}\n"
                f"• Opening Balance: ₹{res['opening_balance']:,.2f}\n"
                f"• Final Balance: ₹{res['final_balance']:,.2f}",
            )
        except Exception as e:
            show_colorful_error(mgr_win, "Recalculation Failed", f"Error: {e}")

    # ------------------------------------------------------------------
    # Delete action
    # ------------------------------------------------------------------
    def _on_delete() -> None:
        trans_id, account_label, entry_type = _get_selected()
        if trans_id is None:
            return

        # ── Step 1: fetch everything we need before touching the DB ────
        row_data = None
        try:
            with get_db_connection(BANK_DB_PATH) as conn:
                cur = conn.cursor()
                cur.execute(
                    """
                    SELECT account_id,
                           trans_date,
                           deposit_amount,
                           withdrawal_amount,
                           pair_id,
                           module_type,
                           module_ref_id
                    FROM   bank_transactions
                    WHERE  trans_id = ?
                    """,
                    (trans_id,),
                )
                row_data = cur.fetchone()
        except sqlite3.Error as e:
            show_colorful_error(
                mgr_win, "Error", f"Could not fetch transaction details: {e}"
            )
            return

        if row_data is None:
            show_colorful_error(
                mgr_win, "Error", "Transaction not found in the database."
            )
            return

        (
            account_id,
            del_date,
            deposit_amt,
            withdrawal_amt,
            row_pair_id,
            module_type,
            module_ref_id,
        ) = row_data

        # Net effect this row had on the running balance.
        # Positive  → account went up   (we must subtract it downstream).
        # Negative  → account went down (we must add it back downstream).
        delta = (deposit_amt or 0.0) - (withdrawal_amt or 0.0)

        # ── Step 2: confirm ────────────────────────────────────────────
        confirm = show_colorful_yesno(
            mgr_win,
            "Confirm Delete",
            f"Are you sure you want to permanently delete this "
            f"{entry_type} transaction for:\n\n"
            f"{account_label}\n\n"
            f"This will also:\n"
            f"  • Remove any linked sub-ledger entry (FD / CC / Loan / PPF).\n"
            f"  • Clear pair references on the transfer counterpart.\n"
            f"  • Recalculate all subsequent balances for this account.\n\n"
            f"This action cannot be undone.",
        )
        if not confirm:
            return

        # ── Step 3: execute all DB changes in one connection ───────────
        _SUB_LEDGER = {
            "FD": ("fd_transactions", "fd_trans_id"),
            "CC": ("cc_transactions", "cc_trans_id"),
            "LOAN": ("loan_transactions", "loan_trans_id"),
            "PPF": ("ppf_transactions", "ppf_trans_id"),
        }

        try:
            with get_db_connection(BANK_DB_PATH) as conn:
                cur = conn.cursor()

                # 3a. Remove the sub-ledger row (if any).
                if module_type in _SUB_LEDGER and module_ref_id:
                    tbl, pk = _SUB_LEDGER[module_type]
                    cur.execute(
                        f"DELETE FROM {tbl} WHERE {pk} = ?",
                        (module_ref_id,),
                    )

                # 3b. Null out pair_id references.
                #
                # Two cases handled:
                #   (i)  Another row has pair_id = deleted trans_id  → direct
                #        pointer to this specific row (common convention).
                #   (ii) This row's own pair_id is non-NULL          → both
                #        sides share the same group value; orphan the partner.
                cur.execute(
                    "UPDATE bank_transactions "
                    "SET    pair_id = NULL "
                    "WHERE  pair_id = ?",
                    (trans_id,),
                )
                if row_pair_id is not None:
                    cur.execute(
                        "UPDATE bank_transactions "
                        "SET    pair_id = NULL "
                        "WHERE  pair_id = ? AND trans_id != ?",
                        (row_pair_id, trans_id),
                    )

                # 3c. Delete the main row.
                cur.execute(
                    "DELETE FROM bank_transactions WHERE trans_id = ?",
                    (trans_id,),
                )

                # 3d. Recalculate balance_after for every subsequent
                #     transaction in the same account.
                #
                #     "Subsequent" is defined by the natural ledger order:
                #     (trans_date ASC, trans_id ASC).  Any row that comes
                #     after the deleted one is affected by exactly `delta`.
                if delta != 0.0:
                    cur.execute(
                        """
                        UPDATE bank_transactions
                        SET    balance_after = balance_after - ?
                        WHERE  account_id = ?
                          AND  (
                                 trans_date > ?
                                 OR (trans_date = ? AND trans_id > ?)
                               )
                        """,
                        (delta, account_id, del_date, del_date, trans_id),
                    )

                conn.commit()

            show_colorful_info(
                mgr_win,
                "Delete Successful",
                f"The {entry_type} transaction for\n{account_label}\n"
                f"has been deleted and downstream balances have been "
                f"recalculated.",
            )
            load_data()

        except sqlite3.Error as e:
            show_colorful_error(mgr_win, "Delete Failed", f"Database error: {e}")

    # ------------------------------------------------------------------
    # Close helper
    # ------------------------------------------------------------------
    def close_manager() -> None:
        safe_close_modal(mgr_win, parent, calling_button)

    # ------------------------------------------------------------------
    # Footer buttons — same layout as trade_manager.py
    # ------------------------------------------------------------------
    btn_frame = tk.Frame(mgr_win, bg=UI_THEME["bg_input"])
    btn_frame.pack(fill="x", padx=15, pady=(0, 15))

    edit_btn = tk.Button(
        btn_frame,
        text="✏️ Edit Selected",
        command=_on_edit,
        bg=UI_THEME.get("bg_header", "#1e293b"),
        fg="#60a5fa",
        font=UI_THEME.get("font_bold", ("Helvetica", 14, "bold")),
        width=20,
        cursor="hand2",
        relief="flat",
    )
    edit_btn.pack(side="left")

    del_btn = tk.Button(
        btn_frame,
        text="🗑️ Delete Selected",
        command=_on_delete,
        bg=UI_THEME.get("bg_header", "#1e293b"),
        fg="#ef4444",
        font=UI_THEME.get("font_bold", ("Helvetica", 14, "bold")),
        width=20,
        cursor="hand2",
        relief="flat",
    )
    del_btn.pack(side="left", padx=(10, 0))

    recalc_btn = tk.Button(
        btn_frame,
        text="🔄 Recalculate Balances",
        command=_on_recalculate,
        bg=UI_THEME.get("bg_header", "#1e293b"),
        fg="#10b981",
        font=UI_THEME.get("font_bold", ("Helvetica", 14, "bold")),
        width=22,
        cursor="hand2",
        relief="flat",
    )
    recalc_btn.pack(side="left", padx=(10, 0))

    close_btn = tk.Button(
        btn_frame,
        text="Close",
        command=close_manager,
        bg=UI_THEME.get("bg_header", "#1e293b"),
        fg=UI_THEME.get("fg_header", "#ffffff"),
        font=UI_THEME.get("font_bold", ("Helvetica", 14, "bold")),
        width=15,
        cursor="hand2",
        relief="flat",
    )
    close_btn.pack(side="right")

    apply_button_animations(edit_btn, UI_THEME["bg_header"], UI_THEME["bg_focus"])
    apply_button_animations(del_btn, UI_THEME["bg_header"], UI_THEME["bg_focus"])
    apply_button_animations(recalc_btn, UI_THEME["bg_header"], UI_THEME["bg_focus"])
    apply_button_animations(close_btn, UI_THEME["bg_header"], UI_THEME["bg_focus"])

    # ------------------------------------------------------------------
    # Keyboard and window-close bindings — mirrors trade_manager exactly
    # ------------------------------------------------------------------
    def on_esc(_event=None):
        close_manager()
        return "break"  # stop the event reaching the parent window

    mgr_win.bind("<Escape>", on_esc)
    mgr_win.protocol("WM_DELETE_WINDOW", close_manager)

    parent.wait_window(mgr_win)

    # CRITICAL: Restore grab to the calling window so it stays in focus.
    try:
        if parent.winfo_exists():
            try:
                parent.grab_set()
            except Exception:
                pass
    except tk.TclError:
        pass
