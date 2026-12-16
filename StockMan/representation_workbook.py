# -*- coding: utf-8 -*-
# StockMan/representation_workbook.py

"""
Read-Only SQLite Table Representations for the Central Excel Workbook.

This module materializes allow-listed SQLite tables into structured Excel Table
worksheets (plus a formula-driven `trade_summary` sheet) with worksheet
protection, number formatting, total rows, and post-save verification.

Key Classes & Functions:
    • `TableRepresentation`: Immutable snapshot of an exported table's columns and rows.
    • `validate_approved_tables(conn)`: Ensures all allow-listed names are real SQLite tables.
    • `discover_ordered_columns(conn, table_name)`: Lists physical and generated columns.
    • `retrieve_table_data(conn, table_name)`: Reads an approved table into a `TableRepresentation`.
    • `materialize_representations(conn)`: Snapshots all approved tables in order.
    • `create_or_refresh_worksheets(workbook, representations)`: Writes representation sheets.
    • `verify_worksheets(workbook, representations)`: Audits generated sheets and formulas.
"""

from dataclasses import dataclass
import math
import os
import posixpath
import sqlite3
import tempfile
from typing import Any, Dict, Iterable, List, Optional, Tuple
import xml.etree.ElementTree as ET
import zipfile

from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Protection, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.formula import ArrayFormula
from openpyxl.worksheet.protection import SheetProtection
from openpyxl.worksheet.table import AutoFilter, Table, TableColumn, TableStyleInfo


REPRESENTATION_TABLES = (
    "stocks", "contracts", "transactions", "exchange_orders", "sell_records",
    "computed_bank", "actual_bank", "corp_acts", "dividends", "merger",
    "splits", "bonus_issues", "demerger_events", "demerger_allotments",
    "primary_offers", "offer_allotments", "watchlist", "advice_log",
    "investment_settings", "investment_settings_history",
)
REPRESENTATION_SHEET_NAMES = tuple(
    "advice_log_data" if table_name == "advice_log" else table_name
    for table_name in REPRESENTATION_TABLES
)
TABLE_TO_SHEET = dict(zip(REPRESENTATION_TABLES, REPRESENTATION_SHEET_NAMES))
TRADE_SUMMARY_SHEET_NAME = "trade_summary"
REPRESENTATION_MANAGED_SHEETS = (*REPRESENTATION_SHEET_NAMES, TRADE_SUMMARY_SHEET_NAME)

SHEET_TO_TABLE_NAME: Dict[str, str] = {
    "stocks": "tbl_stocks",
    "contracts": "tbl_contracts",
    "transactions": "tbl_transactions",
    "exchange_orders": "tbl_exchange_orders",
    "sell_records": "tbl_sell_records",
    "computed_bank": "tbl_computed_bank",
    "actual_bank": "tbl_actual_bank",
    "corp_acts": "tbl_corp_acts",
    "dividends": "tbl_dividends",
    "merger": "tbl_merger",
    "splits": "tbl_splits",
    "bonus_issues": "tbl_bonus_issues",
    "demerger_events": "tbl_demerger_events",
    "demerger_allotments": "tbl_demerger_allotments",
    "primary_offers": "tbl_primary_offers",
    "offer_allotments": "tbl_offer_allotments",
    "watchlist": "tbl_watchlist",
    "advice_log_data": "tbl_advice_log",
    "investment_settings": "tbl_investment_settings",
    "investment_settings_history": "tbl_investment_settings_history",
}
TABLE_TO_EXCEL_TABLE_NAME: Dict[str, str] = {
    table_name: SHEET_TO_TABLE_NAME[sheet_name]
    for table_name, sheet_name in TABLE_TO_SHEET.items()
}

# Distinct Excel Table styles and muted header colors per representation sheet
# (no banded row/column striping).
SHEET_TABLE_VISUALS: Dict[str, Tuple[str, str]] = {
    "stocks": ("TableStyleMedium2", "1E3A5F"),
    "contracts": ("TableStyleMedium3", "2B4C7E"),
    "transactions": ("TableStyleMedium4", "1F5E5B"),
    "exchange_orders": ("TableStyleMedium5", "2E5A36"),
    "sell_records": ("TableStyleMedium6", "4A5D23"),
    "computed_bank": ("TableStyleMedium7", "5B4636"),
    "actual_bank": ("TableStyleMedium9", "6B3E26"),
    "corp_acts": ("TableStyleMedium10", "6D2E46"),
    "dividends": ("TableStyleMedium11", "513B56"),
    "merger": ("TableStyleMedium12", "3D348B"),
    "splits": ("TableStyleMedium13", "3A506B"),
    "bonus_issues": ("TableStyleMedium14", "2C6E49"),
    "demerger_events": ("TableStyleMedium16", "7A4E2D"),
    "demerger_allotments": ("TableStyleMedium17", "6A4C93"),
    "primary_offers": ("TableStyleMedium18", "1B4965"),
    "offer_allotments": ("TableStyleMedium19", "3C6E71"),
    "watchlist": ("TableStyleMedium20", "4A4E69"),
    "advice_log_data": ("TableStyleMedium21", "7F4F24"),
    "investment_settings": ("TableStyleMedium23", "2F3E46"),
    "investment_settings_history": ("TableStyleMedium24", "5C4742"),
}

_SUBTOTAL_CODES: Dict[str, int] = {
    "average": 101,
    "countNums": 102,
    "count": 103,
    "max": 104,
    "min": 105,
    "sum": 109,
}

# Minimum Excel version assumed by this module: Microsoft Excel 2007 (OOXML .xlsx).
# All workbook features and formulas (Excel Tables, AutoFilter, structured Table
# references, SUBTOTAL 101..109, SUMPRODUCT, OFFSET, ROW, INDEX, ISNUMBER, IF,
# MAX/MIN, and legacy CSE ArrayFormula) are core Excel 2007+ capabilities with
# zero `_xlfn.` Excel 2010+/2019+ function dependencies.
MIN_ASSUMED_EXCEL_VERSION = "Excel 2007"

# Explicit per-table Total Row aggregate specs.
# Non-additive IDs, dates, ratios, flags, per-unit rates, mixed-sign unsigned amounts,
# cross-stock share quantities, and `transactions.error` (a generated signed calculation
# residual whose positive and negative values cancel and conceal individual errors)
# are intentionally omitted (left blank).
_TOTAL_ROW_SPECS: Dict[str, Dict[str, str]] = {
    "stocks": {
        "stk_code": "count",
        "total_investment_amt": "sum",
        "sell_amt": "sum",
        "disinvestment_amt": "sum",
        "rpnl_amt": "sum",
        "curr_investment_amt": "sum",
        "div_amt": "sum",
        "no_of_div": "sum",
    },
    "contracts": {
        "cont_no": "count",
        "no_of_trades": "sum",
        "brok_cont": "sum",
        "etc_cont": "sum",
        "sebi_cont": "sum",
        "gst_cont": "sum",
        "stamp_cont": "sum",
        "stt_cont": "sum",
        "igst_cont": "sum",
        "sell_chrg_cont": "sum",
        "etc_cont_applicable": "sum",
        "gst_cont_applicable": "sum",
        "stt_cont_applicable": "sum",
        "tax_cont": "sum",
        "chrg_cont": "sum",
        # Deliberately retained as a net signed reconciliation difference (actual - applicable).
        "difference_cont": "sum",
    },
    "transactions": {
        "cont_no": "count",
        "brok_lot_trd": "sum",
        "etc_trd": "sum",
        "sebi_trd": "sum",
        "sell_chrg_trd": "sum",
        "gst_trd": "sum",
        "stamp_trd": "sum",
        "stt_trd": "sum",
        "igst_trd": "sum",
        "etc_trd_applicable": "sum",
        "gst_trd_applicable": "sum",
        "stt_trd_applicable": "sum",
        "tax_trd": "sum",
        "chrg_trd": "sum",
        # `error` is intentionally excluded: summing signed calculation residuals
        # cancels positive and negative discrepancies. Individual residuals are surfaced
        # via MAXIMUM/MINIMUM on `trade_summary`.
        # Deliberately retained as a net signed reconciliation difference (actual - applicable).
        "difference_trd": "sum",
    },
    "exchange_orders": {
        "exchange_eo": "count",
    },
    "sell_records": {
        "buy_dt": "count",
        "buy_value": "sum",
        "sell_value": "sum",
        "pnl_amt": "sum",
        "holding_days": "average",
    },
    "computed_bank": {
        "comp_bt_type": "count",
        # Deliberately retained as a net signed reconciliation difference (actual - applicable).
        "difference_bt": "sum",
    },
    "actual_bank": {
        "actu_bt_type": "count",
    },
    "corp_acts": {
        "type_act": "count",
    },
    "dividends": {
        "div_type": "count",
        "gross_amt": "sum",
        "tds_amt": "sum",
        "net_amt": "sum",
    },
    "merger": {
        "name": "count",
        "invested_amt": "sum",
        "refund_amt": "sum",
    },
    "splits": {
        "ex_dt": "count",
    },
    "bonus_issues": {
        "ex_dt": "count",
    },
    "demerger_events": {
        "ex_dt": "count",
        "total_invested_amt": "sum",
    },
    "demerger_allotments": {
        "id_stk_child": "count",
        "transferred_cost": "sum",
        "refund_amt": "sum",
    },
    "primary_offers": {
        "offer_type": "count",
    },
    "offer_allotments": {
        "allotment_dt": "count",
        "allotted_amt": "sum",
    },
    "watchlist": {
        "id_stk": "count",
    },
    "advice_log": {
        "advice_date": "count",
    },
    "investment_settings": {
        "effective_date": "count",
        "appetite_amt": "sum",
        "overinvestment_capacity_amt": "sum",
    },
    "investment_settings_history": {
        "effective_date": "count",
    },
}

# Signed reconciliation difference columns deliberately retained in Total Rows as
# net differences (actual minus applicable), annotated with a cell note.
_NET_RECONCILIATION_DIFFERENCE_COLS: Dict[Tuple[str, str], str] = {
    ("contracts", "difference_cont"): (
        "Net signed reconciliation difference (net_amt_cont - net_amt_cont_applicable); "
        "positive and negative row differences net out."
    ),
    ("transactions", "difference_trd"): (
        "Net signed reconciliation difference (net_amt_trd - net_amt_trd_applicable); "
        "positive and negative row differences net out. See trade_summary for MIN/MAX."
    ),
    ("computed_bank", "difference_bt"): (
        "Net signed reconciliation difference (comp_bt_amt - comp_bt_amt_applicable); "
        "positive and negative row differences net out."
    ),
}

_TRADE_SUMMARY_OVERALL_METRICS: Tuple[Tuple[str, str], ...] = (
    ("Gross Lot Value", "price_lot_trd"),
    ("Net Transaction Amount", "net_amt_trd"),
    ("Applicable Net Amount", "net_amt_trd_applicable"),
    ("Total Brokerage", "brok_lot_trd"),
    ("Total Taxes", "tax_trd"),
    ("Total Charges", "chrg_trd"),
    ("STT", "stt_trd"),
    ("GST", "gst_trd"),
    ("Stamp Duty", "stamp_trd"),
    ("Exchange Transaction Charge", "etc_trd"),
    ("SEBI Turnover Charge", "sebi_trd"),
    ("Sell / DP Charges", "sell_chrg_trd"),
    ("IGST", "igst_trd"),
    ("Applicable ETC", "etc_trd_applicable"),
    ("Applicable GST", "gst_trd_applicable"),
    ("Applicable STT", "stt_trd_applicable"),
    ("Net Reconciliation Difference (Signed)", "difference_trd"),
    ("Reconciliation Error (Signed Residual)", "error"),
)

_TRADE_SUMMARY_BREAKDOWN_METRICS: Tuple[Tuple[str, str], ...] = (
    ("Gross Lot Value", "price_lot_trd"),
    ("Net Transaction Amount", "net_amt_trd"),
    ("Total Brokerage", "brok_lot_trd"),
    ("Total Taxes", "tax_trd"),
    ("Total Charges", "chrg_trd"),
)

_DATE_OR_TIMESTAMP_COLS = frozenset({
    "advice_date", "execution_date", "effective_date", "created_at", "updated_at",
})
_PERCENT_COLS = frozenset({
    "div_percent", "div_percent_act", "coa_percent", "annual_return_percent",
})
_UNIT_PRICE_COLS = frozenset({
    "curr_avg_price", "wap_unit_trd", "brok_unit_trd", "rate_eo", "brok_unit_eo",
    "net_rate_eo", "per_share_amt", "issue_price", "target_buy_price",
    "target_sell_price", "face_value", "tick", "old_fv", "new_fv",
})
_MONETARY_COLS = frozenset({
    "total_investment_amt", "sell_amt", "disinvestment_amt", "rpnl_amt",
    "curr_investment_amt", "div_amt", "brok_cont", "etc_cont", "sebi_cont",
    "gst_cont", "stamp_cont", "stt_cont", "igst_cont", "sell_chrg_cont",
    "net_amt_cont", "etc_cont_applicable", "gst_cont_applicable",
    "stt_cont_applicable", "net_amt_cont_applicable", "tax_cont", "chrg_cont",
    "difference_cont", "price_lot_trd", "brok_lot_trd", "etc_trd", "sebi_trd",
    "sell_chrg_trd", "gst_trd", "stamp_trd", "stt_trd", "igst_trd",
    "net_amt_trd", "etc_trd_applicable", "gst_trd_applicable",
    "stt_trd_applicable", "net_amt_trd_applicable", "tax_trd", "chrg_trd",
    "error", "difference_trd", "net_total_eo", "buy_value", "sell_value",
    "pnl_amt", "comp_bt_amt", "comp_bt_amt_applicable", "difference_bt",
    "actu_bt_amt", "div_amount_act", "gross_amt", "tds_amt", "net_amt",
    "allotted_amt", "invested_amt", "refund_amt", "total_invested_amt",
    "transferred_cost", "appetite_amt", "overinvestment_capacity_amt",
})
_INTEGER_QTY_OR_COUNT_COLS = frozenset({
    "buy_qty", "sell_qty", "current_qty", "no_of_div", "no_of_trades",
    "qty_trd", "sold_qty", "qty_eo", "holding_days", "entitled_qty",
    "record_qty", "entitlement_qty", "applied_qty", "allotted_qty",
    "renounced_qty", "held_qty", "newly_allotted_qty", "old_qty",
    "new_allotted_qty", "bonus_qty", "total_held_qty",
})
_INTEGER_ID_OR_FLAG_COLS = frozenset({
    "id", "settle_no", "is_active", "is_etf", "is_backdated", "ratio_old",
    "ratio_new", "ratio_parent", "ratio_child", "ord_no", "trd_no",
})
_CENTERED_CODE_COLS = frozenset({
    "stk_code", "isin", "trade_type_trd", "exchange", "exchange_eo",
    "comp_bt_type", "actu_bt_type", "offer_type", "div_type", "status",
    "fy_label", "source",
})

MAX_EXCEL_ROWS = 1_048_576
MAX_EXCEL_CELL_TEXT = 32_767
# Excel stores numbers as IEEE 754 doubles with 15 significant digits of precision.
MAX_EXCEL_SIGNIFICANT_INT = 999_999_999_999_999
_NUMERIC_REL_TOL = 1e-12
_NUMERIC_ABS_TOL = 1e-12
# Keep the relative tolerance from masking even a small but meaningful currency
# difference at large magnitudes. This cap is far below one paisa/cent.
_MAX_NUMERIC_ABS_DELTA = 1e-9

_HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
_DATA_FONT = Font(name="Calibri", size=11)
_TOTAL_FONT = Font(name="Calibri", size=11, bold=True)
_TOTAL_BORDER = Border(
    top=Side(style="thin", color="404040"),
    bottom=Side(style="double", color="404040"),
)
_TOTAL_FILL = PatternFill(start_color="F2F4F7", end_color="F2F4F7", fill_type="solid")
_LOCKED_CELL = Protection(locked=True)
_MIN_COL_WIDTH = 12
_MAX_COL_WIDTH = 45


@dataclass(frozen=True)
class TableRepresentation:
    """Immutable snapshot of an SQLite table's columns and row values."""

    name: str
    columns: Tuple[str, ...]
    rows: Tuple[Tuple[Any, ...], ...]


def _quote_identifier(identifier: str) -> str:
    """Quote an identifier discovered from SQLite metadata."""
    return '"' + identifier.replace('"', '""') + '"'


def validate_approved_tables(conn: sqlite3.Connection) -> None:
    """Fail clearly unless every allow-listed name resolves to a real table."""
    objects = {name: kind for name, kind in conn.execute(
        "SELECT name, type FROM sqlite_master WHERE name IN (%s)" %
        ",".join("?" for _ in REPRESENTATION_TABLES), REPRESENTATION_TABLES
    )}
    missing = [name for name in REPRESENTATION_TABLES if name not in objects]
    views = [name for name in REPRESENTATION_TABLES if objects.get(name) == "view"]
    wrong = [name for name in REPRESENTATION_TABLES if name in objects and objects[name] != "table"]
    if missing or views or wrong:
        details = []
        if missing:
            details.append("missing tables: " + ", ".join(missing))
        if views:
            details.append("approved names resolve to views: " + ", ".join(views))
        if wrong:
            details.append("approved names are not tables: " + ", ".join(wrong))
        raise ValueError("Invalid representation schema (" + "; ".join(details) + ")")


def discover_ordered_columns(conn: sqlite3.Connection, table_name: str) -> Tuple[str, ...]:
    """Return physical and generated columns in declared order; omit hidden virtual columns."""
    if table_name not in REPRESENTATION_TABLES:
        raise ValueError(f"Unapproved representation table: {table_name!r}")
    rows = conn.execute(f"PRAGMA table_xinfo({_quote_identifier(table_name)})").fetchall()
    # table_xinfo hidden=0 is ordinary, 2/3 are generated; hidden=1 is virtual internals.
    columns = tuple(row[1] for row in rows if row[6] in (0, 2, 3))
    if not columns:
        raise ValueError(f"Approved table {table_name!r} has no exportable columns")
    return columns


def retrieve_table_data(conn: sqlite3.Connection, table_name: str) -> TableRepresentation:
    """Read all exportable columns and rows for an allow-listed SQLite table."""
    if table_name not in REPRESENTATION_TABLES:
        raise ValueError(f"Unapproved representation table: {table_name!r}")
    columns = discover_ordered_columns(conn, table_name)
    projection = ", ".join(_quote_identifier(col) for col in columns)
    rows = tuple(tuple(row) for row in conn.execute(
        f"SELECT {projection} FROM {_quote_identifier(table_name)}"
    ).fetchall())
    return TableRepresentation(table_name, columns, rows)


def materialize_representations(conn: sqlite3.Connection) -> Tuple[TableRepresentation, ...]:
    """Read all approved tables from the caller's active consistent read snapshot."""
    validate_approved_tables(conn)
    return tuple(retrieve_table_data(conn, name) for name in REPRESENTATION_TABLES)


def _is_oversized_excel_integer(value: Any) -> bool:
    """Return True for non-boolean integers exceeding Excel's 15-digit precision."""
    return isinstance(value, int) and not isinstance(value, bool) and abs(value) > MAX_EXCEL_SIGNIFICANT_INT


def _to_excel_cell_value(value: Any) -> Any:
    """Export oversized runtime integers as exact decimal text; keep other values intact."""
    if _is_oversized_excel_integer(value):
        return str(value)
    return value


def _is_date_column(col_name: str) -> bool:
    return col_name.endswith("_dt") or col_name in _DATE_OR_TIMESTAMP_COLS


def _is_identifier_or_flag_column(col_name: str) -> bool:
    return (
        col_name in _INTEGER_ID_OR_FLAG_COLS
        or col_name.startswith("id_")
        or col_name.endswith("_id")
    )


def _column_number_format_and_alignment(col_name: str, sample_value: Any = None) -> Tuple[Optional[str], str]:
    """Determine restrained display number format and horizontal alignment for a column/value."""
    if isinstance(sample_value, str) and sample_value.lstrip("+-").isdigit() and len(sample_value.lstrip("+-")) > 15:
        return "@", "left"
    if col_name in _PERCENT_COLS:
        return '0.00"%"', "right"
    if col_name in _UNIT_PRICE_COLS:
        return "#,##0.00##", "right"
    if col_name in _MONETARY_COLS:
        return "#,##0.00", "right"
    if col_name in _INTEGER_QTY_OR_COUNT_COLS:
        return "#,##0", "right"
    if _is_identifier_or_flag_column(col_name):
        return ("@" if isinstance(sample_value, str) else "0"), ("left" if isinstance(sample_value, str) else "right")
    if _is_date_column(col_name):
        return "@", "center"
    if col_name in _CENTERED_CODE_COLS:
        return None, "center"
    if isinstance(sample_value, bool):
        return None, "center"
    if isinstance(sample_value, int):
        return "#,##0", "right"
    if isinstance(sample_value, float):
        return "#,##0.00##", "right"
    return None, "left"


def _escape_structured_column_name(col_name: str) -> str:
    """Escape special characters inside an Excel Table structured column reference."""
    escaped = col_name
    for ch in ("'", "[", "]", "#", "@"):
        escaped = escaped.replace(ch, "'" + ch)
    return escaped


def _build_total_row_formula(table_name: str, col_name: str, agg_fn: str) -> Tuple[str, str]:
    """Return `(table_column_totals_function, excel_formula)` for a Total Row cell."""
    ref = f"{table_name}[{_escape_structured_column_name(col_name)}]"
    if agg_fn == "sum":
        return "sum", f"=SUBTOTAL(109,{ref})"
    if agg_fn == "count":
        return "count", f"=SUBTOTAL(103,{ref})"
    if agg_fn == "average":
        # Guard empty/filtered tables from #DIV/0! and misleading zero while preserving filter responsiveness.
        return "custom", f'=IF(SUBTOTAL(102,{ref})=0,"",SUBTOTAL(101,{ref}))'
    if agg_fn == "max":
        return "custom", f'=IF(SUBTOTAL(102,{ref})=0,"",SUBTOTAL(104,{ref}))'
    if agg_fn == "min":
        return "custom", f'=IF(SUBTOTAL(102,{ref})=0,"",SUBTOTAL(105,{ref}))'
    raise ValueError(f"Unsupported Total Row aggregate function: {agg_fn!r}")


def _expected_total_row_cells(item: TableRepresentation) -> Tuple[Tuple[Optional[str], Optional[str], Any], ...]:
    """Return per-column `(totalsRowFunction, totalsRowLabel, cell_value)` for `item`."""
    excel_table_name = TABLE_TO_EXCEL_TABLE_NAME[item.name]
    specs = _TOTAL_ROW_SPECS.get(item.name, {})
    result: List[Tuple[Optional[str], Optional[str], Any]] = []
    for idx, col_name in enumerate(item.columns):
        agg_fn = specs.get(col_name)
        if agg_fn is not None:
            tbl_fn, formula = _build_total_row_formula(excel_table_name, col_name, agg_fn)
            result.append((tbl_fn, None, formula))
        elif idx == 0:
            result.append((None, "Total", "Total"))
        else:
            result.append((None, None, None))
    return tuple(result)


def _apply_worksheet_protection(ws) -> None:
    """Lock all populated cells and enable non-password worksheet protection.

    In OOXML `<sheetProtection>`, Boolean permission attributes represent
    *restrictions* (`True` = blocked, `False` = allowed). Selecting cells,
    filtering (`autoFilter=False`), and sorting (`sort=False`) are permitted
    while editing/formatting/structural mutations remain blocked.
    """
    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, min_col=1, max_col=ws.max_column):
        for cell in row:
            cell.protection = _LOCKED_CELL
    ws.protection = SheetProtection(
        sheet=True,
        objects=True,
        scenarios=True,
        formatCells=True,
        formatRows=True,
        formatColumns=True,
        insertColumns=True,
        insertRows=True,
        insertHyperlinks=True,
        deleteColumns=True,
        deleteRows=True,
        selectLockedCells=False,
        selectUnlockedCells=False,
        sort=False,
        autoFilter=False,
        pivotTables=True,
    )


def _next_available_table_id(workbook, exclude_sheets: Iterable[str] = ()) -> int:
    """Return the lowest positive Table id unused on non-excluded worksheets."""
    excluded = {name.casefold() for name in exclude_sheets}
    used = {
        table.id
        for sheet in workbook.worksheets
        if sheet.title.casefold() not in excluded and hasattr(sheet, "tables")
        for table in sheet.tables.values()
        if isinstance(table.id, int)
    }
    candidate = 1
    while candidate in used:
        candidate += 1
    return candidate


def _recreate_sheet(workbook, sheet_name: str):
    """Remove any case-insensitive existing sheet named `sheet_name` and create a fresh one."""
    if sheet_name.casefold() in {name.casefold() for name in workbook.sheetnames}:
        existing_name = next(name for name in workbook.sheetnames if name.casefold() == sheet_name.casefold())
        workbook.remove(workbook[existing_name])
    return workbook.create_sheet(sheet_name)


def _attach_representation_table(
    ws,
    *,
    table_id: int,
    item: TableRepresentation,
    total_row_idx: int,
    last_data_row: int,
    style_name: str,
) -> None:
    """Create and attach the Excel Table object with Total Row and AutoFilter."""
    excel_table_name = TABLE_TO_EXCEL_TABLE_NAME[item.name]
    last_col_letter = get_column_letter(len(item.columns))
    table_ref = f"A1:{last_col_letter}{total_row_idx}"
    autofilter_ref = f"A1:{last_col_letter}{last_data_row}"

    total_specs = _expected_total_row_cells(item)
    table_columns: List[TableColumn] = []
    for col_idx, (col_name, (tbl_fn, tbl_label, cell_val)) in enumerate(zip(item.columns, total_specs), 1):
        table_columns.append(
            TableColumn(
                id=col_idx,
                name=col_name,
                totalsRowFunction=tbl_fn,
                totalsRowLabel=tbl_label,
            )
        )
        t_cell = ws.cell(total_row_idx, col_idx, cell_val)
        t_cell.font = _TOTAL_FONT
        t_cell.fill = _TOTAL_FILL
        t_cell.border = _TOTAL_BORDER
        diff_note = _NET_RECONCILIATION_DIFFERENCE_COLS.get((item.name, col_name))
        if diff_note and tbl_fn == "sum":
            t_cell.comment = Comment(diff_note, "StockMan")
        if tbl_fn == "count":
            t_cell.number_format = "#,##0"
            t_cell.alignment = Alignment(horizontal="right", vertical="center")
        elif tbl_fn is not None:
            fmt, align = _column_number_format_and_alignment(col_name, 0.0)
            if fmt:
                t_cell.number_format = fmt
            t_cell.alignment = Alignment(horizontal=align, vertical="center")
        elif col_idx == 1:
            t_cell.alignment = Alignment(horizontal="left", vertical="center")

    tbl = Table(
        id=table_id,
        displayName=excel_table_name,
        name=excel_table_name,
        ref=table_ref,
        headerRowCount=1,
        totalsRowCount=1,
        totalsRowShown=True,
    )
    tbl.autoFilter = AutoFilter(ref=autofilter_ref)
    tbl.tableColumns = table_columns
    tbl.tableStyleInfo = TableStyleInfo(
        name=style_name,
        showFirstColumn=False,
        showLastColumn=False,
        showRowStripes=False,
        showColumnStripes=False,
    )
    ws.add_table(tbl)


def _format_representation_columns(ws, item: TableRepresentation, total_row_idx: int) -> None:
    """Apply restrained column widths, header formatting, and frozen header row."""
    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 22
    ws.row_dimensions[total_row_idx].height = 20

    for col_idx, col_name in enumerate(item.columns, 1):
        max_len = len(str(col_name)) + 4  # Leave breathing room for filter dropdown arrow.
        for row_idx in range(2, len(item.rows) + 2):
            val = ws.cell(row_idx, col_idx).value
            if val is not None:
                max_len = max(max_len, len(str(val)) + 2)
        col_letter = get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = max(_MIN_COL_WIDTH, min(max_len, _MAX_COL_WIDTH))


def _build_trade_summary_overall_formulas(
    col_name: str,
    col_ref: str,
    row_idx: int,
) -> Tuple[Tuple[int, Any, str], ...]:
    """Build filter-aware Section 1 formulas for `trade_summary` row `row_idx`.

    `SUBTOTAL(102/109/101/104/105, ...)` ignores rows hidden by an AutoFilter.
    When `Count` (`C{row_idx}`) is 0, AVERAGE/MAXIMUM/MINIMUM evaluate to `""`
    (blank) so empty or filtered-out subsets never display a misleading zero.
    For `transactions.error` (a signed calculation residual), SUM and AVERAGE
    are intentionally omitted (`None`) because positive and negative residuals
    cancel; MAXIMUM and MINIMUM still surface individual discrepancies.
    """
    count_ref = f"C{row_idx}"
    if col_name == "error":
        return (
            (3, f"=SUBTOTAL(102,{col_ref})", "#,##0"),
            (4, None, "#,##0.00"),
            (5, None, "#,##0.00"),
            (6, f'=IF({count_ref}=0,"",SUBTOTAL(104,{col_ref}))', "#,##0.00"),
            (7, f'=IF({count_ref}=0,"",SUBTOTAL(105,{col_ref}))', "#,##0.00"),
        )
    return (
        (3, f"=SUBTOTAL(102,{col_ref})", "#,##0"),
        (4, f"=SUBTOTAL(109,{col_ref})", "#,##0.00"),
        (5, f'=IF({count_ref}=0,"",SUBTOTAL(101,{col_ref}))', "#,##0.00"),
        (6, f'=IF({count_ref}=0,"",SUBTOTAL(104,{col_ref}))', "#,##0.00"),
        (7, f'=IF({count_ref}=0,"",SUBTOTAL(105,{col_ref}))', "#,##0.00"),
    )


def _build_trade_summary_breakdown_formulas(
    type_ref: str,
    col_ref: str,
    trade_type: str,
    row_idx: int,
) -> Tuple[Tuple[int, Any, str], ...]:
    """Build filter-responsive BUY/SELL breakdown formulas for `trade_summary`.

    Strategy & Compatibility (Excel 2007+):
    - Conditional functions (`SUMIF`, `COUNTIFS`, `AVERAGEIF`, `MAXIFS`, `MINIFS`)
      ignore Excel AutoFilter row visibility and `_xlfn.MAXIFS`/`_xlfn.MINIFS`
      require Excel 2019+/365.
    - Per-row visibility is evaluated via `SUBTOTAL(103,OFFSET(type_ref,ROW(type_ref)-ROW(INDEX(type_ref,1)),0,1))`,
      yielding 1 for visible non-empty rows and 0 for filtered-out or placeholder
      rows. `ROW(INDEX(type_ref,1))` avoids an O(N) `MIN(ROW(...))` scan.
    - `cond` gates on `(trade_type_trd = trade_type) * ISNUMBER(col_ref) * vis_mask`,
      preserving valid `0` and negative numeric values while excluding blanks/text.
    - `SUM` short-circuits to `0` when `Count=0` (avoiding single-cell empty-table
      `#VALUE!` in `SUMPRODUCT(..., col_ref)` and skipping `OFFSET` when empty).
    - `AVERAGE` computes `D{row_idx}/C{row_idx}` guarded by `C{row_idx}=0 -> ""`,
      reusing `SUM`/`Count` without repeating volatile `OFFSET` evaluations.
    - `MAXIMUM` and `MINIMUM` use legacy CSE `ArrayFormula` `MAX(IF(cond, col_ref))`
      and `MIN(IF(cond, col_ref))` guarded by `C{row_idx}=0 -> ""`. Because `FALSE`
      entries in `IF(cond, col_ref)` are ignored by `MAX`/`MIN`, non-matching rows
      never inject false zeros and genuine zero/negative values are preserved.
      Every function used is core Excel 2007+ with no `_xlfn.` extensions.
    """
    vis_mask = f"SUBTOTAL(103,OFFSET({type_ref},ROW({type_ref})-ROW(INDEX({type_ref},1)),0,1))"
    cond = f'({type_ref}="{trade_type}")*ISNUMBER({col_ref})*{vis_mask}'
    count_cell = f"C{row_idx}"
    sum_cell = f"D{row_idx}"
    return (
        (3, f"=SUMPRODUCT({cond})", "#,##0"),
        (4, f"=IF({count_cell}=0,0,SUMPRODUCT({cond},{col_ref}))", "#,##0.00"),
        (5, f'=IF({count_cell}=0,"",{sum_cell}/{count_cell})', "#,##0.00"),
        (6, ArrayFormula(f"F{row_idx}", f'=IF({count_cell}=0,"",MAX(IF({cond},{col_ref})))'), "#,##0.00"),
        (7, ArrayFormula(f"G{row_idx}", f'=IF({count_cell}=0,"",MIN(IF({cond},{col_ref})))'), "#,##0.00"),
    )


def _create_or_refresh_trade_summary(workbook, transactions_rep: TableRepresentation) -> None:
    """Create or regenerate the protected, formula-driven `trade_summary` worksheet."""
    ws = _recreate_sheet(workbook, TRADE_SUMMARY_SHEET_NAME)
    tbl_name = TABLE_TO_EXCEL_TABLE_NAME["transactions"]
    tx_cols = set(transactions_rep.columns)

    title_fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    section_fill = PatternFill(start_color="2B4C7E", end_color="2B4C7E", fill_type="solid")
    subhdr_fill = PatternFill(start_color="D9E2EC", end_color="D9E2EC", fill_type="solid")
    title_font = Font(name="Calibri", size=12, bold=True, color="FFFFFF")
    note_font = Font(name="Calibri", size=10, italic=True, color="486581")
    section_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    subhdr_font = Font(name="Calibri", size=11, bold=True, color="102A43")
    thin_border = Border(bottom=Side(style="thin", color="BCCCDC"))

    ws.cell(1, 1, "Trade Summary (Source: tbl_transactions)")
    for col_idx in range(1, 8):
        c = ws.cell(1, col_idx)
        c.fill = title_fill
        c.font = title_font
    ws.row_dimensions[1].height = 24

    ws.cell(
        2, 1,
        "All overall and BUY/SELL metrics respond to active filters on tbl_transactions; newly added rows are included automatically.",
    ).font = note_font

    # Section 1: Overall visible transaction metrics (filter-aware).
    ws.cell(3, 1, "Overall Transaction Metrics (Filter-Aware via SUBTOTAL)")
    for col_idx in range(1, 8):
        c = ws.cell(3, col_idx)
        c.fill = section_fill
        c.font = section_font

    headers = ("Metric", "Source Column", "Count", "SUM", "AVERAGE", "MAXIMUM", "MINIMUM")
    for col_idx, text in enumerate(headers, 1):
        c = ws.cell(4, col_idx, text)
        c.fill = subhdr_fill
        c.font = subhdr_font
        c.border = thin_border
        c.alignment = Alignment(horizontal="left" if col_idx <= 2 else "right", vertical="center")
    ws.row_dimensions[4].height = 21

    row_idx = 5
    count_col = (
        "cont_no" if "cont_no" in tx_cols
        else ("id_trd" if "id_trd" in tx_cols else transactions_rep.columns[0])
    )
    count_ref = f"{tbl_name}[{_escape_structured_column_name(count_col)}]"
    ws.cell(row_idx, 1, "Visible Transactions").font = _DATA_FONT
    ws.cell(row_idx, 2, count_col).font = _DATA_FONT
    cnt_cell = ws.cell(row_idx, 3, f"=SUBTOTAL(103,{count_ref})")
    cnt_cell.font = _DATA_FONT
    cnt_cell.number_format = "#,##0"
    cnt_cell.alignment = Alignment(horizontal="right")
    row_idx += 1

    for label, col_name in _TRADE_SUMMARY_OVERALL_METRICS:
        if col_name not in tx_cols:
            continue
        col_ref = f"{tbl_name}[{_escape_structured_column_name(col_name)}]"
        metric_cell = ws.cell(row_idx, 1, label)
        metric_cell.font = _DATA_FONT
        if col_name == "error":
            metric_cell.comment = Comment(
                "Signed calculation residual; SUM and AVERAGE are intentionally omitted so "
                "positive and negative residuals cannot cancel. Use MAXIMUM and MINIMUM to spot discrepancies.",
                "StockMan",
            )
        ws.cell(row_idx, 2, col_name).font = _DATA_FONT
        for col_idx, formula, num_fmt in _build_trade_summary_overall_formulas(col_name, col_ref, row_idx):
            cell = ws.cell(row_idx, col_idx, formula)
            cell.font = _DATA_FONT
            cell.number_format = num_fmt
            cell.alignment = Alignment(horizontal="right")
        row_idx += 1

    # Section 2: Filter-responsive BUY vs SELL breakdown across tbl_transactions.
    if "trade_type_trd" in tx_cols and any(col in tx_cols for _, col in _TRADE_SUMMARY_BREAKDOWN_METRICS):
        row_idx += 1
        ws.cell(row_idx, 1, "Trade Type Breakdown (Filter-Aware BUY vs SELL across tbl_transactions)")
        for col_idx in range(1, 8):
            c = ws.cell(row_idx, col_idx)
            c.fill = section_fill
            c.font = section_font
        row_idx += 1

        breakdown_headers = ("Trade Type & Metric", "Source Column", "Count", "SUM", "AVERAGE", "MAXIMUM", "MINIMUM")
        for col_idx, text in enumerate(breakdown_headers, 1):
            c = ws.cell(row_idx, col_idx, text)
            c.fill = subhdr_fill
            c.font = subhdr_font
            c.border = thin_border
            c.alignment = Alignment(horizontal="left" if col_idx <= 2 else "right", vertical="center")
        ws.row_dimensions[row_idx].height = 21
        row_idx += 1

        type_ref = f"{tbl_name}[{_escape_structured_column_name('trade_type_trd')}]"
        for trade_type in ("BUY", "SELL"):
            for label, col_name in _TRADE_SUMMARY_BREAKDOWN_METRICS:
                if col_name not in tx_cols:
                    continue
                col_ref = f"{tbl_name}[{_escape_structured_column_name(col_name)}]"
                ws.cell(row_idx, 1, f"{trade_type} - {label}").font = _DATA_FONT
                ws.cell(row_idx, 2, col_name).font = _DATA_FONT
                for col_idx, formula, num_fmt in _build_trade_summary_breakdown_formulas(
                    type_ref, col_ref, trade_type, row_idx
                ):
                    cell = ws.cell(row_idx, col_idx, formula)
                    cell.font = _DATA_FONT
                    cell.number_format = num_fmt
                    cell.alignment = Alignment(horizontal="right")
                row_idx += 1

    ws.freeze_panes = "A5"
    widths = {1: 42, 2: 26, 3: 14, 4: 18, 5: 18, 6: 18, 7: 18}
    for col_idx, width in widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    _apply_worksheet_protection(ws)


def create_or_refresh_worksheets(workbook, representations: Iterable[TableRepresentation]) -> None:
    """Create or replace each allow-listed sheet (and `trade_summary`) from SQLite values."""
    items = tuple(representations)
    names = tuple(item.name for item in items)
    if names != REPRESENTATION_TABLES:
        raise ValueError("Representation payload must contain the exact ordered 20-table allow-list")

    next_table_id = _next_available_table_id(workbook, exclude_sheets=REPRESENTATION_SHEET_NAMES)
    transactions_rep: Optional[TableRepresentation] = None

    for item in items:
        if item.name == "transactions":
            transactions_rep = item
        required_rows = len(item.rows) + 2 if item.rows else 3
        if required_rows > MAX_EXCEL_ROWS:
            raise ValueError(
                f"Table {item.name!r} has {len(item.rows)} rows; Excel limit including header and total row is {MAX_EXCEL_ROWS}"
            )
        if any(len(row) != len(item.columns) for row in item.rows):
            raise ValueError(f"Malformed row width in representation table {item.name!r}")

        sheet_name = TABLE_TO_SHEET[item.name]
        style_name, header_hex = SHEET_TABLE_VISUALS[sheet_name]
        ws = _recreate_sheet(workbook, sheet_name)
        header_fill = PatternFill(start_color=header_hex, end_color=header_hex, fill_type="solid")

        for col_idx, col_name in enumerate(item.columns, 1):
            h_cell = ws.cell(1, col_idx, col_name)
            h_cell.font = _HEADER_FONT
            h_cell.fill = header_fill
            _, align = _column_number_format_and_alignment(col_name)
            h_cell.alignment = Alignment(horizontal=align, vertical="center")

        for row_idx, row in enumerate(item.rows, 2):
            for col_idx, (col_name, value) in enumerate(zip(item.columns, row), 1):
                export_value = _to_excel_cell_value(value)
                if isinstance(export_value, str):
                    if len(export_value) > MAX_EXCEL_CELL_TEXT:
                        raise ValueError(
                            f"Text in {item.name!r} row {row_idx} column {col_idx} exceeds Excel's {MAX_EXCEL_CELL_TEXT}-character cell limit"
                        )
                    if ILLEGAL_CHARACTERS_RE.search(export_value):
                        raise ValueError(f"Unsupported control character in {item.name!r} row {row_idx} column {col_idx}")
                cell = ws.cell(row_idx, col_idx, export_value)
                cell.font = _DATA_FONT
                if isinstance(export_value, str):
                    cell.data_type = "s"  # Keep formula-looking database text literal.
                fmt, align = _column_number_format_and_alignment(col_name, export_value)
                if fmt:
                    cell.number_format = fmt
                cell.alignment = Alignment(horizontal=align, vertical="center")

        # Excel requires at least 1 data row between headerRow and totalsRow.
        if not item.rows:
            for col_idx in range(1, len(item.columns) + 1):
                ws.cell(2, col_idx, None)
            last_data_row = 2
            total_row_idx = 3
        else:
            last_data_row = len(item.rows) + 1
            total_row_idx = len(item.rows) + 2

        _attach_representation_table(
            ws,
            table_id=next_table_id,
            item=item,
            total_row_idx=total_row_idx,
            last_data_row=last_data_row,
            style_name=style_name,
        )
        next_table_id += 1
        _format_representation_columns(ws, item, total_row_idx)
        _apply_worksheet_protection(ws)

    assert transactions_rep is not None
    _create_or_refresh_trade_summary(workbook, transactions_rep)


def restore_empty_string_cells(xlsx_path: str, representations: Iterable[TableRepresentation]) -> None:
    """Preserve zero-length SQLite strings as OOXML empty inline strings.

    openpyxl emits an empty inline-string cell without an ``<is>`` value and
    then reads it as ``None``. Adding the empty inline-string payload keeps it
    distinct from SQL NULL without introducing a formula or changing sheets.
    """
    items = tuple(representations)
    empty_cells = {}
    for item in items:
        refs = {
            f"{get_column_letter(col)}1"
            for col, value in enumerate(item.columns, 1) if value == ""
        }
        refs.update(
            f"{get_column_letter(col)}{row}"
            for row, values in enumerate(item.rows, 2)
            for col, value in enumerate(values, 1) if value == ""
        )
        empty_cells[TABLE_TO_SHEET[item.name]] = refs
    empty_cells = {title: refs for title, refs in empty_cells.items() if refs}
    if not empty_cells:
        return

    main_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg_rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    ET.register_namespace("", main_ns)
    ET.register_namespace("r", rel_ns)

    patch_path = None
    try:
        with zipfile.ZipFile(xlsx_path, "r") as source:
            workbook_xml = ET.fromstring(source.read("xl/workbook.xml"))
            rels_xml = ET.fromstring(source.read("xl/_rels/workbook.xml.rels"))
            targets = {
                rel.attrib["Id"]: rel.attrib["Target"]
                for rel in rels_xml.findall(f"{{{pkg_rel_ns}}}Relationship")
            }
            sheet_paths = {}
            for sheet in workbook_xml.findall(f".//{{{main_ns}}}sheet"):
                title = sheet.attrib["name"]
                target = targets[sheet.attrib[f"{{{rel_ns}}}id"]]
                sheet_paths[title] = (
                    target.lstrip("/") if target.startswith("/")
                    else posixpath.normpath(posixpath.join("xl", target))
                )

            sheet_updates = {}
            for title, refs in empty_cells.items():
                member = sheet_paths[title]
                root = ET.fromstring(source.read(member))
                found = set()
                for cell in root.findall(f".//{{{main_ns}}}c"):
                    ref = cell.attrib.get("r")
                    if ref in refs:
                        cell.attrib["t"] = "inlineStr"
                        inline = cell.find(f"{{{main_ns}}}is")
                        if inline is None:
                            inline = ET.SubElement(cell, f"{{{main_ns}}}is")
                        text = inline.find(f"{{{main_ns}}}t")
                        if text is None:
                            text = ET.SubElement(inline, f"{{{main_ns}}}t")
                        text.text = ""
                        found.add(ref)
                if found != refs:
                    raise ValueError(
                        f"Could not locate empty-string cell(s) in worksheet {title!r}: "
                        f"{', '.join(sorted(refs - found))}"
                    )
                sheet_updates[member] = ET.tostring(root, encoding="utf-8", xml_declaration=True)

            fd, patch_path = tempfile.mkstemp(
                prefix=".stockman_xlsx_patch_", suffix=".tmp.xlsx",
                dir=os.path.dirname(os.path.abspath(xlsx_path)),
            )
            os.close(fd)
            with zipfile.ZipFile(patch_path, "w") as target:
                target.comment = source.comment
                for entry in source.infolist():
                    data = sheet_updates[entry.filename] if entry.filename in sheet_updates else source.read(entry.filename)
                    target.writestr(entry, data)
        with zipfile.ZipFile(patch_path, "r") as archive:
            bad_member = archive.testzip()
            if bad_member is not None:
                raise ValueError(f"Corrupt XLSX archive member after empty-string preservation: {bad_member}")
        os.replace(patch_path, xlsx_path)
        patch_path = None
    finally:
        if patch_path and os.path.exists(patch_path):
            try:
                os.remove(patch_path)
            except OSError:
                pass


_DISALLOWED_TRADE_SUMMARY_FUNCTIONS = ("SUMIF(", "COUNTIFS(", "AVERAGEIF(", "MAXIFS(", "MINIFS(")


def _formula_text(value: Any) -> Optional[str]:
    """Return formula string from a plain formula str or ArrayFormula, else None."""
    if isinstance(value, ArrayFormula):
        return value.text
    if isinstance(value, str) and value.startswith("="):
        return value
    return None


def _verify_worksheet_protection(ws, sheet_name: str) -> None:
    """Verify non-password protection allowing select/filter/sort while blocking edits."""
    prot = ws.protection
    if not prot.sheet:
        raise ValueError(f"Worksheet {sheet_name!r} is not protected")
    if prot.password is not None:
        raise ValueError(f"Unexpected password protection on worksheet {sheet_name!r}")
    if prot.autoFilter or prot.sort or prot.selectLockedCells or prot.selectUnlockedCells:
        raise ValueError(f"Unexpected protection restriction flags on worksheet {sheet_name!r}")
    required_restrictions = (
        "objects",
        "scenarios",
        "formatCells",
        "formatRows",
        "formatColumns",
        "insertColumns",
        "insertRows",
        "insertHyperlinks",
        "deleteColumns",
        "deleteRows",
        "pivotTables",
    )
    missing_restrictions = [attr for attr in required_restrictions if not getattr(prot, attr)]
    if missing_restrictions:
        raise ValueError(
            f"Expected protection restriction(s) missing on worksheet {sheet_name!r}: "
            f"{', '.join(missing_restrictions)}"
        )
    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, min_col=1, max_col=ws.max_column):
        for cell in row:
            if not cell.protection.locked:
                raise ValueError(
                    f"Unlocked cell found on protected worksheet {sheet_name!r} at {cell.coordinate}"
                )


def verify_trade_summary(workbook, transactions_rep: TableRepresentation) -> None:
    """Verify the `trade_summary` worksheet structure, formulas, and protection."""
    if TRADE_SUMMARY_SHEET_NAME not in workbook.sheetnames:
        raise ValueError(f"Missing required summary worksheet {TRADE_SUMMARY_SHEET_NAME!r}")
    ws = workbook[TRADE_SUMMARY_SHEET_NAME]
    if ws.max_row < 5 or ws.cell(1, 1).value != "Trade Summary (Source: tbl_transactions)":
        raise ValueError(f"Unexpected header structure in {TRADE_SUMMARY_SHEET_NAME!r}")
    if getattr(workbook, "read_only", False):
        return

    _verify_worksheet_protection(ws, TRADE_SUMMARY_SHEET_NAME)
    if ws.freeze_panes != "A5":
        raise ValueError(f"Unexpected freeze_panes on {TRADE_SUMMARY_SHEET_NAME!r}: {ws.freeze_panes!r}")

    tbl_name = TABLE_TO_EXCEL_TABLE_NAME["transactions"]
    tx_cols = set(transactions_rep.columns)
    type_ref = f"{tbl_name}[{_escape_structured_column_name('trade_type_trd')}]"

    # Reject non-filter-responsive legacy conditional functions anywhere in trade_summary.
    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, min_col=1, max_col=ws.max_column):
        for cell in row:
            f_text = _formula_text(cell.value)
            if f_text is not None:
                upper_f = f_text.upper()
                for forbidden in _DISALLOWED_TRADE_SUMMARY_FUNCTIONS:
                    if forbidden in upper_f:
                        raise ValueError(
                            f"Non-filter-responsive or incompatible function {forbidden.rstrip('(')!r} "
                            f"found in {TRADE_SUMMARY_SHEET_NAME!r} at {cell.coordinate}: {f_text!r}"
                        )

    rows_by_label = {
        ws.cell(r, 1).value: r
        for r in range(5, ws.max_row + 1)
        if ws.cell(r, 1).value is not None
    }
    if "Visible Transactions" not in rows_by_label:
        raise ValueError(f"Missing 'Visible Transactions' row in {TRADE_SUMMARY_SHEET_NAME!r}")
    vis_row = rows_by_label["Visible Transactions"]
    vis_formula = _formula_text(ws.cell(vis_row, 3).value)
    if not (vis_formula and vis_formula.startswith("=SUBTOTAL(103,") and f"{tbl_name}[" in vis_formula):
        raise ValueError(
            f"Unexpected 'Visible Transactions' formula in {TRADE_SUMMARY_SHEET_NAME!r}: "
            f"{ws.cell(vis_row, 3).value!r}"
        )

    for label, col_name in _TRADE_SUMMARY_OVERALL_METRICS:
        if col_name not in tx_cols:
            continue
        if label not in rows_by_label:
            raise ValueError(f"Missing expected overall metric {label!r} in {TRADE_SUMMARY_SHEET_NAME!r}")
        r_idx = rows_by_label[label]
        if ws.cell(r_idx, 2).value != col_name:
            raise ValueError(f"Source column mismatch for {label!r} in {TRADE_SUMMARY_SHEET_NAME!r}")
        col_ref = f"{tbl_name}[{_escape_structured_column_name(col_name)}]"
        for c_idx, expected_val, _ in _build_trade_summary_overall_formulas(col_name, col_ref, r_idx):
            actual_val = ws.cell(r_idx, c_idx).value
            if actual_val != expected_val:
                raise ValueError(
                    f"Formula mismatch in {TRADE_SUMMARY_SHEET_NAME!r} at row {r_idx} col {c_idx}: "
                    f"expected {expected_val!r}, got {actual_val!r}"
                )

    if "trade_type_trd" in tx_cols and any(col in tx_cols for _, col in _TRADE_SUMMARY_BREAKDOWN_METRICS):
        for trade_type in ("BUY", "SELL"):
            for label, col_name in _TRADE_SUMMARY_BREAKDOWN_METRICS:
                if col_name not in tx_cols:
                    continue
                full_label = f"{trade_type} - {label}"
                if full_label not in rows_by_label:
                    raise ValueError(
                        f"Missing expected breakdown metric {full_label!r} in {TRADE_SUMMARY_SHEET_NAME!r}"
                    )
                r_idx = rows_by_label[full_label]
                if ws.cell(r_idx, 2).value != col_name:
                    raise ValueError(f"Source column mismatch for {full_label!r} in {TRADE_SUMMARY_SHEET_NAME!r}")
                col_ref = f"{tbl_name}[{_escape_structured_column_name(col_name)}]"
                for c_idx, expected_val, _ in _build_trade_summary_breakdown_formulas(
                    type_ref, col_ref, trade_type, r_idx
                ):
                    actual_val = ws.cell(r_idx, c_idx).value
                    if isinstance(expected_val, ArrayFormula):
                        if not isinstance(actual_val, ArrayFormula) or (
                            actual_val.ref != expected_val.ref or actual_val.text != expected_val.text
                        ):
                            raise ValueError(
                                f"ArrayFormula mismatch in {TRADE_SUMMARY_SHEET_NAME!r} at row {r_idx} col {c_idx}: "
                                f"expected ({expected_val.ref!r}, {expected_val.text!r}), got {actual_val!r}"
                            )
                    elif actual_val != expected_val:
                        raise ValueError(
                            f"Breakdown formula mismatch in {TRADE_SUMMARY_SHEET_NAME!r} at row {r_idx} col {c_idx}: "
                            f"expected {expected_val!r}, got {actual_val!r}"
                        )


def verify_worksheets(workbook, representations: Iterable[TableRepresentation]) -> None:
    """Verify SQLite representation values, Excel Tables, Total Rows, protection, and `trade_summary`."""
    items = tuple(representations)
    if tuple(item.name for item in items) != REPRESENTATION_TABLES:
        raise ValueError("Expected exact ordered representation allow-list")
    is_read_only = bool(getattr(workbook, "read_only", False))
    transactions_rep: Optional[TableRepresentation] = None

    for item in items:
        if item.name == "transactions":
            transactions_rep = item
        sheet_name = TABLE_TO_SHEET[item.name]
        if sheet_name not in workbook.sheetnames:
            raise ValueError(f"Missing representation worksheet {sheet_name!r} for table {item.name!r}")
        ws = workbook[sheet_name]
        expected_max_row = len(item.rows) + 2 if item.rows else 3
        if ws.max_row != expected_max_row or ws.max_column != len(item.columns):
            raise ValueError(f"Unexpected dimensions in representation worksheet {sheet_name!r}")
        num_cols = len(item.columns)
        data_max_row = len(item.rows) + 1 if item.rows else 2
        row_iter = ws.iter_rows(
            min_row=1,
            max_row=data_max_row,
            min_col=1,
            max_col=num_cols,
            values_only=False,
        )
        header_row = next(row_iter, None)
        if header_row is None or tuple(cell.value for cell in header_row) != item.columns:
            raise ValueError(f"Column headers mismatch in representation worksheet {sheet_name!r}")

        if item.rows:
            for row_idx, expected in enumerate(item.rows, 2):
                row_cells = next(row_iter, None)
                if row_cells is None:
                    raise ValueError(
                        f"Missing row {row_idx} in representation worksheet {sheet_name!r}"
                    )
                if any(cell.data_type == "f" for cell in row_cells):
                    raise ValueError(
                        f"Formula found in representation worksheet {sheet_name!r} row {row_idx}"
                    )
                actual = tuple(cell.value for cell in row_cells)
                if not all(_cell_values_match(want, got) for want, got in zip(expected, actual)):
                    raise ValueError(
                        f"Data mismatch in representation worksheet {sheet_name!r} row {row_idx}: "
                        f"expected {expected!r}, got {actual!r}"
                    )
        else:
            placeholder_row = next(row_iter, None)
            placeholder_vals = (
                tuple(cell.value for cell in placeholder_row)
                if placeholder_row is not None
                else ()
            )
            if any(val is not None for val in placeholder_vals):
                raise ValueError(
                    f"Empty representation worksheet {sheet_name!r} has non-null placeholder row 2: {placeholder_vals!r}"
                )

        if not is_read_only:
            expected_table_name = TABLE_TO_EXCEL_TABLE_NAME[item.name]
            if len(ws.tables) != 1 or expected_table_name not in ws.tables:
                raise ValueError(
                    f"Expected single Excel Table {expected_table_name!r} on worksheet {sheet_name!r}, "
                    f"found {list(ws.tables.keys())!r}"
                )
            tbl = ws.tables[expected_table_name]
            last_col = get_column_letter(len(item.columns))
            expected_ref = f"A1:{last_col}{expected_max_row}"
            if tbl.ref != expected_ref:
                raise ValueError(
                    f"Table {expected_table_name!r} ref mismatch on {sheet_name!r}: "
                    f"expected {expected_ref!r}, got {tbl.ref!r}"
                )
            if tbl.totalsRowCount != 1 or not tbl.totalsRowShown:
                raise ValueError(f"Total Row not enabled on Excel Table {expected_table_name!r}")
            expected_autofilter_ref = f"A1:{last_col}{expected_max_row - 1}"
            if tbl.autoFilter is None or tbl.autoFilter.ref != expected_autofilter_ref:
                raise ValueError(
                    f"AutoFilter missing or range mismatch on Excel Table {expected_table_name!r}: "
                    f"expected {expected_autofilter_ref!r}, got {getattr(tbl.autoFilter, 'ref', None)!r}"
                )
            if tbl.tableStyleInfo is None or tbl.tableStyleInfo.showRowStripes or tbl.tableStyleInfo.showColumnStripes:
                raise ValueError(f"Invalid or banded TableStyleInfo on Excel Table {expected_table_name!r}")
            if tuple(tbl.column_names) != item.columns:
                raise ValueError(f"Table column headers mismatch on Excel Table {expected_table_name!r}")

            expected_totals = _expected_total_row_cells(item)
            for col_idx, (exp_fn, exp_label, exp_val) in enumerate(expected_totals, 1):
                t_col = tbl.tableColumns[col_idx - 1]
                if t_col.totalsRowFunction != exp_fn or t_col.totalsRowLabel != exp_label:
                    raise ValueError(
                        f"TableColumn Total Row config mismatch on {sheet_name!r} col {col_idx}"
                    )
                actual_total_val = ws.cell(expected_max_row, col_idx).value
                if actual_total_val != exp_val:
                    raise ValueError(
                        f"Total Row cell mismatch on {sheet_name!r} row {expected_max_row} col {col_idx}: "
                        f"expected {exp_val!r}, got {actual_total_val!r}"
                    )

            _verify_worksheet_protection(ws, sheet_name)
            if ws.freeze_panes != "A2":
                raise ValueError(f"Header freeze_panes missing on worksheet {sheet_name!r}")

    assert transactions_rep is not None
    verify_trade_summary(workbook, transactions_rep)


def _cell_values_match(expected: Any, actual: Any) -> bool:
    """Compare SQLite and reloaded XLSX cell values without hiding type changes."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(expected) is bool and type(actual) is bool and expected is actual
    if expected is None or actual is None:
        return expected is None and actual is None
    if _is_oversized_excel_integer(expected):
        return type(actual) is str and actual == str(expected)

    expected_numeric = isinstance(expected, (int, float))
    actual_numeric = isinstance(actual, (int, float))
    if expected_numeric or actual_numeric:
        if not (expected_numeric and actual_numeric):
            return False
        if isinstance(expected, int) and isinstance(actual, int):
            return expected == actual
        if isinstance(expected, int) and isinstance(actual, float):
            # An SQLite integer must remain exactly integral and unchanged.
            return math.isfinite(actual) and actual.is_integer() and int(actual) == expected

        expected_float = float(expected)
        actual_float = float(actual)
        if not (math.isfinite(expected_float) and math.isfinite(actual_float)):
            return expected_float == actual_float
        difference = abs(expected_float - actual_float)
        return (
            difference <= _MAX_NUMERIC_ABS_DELTA
            and math.isclose(
                expected_float,
                actual_float,
                rel_tol=_NUMERIC_REL_TOL,
                abs_tol=_NUMERIC_ABS_TOL,
            )
        )

    return type(expected) is type(actual) and expected == actual
