# -*- coding: utf-8 -*-
# Shared/global_help.py

"""
Searchable Global Help Center for FinanceManager.

Provides the structured application guide (`GUIDE_SECTIONS`), FAQ catalog
(`FAQ_ENTRIES`), and module directory (`MODULE_DIRECTORY`) rendered inside
the singleton `GlobalHelpWindow` (`Ctrl+F1`) with live search, dark/light
theming, font scaling, and navigation tree support.

Key Classes & Functions:
    • `GlobalHelpWindow`: Toplevel help browser supporting guide/FAQ/module search,
      theme switching, font resizing, and safe focus restoration.
    • `show_global_help(parent=None)`: Opens or raises the singleton Global Help window.
"""

from __future__ import annotations

import tkinter as tk
import re
from tkinter import font as tkfont
from tkinter import ttk


# Blocks are (kind, text) pairs. Supported kinds: heading, subheading,
# paragraph, bullet and note.
GUIDE_SECTIONS = [
    ("welcome", "Welcome to FinanceManager", [
        ("paragraph", "FinanceManager helps you keep records of stock investments, bank activity, mutual funds and insurance policies in one desktop application."),
        ("paragraph", "It records information you enter, calculates selected portfolio and balance figures, and provides reports and data-transfer tools. It is a personal record-keeping application; verify important figures against statements from your bank, broker, fund provider and insurer."),
    ]),
    ("dashboard", "Getting Started with the Dashboard", [
        ("paragraph", "The dashboard is the starting point for the application's main areas. Choose a launch button to open its menu."),
        ("bullet", "Launch StockMan — stock records, trades, corporate actions, watchlists and reports."),
        ("bullet", "Launch BankMan — banks, accounts, passbook transactions and related financial records."),
        ("bullet", "Launch MFMan (Mutual Funds) — entry point to mutual fund facilities implemented in BankMan."),
        ("bullet", "Launch InsMan (Insurance) — entry point to insurance facilities implemented in BankMan."),
        ("paragraph", "The module menus provide the next level of navigation. MFMan and InsMan use BankMan's database."),
    ]),
    ("architecture", "Application Architecture", [
        ("paragraph", "FinanceManager has two main data areas. StockMan maintains investment and portfolio records. BankMan maintains bank and personal-finance records, including mutual fund and insurance records."),
        ("paragraph", "Shared application facilities provide common windows, menus, validation, help and other utilities. They support the modules but do not merge their databases."),
        ("bullet", "StockMan data is stored in data/mystocks.db."),
        ("bullet", "BankMan, MFMan and InsMan data is stored in data/mybanks.db."),
    ]),
    ("stockman", "StockMan — Stock Portfolio Management", [
        ("paragraph", "StockMan maintains company and stock records, purchase and sale trades, supported corporate actions, dividends, watchlists and advice-related records."),
        ("paragraph", "Trade entry supports manual and broker-oriented workflows. Trade Management lets you review, edit and remove trades. Holdings, capital-gains, dividend and other reports calculate results from stored transactions; selected views also retrieve external market data."),
        ("paragraph", "Sell allocations use FIFO: eligible buy lots dated on or before a sale are consumed oldest first. A sale can use part of a lot. An attempted sale beyond eligible holdings is rejected. Editing rebuilds allocations within the edit operation. Deleting a trade requests a separate rebuild; check its result."),
        ("paragraph", "StockMan keeps computed cash records for expected amounts associated with activities and actual cash records for cash movements such as broker-wallet transfers. Dividends create a computed-cash credit when the net amount is positive. Splits and bonuses do not create computed-cash records. Mergers and demergers create a computed-cash credit only for a positive fractional-share refund. IPO or Rights allotment creates a computed-cash debit for the allotment amount when no computed-cash link already exists."),
        ("paragraph", "These are StockMan computed-cash records, not BankMan passbook transactions."),
    ]),
    ("bankman", "BankMan — Banking and Personal Finance", [
        ("paragraph", "BankMan maintains bank and account records, passbook transactions, budget heads and supported subledgers for products such as fixed deposits, credit cards, loans and PPF."),
        ("paragraph", "Passbook rows record deposits, withdrawals, dates and a balance after the transaction. Adding, editing or deleting a row adjusts later balances according to the ledger's date and transaction order. A separate recalculation utility can rebuild an account's sequence from its opening balance."),
        ("paragraph", "Paired transfers link two passbook transactions. Each side still affects its own account balance. Bank statement spreadsheet import stages rows for review; each row is then saved through the transaction form."),
    ]),
    ("mfman", "MFMan — Mutual Fund Management", [
        ("paragraph", "MFMan is the dashboard entry point to mutual fund facilities implemented in BankMan. You can maintain fund records and transaction history."),
        ("paragraph", "The standalone MF transaction form records purchase or redemption amounts and allows entry of units and NAV. It records the MF transaction only; it does not create a BankMan passbook transaction."),
        ("paragraph", "When an MF master is selected in the BankMan transaction form, saving a withdrawal records an MF purchase and saving a deposit records an MF redemption. That linked path records date and description, but does not enter units or NAV; those fields retain their defaults. The passbook and MF subledger rows are saved together in the BankMan database."),
        ("note", "The verified workflows do not establish automatic live NAV retrieval or scheduled SIP execution."),
    ]),
    ("insman", "InsMan — Insurance Management", [
        ("paragraph", "InsMan is the dashboard entry point to insurance facilities implemented in BankMan. Policy records can be associated with recorded premium and payout transactions."),
        ("paragraph", "The standalone Insurance transaction form records the policy transaction without creating a BankMan passbook entry. When an Insurance policy is selected in the BankMan transaction form, a withdrawal is recorded as premium paid and a deposit as payout received. The linked passbook and Insurance subledger rows are saved together in the BankMan database."),
        ("note", "The verified workflows do not establish premium reminders, renewal alerts, automatic premium payments or claims management."),
    ]),
    ("relationships", "Relationships Between Modules", [
        ("paragraph", "A StockMan computed cash record describes an expected cash amount, such as a trade settlement or a supported corporate-action amount. A StockMan actual cash record describes an actual cash movement. A BankMan passbook row records the bank-side transaction."),
        ("paragraph", "When recording the bank-side transaction, select the corresponding StockMan record: STOCK_COMP for computed cash or STOCK_ACTU for actual cash. The form can also create a new StockMan actual-cash record. The stock and bank databases do not have a direct database-level foreign key between them."),
        ("paragraph", "StockMan events do not automatically post passbook entries. The user records and links the bank-side event. Changes to one side should be reviewed against the other; the association is not automatic reconciliation."),
        ("paragraph", "MF and Insurance linked entries are different: their passbook and subledger rows are in the same BankMan database and are committed together by the linked transaction workflow."),
        ("paragraph", "Editing or deleting a BankMan transaction does not update or delete the referenced StockMan cash record. If you create a new StockMan actual-cash record in the BankMan form, that StockMan record is saved before you submit the passbook transaction. If you do not complete the passbook submission, the actual-cash record can remain without a matching passbook row."),
        ("paragraph", "For linked MF and Insurance entries, editing a BankMan transaction while keeping the same module type can update the associated subledger row. Changing the module type can leave the old subledger row untouched. Deleting the passbook transaction does not necessarily delete its MF or Insurance subledger row."),
    ]),
    ("workflows", "Important Financial Workflows", [
        ("subheading", "Recording a stock trade"),
        ("paragraph", "Enter a buy or sell with the correct date, quantity and amounts. StockMan validates the stock's FIFO allocations before committing. For a corresponding bank movement, enter a separate BankMan passbook transaction and select its StockMan computed or actual cash reference when appropriate."),
        ("subheading", "Recording an MF or Insurance payment"),
        ("paragraph", "Use the standalone form when you need to record the product transaction independently. Use the BankMan transaction form with the MF master or Insurance policy selected when the passbook movement and subledger record should be saved together."),
        ("subheading", "Correcting a stock trade"),
        ("paragraph", "Edit or remove the trade using the management workflow. An edit attempts to rebuild allocations as part of its transaction. A deletion is followed by a distinct allocation rebuild; review any reported failure."),
        ("subheading", "Recording a bank statement"),
        ("paragraph", "Import the statement spreadsheet into staging, select pending rows in the passbook form, verify the details and save each entry. The standard downstream balance adjustment applies when each row is saved."),
    ]),
    ("storage", "Database and Data Storage", [
        ("paragraph", "The project data directory contains two SQLite databases: data/mystocks.db for StockMan and data/mybanks.db for BankMan, MFMan and InsMan."),
        ("paragraph", "Use the application’s import and export tools for the particular records they support. A spreadsheet or text export is a data representation, not a complete database image."),
        ("paragraph", "The source inspected for this help guide does not provide a complete in-application backup and restore facility for both databases. Protect both database files using a separate backup process and verify that backups can be restored."),
    ]),
    ("transfer", "Import, Export, Backup and Synchronization", [
        ("paragraph", "StockMan can import legacy trade and watchlist data and export StockMan tables to a multi-sheet Excel workbook. Company records have a separate text import/export. BankMan provides module-specific import/export for bank and account records, budget heads, credit cards, fixed deposits, loans, PPF, mutual funds and insurance. These tools transfer particular data sets; they are not paired database backups."),
        ("paragraph", "Bank statement import reads an Excel file into a staging list. The user reviews and saves the rows through the normal passbook workflow. The central BankMan export menu does not provide passbook export."),
        ("paragraph", "Google Drive operations upload the StockMan portfolio/advice workbook and can download a Pick of the Day report. They do not synchronize mystocks.db or mybanks.db."),
        ("paragraph", "Maintain separate, verified backups of both databases. Do not rely on an exported workbook or Drive-synchronized report as a database restore point."),
    ]),
    ("limitations", "Important Limitations and Precautions", [
        ("bullet", "Check important figures against original bank, broker, fund and insurance records."),
        ("bullet", "A StockMan cash reference is an association, not an automatically posted BankMan transaction or a reconciliation."),
        ("bullet", "Many report values come from locally stored data. Identified views retrieve prices, corporate actions or intraday data from external services; results depend on connectivity and provider availability."),
        ("bullet", "Gemini-based research requires service access and configured credentials."),
        ("bullet", "The verified MF workflow does not automatically retrieve NAVs or schedule SIPs. The verified Insurance workflow does not establish reminders, renewal alerts or claims management."),
        ("bullet", "Keep separate backups of both SQLite databases; exports and workbook synchronization are not complete database backups."),
    ]),
    ("shortcuts", "Keyboard Shortcuts and Help Facilities", [
        ("paragraph", "On the dashboard menu, S opens StockMan, B opens BankMan, M opens MFMan, I opens InsMan and X exits. These keys are handled by the active menu window."),
        ("paragraph", "Ctrl+F1 opens Global Help through a binding installed on the dashboard's Tk application root. F1 opens context-specific help only on screens that implement an F1 binding; availability and content vary by screen."),
        ("paragraph", "Global Help provides this guide, a searchable FAQ and a Module Directory. Individual screens may also provide their own help."),
    ]),
]


FAQ_ENTRIES = [
    ("faq-01", "How do I open the main application areas?", "Choose Launch StockMan, Launch BankMan, Launch MFMan (Mutual Funds) or Launch InsMan (Insurance). The buttons open their respective menus."),
    ("faq-02", "What do the dashboard shortcut keys do?", "While the dashboard menu is active, S opens StockMan, B BankMan, M MFMan, I InsMan and X exits. They are menu shortcuts, not application-wide launch keys."),
    ("faq-03", "How do I open Global Help or screen help?", "Ctrl+F1 opens Global Help through the binding installed on the dashboard's Tk application root. F1 opens context help only on screens that implement it."),
    ("faq-04", "What is the difference between StockMan and BankMan?", "StockMan records stock investments, trades, corporate actions and related portfolio information. BankMan records banks, accounts, passbook activity and its supported personal-finance subledgers."),
    ("faq-05", "What are computed cash and actual cash in StockMan?", "Computed cash represents an expected cash amount generated by supported investment workflows. Actual cash records a cash movement, such as money moved to or from a broker account. Neither is itself a BankMan passbook transaction."),
    ("faq-06", "How do I link a StockMan cash record to a bank transaction?", "In the BankMan transaction form, select STOCK_COMP for a computed-cash record or STOCK_ACTU for an actual-cash record. The form can also create a new StockMan actual-cash record."),
    ("faq-07", "Do stock trades or dividends automatically appear in BankMan?", "No. StockMan records do not automatically post a BankMan passbook entry. Record the bank-side transaction separately and link the appropriate StockMan cash item when relevant."),
    ("faq-08", "How are stock sales allocated to purchases?", "FIFO uses eligible purchases dated on or before the sale, oldest first. If multiple lots have the same date, transaction ID determines their order. A sale may consume part of a lot."),
    ("faq-09", "Can I sell more shares than are available?", "No. The allocation check rejects a sale that exceeds eligible buy quantities dated on or before the sale."),
    ("faq-10", "What happens to FIFO allocations when I edit or delete a trade?", "Editing attempts a stock-wide allocation rebuild within the edit transaction; an invalid allocation prevents the edit from committing. Deletion requests a separate rebuild afterward, and its result should be checked."),
    ("faq-11", "Do corporate actions create cash records?", "Not all of them. Dividends can create a computed-cash credit for positive net amounts. Splits and bonuses adjust quantities without computed cash. Merger/demerger fractional refunds can create computed-cash credits when a positive refund is entered."),
    ("faq-12", "Does a primary-offer allotment create a cash record?", "A successful allotment creates its share transaction and, if no computed-cash link exists, a StockMan computed-cash debit for the allotment amount. It does not automatically create a BankMan passbook transaction."),
    ("faq-13", "How are BankMan running balances maintained?", "A new entry stores the balance supplied in the form and adjusts later transactions by its deposit-minus-withdrawal amount. Edits adjust later entries by the net change; deletion adjusts them by the deleted row's net effect."),
    ("faq-14", "Are paired transfers treated differently in balances?", "Pairing links the two passbook rows. Each side still affects its own account balance as an ordinary deposit or withdrawal."),
    ("faq-15", "How does bank statement import work?", "Excel statement rows are first staged. Review each row in the passbook form and save it; saving applies the normal downstream balance adjustment."),
    ("faq-16", "What does the standalone MF form record?", "It records a purchase or redemption amount and allows entry of units and NAV. It does not create a BankMan passbook transaction."),
    ("faq-17", "What happens when an MF transaction is linked through BankMan?", "A withdrawal records an MF purchase; a deposit records an MF redemption. The linked path records date and description and saves the passbook and MF subledger rows together in the BankMan database."),
    ("faq-18", "Why are units and NAV absent from the BankMan-linked MF path?", "That linked workflow does not enter units or NAV; those fields retain their default values. Use the standalone MF form when you need to record them."),
    ("faq-19", "Does MFMan retrieve live NAVs or run SIPs automatically?", "The inspected workflows do not establish automatic live NAV retrieval or scheduled SIP execution."),
    ("faq-20", "What does the standalone Insurance form record?", "It records an Insurance policy transaction without creating a BankMan passbook entry."),
    ("faq-21", "What happens when Insurance is linked through BankMan?", "A withdrawal is recorded as premium paid and a deposit as payout received. The passbook and Insurance subledger rows are saved together in the BankMan database."),
    ("faq-22", "Does Insurance provide renewal reminders or claims management?", "The inspected workflows do not establish premium reminders, renewal alerts, automatic premium payments or claims management."),
    ("faq-23", "Where are my financial records stored?", "StockMan uses data/mystocks.db. BankMan, MFMan and InsMan use data/mybanks.db."),
    ("faq-24", "Are import and export files complete database backups?", "No. They contain selected module data or spreadsheet representations, not a complete paired SQLite backup and restore."),
    ("faq-25", "What does the StockMan Excel export contain?", "The Export Trades facility writes StockMan database tables to separate sheets in a workbook. It is useful as a data export, but it is not a restorable SQLite database image."),
    ("faq-26", "Can I export BankMan passbook transactions from the central export menu?", "The central BankMan export menu exposes module-specific exports for its supported master and subledger categories; it does not provide passbook export."),
    ("faq-27", "What is synchronized with Google Drive?", "The StockMan Drive workflow uploads the portfolio/advice workbook and can download a Pick of the Day report. It does not synchronize either SQLite database."),
    ("faq-28", "Does FinanceManager provide a full in-app backup and restore?", "The inspected application does not provide a complete in-app backup and restore facility for both mystocks.db and mybanks.db. Keep separate verified backups of both."),
    ("faq-29", "Do all reports use live prices?", "No. Many reports calculate from locally stored records. Certain views retrieve market prices, corporate actions or intraday data externally."),
    ("faq-30", "Why might an external price or research result be unavailable?", "External results depend on the network and provider. Gemini-based research also requires configured credentials. Availability and freshness are not guaranteed."),
    ("faq-31", "Are BankMan-linked MF records saved with their passbook entry?", "Yes. The linked workflow writes both rows in the BankMan database and commits them together. This does not imply synchronization with StockMan or another database."),
    ("faq-32", "Are BankMan-linked Insurance records saved with their passbook entry?", "Yes. The linked workflow writes both rows in the BankMan database and commits them together. Standalone Insurance entry does not create a passbook row."),
    ("faq-33", "Does linking records automatically reconcile the two modules?", "No. Linking provides a reference between records. It does not automatically reconcile StockMan and BankMan or post missing transactions."),
    ("faq-34", "What should I verify before relying on a report?", "Check source transactions and compare important amounts with original statements. External market data may be delayed or unavailable, and locally calculated results depend on the accuracy of the data entered."),
]


MODULE_DIRECTORY = [
    ("StockMan", "Stock and portfolio records, trades, FIFO sale allocation, corporate actions, dividends, watchlists, advice tools, reports and supported workbook synchronization."),
    ("BankMan", "Banks and accounts, passbook transactions and balances, budget heads, statement staging/import, and supported financial-product subledgers."),
    ("MFMan", "Dashboard access to BankMan's mutual fund records and transaction workflows."),
    ("InsMan", "Dashboard access to BankMan's Insurance policy and transaction workflows."),
    ("Shared facilities", "Common navigation, help, dialogs, validation and application utilities used by the modules."),
]


PALETTES = {
    "dark": {"bg": "#252B33", "body": "#E6EAF0", "heading": "#8AB4F8", "secondary": "#B8C0CC", "selected_bg": "#315A85", "selected_fg": "#FFFFFF", "panel": "#20262D", "field": "#303842", "border": "#46515E"},
    "light": {"bg": "#F7F9FC", "body": "#1F2937", "heading": "#1D4ED8", "secondary": "#475569", "selected_bg": "#1D4ED8", "selected_fg": "#FFFFFF", "panel": "#FFFFFF", "field": "#FFFFFF", "border": "#CBD5E1"},
}


def _choose_font_family(available_families, default_family=None):
    """Choose Segoe UI when present, otherwise an available readable font."""
    available = {str(family).casefold(): str(family) for family in available_families}
    for candidate in ("Segoe UI", "Arial", "Calibri", "Tahoma", "Helvetica"):
        if candidate.casefold() in available:
            return available[candidate.casefold()]
    if default_family:
        match = available.get(str(default_family).casefold())
        if match:
            return match
    return next(iter(available.values()), default_family or "TkDefaultFont")


class GlobalHelpWindow(tk.Toplevel):
    """Dedicated two-pane searchable help window."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.parent = parent
        self.theme_name = "dark"
        self.body_size = 16
        try:
            system_default = tkfont.nametofont("TkDefaultFont", root=self).actual("family")
            available_fonts = tkfont.families(self)
        except tk.TclError:
            system_default = "TkDefaultFont"
            available_fonts = []
        self.font_family = _choose_font_family(available_fonts, system_default)
        self._restoring_nav = False
        self._result_destinations = {}
        self._active_search_query = ""
        self._navigation_scrollbars = []
        self._current_destination = ("section", "welcome")
        self._original_focus = None
        if parent is not None:
            try:
                self._original_focus = parent.focus_get()
            except tk.TclError:
                pass

        self.title("Global Help — FinanceManager")
        self.geometry("1200x800")
        self.minsize(820, 600)
        self.resizable(True, True)
        if parent is not None:
            try:
                self.transient(parent)
            except tk.TclError:
                pass

        self._build_widgets()
        self._apply_theme()
        self._render_section("welcome")
        self._select_content_section("welcome")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", self.close)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.lift()
        self.focus_force()

    def _build_widgets(self):
        self._toolbar = tk.Frame(self, padx=8, pady=6)
        self._toolbar.pack(side="top", fill="x")
        self._toolbar_buttons = []
        actions = [
            ("Hide Navigation", self.toggle_navigation),
            ("Home", self.go_home),
            ("Light Theme", self.toggle_theme),
            ("A−", self.decrease_font),
            ("Reset Font", self.reset_font),
            ("A+", self.increase_font),
        ]
        for label, command in actions:
            button = tk.Button(self._toolbar, text=label, command=command, font=(self.font_family, 10), padx=8, pady=5, relief="flat", borderwidth=0, cursor="hand2")
            button.pack(side="left", padx=3)
            self._toolbar_buttons.append(button)

        self._body = ttk.Panedwindow(self, orient="horizontal", style="GlobalHelp.TPanedwindow")
        self._body.pack(side="top", fill="both", expand=True, padx=8, pady=(0, 8))
        self._nav = ttk.Notebook(self._body, style="GlobalHelp.TNotebook")
        self._reader_frame = tk.Frame(self._body, padx=18, pady=14)
        self._body.add(self._nav, weight=1)
        self._body.add(self._reader_frame, weight=4)
        self._nav_visible = True

        self._navigation_frames = []
        self._contents_tree = self._make_tree_tab("Contents")
        for sid, title, _blocks in GUIDE_SECTIONS:
            self._contents_tree.insert("", "end", iid=sid, text=title)
        self._contents_tree.bind("<<TreeviewSelect>>", self._on_section_selected)

        self._search_frame = tk.Frame(self._nav)
        self._navigation_frames.append(self._search_frame)
        self._nav.add(self._search_frame, text="Search")
        self._search_var = tk.StringVar(self)
        self._search_entry = tk.Entry(self._search_frame, textvariable=self._search_var, font=(self.font_family, 10), relief="solid", borderwidth=1, insertwidth=1)
        self._search_entry.pack(fill="x", padx=7, pady=7)
        self._search_entry.bind("<Return>", self._run_search)
        self._search_var.trace_add("write", self._run_search)
        self._search_tree = ttk.Treeview(self._search_frame, show="tree", style="GlobalHelp.Treeview")
        self._search_scroll = tk.Scrollbar(self._search_frame, orient="vertical", command=self._search_tree.yview, relief="flat", borderwidth=0, width=14)
        self._search_tree.configure(yscrollcommand=self._search_scroll.set)
        self._search_tree.pack(side="left", fill="both", expand=True, padx=(7, 0), pady=(0, 7))
        self._search_scroll.pack(side="right", fill="y", padx=(0, 7), pady=(0, 7))
        self._search_tree.bind("<<TreeviewSelect>>", self._on_search_result)

        self._faq_tree = self._make_tree_tab("FAQ")
        for fid, question, _answer in FAQ_ENTRIES:
            self._faq_tree.insert("", "end", iid=fid, text=question)
        self._faq_tree.bind("<<TreeviewSelect>>", self._on_faq_selected)

        self._module_tree = self._make_tree_tab("Module Directory")
        for name, _description in MODULE_DIRECTORY:
            self._module_tree.insert("", "end", iid=f"module:{name}", text=name)
        self._module_tree.bind("<<TreeviewSelect>>", self._on_module_selected)

        self._title_label = tk.Label(self._reader_frame, anchor="w", justify="left", wraplength=850)
        self._title_label.pack(fill="x", pady=(0, 10))
        self._reader = tk.Text(self._reader_frame, wrap="word", undo=False, padx=12, pady=10, borderwidth=1, relief="solid", exportselection=True)
        self._reader_scroll = tk.Scrollbar(self._reader_frame, orient="vertical", command=self._reader.yview, relief="flat", borderwidth=0, width=14)
        self._reader.configure(yscrollcommand=self._reader_scroll.set)
        self._reader_scroll.pack(side="right", fill="y")
        self._reader.pack(fill="both", expand=True, side="left")
        self._reader.tag_configure("section", spacing1=4, spacing3=12)
        self._reader.tag_configure("heading", spacing1=10, spacing3=5)
        self._reader.tag_configure("subheading", spacing1=7, spacing3=3)
        self._reader.tag_configure("body", spacing3=10, lmargin1=2, lmargin2=2)
        self._reader.tag_configure("bullet", lmargin1=20, lmargin2=36, spacing3=6)
        self._reader.tag_configure("note", lmargin1=12, lmargin2=12, spacing1=5, spacing3=8)
        self._reader.tag_configure("question", spacing1=4, spacing3=8)
        self._reader.tag_configure("answer", spacing3=8)
        self._reader.tag_configure(
            "search-highlight", background="#FDE047", foreground="#1F2937"
        )
        self._reader.bind("<MouseWheel>", self._on_reader_mousewheel)

    def _make_tree_tab(self, label):
        frame = tk.Frame(self._nav)
        self._navigation_frames.append(frame)
        self._nav.add(frame, text=label)
        tree = ttk.Treeview(frame, show="tree", style="GlobalHelp.Treeview", selectmode="browse")
        scroll = tk.Scrollbar(frame, orient="vertical", command=tree.yview, relief="flat", borderwidth=0, width=14)
        self._navigation_scrollbars.append(scroll)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        return tree

    def _apply_theme(self):
        colors = PALETTES[self.theme_name]
        self.configure(bg=colors["bg"])
        self._toolbar.configure(bg=colors["bg"], highlightbackground=colors["border"])
        self._reader_frame.configure(bg=colors["bg"], highlightbackground=colors["border"])
        for frame in self._navigation_frames:
            frame.configure(bg=colors["bg"], highlightbackground=colors["border"])
        self._title_label.configure(bg=colors["bg"], fg=colors["heading"], font=(self.font_family, 24, "bold"))
        self._reader.configure(bg=colors["panel"], fg=colors["body"], insertbackground=colors["body"], selectbackground=colors["selected_bg"], selectforeground=colors["selected_fg"], highlightbackground=colors["border"], highlightcolor=colors["heading"], font=(self.font_family, self.body_size))
        self._reader_scroll.configure(bg=colors["panel"], troughcolor=colors["bg"], activebackground=colors["selected_bg"], highlightbackground=colors["border"])
        self._search_scroll.configure(bg=colors["panel"], troughcolor=colors["bg"], activebackground=colors["selected_bg"], highlightbackground=colors["border"])
        self._search_entry.configure(bg=colors["field"], fg=colors["body"], insertbackground=colors["body"], selectbackground=colors["selected_bg"], selectforeground=colors["selected_fg"], highlightbackground=colors["border"], highlightcolor=colors["heading"])
        for scroll in self._navigation_scrollbars:
            scroll.configure(bg=colors["panel"], troughcolor=colors["bg"], activebackground=colors["selected_bg"], highlightbackground=colors["border"])
        for tag, size, weight, color in (
            ("section", 20, "bold", colors["heading"]),
            ("heading", 20, "bold", colors["heading"]),
            ("subheading", 18, "bold", colors["heading"]),
            ("body", self.body_size, "normal", colors["body"]),
            ("bullet", self.body_size, "normal", colors["body"]),
            ("note", self.body_size, "italic", colors["secondary"]),
            ("question", 17, "bold", colors["heading"]),
            ("answer", self.body_size, "normal", colors["body"]),
        ):
            self._reader.tag_configure(tag, font=(self.font_family, size, weight), foreground=color)

        style = ttk.Style(self)
        style.configure("GlobalHelp.TPanedwindow", background=colors["border"])
        style.configure("GlobalHelp.TNotebook", background=colors["bg"], borderwidth=1, tabmargins=(2, 2, 2, 0))
        style.configure("GlobalHelp.TNotebook.Tab", font=(self.font_family, 10), padding=(9, 5), background=colors["panel"], foreground=colors["body"])
        style.map("GlobalHelp.TNotebook.Tab", background=[("selected", colors["selected_bg"])], foreground=[("selected", colors["selected_fg"])])
        style.configure("GlobalHelp.Treeview", background=colors["panel"], fieldbackground=colors["panel"], foreground=colors["body"], font=(self.font_family, 10), rowheight=25, borderwidth=1, relief="solid")
        style.map("GlobalHelp.Treeview", background=[("selected", colors["selected_bg"])], foreground=[("selected", colors["selected_fg"])])
        for button in self._toolbar_buttons:
            button.configure(bg=colors["panel"], fg=colors["body"], activebackground=colors["selected_bg"], activeforeground=colors["selected_fg"], highlightbackground=colors["border"], highlightcolor=colors["heading"])
        self._toolbar_buttons[0].configure(text="Hide Navigation" if self._nav_visible else "Show Navigation")
        self._toolbar_buttons[2].configure(text="Light Theme" if self.theme_name == "dark" else "Dark Theme")

    def _write(self, text, tag):
        self._reader.insert("end", text + "\n\n", tag)

    def _display(self, title, lines):
        self._clear_search_highlight()
        self._title_label.configure(text=title)
        self._reader.configure(state="normal")
        self._reader.delete("1.0", "end")
        for text, tag in lines:
            self._write(text, tag)
        self._reader.configure(state="disabled")
        self._reader.yview_moveto(0)

    def _clear_search_highlight(self):
        if not hasattr(self, "_reader"):
            return
        previous_state = self._reader.cget("state")
        if previous_state == "disabled":
            self._reader.configure(state="normal")
        self._reader.tag_remove("search-highlight", "1.0", "end")
        if previous_state == "disabled":
            self._reader.configure(state="disabled")
        self._active_search_query = ""

    def _highlight_search_phrase(self, phrase):
        self._clear_search_highlight()
        query = phrase.strip()
        if len(query) < 2:
            return

        content = self._reader.get("1.0", "end-1c")
        # Casefold each source character while retaining a map back to its
        # original character offset (casefold can expand some Unicode chars).
        folded_chars = []
        source_offsets = []
        for source_offset, char in enumerate(content):
            folded_char = char.casefold()
            folded_chars.extend(folded_char)
            source_offsets.extend([source_offset] * len(folded_char))
        folded_content = "".join(folded_chars)
        folded_query = query.casefold()
        if not folded_query:
            return

        previous_state = self._reader.cget("state")
        if previous_state == "disabled":
            self._reader.configure(state="normal")
        search_from = 0
        while True:
            match_start = folded_content.find(folded_query, search_from)
            if match_start < 0:
                break
            match_end = match_start + len(folded_query)
            source_start = source_offsets[match_start]
            source_end = source_offsets[match_end - 1] + 1
            start_index = f"1.0 + {source_start} chars"
            end_index = f"1.0 + {source_end} chars"
            self._reader.tag_add("search-highlight", start_index, end_index)
            search_from = match_end
        if previous_state == "disabled":
            self._reader.configure(state="disabled")
        self._active_search_query = query

    def _on_reader_mousewheel(self, event):
        """Zoom with Ctrl+wheel; let Tk's Text class binding handle scrolling."""
        if getattr(event, "state", 0) & 0x0004:
            if event.delta > 0:
                self.increase_font()
            elif event.delta < 0:
                self.decrease_font()
            return "break"
        return None

    def _render_section(self, section_id):
        section = next((item for item in GUIDE_SECTIONS if item[0] == section_id), None)
        if section is None:
            return
        _sid, title, blocks = section
        rendered = []
        for kind, text in blocks:
            tag = {"heading": "heading", "subheading": "subheading", "paragraph": "body", "bullet": "bullet", "note": "note"}.get(kind, "body")
            rendered.append((f"•  {text}" if kind == "bullet" else text, tag))
        self._display(title, rendered)
        self._current_destination = ("section", section_id)

    def _render_faq(self, faq_id):
        entry = next((item for item in FAQ_ENTRIES if item[0] == faq_id), None)
        if entry is None:
            return
        _fid, question, answer = entry
        self._display("Frequently Asked Questions", [(question, "question"), (answer, "answer")])
        self._current_destination = ("faq", faq_id)

    def _render_module(self, name):
        entry = next((item for item in MODULE_DIRECTORY if item[0] == name), None)
        if entry is None:
            return
        self._display("Module Directory", [(name, "heading"), (entry[1], "body")])
        self._current_destination = ("module", name)

    def _select_content_section(self, section_id):
        if self._contents_tree.exists(section_id):
            self._contents_tree.selection_set(section_id)
            self._contents_tree.see(section_id)

    def _on_section_selected(self, _event=None):
        selected = self._contents_tree.selection()
        if selected and self._current_destination != ("section", selected[0]):
            self._render_section(selected[0])

    def _on_faq_selected(self, _event=None):
        selected = self._faq_tree.selection()
        if selected and self._current_destination != ("faq", selected[0]):
            self._render_faq(selected[0])

    def _on_module_selected(self, _event=None):
        selected = self._module_tree.selection()
        if selected:
            name = selected[0].split(":", 1)[1]
            if self._current_destination != ("module", name):
                self._render_module(name)

    def _on_search_result(self, _event=None):
        selected = self._search_tree.selection()
        if not selected:
            return
        destination = self._result_destinations.get(selected[0])
        if not destination:
            return
        kind, identifier = destination
        if kind == "section":
            self._nav.select(self._nav.tabs()[0])
            self._select_content_section(identifier)
            self._render_section(identifier)
        elif kind == "faq":
            self._nav.select(self._nav.tabs()[2])
            self._faq_tree.selection_set(identifier)
            self._faq_tree.see(identifier)
            self._render_faq(identifier)
        else:
            self._nav.select(self._nav.tabs()[3])
            item = f"module:{identifier}"
            self._module_tree.selection_set(item)
            self._module_tree.see(item)
            self._render_module(identifier)
        self._highlight_search_phrase(self._search_var.get())

    def _run_search(self, *_args):
        if not hasattr(self, "_search_tree"):
            return
        query = self._search_var.get().strip().casefold()
        self._clear_search_highlight()
        self._search_tree.delete(*self._search_tree.get_children())
        self._result_destinations.clear()
        if len(query) < 2:
            return
        for section_id, title, blocks in GUIDE_SECTIONS:
            haystack = " ".join([title] + [text for _kind, text in blocks]).casefold()
            if query in haystack:
                item = self._search_tree.insert("", "end", text=f"Guide — {title}")
                self._result_destinations[item] = ("section", section_id)
        for faq_id, question, answer in FAQ_ENTRIES:
            if query in f"{question} {answer}".casefold():
                item = self._search_tree.insert("", "end", text=f"FAQ — {question}")
                self._result_destinations[item] = ("faq", faq_id)
        for name, description in MODULE_DIRECTORY:
            if query in f"{name} {description}".casefold():
                item = self._search_tree.insert("", "end", text=f"Module — {name}")
                self._result_destinations[item] = ("module", name)

    def toggle_navigation(self):
        """Show or hide the left navigation sidebar and refresh the active theme."""
        if self._nav_visible:
            self._body.forget(self._nav)
            self._nav_visible = False
        else:
            self._body.insert(0, self._nav, weight=1)
            self._nav_visible = True
        self._apply_theme()

    def toggle_theme(self):
        """Toggle between dark and light color themes and re-apply styling."""
        self.theme_name = "light" if self.theme_name == "dark" else "dark"
        self._apply_theme()

    def increase_font(self):
        """Increase body font size up to the 22pt ceiling and refresh styling."""
        self.body_size = min(22, self.body_size + 1)
        self._apply_theme()

    def decrease_font(self):
        """Decrease body font size down to the 14pt floor and refresh styling."""
        self.body_size = max(14, self.body_size - 1)
        self._apply_theme()

    def reset_font(self):
        """Reset body font size to the default 16pt and refresh styling."""
        self.body_size = 16
        self._apply_theme()

    def go_home(self):
        """Navigate back to the top-level Welcome guide section."""
        self._nav.select(self._nav.tabs()[0])
        self._select_content_section("welcome")
        self._render_section("welcome")

    def close(self, _event=None):
        """Release modal grab, destroy the help window, and restore focus to the parent."""
        parent = self.parent
        try:
            self.grab_release()
        except tk.TclError:
            pass
        if parent is not None:
            try:
                if getattr(parent, "_global_help_window", None) is self:
                    delattr(parent, "_global_help_window")
            except (tk.TclError, AttributeError):
                pass
        try:
            if self.winfo_exists():
                self.destroy()
        except tk.TclError:
            pass
        if parent is not None:
            try:
                if parent.winfo_exists():
                    parent.deiconify()
                    parent.lift()
                    parent.focus_force()
                    try:
                        parent.grab_set()
                    except tk.TclError:
                        pass
            except tk.TclError:
                pass
        focus = self._original_focus
        if focus is not None:
            try:
                if focus.winfo_exists():
                    focus.focus_force()
            except tk.TclError:
                pass
        return "break"


def show_global_help(parent=None):
    """Open or raise the singleton Global Help window for ``parent``."""
    if parent is not None:
        try:
            existing = getattr(parent, "_global_help_window", None)
            if existing is not None and existing.winfo_exists():
                existing.deiconify()
                existing.lift()
                existing.focus_force()
                return existing
        except tk.TclError:
            pass
    window = GlobalHelpWindow(parent)
    if parent is not None:
        try:
            parent._global_help_window = window
        except tk.TclError:
            pass
    return window
