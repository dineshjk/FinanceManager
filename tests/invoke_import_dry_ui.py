# -*- coding: utf-8 -*-
# tests/invoke_import_dry_ui.py
#!/usr/bin/env python3
"""
UI Migration Runner Manual Invocation Wrapper.

This helper script creates a hidden Tkinter root window, invokes
`StockMan.trade_menu.show_trade_menu_modal(root)`, and destroys the root once the
modal closes.

Key Responsibilities:
    • Modal Launch: Instantiates the trade menu modal for interactive dry-run testing.
    • Clean Teardown: Destroys the temporary Tkinter root window after modal return.
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import tkinter as tk
from StockMan.trade_menu import show_trade_menu_modal

root = tk.Tk()
root.withdraw()
# Show the menu modal; user would click Import (dry-run). We directly call
# the menu routine so code constructs the menu (buttons) and waits on modal.
show_trade_menu_modal(root)
print("Menu modal returned")
root.destroy()
