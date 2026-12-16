# -*- coding: utf-8 -*-
# StockMan/company_remove.py

"""
Secure Company Deletion & Dependency Verification Engine.

This module provides the user interface and safety verification logic for removing
companies from the `stocks` master table.

Key Responsibilities:
    • Referential Integrity Check: Queries `transactions` for dependent trades by `id_stk`
      before allowing deletion from `stocks`.
    • Accidental Deletion Prevention: Blocks deletion of any company with existing trades,
      and prompts for confirmation before permanently removing untraded company records.

Key Functions:
    • `remove_company(parent)`: Runs the company selection, trade-count verification,
      confirmation, and deletion flow.
"""

from typing import Union
import tkinter as tk
import sqlite3

from Shared.globals import get_db_connection, logger
from Shared.dialog_utils import (
    show_colorful_info,
    show_colorful_error,
    show_colorful_yesno,
)
from .trade_utils import select_company_from_list


def remove_company(parent: Union[tk.Toplevel, tk.Tk]) -> None:
    """
    Handles the full UI flow for selecting and removing a company.
    It checks for existing trades before allowing deletion.
    """
    id_stk, company_name = select_company_from_list(
        parent, button_text="Remove"
    )
    if not id_stk:
        return

    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT COUNT(*) FROM transactions WHERE id_stk = ?", (id_stk,)
            )
            trade_count = cursor.fetchone()[0]
    except sqlite3.Error as e:
        show_colorful_error(
            parent,
            "Database Error",
            f"Could not check for existing trades: {e}",
        )
        logger.error("Failed to check trades for id_stk %s: %s", id_stk, e)
        return

    if trade_count > 0:
        show_colorful_error(
            parent,
            "Cannot Remove Company",
            f"Company '{company_name}' has {trade_count} existing trade(s)."
            "\n\nPlease remove all associated trades first, then try "
            "removing the company again.",
        )
        return

    confirmation = show_colorful_yesno(
        parent,
        "Confirm Removal",
        f"Are you sure you want to permanently remove the company "
        f"'{company_name}'?\n\nThis action cannot be undone.",
    )

    if not confirmation:
        return

    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM stocks WHERE id_stk = ?", (id_stk,))
            conn.commit()

        show_colorful_info(
            parent,
            "Success",
            f"Company '{company_name}' has been removed successfully.",
        )
        logger.info(
            "Successfully removed company id_stk=%s, name=%s",
            id_stk,
            company_name,
        )
    except sqlite3.Error as e:
        show_colorful_error(
            parent, "Database Error", f"Failed to remove company: {e}"
        )
        logger.error("Failed to remove company id_stk %s: %s", id_stk, e)
