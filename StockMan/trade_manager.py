# -*- coding: utf-8 -*-
# StockMan/trade_manager.py

"""
Trade Transaction Review & Historical Ledger Manager.

This module provides an interactive graphical interface for reviewing, sorting, editing,
and safely deleting historical BUY and SELL stock trades.

Key Responsibilities:
    • Interactive Trade Treeview: Displays trades sorted by trade date with sortable columns
      for Date, Company, Type (`BUY`/`SELL`), Qty, Avg Price, and Net Amount.
    • Trade Editing: Launches `StockMan.trade_update.update_trade` for the selected trade.
    • Rollback & Sync Integration: Triggers safe trade deletion via
      `StockMan.rollback_manager.delete_trade`, rebuilds FIFO allocations via
      `rebuild_sell_allocations`, and updates workbook cash / Drive sync via `drive_sync`.

Key Functions:
    • `show_trade_manager(parent, calling_button=None)`: Displays the trade manager window.
"""

import tkinter as tk
from tkinter import ttk
import sqlite3
from typing import Union

# Local imports
from Shared.globals import get_db_connection, logger, UI_THEME
from Shared.dialog_utils import (
    show_colorful_yesno,
    show_colorful_info,
    show_colorful_error,
)
from .rollback_manager import delete_trade
from .trade_update import update_trade
from .trade_utils import rebuild_sell_allocations
from Shared.modal_utils import disable_parent
from Shared.window_manager import push_window, safe_close_modal
from Shared.gui_utils import apply_button_animations, universal_tree_sort
from Shared.help_utils import show_standard_help


def show_trade_manager(
    parent: Union[tk.Toplevel, tk.Tk], calling_button: tk.Widget | None = None
) -> None:
    """
    Opens a modal window displaying all trades with options to delete/rollback.
    """
    # Centralized modal management: Disable parent window to prevent interaction
    disable_parent(parent, calling_button=calling_button)

    mgr_win = tk.Toplevel(parent)
    mgr_win.title("Trade Manager — Manage / Edit / Remove")
    mgr_win.geometry("950x600")
    mgr_win.configure(bg=UI_THEME["bg_input"])
    mgr_win.transient(parent)
    mgr_win.grab_set()
    mgr_win.focus_set()
    push_window(mgr_win, parent)

    # --- Header ---
    tk.Label(
        mgr_win,
        text="📊 TRADE MANAGER — MANAGE / EDIT / REMOVE",
        font=UI_THEME.get("font_bold", ("Helvetica", 14, "bold")),
        bg=UI_THEME.get("bg_header", "#1e293b"),
        fg=UI_THEME.get("fg_header", "#ffffff"),
        pady=10,
    ).pack(fill="x")

    # --- Treeview Theming ---
    style = ttk.Style()
    if "clam" not in style.theme_names():
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

    # Apply your high-contrast theme to the Treeview table
    style.configure(
        "Dark.Treeview",
        background=UI_THEME.get("charcoal", "#334155"),
        foreground="white",
        fieldbackground=UI_THEME.get("charcoal", "#334155"),
        bordercolor=UI_THEME.get("slate_light", "#475569"),
        rowheight=30,
        font=UI_THEME.get("font_main", ("Helvetica", 12)),
    )
    style.configure(
        "Dark.Treeview.Heading",
        background=UI_THEME.get("dark_slate", "#1e293b"),
        foreground=UI_THEME.get("gold", "#FFD700"),
        font=UI_THEME.get("font_bold", ("Helvetica", 12, "bold")),
    )
    # --- Treeview Setup ---
    tree_frame = tk.Frame(
        mgr_win, bg=UI_THEME["bg_input"], bd=1, relief="ridge"
    )
    tree_frame.pack(fill="both", expand=True, padx=15, pady=15)

    tree_scroll = ttk.Scrollbar(tree_frame)
    tree_scroll.pack(side="right", fill="y")

    cols = ("ID", "Date", "Company", "Type", "Qty", "Price", "Net Amount")
    tree = ttk.Treeview(
        tree_frame,
        columns=cols,
        show="headings",
        yscrollcommand=tree_scroll.set,
        style="Dark.Treeview",
    )
    tree_scroll.config(command=tree.yview)

    # Configure the headings and bind the click-to-sort command
    columns_setup = {
        "ID": "ID",
        "Date": "Trade Date",
        "Company": "Company",
        "Type": "Type",
        "Qty": "Quantity",
        "Price": "Avg Price",
        "Net Amount": "Net Amount",
    }

    for col, text in columns_setup.items():
        tree.heading(
            col,
            text=text,
            command=lambda c=col: universal_tree_sort(tree, c, False),
        )

    # Configure Color Tags for row insertion
    tree.tag_configure("buy_row", foreground="#4ade80")  # Soft green
    tree.tag_configure("sell_row", foreground="#f87171")  # Soft red

    # Hide the ID column
    tree.column("ID", width=0, stretch=tk.NO)
    tree.column("Date", width=120, anchor="center")
    tree.column("Company", width=250, anchor="w")
    tree.column("Type", width=80, anchor="center")
    tree.column("Qty", width=100, anchor="e")
    tree.column("Price", width=120, anchor="e")
    tree.column("Net Amount", width=150, anchor="e")

    tree.pack(fill="both", expand=True)

    # --- Data Loading Logic ---
    def load_data():
        for item in tree.get_children():
            tree.delete(item)
        try:
            with get_db_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    SELECT t.id_trd, t.trd_dt, c.company_name, t.trade_type_trd, t.qty_trd, t.wap_unit_trd, t.net_amt_trd
                    FROM transactions t
                    JOIN stocks c ON t.id_stk = c.id_stk
                    WHERE t.trade_type_trd IN ('BUY', 'SELL')
                    ORDER BY t.trd_dt DESC, t.id_trd DESC
                """)
                for row in cursor.fetchall():
                    # Determine the trade type to apply the correct color tag
                    trade_type = row[3]
                    row_tag = "buy_row" if trade_type == "BUY" else "sell_row"

                    tree.insert(
                        "",
                        "end",
                        values=(
                            row[0],
                            row[1],
                            row[2],
                            row[3],
                            row[4],
                            f"₹ {row[5]:.2f}",
                            f"₹ {row[6]:.2f}",
                        ),
                        tags=(row_tag,),  # Apply the tag here
                    )
        except sqlite3.Error as e:
            logger.error(f"Failed to load trades: {e}")

    # Load data immediately upon opening
    load_data()

    def _get_selected_trd_id():
        """Return (trd_id, comp_name, trd_type) for the selected row, or None."""
        selected = tree.selection()
        if not selected:
            show_colorful_error(
                mgr_win,
                "Selection Error",
                "Please select a trade from the list first.",
            )
            return None, None, None
        item = tree.item(selected[0])
        return item["values"][0], item["values"][2], item["values"][3]

    def _on_edit():
        trd_id, comp_name, _ = _get_selected_trd_id()
        if trd_id is None:
            return
        update_trade(mgr_win, id_trd=trd_id)
        load_data()

    # --- Action Logic ---
    def _on_delete():
        trd_id, comp_name, trd_type = _get_selected_trd_id()
        if trd_id is None:
            return

        # Fetch id_stk, trade_type_trd, and net_amt_trd before deletion for FIFO rebalance and cash reversal
        id_stk = None
        trd_type_db = None
        trd_net_amt = 0.0
        try:
            with get_db_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT id_stk, trade_type_trd, net_amt_trd FROM transactions WHERE id_trd = ?",
                    (trd_id,),
                )
                row = cur.fetchone()
                if row:
                    id_stk = row[0]
                    trd_type_db = row[1]
                    trd_net_amt = float(row[2] or 0.0)
        except Exception:
            pass

        # The Safety Net
        confirm = show_colorful_yesno(
            mgr_win,
            "Confirm Rollback",
            f"Are you sure you want to permanently delete this {trd_type} trade for {comp_name}?\n\nThis will reverse all financial calculations and allocations tied to this specific trade.",
        )

        if confirm:
            # Full rollback
            success, msg = delete_trade(trd_id)
            if success:
                # Rebuild FIFO allocations for the affected stock
                if id_stk is not None:
                    rebuild_sell_allocations([id_stk])

                # Automatically adjust cash in FinanceManager_Data.xlsx and sync to Drive
                try:
                    from .drive_sync import (
                        GOOGLE_DRIVE_AVAILABLE,
                        _make_tk_retry_decider,
                        get_credentials_file,
                        get_drive_service,
                        update_portfolio_excel,
                        upload_portfolio_to_drive,
                        adjust_cash_for_trade,
                    )
                    import threading

                    retry_decider = _make_tk_retry_decider(mgr_win)
                    if trd_type_db and trd_net_amt > 0:
                        # Reversing a BUY refunds cash (+net_amt -> SELL adjustment);
                        # Reversing a SELL removes cash proceeds (-net_amt -> BUY adjustment).
                        reverse_type = "SELL" if trd_type_db.upper() == "BUY" else "BUY"
                        new_cash, appetite, excel_path = adjust_cash_for_trade(
                            trade_type=reverse_type,
                            net_amount=trd_net_amt,
                            retry_decider=retry_decider,
                        )
                        logger.info(
                            f"Reversed cash for deleted {trd_type_db} trade #{trd_id}: New cash = ₹{new_cash:,.2f}"
                        )
                    else:
                        excel_path = update_portfolio_excel(retry_decider=retry_decider)
                        if GOOGLE_DRIVE_AVAILABLE:
                            def _bg_upload():
                                try:
                                    cred_file = get_credentials_file()
                                    if cred_file:
                                        svc = get_drive_service()
                                        upload_portfolio_to_drive(svc, file_path=excel_path)
                                except Exception as up_err:
                                    logger.warning("Background Google Drive upload notice: %s", up_err)

                            threading.Thread(target=_bg_upload, daemon=True).start()
                except Exception as ex:
                    logger.warning("Failed to refresh portfolio excel on trade delete: %s", ex)

                show_colorful_info(
                    mgr_win,
                    "Delete Successful",
                    f"The {trd_type} trade for {comp_name} has been deleted "
                    f"and sell allocations have been rebalanced.",
                )
                load_data()
            else:
                show_colorful_error(mgr_win, "Delete Failed", msg)

    def close_manager():
        safe_close_modal(mgr_win, parent, calling_button)

    # --- Footer Buttons ---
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

    apply_button_animations(
        edit_btn, UI_THEME["bg_header"], UI_THEME["bg_focus"]
    )
    apply_button_animations(
        del_btn, UI_THEME["bg_header"], UI_THEME["bg_focus"]
    )
    apply_button_animations(
        close_btn, UI_THEME["bg_header"], UI_THEME["bg_focus"]
    )

    def on_esc(_event=None):
        close_manager()
        return "break"  # This is the magic bullet that stops the event from reaching the parent

    def _show_help(e=None):
        if e and (getattr(e, "state", 0) & 0x0004):
            return  # Let global handler process Ctrl+F1
        guide_lines = [
            "Trade Manager provides a centralized ledger to review, edit, or delete stock trades.",
            "",
            "Features:",
            "• Search & Sort: Click column headers to sort; use search bar to filter by ticker or company name.",
            "• Edit Selected: Modify trade details, brokerage, or exchange execution rates.",
            "• Delete Selected: Safely delete an incorrect trade with full mathematical rollback.",
            "",
            "Automated Synchronization:",
            "• Deleting or editing a trade automatically recalculates FIFO allocations and holding averages.",
            "• 'FinanceManager_Data.xlsx' (both Portfolio and Advice_Log sheets) is immediately regenerated and uploaded to Google Drive.",
            "",
            "Hotkeys:",
            "• Escape: Close Trade Manager",
            "• F1: Show this Help window"
        ]
        faq_data = [
            (
                "Q: What happens when I delete a trade?",
                "A: The trade record is removed, FIFO sell allocations are automatically rebalanced, stock average prices are recomputed, and 'FinanceManager_Data.xlsx' is updated and synced to Google Drive."
            ),
            (
                "Q: Will deleting a trade affect BankMan?",
                "A: Yes, associated computed bank ledger entries are reversed to maintain complete financial reconciliation."
            )
        ]
        show_standard_help(mgr_win, "Trade Manager Help", guide_lines, faq_data)

    mgr_win.bind("<F1>", _show_help)
    mgr_win.bind("<Escape>", on_esc)
    # mgr_win.bind("<KeyRelease-Escape>", on_esc)
    mgr_win.protocol("WM_DELETE_WINDOW", close_manager)

    parent.wait_window(mgr_win)

    # CRITICAL: Restore grab to the Trade Menu so it doesn't fall out of focus
    try:
        if parent.winfo_exists():
            try:
                parent.grab_set()
            except Exception:
                pass
    except tk.TclError:
        pass
