# -*- coding: utf-8 -*-
# BankMan/export_menu.py

"""
Central Data Export Hub for BankMan.

This module constructs the central export menu for serializing banks/accounts,
budget heads, and sub-ledger masters/transactions into tuple-literal text files.

Key Responsibilities:
    • Export Categories:
        - [B] Bank: Exports banks and accounts (`export_banks`).
        - [C] Credit Card: Opens credit card export sub-menu.
        - [D] Fixed Deposit: Opens FD export sub-menu.
        - [L] Loan: Opens loan export sub-menu.
        - [F] PPF: Opens PPF export sub-menu.
        - [M] Mutual Funds: Opens MF export sub-menu.
        - [I] Insurance: Opens insurance export sub-menu.
        - [H] Budget Heads: Exports budget categories (`export_budget_head`).
        - [P] Previous Menu: Returns to the parent menu.

Key Functions:
    • `show_export_menu(parent, come_back_index=None)`: Launches the central export menu window.
"""

from Shared.menu_factory import create_menu_window
from Shared.modal_utils import disable_parent, enable_parent
from Shared.window_manager import push_window, pop_window
from .budget_head_ex_import import export_budget_head
from .banks_ex_import import export_banks
from .cc_ex_import_menu import show_cc_export_menu
from .fd_ex_import_menu import show_fd_export_menu
from .loan_ex_import_menu import show_loan_export_menu
from .ppf_ex_import_menu import show_ppf_export_menu
from .mf_ex_import_menu import show_mf_export_menu
from .ins_ex_import_menu import show_ins_export_menu


def show_export_menu(parent, come_back_index=None):
    """
    Displays the Export Data menu for BankMan.
    """

    modal_id = disable_parent(parent)

    def close_modal() -> None:
        pop_window()
        menu_window.destroy()

    menu_config = {
        "title": "Export Data",
        "geometry": "400x610",
        "style": "Menu.TButton",
        "parent": parent,
        "modal": True,
        "bg": "#e4c5f7",
        "buttons": [
            {
                "text": "Bank",
                "hotkey": "B",
                "command": lambda: export_banks(menu_window),
            },
            {
                "text": "Credit Card",
                "hotkey": "C",
                "command": lambda: show_cc_export_menu(menu_window),
            },
            {
                "text": "Fixed Deposit",
                "hotkey": "D",
                "command": lambda: show_fd_export_menu(menu_window),
            },
            {
                "text": "Loan",
                "hotkey": "L",
                "command": lambda: show_loan_export_menu(menu_window),
            },
            {
                "text": "PPF",
                "hotkey": "F",
                "command": lambda: show_ppf_export_menu(menu_window),
            },
            {
                "text": "Mutual Funds",
                "hotkey": "M",
                "command": lambda: show_mf_export_menu(menu_window),
            },
            {
                "text": "Insurance",
                "hotkey": "I",
                "command": lambda: show_ins_export_menu(menu_window),
            },
            {
                "text": "Budget Heads",
                "hotkey": "H",
                "command": lambda: export_budget_head(menu_window),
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

    menu_window, _ = create_menu_window(menu_config)
    menu_window.protocol("WM_DELETE_WINDOW", close_modal)

    push_window(menu_window, parent)
    parent.wait_window(menu_window)
    try:
        parent.grab_set()
    except Exception:
        pass
    enable_parent(modal_id)
