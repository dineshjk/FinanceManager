# -*- coding: utf-8 -*-
# StockMan/portfolio_workbook.py

"""
Portfolio Workbook Construction & Structural Validation Helpers.

This module builds the `Portfolio` and `Advice_Log` worksheets in memory,
preserves unrelated user sheets when updating existing workbooks, locates
and classifies parameter cells safely, and verifies saved temporary workbooks.

Key Functions:
    • `build_portfolio_workbook(...)`: Creates the `Portfolio` and `Advice_Log` workbook.
    • `preserve_additional_sheets(...)`: Retains unmanaged sheets while replacing managed ones.
    • `verify_temp_workbook(...)`: Validates sheet structure and row counts on temp workbooks.
    • `locate_portfolio_parameter_cells(...)`: Resolves cash and appetite parameter cell coords.
    • `verify_cash_temp_workbook(...)`: Verifies saved cash and appetite cell values.
"""

import math
import logging
import re
import os
import zipfile
from copy import copy, deepcopy
from typing import Any, List, Optional, Tuple

import openpyxl
from openpyxl.cell.cell import MergedCell
from openpyxl.styles import Alignment, Font, PatternFill

from StockMan.export_errors import WorkbookConstructionError

logger = logging.getLogger("StockMan.DriveSync")

_PORTFOLIO_COLUMNS = [
    "id_stk", "stk_code", "isin", "company_name", "curr_avg_price",
    "current_qty", "curr_investment_amt", "CMP", "Unrealized_PnL_Amount",
    "Unrealized_PnL_Percentage",
]
_ADVICE_LOG_HEADERS = ["Date of Advice", "The Advice Given", "Execution Status", "Execution Date", "Notes"]
_CASH_LABELS = frozenset({"cash available for investment", "cash available"})
_APPETITE_LABELS = frozenset({"current appetite"})
_PORTFOLIO_HEADER_PREFIX = ("id_stk", "stk_code", "isin", "company_name")
_CURRENCY_TEXT_RE = re.compile(
    r"^\s*(?:(?P<sign1>[+-])\s*)?(?:(?:₹|\$|INR|USD)\s*)?(?:(?P<sign2>[+-])\s*)?(?P<num>(?:\d+(?:,\d+)*)(?:\.\d+)?|\.\d+)\s*$",
    re.IGNORECASE,
)


def build_portfolio_workbook(
    *,
    current_appetite: float,
    cash_available: float,
    portfolio_df: "pd.DataFrame",
    advice_rows: List[Tuple[Any, ...]],
    portfolio_columns: List[str] = _PORTFOLIO_COLUMNS,
    advice_log_headers: List[str] = _ADVICE_LOG_HEADERS,
) -> openpyxl.Workbook:
    """Build the in-memory `openpyxl.Workbook` containing Portfolio & Advice_Log."""
    wb = openpyxl.Workbook()
    try:
        ws = wb.active
        ws.title = "Portfolio"

        # Row 1: Current Appetite
        ws.cell(row=1, column=1, value="Current Appetite")
        cell_app = ws.cell(row=1, column=2, value=float(current_appetite))
        cell_app.number_format = "#,##0.00"

        # Row 2: Cash Available
        ws.cell(row=2, column=1, value="Cash Available for Investment")
        cell_cash = ws.cell(row=2, column=2, value=float(cash_available))
        cell_cash.number_format = "#,##0.00"

        # Row 3: Headers
        header_fill = PatternFill(
            start_color="1E3A5F", end_color="1E3A5F", fill_type="solid"
        )
        header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")

        for col_idx, h in enumerate(portfolio_columns, 1):
            c = ws.cell(row=3, column=col_idx, value=h)
            c.fill = header_fill
            c.font = header_font
            c.alignment = Alignment(
                horizontal="center" if col_idx in (1, 6) else "left"
            )

        # Populate Row 4+: Stock records from DataFrame
        for row_offset, record in enumerate(
            portfolio_df.itertuples(index=False), start=4
        ):
            for col_idx, val in enumerate(record, 1):
                cell = ws.cell(row=row_offset, column=col_idx, value=val)
                if col_idx in (5, 7, 8, 9, 10):
                    cell.number_format = "#,##0.00"
                elif col_idx == 6:
                    cell.number_format = "#,##0"

        ws_advice = wb.create_sheet(title="Advice_Log")
        for col_idx, h in enumerate(advice_log_headers, 1):
            c = ws_advice.cell(row=1, column=col_idx, value=h)
            c.fill = header_fill
            c.font = header_font
            c.alignment = Alignment(
                horizontal="center" if col_idx in (1, 3, 4) else "left"
            )

        for row_offset, record in enumerate(advice_rows, start=2):
            for col_idx, val in enumerate(record, 1):
                cell = ws_advice.cell(row=row_offset, column=col_idx, value=val)
                if col_idx in (1, 3, 4):
                    cell.alignment = Alignment(horizontal="center")
                else:
                    cell.alignment = Alignment(horizontal="left")

        # Auto-adjust column widths for Portfolio sheet
        for col in ws.columns:
            max_len = max(len(str(cell.value or "")) for cell in col)
            col_letter = openpyxl.utils.get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = max(max_len + 3, 12)

        # Auto-adjust column widths for Advice_Log sheet
        for col in ws_advice.columns:
            max_len = max(len(str(cell.value or "")) for cell in col)
            col_letter = openpyxl.utils.get_column_letter(col[0].column)
            ws_advice.column_dimensions[col_letter].width = max(max_len + 3, 14)

        return wb
    except Exception:
        try:
            wb.close()
        except Exception:
            pass
        raise


class UnsupportedWorkbookFeatureError(WorkbookConstructionError):
    """The source workbook contains features that cannot be safely retained."""


_UNSUPPORTED_XLSX_PARTS = (
    "xl/pivotTables/",
    "xl/pivotCache/",
    "xl/slicers/",
    "xl/timelines/",
    "xl/activeX/",
    "xl/ctrlProps/",
    "xl/embeddings/",
    "xl/externalLinks/",
    "xl/threadedComments/",
    "xl/persons/",
    "xl/richData/",
    "xl/webExtensions/",
    "xl/queryTables/",
    "xl/diagrams/",
    "xl/ink/",
    "xl/connections.xml",
    "xl/metadata.xml",
    "xl/model/",
    "customXml/",
    "customUI/",
    "_xmlsignatures/",
)
_KNOWN_PRESERVABLE_XLSX_PART = re.compile(
    r"^(?:"
    r"\[Content_Types\]\.xml|_rels/\.rels|"
    r"docProps/(?:app|core|custom)\.xml|"
    r"xl/(?:workbook\.xml|styles\.xml|sharedStrings\.xml|"
    r"_rels/workbook\.xml\.rels|theme/theme\d+\.xml|"
    r"worksheets/sheet\d+\.xml|worksheets/_rels/sheet\d+\.xml\.rels|"
    r"drawings/drawing\d+\.xml|drawings/_rels/drawing\d+\.xml\.rels|"
    r"drawings/commentsDrawing\d+\.vml|comments/comment\d+\.xml|"
    r"tables/table\d+\.xml|charts/chart\d+\.xml|"
    r"charts/_rels/chart\d+\.xml\.rels)"
    r")$"
)
_KNOWN_ROOT_XLSX_PARTS = frozenset(
    {"[Content_Types].xml", "_rels/.rels", "docProps/app.xml", "docProps/core.xml", "docProps/custom.xml"}
)


def _unsupported_workbook_features(path: str, workbook: openpyxl.Workbook) -> List[str]:
    """Find package features openpyxl cannot guarantee to round-trip."""
    unsupported = []
    try:
        with zipfile.ZipFile(path, "r") as archive:
            names = archive.namelist()
            unknown_parts = [
                name for name in names
                if not name.endswith("/")
                and name not in _KNOWN_ROOT_XLSX_PARTS
                and not _KNOWN_PRESERVABLE_XLSX_PART.fullmatch(name)
            ]
            if unknown_parts:
                unsupported.append(
                    "unrecognized OOXML package parts: " + ", ".join(sorted(unknown_parts))
                )
            for marker in _UNSUPPORTED_XLSX_PARTS:
                if any(name.startswith(marker) for name in names):
                    unsupported.append(marker.rstrip("/"))
            for name in names:
                if not name.endswith(".xml"):
                    continue
                raw = archive.read(name)
                if b"<extLst" in raw or b":extLst" in raw:
                    unsupported.append("extension-list feature")
                    break
            for name in names:
                if name.startswith("xl/drawings/drawing") and name.endswith(".xml"):
                    raw = archive.read(name)
                    if b"<xdr:sp>" in raw or b":sp>" in raw:
                        unsupported.append("drawing shapes")
                    if b"<xdr:pic>" in raw or b":pic>" in raw:
                        unsupported.append("embedded images")
    except (OSError, zipfile.BadZipFile) as exc:
        raise UnsupportedWorkbookFeatureError(
            f"Cannot safely inspect workbook package '{path}': {exc}"
        ) from exc

    if getattr(workbook, "vba_archive", None) is not None:
        unsupported.append("VBA project")
    for sheet in workbook.worksheets:
        if getattr(sheet, "_pivots", None):
            unsupported.append(f"pivot table on worksheet '{sheet.title}'")
        if getattr(sheet, "_images", None):
            unsupported.append(f"image on worksheet '{sheet.title}'")
    return sorted(set(unsupported))


def _copy_cell(source_cell, target_cell) -> None:
    """Copy cell payload and style components into another workbook's registry."""
    target_cell.value = source_cell.value
    if source_cell.has_style:
        target_cell.font = copy(source_cell.font)
        target_cell.fill = copy(source_cell.fill)
        target_cell.border = copy(source_cell.border)
        target_cell.alignment = copy(source_cell.alignment)
        target_cell.protection = copy(source_cell.protection)
        target_cell.number_format = source_cell.number_format
    if source_cell.hyperlink:
        target_cell._hyperlink = copy(source_cell.hyperlink)
    if source_cell.comment:
        target_cell.comment = copy(source_cell.comment)


def _copy_worksheet_contents(source, target, destination_wb) -> None:
    """Copy a freshly generated managed worksheet into a base workbook."""
    for differential_style in source.parent._differential_styles.styles:
        destination_wb._differential_styles.add(copy(differential_style))
    for source_cell in source._cells.values():
        _copy_cell(source_cell, target.cell(source_cell.row, source_cell.column))
    for key, dim in source.column_dimensions.items():
        target.column_dimensions[key] = copy(dim)
    for key, dim in source.row_dimensions.items():
        target.row_dimensions[key] = copy(dim)
    for merged_range in source.merged_cells.ranges:
        target.merge_cells(str(merged_range))
    used_table_ids = {
        t.id
        for sheet in destination_wb.worksheets
        if hasattr(sheet, "tables")
        for t in sheet.tables.values()
        if isinstance(t.id, int)
    }
    for table in source.tables.values():
        table_copy = deepcopy(table)
        if not isinstance(table_copy.id, int) or table_copy.id in used_table_ids:
            next_id = 1
            while next_id in used_table_ids:
                next_id += 1
            table_copy.id = next_id
        used_table_ids.add(table_copy.id)
        target.add_table(table_copy)
    target.data_validations = deepcopy(source.data_validations)
    for conditional_range, rules in source.conditional_formatting._cf_rules.items():
        for rule in rules:
            target.conditional_formatting.add(str(conditional_range.sqref), deepcopy(rule))
    for chart in source._charts:
        target.add_chart(deepcopy(chart), deepcopy(chart.anchor))
    target.auto_filter = copy(source.auto_filter)
    target.freeze_panes = source.freeze_panes
    target.sheet_format = copy(source.sheet_format)
    target.sheet_properties = copy(source.sheet_properties)
    target.sheet_view.showGridLines = source.sheet_view.showGridLines
    target.sheet_view.showRowColHeaders = source.sheet_view.showRowColHeaders
    target.sheet_view.showRuler = source.sheet_view.showRuler
    target.sheet_view.showWhiteSpace = source.sheet_view.showWhiteSpace
    target.sheet_view.zoomScale = source.sheet_view.zoomScale
    target.sheet_view.zoomScaleNormal = source.sheet_view.zoomScaleNormal
    target.sheet_view.zoomScalePageLayoutView = source.sheet_view.zoomScalePageLayoutView
    target.sheet_view.view = source.sheet_view.view
    target.sheet_view.topLeftCell = source.sheet_view.topLeftCell
    target.sheet_view.selection = deepcopy(source.sheet_view.selection)
    target.sheet_state = source.sheet_state
    target.page_margins = copy(source.page_margins)
    target.page_setup = copy(source.page_setup)
    target.print_options = copy(source.print_options)
    target.row_breaks = copy(source.row_breaks)
    target.col_breaks = copy(source.col_breaks)
    target.protection = copy(source.protection)


def preserve_additional_sheets(
    existing_path: str,
    generated_wb: openpyxl.Workbook,
    *,
    managed_sheets: Tuple[str, ...] = ("Portfolio", "Advice_Log"),
) -> None:
    """Use the existing workbook as the base, replacing only managed sheets.

    Unrelated worksheets stay as the loaded worksheet objects, in their original
    order, with workbook-level properties and defined names owned by the base
    workbook. The passed workbook is updated in place for the existing export
    caller. Unsupported package features are refused before canonical replacement.
    """
    if not existing_path or not os.path.isfile(existing_path):
        return
    base_wb = openpyxl.load_workbook(existing_path, data_only=False)
    try:
        unsupported = _unsupported_workbook_features(existing_path, base_wb)
        if unsupported:
            raise UnsupportedWorkbookFeatureError(
                "Refusing workbook export because these existing workbook features "
                f"cannot be safely preserved: {', '.join(unsupported)}"
            )

        managed = tuple(managed_sheets)
        generated_sheets = {sheet.title: sheet for sheet in generated_wb.worksheets}
        if any(title not in generated_sheets for title in managed):
            raise WorkbookConstructionError("Generated workbook is missing a managed worksheet")

        original_order = list(base_wb._sheets)
        original_active = base_wb.active
        original_positions = {}
        for title in managed:
            existing = next((sheet for sheet in original_order if sheet.title == title), None)
            if existing is not None and not isinstance(existing, openpyxl.worksheet.worksheet.Worksheet):
                raise UnsupportedWorkbookFeatureError(
                    f"Refusing replacement because managed sheet '{title}' is not a worksheet"
                )
            if existing is not None:
                original_positions[title] = original_order.index(existing)
                base_wb.remove(existing)

        replacements = {}
        for title in managed:
            source = generated_sheets[title]
            target = base_wb.create_sheet(title)
            _copy_worksheet_contents(source, target, base_wb)
            replacements[title] = target

        # Rebuild the ordering from original objects; append only previously absent managed sheets.
        ordered = []
        for old_sheet in original_order:
            if old_sheet.title in managed:
                ordered.append(replacements[old_sheet.title])
            else:
                ordered.append(old_sheet)
        for title in managed:
            if title not in original_positions:
                ordered.append(replacements[title])
        base_wb._sheets = ordered

        active_sheet = original_active
        if active_sheet is not None and active_sheet.title in managed:
            active_sheet = replacements[active_sheet.title]
        if active_sheet in ordered:
            base_wb.active = ordered.index(active_sheet)

        # Preserve the caller's Workbook object while adopting the loaded base state.
        base_state = dict(base_wb.__dict__)
        generated_wb.__dict__.clear()
        generated_wb.__dict__.update(base_state)
        for sheet in generated_wb._sheets:
            sheet._parent = generated_wb
    except Exception:
        base_wb.close()
        raise


def verify_temp_workbook(
    tmp_path: str,
    *,
    expected_portfolio_rows: int,
    expected_advice_rows: int,
    portfolio_columns: List[str] = _PORTFOLIO_COLUMNS,
    advice_log_headers: List[str] = _ADVICE_LOG_HEADERS,
    representations=(),
) -> None:
    """Reopen a saved temporary workbook and verify sheets, headers, and row counts."""
    wb_check = None
    try:
        wb_check = openpyxl.load_workbook(tmp_path, read_only=True, data_only=True)
        if "Portfolio" not in wb_check.sheetnames or "Advice_Log" not in wb_check.sheetnames:
            raise ValueError(
                f"Expected sheets 'Portfolio' and 'Advice_Log'; found {wb_check.sheetnames!r}"
            )

        ws_p = wb_check["Portfolio"]
        p_rows = list(ws_p.iter_rows(min_row=1, max_row=3, max_col=len(portfolio_columns), values_only=True))
        if len(p_rows) < 3:
            raise ValueError("Portfolio sheet header block is incomplete.")
        if p_rows[0][0] != "Current Appetite":
            raise ValueError(f"Unexpected Portfolio Row 1 label: {p_rows[0][0]!r}")
        if p_rows[1][0] != "Cash Available for Investment":
            raise ValueError(f"Unexpected Portfolio Row 2 label: {p_rows[1][0]!r}")
        if tuple(p_rows[2]) != tuple(portfolio_columns):
            raise ValueError(f"Unexpected Portfolio Row 3 headers: {p_rows[2]!r}")

        actual_p_rows = sum(1 for _ in ws_p.iter_rows(min_row=4, max_col=1, values_only=True))
        if actual_p_rows != expected_portfolio_rows:
            raise ValueError(
                f"Portfolio row count mismatch: expected {expected_portfolio_rows}, got {actual_p_rows}"
            )

        ws_a = wb_check["Advice_Log"]
        a_header_rows = list(
            ws_a.iter_rows(min_row=1, max_row=1, max_col=len(advice_log_headers), values_only=True)
        )
        if not a_header_rows or tuple(a_header_rows[0]) != tuple(advice_log_headers):
            raise ValueError(f"Unexpected Advice_Log headers: {a_header_rows!r}")

        actual_a_rows = sum(1 for _ in ws_a.iter_rows(min_row=2, max_col=1, values_only=True))
        if actual_a_rows != expected_advice_rows:
            raise ValueError(
                f"Advice_Log row count mismatch: expected {expected_advice_rows}, got {actual_a_rows}"
            )

        if representations:
            from StockMan.representation_workbook import verify_worksheets
            verify_worksheets(wb_check, representations)
            wb_check.close()
            wb_check = None
            wb_meta = openpyxl.load_workbook(tmp_path, read_only=False, data_only=False)
            try:
                verify_worksheets(wb_meta, representations)
            finally:
                wb_meta.close()

    finally:
        if wb_check is not None:
            try:
                wb_check.close()
            except Exception:
                pass


def normalize_label(val: Any) -> str:
    """Normalize a candidate workbook label for strict exact matching."""
    if not isinstance(val, str):
        return ""
    normalized = " ".join(val.strip().lower().split())
    if normalized.endswith(":"):
        normalized = normalized[:-1].strip()
    return normalized


def is_coord_merged(ws: Any, row: int, col: int) -> bool:
    """Return True if `(row, col)` falls inside any merged cell range or is a MergedCell."""
    try:
        for mr in ws.merged_cells.ranges:
            if mr.min_row <= row <= mr.max_row and mr.min_col <= col <= mr.max_col:
                return True
    except Exception:
        pass
    if row <= ws.max_row and col <= ws.max_column:
        if isinstance(ws.cell(row=row, column=col), MergedCell):
            return True
    return False


def classify_value_cell(ws: Any, row: int, col: int, *, is_coord_merged=is_coord_merged) -> str:
    """Classify a candidate parameter value cell structurally without leaking values."""
    if is_coord_merged(ws, row, col):
        return "merged"
    if row > ws.max_row or col > ws.max_column:
        return "empty"
    val = ws.cell(row=row, column=col).value
    if val is None:
        return "empty"
    if isinstance(val, bool):
        return "non_numeric_or_invalid"
    if isinstance(val, (int, float)):
        return "numeric" if math.isfinite(float(val)) else "non_numeric_or_invalid"
    if isinstance(val, str):
        stripped = val.strip()
        if stripped.startswith("="):
            return "formula"
        match = _CURRENCY_TEXT_RE.match(val)
        if match:
            if match.group("sign1") and match.group("sign2"):
                return "non_numeric_or_invalid"
            num_str = match.group("num").replace(",", "")
            try:
                parsed = float(num_str)
            except (ValueError, OverflowError):
                return "non_numeric_or_invalid"
            if math.isfinite(parsed):
                return "currency_text"
        return "non_numeric_or_invalid"
    return "non_numeric_or_invalid"


def format_cell_coord(row: int, col: int) -> str:
    """Return Excel A1-style coordinate for `(row, col)`."""
    return f"{openpyxl.utils.get_column_letter(col)}{row}"


def locate_portfolio_parameter_cells(
    ws: Any,
    *,
    require_appetite: bool,
    workbook_path: str = "<workbook>",
    cash_labels=_CASH_LABELS, appetite_labels=_APPETITE_LABELS,
    portfolio_header_prefix=_PORTFOLIO_HEADER_PREFIX, normalize_label=normalize_label,
    is_coord_merged=is_coord_merged, classify_value_cell=classify_value_cell,
    format_cell_coord=format_cell_coord, error_type=WorkbookConstructionError, log=logger,
) -> Tuple[Tuple[int, int], Optional[Tuple[int, int]]]:
    """
    Locate unambiguous cash (and optional appetite) target value coordinates on `Portfolio`.

    Scans strictly above `_PORTFOLIO_COLUMNS` (when present) and rejects missing,
    duplicate, formula-containing, merged, non-numeric, or dual-B/C layouts with
    PII-free structural diagnostics.
    """
    header_row: Optional[int] = None
    if ws.max_column >= len(portfolio_header_prefix):
        for r in range(1, min(ws.max_row, 25) + 1):
            row_prefix = tuple(
                ws.cell(row=r, column=c).value.strip().lower()
                if isinstance(ws.cell(row=r, column=c).value, str)
                else ""
                for c in range(1, len(portfolio_header_prefix) + 1)
            )
            if row_prefix == portfolio_header_prefix:
                header_row = r
                break

    if header_row is not None:
        max_scan_row = min(header_row - 1, 14)
        max_scan_col = 3
    else:
        max_scan_row = min(ws.max_row, 14)
        max_scan_col = 2

    cash_matches: List[Tuple[int, int, str]] = []
    appetite_matches: List[Tuple[int, int, str]] = []

    if max_scan_row >= 1 and ws.max_column >= 1:
        for r in range(1, max_scan_row + 1):
            for c in range(1, min(max_scan_col, ws.max_column) + 1):
                if is_coord_merged(ws, r, c) and isinstance(ws.cell(row=r, column=c), MergedCell):
                    continue
                norm = normalize_label(ws.cell(row=r, column=c).value)
                if norm in cash_labels:
                    cash_matches.append((r, c, norm))
                elif norm in appetite_labels:
                    appetite_matches.append((r, c, norm))

    if len(cash_matches) != 1:
        coords = [format_cell_coord(r, c) for r, c, _ in cash_matches]
        msg = (
            f"Refused cash workbook update on '{workbook_path}' sheet 'Portfolio': "
            f"expected exactly 1 'cash' parameter label above stock table, found {len(cash_matches)} "
            f"(coordinates={coords})."
        )
        log.error(msg)
        raise error_type(msg)

    if require_appetite and len(appetite_matches) != 1:
        coords = [format_cell_coord(r, c) for r, c, _ in appetite_matches]
        msg = (
            f"Refused cash workbook update on '{workbook_path}' sheet 'Portfolio': "
            f"expected exactly 1 'appetite' parameter label above stock table, found {len(appetite_matches)} "
            f"(coordinates={coords})."
        )
        log.error(msg)
        raise error_type(msg)

    def _resolve_target(match: Tuple[int, int, str], param_kind: str) -> Tuple[int, int]:
        r, c, norm_label = match
        c1_coord = format_cell_coord(r, c + 1)
        c2_coord = format_cell_coord(r, c + 2)
        c1_type = classify_value_cell(ws, r, c + 1)
        c2_type = classify_value_cell(ws, r, c + 2)
        label_coord = format_cell_coord(r, c)

        if c1_type in ("numeric", "currency_text") and c2_type == "empty":
            return (r, c + 1)
        if c1_type == "empty" and c2_type in ("numeric", "currency_text"):
            return (r, c + 2)
        if c1_type == "empty" and c2_type == "empty":
            return (r, c + 1)

        msg = (
            f"Refused ambiguous or unsafe parameter layout on '{workbook_path}' sheet 'Portfolio' "
            f"for parameter={param_kind} label='{norm_label}' at {label_coord}: "
            f"{c1_coord}={c1_type}, {c2_coord}={c2_type}."
        )
        log.error(msg)
        raise error_type(msg)

    cash_target = _resolve_target(cash_matches[0], "cash")
    appetite_target: Optional[Tuple[int, int]] = None
    if require_appetite:
        appetite_target = _resolve_target(appetite_matches[0], "appetite")
        if appetite_target == cash_target:
            msg = (
                f"Refused cash workbook update on '{workbook_path}' sheet 'Portfolio': "
                f"cash and appetite resolved to identical target coordinate {format_cell_coord(*cash_target)}."
            )
            log.error(msg)
            raise error_type(msg)

    return cash_target, appetite_target


def verify_cash_temp_workbook(
    tmp_path: str,
    *,
    format_cell_coord=format_cell_coord,
    cash_coord: Tuple[int, int],
    expected_cash: float,
    appetite_coord: Optional[Tuple[int, int]] = None,
    expected_appetite: Optional[float] = None,
) -> None:
    """Reopen a saved temporary cash workbook and verify target values and sheet integrity."""
    wb_check = None
    try:
        wb_check = openpyxl.load_workbook(tmp_path, read_only=True, data_only=False)
        if "Portfolio" not in wb_check.sheetnames:
            raise ValueError(f"Expected 'Portfolio' sheet; found {wb_check.sheetnames!r}")

        for sname in wb_check.sheetnames:
            for _ in wb_check[sname].iter_rows(values_only=True):
                pass

        ws_p = wb_check["Portfolio"]
        max_row = max(cash_coord[0], appetite_coord[0] if appetite_coord else 0)
        max_col = max(cash_coord[1], appetite_coord[1] if appetite_coord else 0)
        rows = list(ws_p.iter_rows(min_row=1, max_row=max_row, max_col=max_col, values_only=True))

        def _get_val(coord: Tuple[int, int]) -> Any:
            r_idx, c_idx = coord[0] - 1, coord[1] - 1
            if r_idx >= len(rows) or c_idx >= len(rows[r_idx]):
                return None
            return rows[r_idx][c_idx]

        actual_cash = _get_val(cash_coord)
        if (
            actual_cash is None
            or isinstance(actual_cash, (bool, str))
            or not isinstance(actual_cash, (int, float))
            or not math.isfinite(float(actual_cash))
            or abs(float(actual_cash) - float(expected_cash)) > 1e-6
        ):
            raise ValueError(
                f"Cash verification mismatch at {format_cell_coord(*cash_coord)}"
            )

        if appetite_coord is not None and expected_appetite is not None:
            actual_app = _get_val(appetite_coord)
            if (
                actual_app is None
                or isinstance(actual_app, (bool, str))
                or not isinstance(actual_app, (int, float))
                or not math.isfinite(float(actual_app))
                or abs(float(actual_app) - float(expected_appetite)) > 1e-6
            ):
                raise ValueError(
                    f"Appetite verification mismatch at {format_cell_coord(*appetite_coord)}"
                )
    finally:
        if wb_check is not None:
            try:
                wb_check.close()
            except Exception:
                pass


