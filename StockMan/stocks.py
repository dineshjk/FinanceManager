# -*- coding: utf-8 -*-
# StockMan/stocks.py

"""
StockMan Subsystem Root Window & Central Application Hub.

This script is the main entry point and master GUI window for the Stock Portfolio
Management (StockMan) subsystem. It builds the primary navigation menu, manages
modal sub-menu launches, and triggers the asynchronous morning startup sync.

Key Responsibilities:
    • Root GUI Window: Initializes the StockMan main window (or modal menu via
      `show_stock_portfolio_menu`) using `Shared.menu_factory.create_menu_window`.
    • Navigation Hub: Hosts primary buttons for:
        - Database setup (`stock_database_setup.py`)
        - Company Management (`company_menu.py`)
        - Trade Management (`trade_menu.py`)
        - Corporate Actions (`corpo_menu.py`)
        - Maintenance (`maint_menu.py`)
        - Reports (`report_menu.py`)
        - Watchlist & Alerts (`watchlist_menu.py`)
        - Advice Tracking (`advice_tracker.py`)
        - Transfer Data (`transfer_data.py`)
    • First-Run Startup Cycle: Launches `StockMan.drive_sync.run_startup_sequence`
      asynchronously via `_launch_startup_sequence_async` with lifecycle-owned notice
      deduplication (`_StartupEventContext`).

Key Functions:
    • `show_stock_portfolio_menu(parent, come_back_index=None, *, event_context=None)`:
      Spawns the modal StockMan hub window.
    • `main()`: Standalone execution entry point for running StockMan independently.
"""

import inspect
import queue
import threading
import tkinter as tk
import sys
import os
import uuid
from typing import Any, Callable, Dict, Optional, Set, Tuple

# Ensure absolute imports from the Shared package work correctly
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from .corpo_menu import show_corporate_menu_modal

from .report_menu import show_report_menu_modal

from Shared.dialog_utils import show_colorful_info, show_colorful_error, _is_window_valid
from Shared.help_utils import show_standard_help
from Shared.globals import STOCK_APP_TITLE, logger
from Shared.menu_factory import create_menu_window
from Shared.modal_utils import disable_parent, enable_parent
from Shared.window_manager import push_window, pop_window
from .stock_database_setup import create_stockman_database
from .company_menu import show_company_menu_modal
from .trade_menu import show_trade_menu_modal
from .maint_menu import show_maint_menu_modal
from .watchlist_menu import show_watchlist
from .advice_tracker import show_advice_tracker  # noqa: E402
from .transfer_data import export_transfer_data_gui


class _StartupEventContext:
    """Lifecycle-owned startup notice deduplication context for one StockMan launch."""

    def __init__(self, owner_window: Any, *, event_id: Optional[str] = None) -> None:
        self.event_id: str = event_id or uuid.uuid4().hex
        self.owner_window: Any = owner_window
        self.notice_keys: Set[Tuple[Any, ...]] = set()
        self.closed: bool = False
        self.close_event: threading.Event = threading.Event()

    def close(self) -> None:
        """Mark the startup notice context closed and clear tracked notice keys."""
        self.closed = True
        self.close_event.set()
        self.notice_keys.clear()
        self.owner_window = None


def _attach_startup_context_destroy_hook(
    window: Any, event_context: Optional[_StartupEventContext]
) -> None:
    """Attach a non-clobbering <Destroy> cleanup hook when window and context are active."""
    if (
        window is None
        or not isinstance(event_context, _StartupEventContext)
        or event_context.closed
    ):
        return
    bind_fn = getattr(window, "bind", None)
    if not callable(bind_fn):
        return

    def _on_destroy(event: Any = None) -> None:
        if event is not None and getattr(event, "widget", None) is not window:
            return
        _cleanup_startup_notice_event(window, event_context=event_context)

    try:
        bind_fn("<Destroy>", _on_destroy, add="+")
    except (tk.TclError, AttributeError, RuntimeError, TypeError):
        pass


def _cleanup_startup_notice_event(
    window: Any, *, event_context: Optional[_StartupEventContext] = None
) -> None:
    """Deterministically clean up window notice references and close owner context."""
    if window is None:
        return
    try:
        existing_notice = getattr(window, "_active_startup_notice", None)
        if existing_notice is not None and _is_window_valid(existing_notice):
            existing_notice.destroy()
    except (tk.TclError, RuntimeError, AttributeError):
        pass
    try:
        window._active_startup_notice = None
    except (AttributeError, TypeError):
        pass

    win_ctx = getattr(window, "_startup_event_context", None)
    if not isinstance(win_ctx, _StartupEventContext):
        win_ctx = None
    target_ctx = (
        event_context if isinstance(event_context, _StartupEventContext) else win_ctx
    )
    try:
        window._startup_event_context = None
    except (AttributeError, TypeError):
        pass

    if target_ctx is None:
        return

    if target_ctx.owner_window is window and not target_ctx.closed:
        target_ctx.close()
        try:
            window._is_stockman_launch_window = False
        except (AttributeError, TypeError):
            pass


def _init_startup_event_context(
    window: Any, *, event_context: Optional[_StartupEventContext] = None
) -> Optional[_StartupEventContext]:
    """Initialize, share, or inherit a lifecycle-owned startup event context."""
    if window is None:
        return None

    if event_context is not None:
        if not isinstance(event_context, _StartupEventContext):
            return None
        if event_context.closed:
            return None

        existing = getattr(window, "_startup_event_context", None)
        if isinstance(existing, _StartupEventContext):
            if existing is event_context:
                return event_context
            return None

        try:
            window._startup_event_context = event_context
        except (AttributeError, TypeError):
            return None
        _attach_startup_context_destroy_hook(window, event_context)
        return event_context

    existing = getattr(window, "_startup_event_context", None)
    if isinstance(existing, _StartupEventContext):
        if existing.closed:
            return None
        return existing

    anc = getattr(window, "master", None)
    visited: Set[int] = {id(window)}
    for _ in range(16):
        if anc is None or id(anc) in visited:
            break
        visited.add(id(anc))
        if getattr(anc, "_is_stockman_launch_window", False) is True:
            anc_ctx = getattr(anc, "_startup_event_context", None)
            if isinstance(anc_ctx, _StartupEventContext) and not anc_ctx.closed:
                try:
                    window._startup_event_context = anc_ctx
                except (AttributeError, TypeError):
                    return None
                _attach_startup_context_destroy_hook(window, anc_ctx)
                return anc_ctx
        anc = getattr(anc, "master", None)

    ctx = _StartupEventContext(owner_window=window)
    try:
        window._is_stockman_launch_window = True
        window._startup_event_context = ctx
    except (AttributeError, TypeError):
        ctx.close()
        return None
    _attach_startup_context_destroy_hook(window, ctx)
    return ctx


def _resolve_startup_event_context(
    parent: Any, *, event_context: Optional[_StartupEventContext] = None
) -> Optional[_StartupEventContext]:
    """Resolve the active startup event context without resurrecting closed or conflicting ones."""
    if event_context is not None:
        if not isinstance(event_context, _StartupEventContext):
            return None
        if event_context.closed:
            return None
        if parent is not None:
            win_ctx = getattr(parent, "_startup_event_context", None)
            if isinstance(win_ctx, _StartupEventContext) and win_ctx is not event_context:
                return None
        return event_context

    if parent is None:
        return None

    win_ctx = getattr(parent, "_startup_event_context", None)
    if isinstance(win_ctx, _StartupEventContext):
        if win_ctx.closed:
            return None
        return win_ctx

    return _init_startup_event_context(parent)


def _format_startup_status_notice(status):
    """Map a run_startup_sequence() status dict to (level, title, message), or None."""
    if not isinstance(status, dict):
        return None
    comp = status.get("completion_status")
    if comp == "invalid_database":
        return (
            "warning",
            "Startup Sync — Invalid Database",
            "The existing StockMan database is corrupt or incomplete and was left untouched. "
            "Please check the application log or restore a valid backup.",
        )
    if comp == "legacy_workbook_conflict":
        return (
            "warning",
            "Startup Sync — Legacy Workbook Preserved",
            "A pre-existing StockMan_Portfolio.xlsx was preserved untouched because "
            "FinanceManager_Data.xlsx does not exist yet and the database is empty.",
        )
    if comp == "conflict_aborted":
        return (
            "warning",
            "Startup Sync — Concurrency Conflict",
            "A concurrent trade updated the portfolio workbook during startup. "
            "Your trade balance was preserved; please re-run startup sync if needed.",
        )
    if comp == "failed":
        return (
            "warning",
            "Startup Sync — Export Failed",
            "Portfolio workbook export did not complete. Please check the application log for details.",
        )
    if comp == "fallback_only_incomplete" or status.get("is_fallback"):
        return (
            "warning",
            "Startup Sync — Fallback Saved",
            "The main portfolio workbook was locked, so changes were saved to a fallback file. "
            "Canonical promotion is still required on next launch.",
        )
    if comp == "local_saved_state_unpersisted":
        return (
            "warning",
            "Startup Sync — State Save Failed",
            "The portfolio workbook was updated, but startup state persistence failed. "
            "The next launch will re-verify the workbook.",
        )
    if comp == "local_complete_drive_pending":
        return (
            "warning",
            "Startup Sync — Drive Upload Pending",
            "Local portfolio workbook updated, but Google Drive upload failed. "
            "Drive upload will retry on next launch.",
        )
    if comp == "complete_with_step_e_warning":
        if status.get("drive_state") == "not_applicable":
            msg = (
                "Local portfolio workbook is up to date, with a warning during "
                "optional Pick of the Day refresh."
            )
        else:
            msg = (
                "Portfolio workbook and Drive sync completed, with a warning during "
                "optional Pick of the Day refresh."
            )
        return ("info", "Startup Sync — Step E Warning", msg)
    if comp == "complete_offline":
        return (
            "info",
            "Startup Sync — Offline Complete",
            "Portfolio workbook updated locally (offline mode; Google Drive sync skipped).",
        )
    return None


def _show_nonblocking_startup_notice(
    parent, status, *, event_context: Optional[_StartupEventContext] = None
):
    """Display a non-blocking startup status notice when parent is valid and visible."""
    notice_spec = _format_startup_status_notice(status)
    if notice_spec is None:
        return False

    level, title, message = notice_spec
    comp = status.get("completion_status") if isinstance(status, dict) else None
    op_id = status.get("operation_id") if isinstance(status, dict) else None
    diag = (
        status.get("step_e_error")
        or status.get("state_error")
        or status.get("error")
        if isinstance(status, dict)
        else None
    )
    if level == "warning":
        logger.warning("Startup status (%s): %s%s", comp, message, f" [{diag}]" if diag else "")
    else:
        logger.info("Startup status (%s): %s%s", comp, message, f" [{diag}]" if diag else "")

    if not _is_window_valid(parent):
        _cleanup_startup_notice_event(parent, event_context=event_context)
        return False
    try:
        if hasattr(parent, "state") and parent.state() == "withdrawn":
            return False
    except (tk.TclError, AttributeError):
        return False

    ctx = _resolve_startup_event_context(parent, event_context=event_context)
    if ctx is None or ctx.closed:
        return False

    notice_key = (
        op_id,
        comp,
        status.get("step") if op_id is None else None,
        diag if op_id is None else None,
    )
    if notice_key in ctx.notice_keys:
        return False

    try:
        existing = getattr(parent, "_active_startup_notice", None)
        if existing is not None and _is_window_valid(existing):
            existing.destroy()
    except (tk.TclError, RuntimeError, AttributeError):
        pass

    bg_color = "#fef3c7" if level == "warning" else "#e0f2fe"
    hdr_color = "#d97706" if level == "warning" else "#3b82f6"
    fg_color = "#92400e" if level == "warning" else "#1e3a8a"

    try:
        notice = tk.Toplevel(parent)
        notice.title(title)
        notice.configure(bg=bg_color)
        notice.resizable(False, False)
        try:
            notice.transient(parent)
        except (tk.TclError, AttributeError):
            pass

        header = tk.Frame(notice, bg=hdr_color, height=40)
        header.pack(fill="x")
        header.pack_propagate(False)
        tk.Label(
            header,
            text=title,
            font=("Arial", 11, "bold"),
            bg=hdr_color,
            fg="white",
        ).pack(side="left", padx=12, pady=8)

        tk.Label(
            notice,
            text=message,
            font=("Arial", 10),
            bg=bg_color,
            fg=fg_color,
            wraplength=380,
            justify="left",
        ).pack(fill="both", expand=True, padx=14, pady=12)

        def close_notice():
            try:
                if _is_window_valid(notice):
                    notice.destroy()
            except (tk.TclError, RuntimeError):
                pass

        btn_frame = tk.Frame(notice, bg=bg_color)
        btn_frame.pack(fill="x", padx=14, pady=(0, 10))
        tk.Button(
            btn_frame,
            text="Dismiss",
            font=("Arial", 10, "bold"),
            bg=hdr_color,
            fg="white",
            relief="flat",
            padx=12,
            pady=4,
            command=close_notice,
        ).pack(side="right")

        notice.bind("<Escape>", lambda _e: close_notice())
        notice.after(8000, close_notice)
        try:
            parent._active_startup_notice = notice
        except Exception:
            pass
        ctx.notice_keys.add(notice_key)
        return True
    except (tk.TclError, RuntimeError, AttributeError) as exc:
        logger.debug("Skipped non-blocking startup notice: %s", exc)
        return False


def _get_stockman_hub_help_data():
    """Return guide lines and FAQ tuples for the StockMan Hub help dialog."""
    guide_lines = [
        "This menu acts as the central launchpad for managing your equity portfolio.",
        "",
        "Module Task Responsibilities:",
        "• Company Management: Register new stock tickers, define sectors, and update company details.",
        "• Trade Management: Log and manage secondary/primary market trades (ICICI & Zerodha); auto-updates portfolio Excel and advice matches.",
        "• Corporate Actions: Record dividends, stock splits, bonuses, and rights issues.",
        "• Maintenance: Update current market prices (CMP) and perform database backups.",
        "• Reports: Generate capital gains statements, holding summaries, and performance metrics.",
        "• Watchlist & Alerts: Track target buy/sell prices, signals, and view daily AI Pick of the Day.",
        "• Advice Tracking: Track daily AI Pick of the Day recommendations, log execution status, and sync to Drive.",
        "• Transfer Data: Calculate and export discrepant holding data for shares transferred from ICICI Direct to Zerodha.",
        "",
        "Automated Synchronization:",
        "• Trade Management automatically triggers 'update_portfolio_excel()' on trade entry, edit, or deletion.",
        "• Advice Tracking maintains the 'Advice_Log' worksheet alongside 'Portfolio' in 'FinanceManager_Data.xlsx' and syncs to Google Drive."
    ]
    faq_data = [
        (
            "Q: Do I need to manually update prices every day?",
            "A: No. You only need to update the Current Market Price (CMP) via the 'Maintenance' menu when you want to view a fresh valuation of your portfolio in the Reports section."
        ),
        (
            "Q: How are AI Pick of the Day recommendations tracked?",
            "A: When you run the AI Pick of the Day scan in Watchlist, click 'Log Advice' to log the winner into the Advice Tracker. When you subsequently execute the trade in Trade Management, it automatically detects the matching advice, transitions its status to 'Fully Followed', and updates 'FinanceManager_Data.xlsx' and Google Drive.",
        ),
        (
            "Q: Where is the exported advice log stored?",
            "A: The advice history is exported to the 'Advice_Log' sheet inside 'data/FinanceManager_Data.xlsx' and uploaded to Google Drive in your Finance folder for external AI agents to read.",
        )
    ]
    return guide_lines, faq_data


def _launch_startup_sequence_async(
    window: Any, event_context: Optional[_StartupEventContext]
) -> None:
    """Run startup checks/prompts on the GUI thread and offload heavy Steps C-E."""
    try:
        if not _is_window_valid(window):
            return
        if not isinstance(event_context, _StartupEventContext) or event_context.closed:
            return

        from . import drive_sync

        run_fn = drive_sync.run_startup_sequence
        ui_queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue()

        def _is_active() -> bool:
            return (
                _is_window_valid(window)
                and isinstance(event_context, _StartupEventContext)
                and not event_context.closed
            )

        def _ui_dispatcher(fn: Callable[[], Any], default: Any = None) -> Any:
            if threading.current_thread() is threading.main_thread():
                if not _is_active():
                    return default
                return fn()
            if event_context.close_event.is_set():
                return default
            done = threading.Event()
            holder: Dict[str, Any] = {"value": default}

            def _run_on_main() -> None:
                try:
                    if _is_active():
                        holder["value"] = fn()
                except Exception:
                    holder["value"] = default
                finally:
                    done.set()

            ui_queue.put(("call", _run_on_main))
            while not done.wait(timeout=0.05):
                if event_context.close_event.is_set() or not threading.main_thread().is_alive():
                    return default
            return holder["value"]

        def _drain_ui_queue() -> bool:
            finished = False
            while True:
                try:
                    kind, payload = ui_queue.get_nowait()
                except queue.Empty:
                    break
                if kind == "call":
                    try:
                        payload()
                    except Exception as exc:
                        logger.warning("Startup UI callback error: %s", exc)
                elif kind == "done":
                    finished = True
                    if _is_active():
                        _show_nonblocking_startup_notice(
                            window, payload, event_context=event_context
                        )
            return finished

        def _poll_ui_queue() -> None:
            if not _is_active():
                return
            if _drain_ui_queue():
                return
            if _is_active():
                try:
                    window.after(50, _poll_ui_queue)
                except (tk.TclError, RuntimeError, AttributeError):
                    pass

        def _on_complete(status: Dict[str, Any]) -> None:
            ui_queue.put(("done", status))

        try:
            sig_params = inspect.signature(run_fn).parameters
        except (ValueError, TypeError):
            sig_params = {}

        if "on_complete" in sig_params and "ui_dispatcher" in sig_params:
            status = run_fn(
                parent=window,
                on_complete=_on_complete,
                ui_dispatcher=_ui_dispatcher,
            )
            if isinstance(status, dict) and status.get("completion_status") == "in_progress":
                if status.get("worker_started"):
                    _poll_ui_queue()
                return
            if _drain_ui_queue():
                return
            if _is_active():
                _show_nonblocking_startup_notice(
                    window, status, event_context=event_context
                )
        else:
            status = run_fn(parent=window)
            if _is_active():
                _show_nonblocking_startup_notice(
                    window, status, event_context=event_context
                )
    except Exception as e:
        logger.warning("Startup sync notice: %s", e)


def show_stock_portfolio_menu(
    parent, come_back_index=None, *, event_context: Optional[_StartupEventContext] = None
):
    """
    Shows the stock portfolio management menu as a modal window.
    """

    modal_id = disable_parent(parent)

    def close_modal() -> None:
        _cleanup_startup_notice_event(stock_menu_window, event_context=active_ctx)
        pop_window()
        stock_menu_window.destroy()

    # This function will be called to close the modal
    # def on_close(window):
    #     if window:
    #         window.grab_release()
    #         window.destroy()

    menu_config = {
        "title": "Stock Portfolio Management",
        "geometry": "400x630",
        "style": "Menu.TButton",
        "parent": parent,
        "modal": True,  # This tells the factory to create a Toplevel window
        "bg": "#e6f7ff",
        "buttons": [
            {
                "text": "Create Database",
                "hotkey": "D",
                "command": lambda: create_stock_database_gui(stock_menu_window),
            },
            {
                "text": "Company Management",
                "hotkey": "C",
                "command": lambda: show_company_menu(stock_menu_window),
            },
            {
                "text": "Trade Management",
                "hotkey": "T",
                "command": lambda: show_trade_menu(stock_menu_window),
            },
            {
                "text": "Corporate Actions",
                "hotkey": "A",
                "command": lambda: show_corporate_action_menu(
                    stock_menu_window
                ),
            },
            {
                "text": "Maintenance",
                "hotkey": "M",
                "command": lambda: show_maint_menu(stock_menu_window),
            },
            {
                "text": "Reports",
                "hotkey": "R",
                "command": lambda: show_report_menu(stock_menu_window),
            },
            {
                "text": "Watchlist & Alerts",
                "hotkey": "W",
                "command": lambda: show_watchlist(stock_menu_window),
            },
            {
                "text": "Advice Tracking",
                "hotkey": "V",
                "command": lambda: show_advice_tracker(stock_menu_window),
            },
            {
                "text": "Transfer Data",
                "hotkey": "F",
                "command": lambda: export_transfer_data_gui(stock_menu_window),
            },
            {
                "text": "Previous Menu",
                "hotkey": "P",
                # "command": lambda w: on_close(w),
                "command": close_modal,
            },
        ],
        "padx": 60,
        "pady": 5,
        "come_back_index": come_back_index,
    }

    # create_menu_window returns the window and the buttons
    stock_menu_window, _ = create_menu_window(menu_config)
    if event_context is not None:
        active_ctx = _init_startup_event_context(
            stock_menu_window, event_context=event_context
        )
    elif (
        getattr(parent, "_is_stockman_launch_window", False) is True
        and isinstance(getattr(parent, "_startup_event_context", None), _StartupEventContext)
        and not parent._startup_event_context.closed
    ):
        active_ctx = _init_startup_event_context(
            stock_menu_window, event_context=parent._startup_event_context
        )
    else:
        active_ctx = _init_startup_event_context(stock_menu_window)

    try:
        # Automatically trigger Google Drive & Portfolio startup sequence (once per session)
        stock_menu_window.after(
            150, lambda: _launch_startup_sequence_async(stock_menu_window, active_ctx)
        )

        # When the modal window's close button (X) is clicked, handle it gracefully
        stock_menu_window.protocol("WM_DELETE_WINDOW", close_modal)

        def _show_help(e=None):
            if e and (getattr(e, "state", 0) & 0x0004):
                return  # Let global handler process Ctrl+F1
            guide, faq = _get_stockman_hub_help_data()
            show_standard_help(
                parent=stock_menu_window,
                title="StockMan Hub Help",
                guide_lines=guide,
                faq_data=faq
            )
        stock_menu_window.bind("<F1>", _show_help)

        push_window(stock_menu_window, parent)
        if active_ctx is not None:
            _attach_startup_context_destroy_hook(stock_menu_window, active_ctx)
        parent.wait_window(stock_menu_window)
        try:
            parent.grab_set()
        except Exception:
            pass
        enable_parent(modal_id)
    finally:
        _cleanup_startup_notice_event(stock_menu_window, event_context=active_ctx)


# Button specifications: (text, hotkey, function)


def create_stock_database_gui(parent=None):
    """Show an appropriate dialog for database and initial workbook creation."""
    success, msg = create_stockman_database(parent)
    lower_msg = (msg or "").lower()
    if success:
        if "already exists" in lower_msg:
            show_colorful_info(parent, "Database Already Exists", msg)
        else:
            show_colorful_info(parent, "Success!", msg)
    else:
        if "database created successfully" in lower_msg:
            show_colorful_error(parent, "Partial Setup — Workbook Not Created", msg)
        elif "corrupt or incomplete" in lower_msg:
            show_colorful_error(parent, "Invalid Existing Database", msg)
        else:
            show_colorful_error(parent, "Error!", msg)


def show_company_menu(root=None):
    """
    Show the company management menu as a modal window (using menu_factory)
    and restore main button state.
    """
    parent = root
    main_buttons = getattr(parent, "_main_menu_buttons", [])
    idx = 0
    if parent is not None:
        focused = parent.focus_get()
        try:
            idx = main_buttons.index(focused)
        except ValueError:
            pass

    show_company_menu_modal(parent, come_back_index=idx)


def show_trade_menu(root=None):
    """
    Show the Trade management menu as a modal window (using menu_factory)
    and restore main button state.
    """
    parent = root
    main_buttons = getattr(parent, "_main_menu_buttons", [])
    idx = 0
    if parent is not None:
        focused = parent.focus_get()
        try:
            idx = main_buttons.index(focused)
        except ValueError:
            pass

    show_trade_menu_modal(parent, come_back_index=idx)


def show_maint_menu(root=None):
    """
    Show the Maintenance menu as a modal window (using menu_factory) and
    restore main button state.
    """
    parent = root
    main_buttons = getattr(parent, "_main_menu_buttons", [])
    idx = 0
    if parent is not None:
        focused = parent.focus_get()
        try:
            idx = main_buttons.index(focused)
        except ValueError:
            pass

    show_maint_menu_modal(parent, come_back_index=idx)


def show_corporate_action_menu(root=None):
    """
    Show an info dialog for the Corporate Action button and restore main
    button state.
    """
    parent = root
    main_buttons = getattr(parent, "_main_menu_buttons", [])
    idx = 0
    if parent is not None:
        focused = parent.focus_get()
        try:
            idx = main_buttons.index(focused)
        except ValueError:
            pass

    show_corporate_menu_modal(parent, come_back_index=idx)


def show_report_menu(root=None):
    """
    Show the Report management menu as a modal window (using menu_factory)
    and restore main button state.
    """
    parent = root
    main_buttons = getattr(parent, "_main_menu_buttons", [])
    idx = 0
    if parent is not None:
        focused = parent.focus_get()
        try:
            idx = main_buttons.index(focused)
        except ValueError:
            pass

    show_report_menu_modal(parent, come_back_index=idx)


def exit_program(root=None):
    """
    Show an info dialog for the Exit button and restore main button
    state.
    """
    show_colorful_info(root, STOCK_APP_TITLE, "Exiting program...")
    if root is not None:
        root.destroy()


def main():
    """
    Initialize and run the stock application window for Stock Portfolio
    Management using the universal menu factory.
    """
    root = tk.Tk()
    event_context = _init_startup_event_context(root)
    try:
        # No longer needed: windows.main_window_instance = root
        menu_config = {
            "title": STOCK_APP_TITLE,
            "geometry": "400x630",
            "style": "MainMenu.TButton",
            "parent": root,
            "modal": False,
            "bg": "#e6f7ff",  # Light blue for main window
            "buttons": [
                {
                    "text": "Create Database",
                    "hotkey": "D",
                    "command": lambda: create_stock_database_gui(root),
                },
                {
                    "text": "Company Management",
                    "hotkey": "C",
                    "command": lambda: show_company_menu(root),
                },
                {
                    "text": "Trade Management",
                    "hotkey": "T",
                    "command": lambda: show_trade_menu(root),
                },
                {
                    "text": "Corporate Actions",
                    "hotkey": "A",
                    "command": lambda: show_corporate_action_menu(root),
                },
                {
                    "text": "Maintenance",
                    "hotkey": "M",
                    "command": lambda: show_maint_menu(root),
                },
                {
                    "text": "Reports",
                    "hotkey": "R",
                    "command": lambda: show_report_menu(root),
                },
                {
                    "text": "Watchlist & Alerts",
                    "hotkey": "W",
                    "command": lambda: show_watchlist(root),
                },
                {
                    "text": "Advice Tracking",
                    "hotkey": "V",
                    "command": lambda: show_advice_tracker(root),
                },
                {
                    "text": "Transfer Data",
                    "hotkey": "F",
                    "command": lambda: export_transfer_data_gui(root),
                },
                {"text": "Exit", "hotkey": "X", "command": root.destroy},
            ],
            "padx": 60,
            "pady": 5,
        }
        create_menu_window(menu_config)

        # Automatically trigger Google Drive & Portfolio startup sequence
        root.after(150, lambda: _launch_startup_sequence_async(root, event_context))
        root.mainloop()
    finally:
        _cleanup_startup_notice_event(root, event_context=event_context)


if __name__ == "__main__":
    main()
