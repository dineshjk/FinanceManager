# -*- coding: utf-8 -*-
# BankMan/ins_data_entry_menu.py

"""
Insurance Policy Data Entry Navigation Sub-Menu.

This module provides the navigation menu for registering insurance policies and
recording standalone insurance transactions.

Key Responsibilities:
    • Menu Options:
        - [I] Insurance Master (`add_ins_master_main`)
        - [T] Insurance Transactions (`add_ins_transaction_main`)
        - [P] Previous Menu: Returns to the parent menu.

Key Functions:
    • `show_ins_data_entry_menu(parent, come_back_index=None)`: Opens the insurance data entry menu.
"""

from Shared.menu_factory import create_menu_window
from Shared.modal_utils import disable_parent, enable_parent
from Shared.window_manager import push_window, pop_window
from .ins_master_add import add_ins_master_main
from .ins_transactions_add import add_ins_transaction_main
from Shared.help_utils import show_standard_help

def _get_ins_data_entry_help_data():
    guide_lines = [
        "This menu manages the data entry for your Insurance ecosystem.",
        "",
        "  Insurance Master: Register a new Insurance Policy (Life, Health, General, etc).",
        "  Insurance Transactions: Log events like bonus additions or maturity payouts that do not directly hit your bank passbook."
    ]
    faq_data = [
        (
            "Q: How do I record premium payments?",
            "A: Do NOT enter the actual money movement here! Go to 'Data Entry' -> 'Bank' -> 'Add Transaction'. Record a Withdrawal in your Savings account, select 'INS' as the Module Type, and pick your Policy. This ensures your bank balance stays perfectly synced."
        )
    ]
    return guide_lines, faq_data


def show_ins_data_entry_menu(parent, come_back_index=None):
    """
    Displays the Insurance Data Entry menu for BankMan.
    """

    modal_id = disable_parent(parent)

    def close_modal() -> None:
        pop_window()
        enable_parent(parent, modal_id)
        ins_menu_window.destroy()

    menu_config = {
        "title": "Insurance Data Entry",
        "geometry": "400x350",
        "style": "Menu.TButton",
        "parent": parent,
        "modal": True,
        "bg": "#ffe4b5",
        "buttons": [
            {
                "text": "Insurance Master",
                "hotkey": "I",
                "command": lambda: add_ins_master_main(ins_menu_window),
            },
            {
                "text": "Insurance Transactions",
                "hotkey": "T",
                "command": lambda: add_ins_transaction_main(ins_menu_window),
            },
            {
                "text": "Previous Menu",
                "hotkey": "P",
                "command": close_modal,
            },
        ],
        "padx": 60,
        "pady": 5,
        "come_back_index": come_back_index,
    }

    # create_menu_window returns the window and the buttons
    ins_menu_window, _ = create_menu_window(menu_config)

    # When the modal window's close button (X) is clicked, handle it gracefully
    ins_menu_window.protocol("WM_DELETE_WINDOW", close_modal)

    def _show_help(_e=None):
        guide, faq = _get_ins_data_entry_help_data()
        show_standard_help(
            parent=ins_menu_window,
            title="Insurance Data Entry Help",
            guide_lines=guide,
            faq_data=faq
        )
    ins_menu_window.bind("<F1>", lambda e: None if getattr(e, "state", 0) & 0x0004 else _show_help(e))

    push_window(ins_menu_window, parent)
    parent.wait_window(ins_menu_window)
    try:
        parent.grab_set()
    except Exception:
        pass
    enable_parent(parent, modal_id)
