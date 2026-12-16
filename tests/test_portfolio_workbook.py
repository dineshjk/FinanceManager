# -*- coding: utf-8 -*-
# tests/test_portfolio_workbook.py
"""
Unit & Concurrency Tests for Portfolio Workbook Construction & Legacy Migration.

This test suite verifies `StockMan.portfolio_workbook` workbook generation, extra-sheet
preservation, feature validation, cell classification, and parameter lookup, as well
as `StockMan.workbook_config.migrate_legacy_workbook` atomic locking and concurrency.

Key Scenarios Tested:
    • `build_portfolio_workbook`, `verify_temp_workbook`, and `verify_cash_temp_workbook`.
    • `preserve_additional_sheets` round-tripping Excel features and rejecting unsupported parts.
    • `migrate_legacy_workbook` atomic publish, temp cleanup, and process/thread locking.
    • `normalize_label`, `is_coord_merged`, `classify_value_cell`, and `locate_portfolio_parameter_cells`.
"""

import math
import hashlib
import multiprocessing
import os
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

import openpyxl
import pytest
from openpyxl.cell.cell import MergedCell
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.formatting.rule import CellIsRule
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.workbook.defined_name import DefinedName

from StockMan import portfolio_workbook
from StockMan.export_errors import WorkbookConstructionError


class _Rows:
    """Minimal DataFrame-like wrapper exposing `itertuples(index=False)` for tests."""

    def __init__(self, rows):
        self._rows = rows

    def itertuples(self, *, index):
        """Yield stored row tuples after asserting `index is False`."""
        assert index is False
        return iter(self._rows)


def _build_workbook():
    return portfolio_workbook.build_portfolio_workbook(
        current_appetite=125000.0,
        cash_available=42000.5,
        portfolio_df=_Rows(
            [(1, "ABC", "IN123", "Example Ltd", 10.0, 3, 30.0, 11.0, 3.0, 10.0)]
        ),
        advice_rows=[("2026-01-01", "Buy", "Pending", "", "note")],
    )


def test_build_portfolio_workbook_preserves_expected_structure_and_values():
    """Verify `build_portfolio_workbook` writes expected sheets, headers, and row values."""
    wb = _build_workbook()
    try:
        assert wb.sheetnames == ["Portfolio", "Advice_Log"]
        portfolio = wb["Portfolio"]
        assert portfolio.cell(1, 1).value == "Current Appetite"
        assert portfolio.cell(1, 2).value == 125000.0
        assert portfolio.cell(2, 1).value == "Cash Available for Investment"
        assert portfolio.cell(2, 2).value == 42000.5
        assert tuple(c.value for c in portfolio[3]) == tuple(
            portfolio_workbook._PORTFOLIO_COLUMNS
        )
        assert portfolio.cell(4, 2).value == "ABC"
        assert portfolio.cell(4, 6).value == 3
        advice = wb["Advice_Log"]
        assert tuple(c.value for c in advice[1]) == tuple(
            portfolio_workbook._ADVICE_LOG_HEADERS
        )
        assert advice.cell(2, 2).value == "Buy"
    finally:
        wb.close()


def test_preserve_additional_sheets_keeps_central_representation_values(tmp_path):
    """Verify `preserve_additional_sheets` retains extra non-Portfolio/Advice_Log sheets."""
    source_path = tmp_path / "central.xlsx"
    source = openpyxl.Workbook()
    source.active.title = "Portfolio"
    source.create_sheet("Advice_Log")
    representation = source.create_sheet("stocks")
    representation.append(["id_stk", "stk_code"])
    representation.append([1, "SYNTH"])
    source.save(source_path)
    source.close()

    generated = _build_workbook()
    try:
        portfolio_workbook.preserve_additional_sheets(str(source_path), generated)
        assert "stocks" in generated.sheetnames
        assert generated["stocks"]["B2"].value == "SYNTH"
    finally:
        generated.close()


def test_legacy_workbook_migration_is_exclusive_and_retains_source(tmp_path):
    """Verify `migrate_legacy_workbook` copies once, preserves source, and avoids overwrite."""
    from StockMan import workbook_config

    legacy = tmp_path / "StockMan_Portfolio.xlsx"
    target = tmp_path / "FinanceManager_Data.xlsx"
    _make_synthetic_migration_workbook(legacy)
    original_hash = _sha256(legacy)
    assert workbook_config.migrate_legacy_workbook(str(target), str(legacy)) == str(target)
    assert _sha256(target) == original_hash
    assert _sha256(legacy) == original_hash
    assert legacy.exists()
    target.write_bytes(b"existing target")
    assert workbook_config.migrate_legacy_workbook(str(target), str(legacy)) == str(target)
    assert target.read_bytes() == b"existing target"


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_synthetic_migration_workbook(path):
    wb = openpyxl.Workbook()
    wb.active.title = "Portfolio"
    wb.create_sheet("Advice_Log")
    wb.save(path)
    wb.close()


def test_preserve_additional_sheets_round_trips_supported_excel_features(tmp_path, monkeypatch):
    """Verify `preserve_additional_sheets` preserves styles, formulas, charts, tables, and names."""
    source_path = tmp_path / "feature-rich.xlsx"
    source = openpyxl.Workbook()
    source.active.title = "Before"
    source.create_sheet("Portfolio")
    ws = source.create_sheet("Reference")
    source.create_sheet("Advice_Log")
    source.create_sheet("After")
    source.properties.creator = "Synthetic owner"
    source.defined_names.add(DefinedName("SyntheticGlobal", attr_text="'Reference'!$A$1"))
    ws.append(["Value", "Double"])
    ws.append([3, "=A2*2"])
    ws["A4"].fill = openpyxl.styles.PatternFill("solid", fgColor="00FF00")
    ws["C2"] = "openpyxl"
    ws["C2"].hyperlink = "https://example.invalid"
    ws["C2"].comment = Comment("synthetic comment", "test")
    ws.merge_cells("D1:E1")
    ws["D1"] = "Merged"
    ws.column_dimensions["G"].width = 31
    ws.row_dimensions[8].height = 27
    ws.print_area = "A1:C10"
    ws.print_title_rows = "1:2"
    ws.print_title_cols = "A:B"
    ws.oddHeader.center.text = "Synthetic header"
    ws.oddFooter.right.text = "Page &P"
    ws["D2"] = 1
    ws["D3"] = 2
    validation = DataValidation(type="whole", operator="between", formula1="1", formula2="10")
    ws.add_data_validation(validation)
    validation.add("D2:D3")
    ws.conditional_formatting.add(
        "A2:A3",
        CellIsRule(operator="greaterThan", formula=["2"],
                   fill=openpyxl.styles.PatternFill("solid", fgColor="FFFF00")),
    )
    table = Table(displayName="SyntheticTable", ref="A1:B2")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
    ws.add_table(table)
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=1, min_row=1, max_row=3), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=2, min_row=1, max_row=3))
    ws.add_chart(chart, "F2")
    source.save(source_path)
    source.close()

    generated = _build_workbook()
    # Add a managed Table with colliding id=1 on Portfolio to verify id deduplication
    # against Reference's SyntheticTable (id=1).
    from openpyxl.worksheet.table import TableStyleInfo as _TSI
    managed_tbl = Table(id=1, displayName="ManagedCollisionTest", ref="A3:B4")
    managed_tbl.tableStyleInfo = _TSI(name="TableStyleMedium2", showRowStripes=False)
    generated["Portfolio"].add_table(managed_tbl)
    output_path = tmp_path / "merged.xlsx"
    loaded_workbooks = []
    original_loader = openpyxl.load_workbook

    def track_base_load(*args, **kwargs):
        wb = original_loader(*args, **kwargs)
        loaded_workbooks.append(wb)
        return wb

    monkeypatch.setattr(openpyxl, "load_workbook", track_base_load)
    try:
        portfolio_workbook.preserve_additional_sheets(str(source_path), generated)
        assert generated["Reference"] is loaded_workbooks[0]["Reference"]
        assert generated.sheetnames == ["Before", "Portfolio", "Reference", "Advice_Log", "After"]
        assert generated["Portfolio"].tables["ManagedCollisionTest"].id != generated["Reference"].tables["SyntheticTable"].id
        generated.save(output_path)
    finally:
        generated.close()

    restored = openpyxl.load_workbook(output_path, data_only=False)
    try:
        result = restored["Reference"]
        assert result["B2"].value == "=A2*2"
        assert result["A4"].value is None and result["A4"].fill.fgColor.rgb.endswith("00FF00")
        assert result["C2"].hyperlink.target == "https://example.invalid"
        assert result["C2"].comment.text == "synthetic comment"
        assert "D1:E1" in {str(item) for item in result.merged_cells.ranges}
        assert result.column_dimensions["G"].width == 31
        assert result.row_dimensions[8].height == 27
        assert "SyntheticTable" in result.tables
        assert len(result.data_validations.dataValidation) == 1
        assert len(result.conditional_formatting) == 1
        assert len(result._charts) == 1
        assert result.print_area == "'Reference'!$A$1:$C$10"
        assert result.print_title_rows == "$1:$2"
        assert result.print_title_cols == "$A:$B"
        assert result.oddHeader.center.text == "Synthetic header"
        assert result.oddFooter.right.text == "Page &P"
        assert restored.sheetnames == ["Before", "Portfolio", "Reference", "Advice_Log", "After"]
        assert restored.properties.creator == "Synthetic owner"
        assert restored.defined_names["SyntheticGlobal"].attr_text == "'Reference'!$A$1"
    finally:
        restored.close()


def test_unsupported_workbook_feature_refuses_preservation_without_touching_source(tmp_path):
    """Verify pivot tables trigger `UnsupportedWorkbookFeatureError` without mutating source."""
    source_path = tmp_path / "unsupported.xlsx"
    _make_synthetic_migration_workbook(source_path)
    rewritten = tmp_path / "with-pivot-part.xlsx"
    with zipfile.ZipFile(source_path, "r") as source, zipfile.ZipFile(rewritten, "w") as target:
        for item in source.infolist():
            target.writestr(item, source.read(item.filename))
        target.writestr("xl/pivotTables/pivotTable1.xml", b"<pivotTableDefinition/>")
    rewritten.replace(source_path)
    source_hash = _sha256(source_path)
    generated = _build_workbook()
    try:
        with pytest.raises(portfolio_workbook.UnsupportedWorkbookFeatureError, match="pivotTables"):
            portfolio_workbook.preserve_additional_sheets(str(source_path), generated)
        assert _sha256(source_path) == source_hash
        assert generated.sheetnames == ["Portfolio", "Advice_Log"]
    finally:
        generated.close()


def test_migration_rejects_invalid_copy_and_cleans_temporary_files(tmp_path):
    """Verify invalid legacy workbooks fail verification and leave no temporary `.tmp.xlsx`."""
    from StockMan.workbook_config import migrate_legacy_workbook

    legacy = tmp_path / "bad-legacy.xlsx"
    target = tmp_path / "FinanceManager_Data.xlsx"
    legacy.write_bytes(b"not an xlsx")
    legacy_hash = _sha256(legacy)
    with pytest.raises((ValueError, zipfile.BadZipFile)):
        migrate_legacy_workbook(str(target), str(legacy))
    assert not target.exists()
    assert _sha256(legacy) == legacy_hash
    assert not list(tmp_path.glob(".FinanceManager_Data.xlsx.migration-*.tmp.xlsx"))
    assert (tmp_path / "FinanceManager_Data.xlsx.migration.oslock").exists()


def test_migration_failure_to_publish_cleans_temporary_file(tmp_path, monkeypatch):
    """Verify an `os.link` publish failure cleans up temporary migration files."""
    from StockMan import workbook_config

    legacy = tmp_path / "legacy.xlsx"
    target = tmp_path / "FinanceManager_Data.xlsx"
    _make_synthetic_migration_workbook(legacy)
    monkeypatch.setattr(workbook_config.os, "link", lambda *_: (_ for _ in ()).throw(OSError("link unavailable")))
    with pytest.raises(OSError, match="link unavailable"):
        workbook_config.migrate_legacy_workbook(str(target), str(legacy))
    assert not target.exists()
    assert not list(tmp_path.glob(".FinanceManager_Data.xlsx.migration-*.tmp.xlsx"))
    assert (tmp_path / "FinanceManager_Data.xlsx.migration.oslock").exists()


def _process_hold_migration_lock(lock_path, ready_queue, release_event=None):
    from StockMan.workbook_config import _migration_file_lock
    with _migration_file_lock(lock_path, timeout=5.0, poll_interval=0.01):
        ready_queue.put("locked")
        if release_event is not None:
            release_event.wait(10)
        else:
            time.sleep(10)


def test_migration_lock_wait_is_bounded_and_does_not_publish(tmp_path):
    """Verify `migrate_legacy_workbook` raises `TimeoutError` within `wait_seconds` when locked."""
    from StockMan import workbook_config

    from StockMan.workbook_config import migrate_legacy_workbook

    legacy = tmp_path / "legacy.xlsx"
    target = tmp_path / "FinanceManager_Data.xlsx"
    _make_synthetic_migration_workbook(legacy)
    context = multiprocessing.get_context("spawn")
    ready = context.Queue()
    lock_holder = context.Process(
        target=_process_hold_migration_lock,
        args=(str(target) + ".migration.oslock", ready),
    )
    lock_holder.start()
    assert ready.get(timeout=5) == "locked"
    before = time.monotonic()
    try:
        with pytest.raises(TimeoutError, match="Timed out"):
            migrate_legacy_workbook(str(target), str(legacy), wait_seconds=0.08, poll_interval=0.01)
        assert time.monotonic() - before < 1.0
    finally:
        lock_holder.terminate()
        lock_holder.join(timeout=5)
    assert not target.exists()
    assert (tmp_path / "FinanceManager_Data.xlsx.migration.oslock").exists()


def test_migration_os_lock_released_when_owner_process_is_terminated(tmp_path):
    """Verify OS-level lock release after holder termination allows migration to succeed."""
    from StockMan.workbook_config import migrate_legacy_workbook

    legacy = tmp_path / "legacy.xlsx"
    target = tmp_path / "FinanceManager_Data.xlsx"
    _make_synthetic_migration_workbook(legacy)
    context = multiprocessing.get_context("spawn")
    ready = context.Queue()
    lock_holder = context.Process(
        target=_process_hold_migration_lock,
        args=(str(target) + ".migration.oslock", ready),
    )
    lock_holder.start()
    assert ready.get(timeout=5) == "locked"
    lock_holder.terminate()
    lock_holder.join(timeout=5)
    assert lock_holder.exitcode is not None

    # The lock file persists, but the OS releases its byte lock with the process.
    assert (tmp_path / "FinanceManager_Data.xlsx.migration.oslock").exists()
    assert migrate_legacy_workbook(str(target), str(legacy), wait_seconds=2) == str(target)
    with zipfile.ZipFile(target) as archive:
        assert archive.testzip() is None


def test_migration_does_not_expose_target_until_copy_verification_finishes(tmp_path, monkeypatch):
    """Verify the target workbook path remains absent until `_verify_workbook` finishes."""
    from StockMan import workbook_config

    legacy = tmp_path / "legacy.xlsx"
    target = tmp_path / "FinanceManager_Data.xlsx"
    _make_synthetic_migration_workbook(legacy)
    verifying = threading.Event()
    release = threading.Event()
    original_verify = workbook_config._verify_workbook

    def paused_verify(path):
        verifying.set()
        assert release.wait(3)
        original_verify(path)

    monkeypatch.setattr(workbook_config, "_verify_workbook", paused_verify)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(workbook_config.migrate_legacy_workbook, str(target), str(legacy))
        assert verifying.wait(3)
        assert not target.exists()
        release.set()
        assert future.result(timeout=3) == str(target)
    assert target.exists()
    assert not list(tmp_path.glob(".FinanceManager_Data.xlsx.migration-*.tmp.xlsx"))


def _process_migrate(target, legacy, result_queue):
    from StockMan.workbook_config import migrate_legacy_workbook
    try:
        result_queue.put(("ok", migrate_legacy_workbook(target, legacy)))
    except Exception as exc:  # pragma: no cover - reported to parent test
        result_queue.put(("error", repr(exc)))


def test_migration_coordinates_independent_processes(tmp_path):
    """Verify concurrent subprocesses coordinate migration safely via the OS file lock."""
    legacy = tmp_path / "legacy.xlsx"
    target = tmp_path / "FinanceManager_Data.xlsx"
    _make_synthetic_migration_workbook(legacy)
    legacy_hash = _sha256(legacy)
    context = multiprocessing.get_context("spawn")
    result_queue = context.Queue()
    processes = [
        context.Process(target=_process_migrate, args=(str(target), str(legacy), result_queue))
        for _ in range(2)
    ]
    for process in processes:
        process.start()
    results = [result_queue.get(timeout=10) for _ in processes]
    for process in processes:
        process.join(timeout=10)
    assert all(process.exitcode == 0 for process in processes)
    assert all(result == ("ok", str(target)) for result in results)
    assert _sha256(target) == legacy_hash
    assert _sha256(legacy) == legacy_hash
    with zipfile.ZipFile(target) as archive:
        assert archive.testzip() is None
    assert not list(tmp_path.glob(".FinanceManager_Data.xlsx.migration-*.tmp.xlsx"))


def test_migration_coordinates_concurrent_threads(tmp_path):
    """Verify concurrent threads migrating the same workbook succeed without corruption."""
    from StockMan.workbook_config import migrate_legacy_workbook

    legacy = tmp_path / "legacy.xlsx"
    target = tmp_path / "FinanceManager_Data.xlsx"
    _make_synthetic_migration_workbook(legacy)
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(
            lambda _: migrate_legacy_workbook(str(target), str(legacy)), range(4)
        ))
    assert results == [str(target)] * 4
    _verify = openpyxl.load_workbook(target, read_only=True)
    try:
        assert _verify.sheetnames == ["Portfolio", "Advice_Log"]
    finally:
        _verify.close()


def test_verify_temp_workbook_accepts_valid_and_rejects_invalid_structure(tmp_path):
    """Verify `verify_temp_workbook` passes valid workbooks and rejects mismatched headers."""
    valid_path = tmp_path / "valid.xlsx"
    wb = _build_workbook()
    wb.save(valid_path)
    wb.close()

    assert portfolio_workbook.verify_temp_workbook(
        str(valid_path), expected_portfolio_rows=1, expected_advice_rows=1
    ) is None

    invalid_path = tmp_path / "invalid.xlsx"
    wb = _build_workbook()
    wb["Portfolio"].cell(3, 2).value = "wrong header"
    wb.save(invalid_path)
    wb.close()
    with pytest.raises(ValueError, match="Unexpected Portfolio Row 3 headers"):
        portfolio_workbook.verify_temp_workbook(
            str(invalid_path), expected_portfolio_rows=1, expected_advice_rows=1
        )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("  Current   Appetite: ", "current appetite"),
        ("Cash Available for Investment", "cash available for investment"),
        (None, ""),
        (123, ""),
    ],
)
def test_normalize_label(value, expected):
    """Verify `normalize_label` normalizes whitespace, colons, case, and non-string inputs."""
    assert portfolio_workbook.normalize_label(value) == expected


def test_merged_cell_detection_and_value_classification():
    """Verify `is_coord_merged` and `classify_value_cell` across cell value types."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "merged"
    ws.merge_cells("A1:B1")
    ws["A2"] = 10.5
    ws["A3"] = True
    ws["A4"] = "=1+1"
    ws["A5"] = "₹ 1,234.50"
    ws["A6"] = "not a number"
    ws["A7"] = math.inf
    try:
        assert portfolio_workbook.is_coord_merged(ws, 1, 2)
        assert isinstance(ws.cell(1, 2), MergedCell)
        assert portfolio_workbook.classify_value_cell(ws, 1, 2) == "merged"
        assert portfolio_workbook.classify_value_cell(ws, 2, 1) == "numeric"
        assert portfolio_workbook.classify_value_cell(ws, 3, 1) == "non_numeric_or_invalid"
        assert portfolio_workbook.classify_value_cell(ws, 4, 1) == "formula"
        assert portfolio_workbook.classify_value_cell(ws, 5, 1) == "currency_text"
        assert portfolio_workbook.classify_value_cell(ws, 6, 1) == "non_numeric_or_invalid"
        assert portfolio_workbook.classify_value_cell(ws, 7, 1) == "non_numeric_or_invalid"
        assert portfolio_workbook.classify_value_cell(ws, 8, 1) == "empty"
    finally:
        wb.close()


def _parameter_sheet():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Current Appetite"
    ws["B1"] = 1000
    ws["A2"] = "Cash Available for Investment"
    ws["B2"] = 500
    for col, header in enumerate(portfolio_workbook._PORTFOLIO_HEADER_PREFIX, 1):
        ws.cell(4, col, header)
    return wb, ws


def test_locate_portfolio_parameter_cells_finds_appetite_and_cash_targets():
    """Verify `locate_portfolio_parameter_cells` returns cash and appetite target coordinates."""
    wb, ws = _parameter_sheet()
    try:
        assert portfolio_workbook.locate_portfolio_parameter_cells(
            ws, require_appetite=True
        ) == ((2, 2), (1, 2))
    finally:
        wb.close()


def test_locate_parameter_cells_rejects_missing_and_duplicate_labels():
    """Verify missing or duplicate parameter labels raise `WorkbookConstructionError`."""
    wb, ws = _parameter_sheet()
    try:
        ws["A2"] = None
        with pytest.raises(WorkbookConstructionError, match="expected exactly 1 'cash'"):
            portfolio_workbook.locate_portfolio_parameter_cells(
                ws, require_appetite=False
            )
    finally:
        wb.close()

    wb, ws = _parameter_sheet()
    try:
        ws["A3"] = "Cash Available"
        with pytest.raises(WorkbookConstructionError, match="found 2"):
            portfolio_workbook.locate_portfolio_parameter_cells(
                ws, require_appetite=False
            )
    finally:
        wb.close()


def test_locate_parameter_cells_rejects_ambiguous_value_layout():
    """Verify multiple candidate value cells in a parameter row raise `WorkbookConstructionError`."""
    wb, ws = _parameter_sheet()
    ws["C2"] = 600
    try:
        with pytest.raises(WorkbookConstructionError, match="ambiguous or unsafe"):
            portfolio_workbook.locate_portfolio_parameter_cells(
                ws, require_appetite=False
            )
    finally:
        wb.close()


def test_verify_cash_temp_workbook_accepts_values_and_rejects_mismatch(tmp_path):
    """Verify `verify_cash_temp_workbook` validates expected cash and raises on mismatch."""
    path = tmp_path / "cash.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Portfolio"
    ws["B1"] = 500.0
    ws["B2"] = 125.0
    wb.save(path)
    wb.close()

    assert portfolio_workbook.verify_cash_temp_workbook(
        str(path), cash_coord=(2, 2), expected_cash=125.0,
        appetite_coord=(1, 2), expected_appetite=500.0,
    ) is None
    with pytest.raises(ValueError, match="Cash verification mismatch"):
        portfolio_workbook.verify_cash_temp_workbook(
            str(path), cash_coord=(2, 2), expected_cash=126.0
        )
