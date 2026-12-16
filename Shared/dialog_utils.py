# -*- coding: utf-8 -*-
# Shared/dialog_utils.py

"""
Standardized Modal Dialog Factory with Dynamic Sizing.

This module provides professionally styled replacement dialogs for standard Tkinter
message boxes (`tkinter.messagebox`). It delivers consistent typography, themed buttons,
content-aware auto-sizing, keyboard accessibility, and safe modal window integration.

Key Responsibilities:
    • Styled Dialog Variants:
        - `show_colorful_error`: Red-themed error alert dialog with an OK button.
        - `show_colorful_info`: Blue-themed informational dialog with optional `on_close` callback.
        - `show_colorful_yesno`: Green/red-themed Yes/No confirmation dialog returning a bool.
    • Dynamic Sizing Integration: Uses `Shared.dialog_sizing` to calculate responsive
      geometry, ensuring long messages or stack traces remain readable without clipping.
    • Window Stack Coordination: Cooperates with `Shared.window_manager` and
      `Shared.modal_utils` to disable the parent window, capture focus, handle Escape/Enter
      key bindings, and gracefully restore parent state upon dismissal.

Key Functions:
    • `show_colorful_error(parent, title, message)`: Displays a themed error dialog.
    • `show_colorful_info(parent, title, message, on_close=None)`: Displays a themed info dialog.
    • `show_colorful_yesno(parent, title, message)`: Displays a Yes/No confirmation prompt; returns bool.
    • `_is_window_valid(win)`: Safely verifies whether a Tkinter parent window still exists.
"""

import tkinter as tk

from .dialog_sizing import calculate_dialog_size
from .window_manager import push_window, pop_window
from .modal_utils import _safe_call
from .globals import logger


def _is_window_valid(win):
    """Check if a window is non-None and currently exists."""
    if win is None:
        return False
    try:
        return bool(hasattr(win, "winfo_exists") and win.winfo_exists())
    except (tk.TclError, AttributeError):
        return False


def show_colorful_error(parent, title, message):
    """
    Create a colorful error dialog with red theme and dynamic sizing.
    """
    if parent is not None and not _is_window_valid(parent):
        logger.debug(
            "show_colorful_error: parent window is destroyed or invalid, skipping error dialog: %s",
            title,
        )
        return

    dialog = tk.Toplevel(parent)
    dialog.title(title)
    width, height = calculate_dialog_size(message, title)
    dialog.geometry(f"{width}x{height}")
    dialog.configure(bg="#fee2e2")
    dialog.resizable(False, False)
    if parent is not None and _is_window_valid(parent):
        try:
            dialog.transient(parent)
        except (tk.TclError, AttributeError):
            pass
    try:
        dialog.grab_set()
    except (tk.TclError, RuntimeError):
        pass
    # push onto central window stack
    try:
        push_window(dialog, parent)
    except (RuntimeError, AttributeError, tk.TclError):
        pass
    dialog.update_idletasks()
    x = (dialog.winfo_screenwidth() // 2) - (width // 2)
    y = (dialog.winfo_screenheight() // 2) - (height // 2)
    dialog.geometry(f"{width}x{height}+{x}+{y}")

    header_frame = tk.Frame(dialog, bg="#dc2626", height=60)
    header_frame.pack(fill="x")
    header_frame.pack_propagate(False)
    icon_label = tk.Label(
        header_frame, text="❌", font=("Arial", 24), bg="#dc2626", fg="white"
    )
    icon_label.pack(side="left", padx=20, pady=15)

    title_label = tk.Label(
        header_frame,
        text=title,
        font=("Arial", 16, "bold"),
        bg="#dc2626",
        fg="white",
    )
    title_label.pack(side="left", pady=15)

    msg_frame = tk.Frame(dialog, bg="#fee2e2")
    msg_frame.pack(fill="both", expand=True, padx=20, pady=20)
    wraplength = int((width - 60) * 0.9)
    msg_label = tk.Label(
        msg_frame,
        text=message,
        font=("Arial", 14),
        bg="#fee2e2",
        fg="#991b1b",
        wraplength=wraplength,
        justify="left",
    )
    msg_label.pack(anchor="w")

    btn_frame = tk.Frame(dialog, bg="#fee2e2", height=50)
    btn_frame.pack(fill="x", padx=20, pady=(0, 20))
    btn_frame.pack_propagate(False)

    def close_error():
        try:
            pop_window()
        except (RuntimeError, AttributeError):
            pass
        try:
            dialog.grab_release()
        except (RuntimeError, tk.TclError):
            pass
        try:
            dialog.destroy()
        except tk.TclError:
            pass

    ok_btn = tk.Button(
        btn_frame,
        text="❌ OK",
        font=("Arial", 14, "bold"),
        bg="#ef4444",
        fg="white",
        activebackground="#dc2626",
        relief="raised",
        bd=3,
        cursor="hand2",
        width=12,
        height=2,
        command=close_error,
    )
    ok_btn.pack(side="right")
    dialog.focus_set()
    ok_btn.focus_set()
    dialog.bind("<Return>", lambda e: close_error())
    dialog.bind("<Escape>", lambda e: close_error())
    # Wait for dialog to close. If caller passed None for parent, fall back
    # to waiting on the dialog itself to avoid AttributeError.
    if parent is None or not _is_window_valid(parent):
        try:
            dialog.wait_window()
        except (RuntimeError, AttributeError, tk.TclError):
            pass
    else:
        try:
            parent.wait_window(dialog)
        except (RuntimeError, AttributeError, tk.TclError):
            # Fallback to dialog.wait_window if parent is not a valid widget
            try:
                dialog.wait_window()
            except (RuntimeError, AttributeError, tk.TclError):
                pass
    try:
        if _is_window_valid(parent):
            try:
                parent.grab_set()
            except Exception:
                pass
    except tk.TclError:
        logger.debug("parent.grab_set skipped: parent destroyed.")


def show_colorful_info(parent, title, message, on_close=None):
    """
    Create a colorful info dialog with blue theme and dynamic sizing.
    Calls on_close after dialog is destroyed if provided.
    """
    if parent is not None and not _is_window_valid(parent):
        logger.debug(
            "show_colorful_info: parent window is destroyed or invalid, skipping: %s",
            title,
        )
        if on_close:
            _safe_call(on_close)
        return

    dialog = tk.Toplevel(parent)
    dialog.title(title)
    width, height = calculate_dialog_size(message, title)
    dialog.geometry(f"{width}x{height}")
    dialog.configure(bg="#e0f2fe")
    dialog.resizable(False, False)
    if parent is not None and _is_window_valid(parent):
        try:
            dialog.transient(parent)
        except (tk.TclError, AttributeError):
            pass
    try:
        dialog.grab_set()
    except (tk.TclError, RuntimeError):
        pass
    try:
        push_window(dialog, parent)
    except (RuntimeError, AttributeError):
        pass
    dialog.update_idletasks()
    x = (dialog.winfo_screenwidth() // 2) - (width // 2)
    y = (dialog.winfo_screenheight() // 2) - (height // 2)
    dialog.geometry(f"{width}x{height}+{x}+{y}")

    header_frame = tk.Frame(dialog, bg="#3b82f6", height=60)
    header_frame.pack(fill="x")
    header_frame.pack_propagate(False)
    tk.Label(
        header_frame, text="ℹ️", font=("Arial", 24), bg="#3b82f6", fg="white"
    ).pack(side="left", padx=20, pady=15)
    tk.Label(
        header_frame,
        text=title,
        font=("Arial", 16, "bold"),
        bg="#3b82f6",
        fg="white",
    ).pack(side="left", pady=15)

    msg_frame = tk.Frame(dialog, bg="#e0f2fe")
    msg_frame.pack(fill="both", expand=True, padx=20, pady=20)
    wraplength = int((width - 60) * 0.9)
    tk.Label(
        msg_frame,
        text=message,
        font=("Arial", 14),
        bg="#e0f2fe",
        fg="#1e3a8a",
        wraplength=wraplength,
        justify="left",
    ).pack(anchor="w")

    btn_frame = tk.Frame(dialog, bg="#e0f2fe", height=50)
    btn_frame.pack(fill="x", padx=20, pady=(0, 20))
    btn_frame.pack_propagate(False)

    # --- Corrected close handler ---
    def close_and_callback():
        try:
            pop_window()
        except (RuntimeError, AttributeError):
            pass
        try:
            dialog.grab_release()  # ✅ release grab cleanly
        except (RuntimeError, tk.TclError):
            pass
        try:
            dialog.destroy()
        except tk.TclError:
            pass
        if on_close:
            _safe_call(on_close)  # ✅ run cleanup after dialog closes

    ok_btn = tk.Button(
        btn_frame,
        text="✅ OK",
        font=("Arial", 14, "bold"),
        bg="#10b981",
        fg="white",
        activebackground="#059669",
        relief="raised",
        bd=3,
        cursor="hand2",
        width=12,
        height=2,
        command=close_and_callback,
    )
    ok_btn.pack(side="right")
    dialog.focus_set()
    ok_btn.focus_set()
    dialog.bind("<Return>", lambda e: close_and_callback())
    dialog.bind("<Escape>", lambda e: close_and_callback())
    # Wait for dialog to close. Support parent being None (some callers pass
    # None when invoked from non-UI code). Use dialog.wait_window as fallback.
    if parent is None or not _is_window_valid(parent):
        try:
            dialog.wait_window()
        except (RuntimeError, AttributeError, tk.TclError):
            pass
    else:
        try:
            parent.wait_window(dialog)
        except (RuntimeError, AttributeError, tk.TclError):
            try:
                dialog.wait_window()
            except (RuntimeError, AttributeError, tk.TclError):
                pass
    try:
        if _is_window_valid(parent):
            try:
                parent.grab_set()
            except Exception:
                pass
    except tk.TclError:
        logger.debug("parent.grab_set skipped: parent destroyed.")


def show_colorful_yesno(parent, title, message):
    """
    Create a colorful yes/no dialog with green/red theme and dynamic sizing
    """
    if parent is not None and not _is_window_valid(parent):
        logger.debug(
            "show_colorful_yesno: parent window is destroyed or invalid, returning False: %s",
            title,
        )
        return False

    result = [False]
    dialog = tk.Toplevel(parent)
    dialog.title(title)
    width, height = calculate_dialog_size(
        message, title, min_width=450, min_height=250
    )
    dialog.geometry(f"{width}x{height}")
    dialog.configure(bg="#f0fdf4")
    dialog.resizable(False, False)
    if parent is not None and _is_window_valid(parent):
        try:
            dialog.transient(parent)
        except (tk.TclError, AttributeError):
            pass
    try:
        dialog.grab_set()
    except (tk.TclError, RuntimeError):
        pass
    try:
        push_window(dialog, parent)
    except (RuntimeError, AttributeError):
        pass
    dialog.update_idletasks()
    x = (dialog.winfo_screenwidth() // 2) - (width // 2)
    y = (dialog.winfo_screenheight() // 2) - (height // 2)
    dialog.geometry(f"{width}x{height}+{x}+{y}")

    header_frame = tk.Frame(dialog, bg="#059669", height=60)
    header_frame.pack(fill="x")
    header_frame.pack_propagate(False)
    icon_label = tk.Label(
        header_frame, text="❓", font=("Arial", 24), bg="#059669", fg="white"
    )
    icon_label.pack(side="left", padx=20, pady=15)

    title_label = tk.Label(
        header_frame,
        text=title,
        font=("Arial", 16, "bold"),
        bg="#059669",
        fg="white",
    )
    title_label.pack(side="left", pady=15)

    msg_frame = tk.Frame(dialog, bg="#f0fdf4")
    msg_frame.pack(fill="both", expand=True, padx=20, pady=20)
    wraplength = int((width - 60) * 0.9)
    msg_label = tk.Label(
        msg_frame,
        text=message,
        font=("Arial", 14),
        bg="#f0fdf4",
        fg="#166534",
        wraplength=wraplength,
        justify="left",
    )
    msg_label.pack(anchor="w")

    btn_frame = tk.Frame(dialog, bg="#f0fdf4", height=50)
    btn_frame.pack(fill="x", padx=20, pady=(0, 20))
    btn_frame.pack_propagate(False)

    # Blank line before nested function
    def on_yes():
        result[0] = True
        try:
            pop_window()
        except (RuntimeError, AttributeError):
            pass
        try:
            dialog.grab_release()
        except (RuntimeError, tk.TclError):
            pass
        try:
            dialog.destroy()
        except tk.TclError:
            pass

    def on_no():
        result[0] = False
        try:
            pop_window()
        except (RuntimeError, AttributeError):
            pass
        try:
            dialog.grab_release()
        except (RuntimeError, tk.TclError):
            pass
        try:
            dialog.destroy()
        except tk.TclError:
            pass

    no_btn = tk.Button(
        btn_frame,
        text="❌ No",
        font=("Arial", 14, "bold"),
        bg="#ef4444",
        fg="white",
        activebackground="#dc2626",
        relief="raised",
        bd=3,
        cursor="hand2",
        command=on_no,
        width=12,
        height=2,
    )
    no_btn.pack(side="right", padx=(10, 0))

    yes_btn = tk.Button(
        btn_frame,
        text="✅ Yes",
        font=("Arial", 14, "bold"),
        bg="#10b981",
        fg="white",
        activebackground="#059669",
        relief="raised",
        bd=3,
        cursor="hand2",
        command=on_yes,
        width=12,
        height=2,
    )
    yes_btn.pack(side="right")
    dialog.focus_set()
    yes_btn.focus_set()
    dialog.bind("<Return>", lambda e: on_yes())
    dialog.bind("<Escape>", lambda e: on_no())
    dialog.bind("y", lambda e: on_yes())
    dialog.bind("Y", lambda e: on_yes())
    dialog.bind("n", lambda e: on_no())
    dialog.bind("N", lambda e: on_no())
    # Wait for dialog to close. If caller did not provide a parent, wait on
    # the dialog itself to avoid raising AttributeError on None.
    if parent is None or not _is_window_valid(parent):
        try:
            dialog.wait_window()
        except (RuntimeError, AttributeError, tk.TclError):
            pass
    else:
        try:
            parent.wait_window(dialog)
        except (RuntimeError, AttributeError, tk.TclError):
            try:
                dialog.wait_window()
            except (RuntimeError, AttributeError, tk.TclError):
                pass
    try:
        if _is_window_valid(parent):
            try:
                parent.grab_set()
            except Exception:
                pass
    except tk.TclError:
        logger.debug("parent.grab_set skipped: parent destroyed.")
    return result[0]


# def apply_dark_entry_theme(window):
#     """Applies a global dark theme to ttk widgets (Combobox, DateEntry) within a given window."""
#     style = ttk.Style(window)
#     if "clam" in style.theme_names():
#         style.theme_use("clam")

#     style.configure(
#         "TCombobox",
#         fieldbackground="black",
#         background="#1e3a8a",
#         foreground="yellow",
#         insertcolor="yellow",
#         bordercolor="black",
#         darkcolor="black",
#         lightcolor="black",
#     )

#     style.map(
#         "TCombobox",
#         fieldbackground=[("readonly", "black"), ("disabled", "black")],
#         foreground=[("readonly", "yellow"), ("disabled", "yellow")],
#         selectbackground=[("readonly", "#8a1e62")],
#         selectforeground=[("readonly", "yellow")],
#     )
