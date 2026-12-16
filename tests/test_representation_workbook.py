# -*- coding: utf-8 -*-
# tests/test_representation_workbook.py
"""
Unit & Integration Tests for SQLite Representation Worksheets & Verification.

This test suite verifies `StockMan.representation_workbook` across allow-list
materialization, openpyxl worksheet generation and resizing, Excel Tables and
Total Rows, `trade_summary` formulas, sheet protection, large-integer/boolean/float
round-tripping, tampering detection, and optional Excel COM formula evaluation.

Key Scenarios Tested:
    • `materialize_representations` allow-list tables, generated columns, and literal strings.
    • `create_or_refresh_worksheets` table creation, growth/shrink/empty resizing, and limits.
    • Type-aware cell verification (`_cell_values_match`, `_to_excel_cell_value`) for
      64-bit identifiers, booleans, floats, and formula-injection rejection.
    • Worksheet protection flags, `trade_summary` formulas, and optional COM filtering tests.
"""

import sqlite3

import openpyxl
import pytest

from StockMan import representation_workbook as rw


def _db(path):
    conn = sqlite3.connect(path)
    for name in rw.REPRESENTATION_TABLES:
        if name == "stocks":
            conn.execute('CREATE TABLE stocks ("id" INTEGER PRIMARY KEY, "text value" TEXT, n REAL, nullable TEXT, stored_time TEXT, empty_text TEXT, generated TEXT GENERATED ALWAYS AS ("text value" || ":gen") STORED)')
        else:
            conn.execute(f'CREATE TABLE "{name}" (id INTEGER PRIMARY KEY, value TEXT)')
    conn.execute("CREATE VIEW buy_lots AS SELECT id FROM stocks")
    conn.execute("CREATE VIEW view_gross_summary AS SELECT id FROM stocks")
    conn.execute("CREATE TABLE advice_log_new (id INTEGER)")
    conn.execute(
        "INSERT INTO stocks(id, \"text value\", n, nullable, stored_time, empty_text) VALUES(1, ?, ?, NULL, ?, '')",
        ("=1+1 +plus -minus @mention Ω " + "x" * 500, 1.25, "2026-01-02 03:04:05"),
    )
    conn.execute(
        "INSERT INTO advice_log(id, value) VALUES(1, 'representation-only advice row')"
    )
    conn.commit()
    return conn


def test_allow_list_metadata_generated_columns_and_literal_values(tmp_path):
    """Verify allow-list materialization, generated columns, literal text, and refresh."""
    conn = _db(tmp_path / "synthetic.sqlite")
    try:
        payload = rw.materialize_representations(conn)
        assert tuple(x.name for x in payload) == rw.REPRESENTATION_TABLES
        stocks = payload[0]
        assert stocks.columns == ("id", "text value", "n", "nullable", "stored_time", "empty_text", "generated")
        assert stocks.rows[0] == (
            1, "=1+1 +plus -minus @mention Ω " + "x" * 500, 1.25, None,
            "2026-01-02 03:04:05",
            "",
            "=1+1 +plus -minus @mention Ω " + "x" * 500 + ":gen",
        )
        wb = openpyxl.Workbook()
        wb.active.title = "Advice_Log"
        rw.create_or_refresh_worksheets(wb, payload)
        assert set(rw.REPRESENTATION_SHEET_NAMES).issubset(wb.sheetnames)
        assert "Advice_Log" in wb.sheetnames and "advice_log_data" in wb.sheetnames
        assert wb["Advice_Log"] is not wb["advice_log_data"]
        assert wb["advice_log_data"]["B2"].value == "representation-only advice row"
        assert not {"buy_lots", "view_gross_summary", "advice_log_new"} & set(wb.sheetnames)
        assert wb["stocks"]["B2"].value == stocks.rows[0][1]
        assert wb["stocks"]["B2"].data_type == "s"
        assert wb["stocks"]["G2"].value == stocks.rows[0][6]
        rw.verify_worksheets(wb, payload)
        # Repeated refresh overwrites manually edited values and does not append.
        wb["stocks"]["B2"] = "manual edit"
        rw.create_or_refresh_worksheets(wb, payload)
        assert wb["stocks"].max_row == 3
        assert wb["stocks"]["B2"].value == stocks.rows[0][1]
        assert "trade_summary" in wb.sheetnames
        assert "tbl_stocks" in wb["stocks"].tables
        assert wb["stocks"].tables["tbl_stocks"].ref == "A1:G3"
        output = tmp_path / "representations.xlsx"
        wb.save(output)
        wb.close()
        reopened = openpyxl.load_workbook(output, data_only=False)
        try:
            assert reopened["stocks"]["B2"].value == stocks.rows[0][1]
            assert reopened["stocks"]["B2"].data_type != "f"
            assert reopened["stocks"]["D2"].value is None
            assert reopened["stocks"]["E2"].value == "2026-01-02 03:04:05"
            assert reopened["stocks"]["F2"].value is None
            reopened.close()
            rw.restore_empty_string_cells(output, payload)
            reopened = openpyxl.load_workbook(output, data_only=False)
            assert reopened["stocks"]["F2"].value == ""
            assert reopened["stocks"]["G2"].value == stocks.rows[0][6]
            rw.verify_worksheets(reopened, payload)
        finally:
            reopened.close()
    finally:
        conn.close()


def test_missing_table_and_approved_view_fail_clearly(tmp_path):
    """Verify `validate_approved_tables` rejects missing tables and views masquerading as tables."""
    conn = _db(tmp_path / "schema.sqlite")
    conn.execute("DROP TABLE contracts")
    conn.commit()
    with pytest.raises(ValueError, match="missing tables: contracts"):
        rw.validate_approved_tables(conn)
    conn.execute("CREATE VIEW contracts AS SELECT id FROM stocks")
    conn.commit()
    with pytest.raises(ValueError, match="approved names resolve to views: contracts"):
        rw.validate_approved_tables(conn)
    conn.close()


def test_empty_tables_and_row_limit_failure(tmp_path, monkeypatch):
    """Verify empty tables emit a placeholder Total row and exceeding `MAX_EXCEL_ROWS` fails."""
    conn = _db(tmp_path / "empty.sqlite")
    conn.execute("DELETE FROM stocks")
    conn.commit()
    payload = rw.materialize_representations(conn)
    assert payload[0].rows == ()
    wb = openpyxl.Workbook()
    rw.create_or_refresh_worksheets(wb, payload)
    assert wb["stocks"].max_row == 3
    assert wb["stocks"]["A2"].value is None
    assert wb["stocks"]["A3"].value == "Total"
    assert wb["stocks"].tables["tbl_stocks"].ref == "A1:G3"
    assert wb["stocks"].tables["tbl_stocks"].totalsRowCount == 1
    wb.close()
    conn.close()

    monkeypatch.setattr(rw, "MAX_EXCEL_ROWS", 2)
    payload = list(payload)
    payload[0] = rw.TableRepresentation("stocks", ("id",), ((1,), (2,)))
    with pytest.raises(ValueError, match="Excel limit"):
        rw.create_or_refresh_worksheets(openpyxl.Workbook(), payload)


def test_advice_log_report_and_representation_sheet_coexist(tmp_path):
    """Verify `Advice_Log` and `advice_log_data` sheets coexist without case conflicts."""
    conn = _db(tmp_path / "case-conflict.sqlite")
    payload = rw.materialize_representations(conn)
    conn.close()
    wb = openpyxl.Workbook()
    wb.active.title = "Advice_Log"
    rw.create_or_refresh_worksheets(wb, payload)
    assert "Advice_Log" in wb.sheetnames
    assert "advice_log_data" in wb.sheetnames
    assert len({title.casefold() for title in wb.sheetnames}) == len(wb.sheetnames)
    rw.verify_worksheets(wb, payload)
    wb.close()


@pytest.mark.parametrize(
    ("expected", "actual", "matches"),
    [
        (10, 10, True),
        (10, 10.0, True),
        (10.0, 10, True),
        (24.471500000000006, 24.47150000000001, True),
        (24.4715, 24.4715001, False),
        (10_000_000_000.0, 10_000_000_000.01, False),
        (10, "10", False),
        (10.0, "10.0", False),
        (True, 1, False),
        (False, 0, False),
        (None, "", False),
        ("", None, False),
        (1719470626161412827, "1719470626161412827", True),
        (1719470626161412827, "1719470626161412828", False),
        (1719470626161412827, "1719470626161412800", False),
        (1719470626161412827, 1719470626161412827, False),
        (1719470626161412827, 1.7194706261614128e+18, False),
        (-1719470626161412827, "-1719470626161412827", True),
        (-1000000000000000, "-1000000000000000", True),
        (-1000000000000000, -1000000000000000, False),
        (999999999999999, 999999999999999, True),
        (999999999999999, 999999999999999.0, True),
        (999999999999999, "999999999999999", False),
        (-999999999999999, -999999999999999, True),
        (-999999999999999, "-999999999999999", False),
        (1000000000000000, "1000000000000000", True),
        (1000000000000000, 1000000000000000, False),
        (1.7194706261614128e+18, "1719470626161412800", False),
        (True, "True", False),
        (False, "False", False),
    ],
)
def test_type_aware_cell_comparison(expected, actual, matches):
    """Verify `_cell_values_match` distinguishes ints, bools, large-int strings, and floats."""
    assert rw._cell_values_match(expected, actual) is matches


@pytest.mark.parametrize(
    ("raw_value", "expected_export"),
    [
        (1719470626161412827, "1719470626161412827"),
        (-1719470626161412827, "-1719470626161412827"),
        (1000000000000000, "1000000000000000"),
        (-1000000000000000, "-1000000000000000"),
        (999999999999999, 999999999999999),
        (-999999999999999, -999999999999999),
        (0, 0),
        (42, 42),
        (-42, -42),
        (True, True),
        (False, False),
        (1.25, 1.25),
        (1.7194706261614128e+18, 1.7194706261614128e+18),
        (None, None),
        ("", ""),
        ("plain", "plain"),
    ],
)
def test_to_excel_cell_value_boundary_and_type_preservation(raw_value, expected_export):
    """Verify `_to_excel_cell_value` stringifies integers >= 10^15 while preserving other types."""
    converted = rw._to_excel_cell_value(raw_value)
    assert type(converted) is type(expected_export)
    assert converted == expected_export


def test_boolean_values_survive_export_and_roundtrip_without_large_int_coercion(tmp_path):
    """Verify bool values retain `bool` type across export/reload rather than int coercion."""
    conn = _db(tmp_path / "bool-roundtrip.sqlite")
    try:
        payload = list(rw.materialize_representations(conn))
    finally:
        conn.close()

    # Inject Python bool values directly into a TableRepresentation payload to ensure
    # bool (a subclass of int) is never coerced by the oversized-integer rule.
    payload[0] = rw.TableRepresentation(
        "stocks",
        ("id", "flag_true", "flag_false", "big_id"),
        ((1, True, False, 1719470626161412827),),
    )

    wb = openpyxl.Workbook()
    rw.create_or_refresh_worksheets(wb, payload)
    assert wb["stocks"]["B2"].value is True
    assert type(wb["stocks"]["B2"].value) is bool
    assert wb["stocks"]["C2"].value is False
    assert type(wb["stocks"]["C2"].value) is bool
    assert wb["stocks"]["D2"].value == "1719470626161412827"
    assert wb["stocks"]["D2"].data_type == "s"

    xlsx_path = tmp_path / "bool-roundtrip.xlsx"
    wb.save(xlsx_path)
    wb.close()
    rw.restore_empty_string_cells(xlsx_path, payload)

    reopened = openpyxl.load_workbook(xlsx_path, data_only=False)
    try:
        assert reopened["stocks"]["B2"].value is True
        assert reopened["stocks"]["C2"].value is False
        assert reopened["stocks"]["D2"].value == "1719470626161412827"
        assert reopened["stocks"]["D2"].data_type == "s"
        rw.verify_worksheets(reopened, payload)
    finally:
        reopened.close()


def test_large_integers_roundtrip_exact_ord_no_trd_no_and_runtime_types(tmp_path):
    """Verify 19-digit order/trade IDs round-trip as exact strings without mutating SQLite."""
    db_path = tmp_path / "large-ints.sqlite"
    conn = _db(db_path)
    try:
        conn.execute("DROP TABLE exchange_orders")
        conn.execute(
            """
            CREATE TABLE exchange_orders (
                id INTEGER PRIMARY KEY,
                ord_no INTEGER,
                trd_no INTEGER,
                threshold_pos INTEGER,
                above_threshold_pos INTEGER,
                threshold_neg INTEGER,
                above_threshold_neg INTEGER,
                ordinary_int INTEGER,
                float_val REAL,
                nullable_text TEXT,
                empty_text TEXT,
                untyped_runtime_col
            )
            """
        )
        conn.execute(
            """
            INSERT INTO exchange_orders (
                id, ord_no, trd_no, threshold_pos, above_threshold_pos,
                threshold_neg, above_threshold_neg, ordinary_int, float_val,
                nullable_text, empty_text, untyped_runtime_col
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                1719470626161412827,
                1719470626161412829,
                999999999999999,
                1000000000000000,
                -999999999999999,
                -1000000000000000,
                42,
                24.471500000000006,
                None,
                "",
                -1719470626161412827,
            ),
        )
        conn.commit()
        payload = rw.materialize_representations(conn)
    finally:
        conn.close()

    wb = openpyxl.Workbook()
    rw.create_or_refresh_worksheets(wb, payload)
    xlsx_path = tmp_path / "large-ints.xlsx"
    wb.save(xlsx_path)
    wb.close()
    rw.restore_empty_string_cells(xlsx_path, payload)

    reopened = openpyxl.load_workbook(xlsx_path, data_only=False)
    try:
        ws = reopened["exchange_orders"]
        assert ws["B2"].value == "1719470626161412827"
        assert type(ws["B2"].value) is str
        assert ws["B2"].data_type == "s"

        assert ws["C2"].value == "1719470626161412829"
        assert type(ws["C2"].value) is str
        assert ws["C2"].data_type == "s"

        assert ws["D2"].value == 999999999999999
        assert isinstance(ws["D2"].value, int)

        assert ws["E2"].value == "1000000000000000"
        assert type(ws["E2"].value) is str
        assert ws["E2"].data_type == "s"

        assert ws["F2"].value == -999999999999999
        assert isinstance(ws["F2"].value, int)

        assert ws["G2"].value == "-1000000000000000"
        assert type(ws["G2"].value) is str
        assert ws["G2"].data_type == "s"

        assert ws["H2"].value == 42
        assert isinstance(ws["H2"].value, int)

        assert ws["I2"].value == pytest.approx(24.471500000000006, rel=1e-12, abs=1e-12)
        assert ws["J2"].value is None
        assert ws["K2"].value == ""

        assert ws["L2"].value == "-1719470626161412827"
        assert type(ws["L2"].value) is str
        assert ws["L2"].data_type == "s"

        rw.verify_worksheets(reopened, payload)
    finally:
        reopened.close()

    # Confirm SQLite stored values remain untouched integers.
    verify_conn = sqlite3.connect(db_path)
    try:
        row = verify_conn.execute(
            "SELECT typeof(ord_no), ord_no, typeof(trd_no), trd_no, typeof(untyped_runtime_col), untyped_runtime_col "
            "FROM exchange_orders WHERE id=1"
        ).fetchone()
        assert row == (
            "integer", 1719470626161412827,
            "integer", 1719470626161412829,
            "integer", -1719470626161412827,
        )
    finally:
        verify_conn.close()


def test_verification_detects_altered_digit_or_numeric_coercion_in_large_identifier(tmp_path):
    """Verify `verify_worksheets` catches single-digit tampering and float truncation in IDs."""
    conn = _db(tmp_path / "altered-digit.sqlite")
    try:
        conn.execute("DROP TABLE exchange_orders")
        conn.execute("CREATE TABLE exchange_orders (id INTEGER PRIMARY KEY, ord_no INTEGER, trd_no INTEGER)")
        conn.execute(
            "INSERT INTO exchange_orders (id, ord_no, trd_no) VALUES (1, ?, ?)",
            (1719470626161412827, 1719470626161412829),
        )
        conn.commit()
        payload = rw.materialize_representations(conn)
    finally:
        conn.close()

    wb = openpyxl.Workbook()
    rw.create_or_refresh_worksheets(wb, payload)
    # Deliberately alter a single trailing digit in ord_no.
    wb["exchange_orders"]["B2"] = "1719470626161412828"
    wb["exchange_orders"]["B2"].data_type = "s"
    with pytest.raises(ValueError, match="worksheet 'exchange_orders' row 2"):
        rw.verify_worksheets(wb, payload)

    # Restore ord_no, then simulate Excel float truncation in trd_no.
    wb["exchange_orders"]["B2"] = "1719470626161412827"
    wb["exchange_orders"]["B2"].data_type = "s"
    wb["exchange_orders"]["C2"] = 1.7194706261614128e+18
    with pytest.raises(ValueError, match="worksheet 'exchange_orders' row 2"):
        rw.verify_worksheets(wb, payload)
    wb.close()


def test_numeric_xlsx_round_trip_verifies_with_small_serialization_delta(tmp_path):
    """Verify `verify_worksheets` tolerates tiny XLSX float serialization deltas."""
    conn = _db(tmp_path / "numeric-roundtrip.sqlite")
    try:
        expected_value = 24.471500000000006
        conn.execute("UPDATE stocks SET n=? WHERE id=1", (expected_value,))
        conn.commit()
        payload = rw.materialize_representations(conn)
    finally:
        conn.close()

    wb = openpyxl.Workbook()
    rw.create_or_refresh_worksheets(wb, payload)
    # Simulate the tiny decimal representation change seen after XLSX reload.
    wb["stocks"]["C2"] = 24.47150000000001
    path = tmp_path / "numeric-roundtrip.xlsx"
    wb.save(path)
    wb.close()
    rw.restore_empty_string_cells(path, payload)

    reopened = openpyxl.load_workbook(path, data_only=False)
    try:
        assert reopened["stocks"]["C2"].value == 24.47150000000001
        rw.verify_worksheets(reopened, payload)
    finally:
        reopened.close()


def test_verification_rejects_genuine_numeric_mismatch_with_details(tmp_path):
    """Verify `verify_worksheets` rejects genuine numeric discrepancies with row details."""
    conn = _db(tmp_path / "numeric-mismatch.sqlite")
    try:
        conn.execute("UPDATE stocks SET n=24.4715 WHERE id=1")
        conn.commit()
        payload = rw.materialize_representations(conn)
    finally:
        conn.close()
    wb = openpyxl.Workbook()
    rw.create_or_refresh_worksheets(wb, payload)
    wb["stocks"]["C2"] = 24.4715001
    with pytest.raises(ValueError, match=r"worksheet 'stocks' row 2: expected .*24\.4715001"):
        rw.verify_worksheets(wb, payload)
    wb.close()


def test_verification_still_rejects_formula_cells(tmp_path):
    """Verify `verify_worksheets` rejects unexpected formula cells in representation sheets."""
    conn = _db(tmp_path / "formula-check.sqlite")
    try:
        payload = rw.materialize_representations(conn)
    finally:
        conn.close()
    wb = openpyxl.Workbook()
    rw.create_or_refresh_worksheets(wb, payload)
    wb["stocks"]["B2"] = "=1+1"
    with pytest.raises(ValueError, match="Formula found in representation worksheet 'stocks' row 2"):
        rw.verify_worksheets(wb, payload)
    wb.close()


def _full_schema_db(db_path, monkeypatch):
    """Create and seed a full StockMan schema database for representation table tests."""
    from StockMan import stock_database_setup as sds

    monkeypatch.setattr(sds, "STOCK_DB_PATH", str(db_path))
    created, msg = sds.create_stockman_database(None)
    assert created, msg
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute(
        "INSERT INTO stocks (id_stk, stk_code, isin, company_name, short_name, ticker, sector, face_value, tick, is_active, is_etf, curr_avg_price) "
        "VALUES (1, 'ALPHA', 'INE001A01011', 'Alpha Industries Ltd', 'ALPHA', 'ALPHA.NS', 'IT', 10.0, 0.05, 1, 0, 100.0)"
    )
    conn.execute(
        "INSERT INTO stocks (id_stk, stk_code, isin, company_name, short_name, ticker, sector, face_value, tick, is_active, is_etf, curr_avg_price) "
        "VALUES (2, 'BETA', 'INE002A01012', 'Beta Corp Ltd', 'BETA', 'BETA.NS', 'Fin', 2.0, 0.01, 1, 0, 200.0)"
    )
    conn.execute(
        "INSERT INTO contracts (cont_no, trd_dt, settle_no, settle_dt, no_of_trades, brok_cont, etc_cont, sebi_cont, gst_cont, stamp_cont, stt_cont, igst_cont, sell_chrg_cont, net_amt_cont, etc_cont_applicable, gst_cont_applicable, stt_cont_applicable, net_amt_cont_applicable) "
        "VALUES ('C-001', '2026-01-10', 101, '2026-01-11', 2, 20.0, 1.5, 0.2, 3.87, 1.0, 5.0, 0.0, 0.0, 3031.57, 1.5, 3.87, 5.0, 3031.57)"
    )
    conn.execute(
        "INSERT INTO contracts (cont_no, trd_dt, settle_no, settle_dt, no_of_trades, brok_cont, etc_cont, sebi_cont, gst_cont, stamp_cont, stt_cont, igst_cont, sell_chrg_cont, net_amt_cont, etc_cont_applicable, gst_cont_applicable, stt_cont_applicable, net_amt_cont_applicable) "
        "VALUES ('C-002', '2026-01-15', 102, '2026-01-16', 1, 10.0, 0.8, 0.1, 1.96, 0.0, 2.0, 0.0, 15.0, 1170.14, 0.8, 1.96, 2.0, 1170.14)"
    )
    conn.execute(
        "INSERT INTO transactions (id_trd, id_stk, cont_no, trd_dt, company_name, trade_type_trd, exchange, qty_trd, wap_unit_trd, brok_unit_trd, price_lot_trd, brok_lot_trd, etc_trd, sebi_trd, sell_chrg_trd, gst_trd, stamp_trd, stt_trd, igst_trd, net_amt_trd, etc_trd_applicable, gst_trd_applicable, stt_trd_applicable, net_amt_trd_applicable, sold_qty, note_trd) "
        "VALUES (1, 1, 'C-001', '2026-01-10', 'Alpha Industries Ltd', 'BUY', 'NSE', 10, 100.25, 1.0, 1000.0, 10.0, 0.75, 0.1, 0.0, 1.94, 1.0, 1.0, 0.0, 1014.79, 0.75, 1.94, 1.0, 1014.79, 5, 'buy alpha')"
    )
    conn.execute(
        "INSERT INTO transactions (id_trd, id_stk, cont_no, trd_dt, company_name, trade_type_trd, exchange, qty_trd, wap_unit_trd, brok_unit_trd, price_lot_trd, brok_lot_trd, etc_trd, sebi_trd, sell_chrg_trd, gst_trd, stamp_trd, stt_trd, igst_trd, net_amt_trd, etc_trd_applicable, gst_trd_applicable, stt_trd_applicable, net_amt_trd_applicable, sold_qty, note_trd) "
        "VALUES (2, 2, 'C-001', '2026-01-10', 'Beta Corp Ltd', 'BUY', 'NSE', 10, 200.0, 1.0, 2000.0, 10.0, 0.75, 0.1, 0.0, 1.93, 0.0, 4.0, 0.0, 2016.78, 0.75, 1.93, 4.0, 2016.78, 0, 'buy beta')"
    )
    conn.execute(
        "INSERT INTO transactions (id_trd, id_stk, cont_no, trd_dt, company_name, trade_type_trd, exchange, qty_trd, wap_unit_trd, brok_unit_trd, price_lot_trd, brok_lot_trd, etc_trd, sebi_trd, sell_chrg_trd, gst_trd, stamp_trd, stt_trd, igst_trd, net_amt_trd, etc_trd_applicable, gst_trd_applicable, stt_trd_applicable, net_amt_trd_applicable, sold_qty, note_trd) "
        "VALUES (3, 1, 'C-002', '2026-01-15', 'Alpha Industries Ltd', 'SELL', 'NSE', 5, 240.0, 2.0, 1200.0, 10.0, 0.8, 0.1, 15.0, 1.96, 0.0, 2.0, 0.0, 1170.14, 0.8, 1.96, 2.0, 1170.14, 0, 'sell alpha')"
    )
    conn.execute(
        "INSERT INTO exchange_orders (id_eo, id_trd, exchange_eo, ord_no, ord_dt, trd_no, qty_eo, rate_eo, brok_unit_eo, net_rate_eo, net_total_eo, note_eo) "
        "VALUES (1, 1, 'NSE', 1719470626161412827, '2026-01-10', 1719470626161412829, 10, 100.0, 1.0, 101.0, 1010.0, 'eo1')"
    )
    conn.execute(
        "INSERT INTO sell_records (id_sell, sell_id_trd, buy_id_trd, id_stk, sell_qty, buy_dt, buy_value, sell_dt, sell_value) "
        "VALUES (1, 3, 1, 1, 5, '2026-01-10', 507.40, '2026-01-15', 1170.14)"
    )
    conn.execute(
        "INSERT INTO computed_bank (id_comp_bt, cont_no, comp_bt_dt, comp_bt_type, comp_bt_amt, comp_bt_amt_applicable, comp_bt_desc) "
        "VALUES (1, 'C-001', '2026-01-11', 'DEBIT', 3031.57, 3031.57, 'Buy settlement')"
    )
    conn.execute(
        "INSERT INTO computed_bank (id_comp_bt, cont_no, comp_bt_dt, comp_bt_type, comp_bt_amt, comp_bt_amt_applicable, comp_bt_desc) "
        "VALUES (2, 'C-002', '2026-01-16', 'CREDIT', 1170.14, 1170.00, 'Sell settlement')"
    )
    conn.execute(
        "INSERT INTO actual_bank (id_actu_bt, actu_bt_dt, actu_bt_type, actu_bt_amt, actu_bt_desc) "
        "VALUES (1, '2026-01-11', 'DEBIT', 3031.57, 'Bank debit')"
    )
    conn.execute(
        "INSERT INTO dividends (id_div, id_stk, ex_dt, record_dt, credit_dt, div_type, div_percent, entitled_qty, per_share_amt, tds_amt) "
        "VALUES (1, 1, '2026-02-01', '2026-02-02', '2026-02-10', 'FINAL', 50.0, 10, 5.0, 5.0)"
    )
    conn.execute(
        "INSERT INTO investment_settings_history (id, appetite_amt, overinvestment_capacity_amt, effective_date, created_at, is_backdated, change_reason, source) "
        "VALUES (1, 100000.0, 25000.0, '2026-01-01', '2026-01-01T09:00:00.000000+05:30', 0, '', 'user')"
    )
    conn.execute(
        "INSERT INTO investment_settings_history (id, appetite_amt, overinvestment_capacity_amt, effective_date, created_at, is_backdated, change_reason, source) "
        "VALUES (2, 150000.0, 30000.0, '2026-02-01', '2026-02-01T09:00:00.000000+05:30', 0, 'raise', 'user')"
    )
    conn.execute(
        "INSERT INTO investment_settings (id, source_history_id, appetite_amt, overinvestment_capacity_amt, effective_date, created_at, updated_at) "
        "VALUES (1, 2, 150000.0, 30000.0, '2026-02-01', '2026-02-01T09:00:00.000000+05:30', '2026-02-01T09:00:00.000000+05:30')"
    )
    conn.execute(
        "INSERT INTO advice_log (advice_date, advice_text, status, execution_date, notes) "
        "VALUES ('2026-01-05', 'Hold Alpha', 'Executed', '2026-01-10', 'ok')"
    )
    conn.commit()
    return conn


def test_excel_tables_total_rows_trade_summary_protection_and_formatting_on_full_schema(tmp_path, monkeypatch):
    """Verify all 20 Excel Tables, Total Rows, `trade_summary` formulas, and sheet protection."""
    conn = _full_schema_db(tmp_path / "full_schema.sqlite", monkeypatch)
    try:
        payload = rw.materialize_representations(conn)
    finally:
        conn.close()

    wb = openpyxl.Workbook()
    wb.active.title = "Portfolio"
    wb.create_sheet("Advice_Log")
    rw.create_or_refresh_worksheets(wb, payload)
    xlsx_path = tmp_path / "full_schema.xlsx"
    wb.save(xlsx_path)
    wb.close()
    rw.restore_empty_string_cells(xlsx_path, payload)

    reopened = openpyxl.load_workbook(xlsx_path, data_only=False)
    try:
        rw.verify_worksheets(reopened, payload)

        # 1. Exact 20 Table objects, unique names/IDs, distinct colors, no banding, frozen headers, protection.
        seen_table_names = set()
        seen_table_ids = set()
        seen_styles = set()
        seen_header_colors = set()
        for item in payload:
            sheet_name = rw.TABLE_TO_SHEET[item.name]
            expected_tbl_name = rw.SHEET_TO_TABLE_NAME[sheet_name]
            ws = reopened[sheet_name]
            assert list(ws.tables.keys()) == [expected_tbl_name]
            tbl = ws.tables[expected_tbl_name]
            seen_table_names.add(tbl.displayName)
            seen_table_ids.add(tbl.id)
            seen_styles.add(tbl.tableStyleInfo.name)
            seen_header_colors.add(ws.cell(1, 1).fill.start_color.rgb)

            assert tbl.totalsRowCount == 1
            assert tbl.totalsRowShown is True
            assert tbl.autoFilter is not None
            assert tbl.tableStyleInfo.showRowStripes is False
            assert tbl.tableStyleInfo.showColumnStripes is False
            assert ws.freeze_panes == "A2"
            assert ws.protection.sheet is True
            assert ws.protection.password is None
            assert ws.protection.autoFilter is False
            assert ws.protection.sort is False
            assert ws.protection.selectLockedCells is False
            assert ws.protection.selectUnlockedCells is False
            for r in range(1, ws.max_row + 1):
                for c in range(1, ws.max_column + 1):
                    assert ws.cell(r, c).protection.locked is True
            for c in range(1, ws.max_column + 1):
                w = ws.column_dimensions[openpyxl.utils.get_column_letter(c)].width
                assert 12 <= w <= 45

        assert seen_table_names == set(rw.SHEET_TO_TABLE_NAME.values())
        assert len(seen_table_ids) == 20
        assert len(seen_styles) == 20
        assert len(seen_header_colors) == 20

        # 2. Verify specific Total Row formulas and non-aggregation rules.
        ws_stk = reopened["stocks"]
        stk_cols = {c: i for i, c in enumerate(payload[0].columns, 1)}
        assert ws_stk.cell(4, stk_cols["id_stk"]).value == "Total"
        assert ws_stk.cell(4, stk_cols["stk_code"]).value == "=SUBTOTAL(103,tbl_stocks[stk_code])"
        assert ws_stk.cell(4, stk_cols["total_investment_amt"]).value == "=SUBTOTAL(109,tbl_stocks[total_investment_amt])"
        assert ws_stk.cell(4, stk_cols["curr_avg_price"]).value is None
        assert ws_stk.cell(4, stk_cols["buy_qty"]).value is None
        assert ws_stk.cell(4, stk_cols["current_qty"]).value is None

        ws_tx = reopened["transactions"]
        tx_cols = {c: i for i, c in enumerate(next(x for x in payload if x.name == "transactions").columns, 1)}
        assert ws_tx.cell(5, tx_cols["id_trd"]).value == "Total"
        assert ws_tx.cell(5, tx_cols["cont_no"]).value == "=SUBTOTAL(103,tbl_transactions[cont_no])"
        assert ws_tx.cell(5, tx_cols["brok_lot_trd"]).value == "=SUBTOTAL(109,tbl_transactions[brok_lot_trd])"
        assert ws_tx.cell(5, tx_cols["tax_trd"]).value == "=SUBTOTAL(109,tbl_transactions[tax_trd])"
        assert ws_tx.cell(5, tx_cols["chrg_trd"]).value == "=SUBTOTAL(109,tbl_transactions[chrg_trd])"
        # `error` is a signed calculation residual and must NOT be summed in the Total Row.
        assert ws_tx.cell(5, tx_cols["error"]).value is None
        assert ws_tx.tables["tbl_transactions"].tableColumns[tx_cols["error"] - 1].totalsRowFunction is None
        # `difference_trd` is deliberately retained as a net signed reconciliation difference with note.
        assert ws_tx.cell(5, tx_cols["difference_trd"]).value == "=SUBTOTAL(109,tbl_transactions[difference_trd])"
        assert ws_tx.cell(5, tx_cols["difference_trd"]).comment is not None
        assert ws_tx.cell(5, tx_cols["id_stk"]).value is None
        assert ws_tx.cell(5, tx_cols["qty_trd"]).value is None
        assert ws_tx.cell(5, tx_cols["wap_unit_trd"]).value is None
        assert ws_tx.cell(5, tx_cols["price_lot_trd"]).value is None
        assert ws_tx.cell(5, tx_cols["net_amt_trd"]).value is None

        ws_eo = reopened["exchange_orders"]
        eo_cols = {c: i for i, c in enumerate(next(x for x in payload if x.name == "exchange_orders").columns, 1)}
        assert ws_eo.cell(2, eo_cols["ord_no"]).value == "1719470626161412827"
        assert ws_eo.cell(2, eo_cols["ord_no"]).number_format == "@"
        assert ws_eo.cell(3, eo_cols["ord_no"]).value is None
        assert ws_eo.cell(3, eo_cols["trd_no"]).value is None

        ws_sr = reopened["sell_records"]
        sr_cols = {c: i for i, c in enumerate(next(x for x in payload if x.name == "sell_records").columns, 1)}
        assert ws_sr.cell(3, sr_cols["pnl_amt"]).value == "=SUBTOTAL(109,tbl_sell_records[pnl_amt])"
        assert ws_sr.cell(3, sr_cols["holding_days"]).value == (
            '=IF(SUBTOTAL(102,tbl_sell_records[holding_days])=0,"",SUBTOTAL(101,tbl_sell_records[holding_days]))'
        )
        assert ws_sr.cell(3, sr_cols["sell_qty"]).value is None
        assert ws_sr.cell(3, sr_cols["annual_return_percent"]).value is None

        ws_cb = reopened["computed_bank"]
        cb_cols = {c: i for i, c in enumerate(next(x for x in payload if x.name == "computed_bank").columns, 1)}
        assert ws_cb.cell(4, cb_cols["comp_bt_amt"]).value is None
        assert ws_cb.cell(4, cb_cols["difference_bt"]).value == "=SUBTOTAL(109,tbl_computed_bank[difference_bt])"
        assert ws_cb.cell(4, cb_cols["difference_bt"]).comment is not None

        ws_hist = reopened["investment_settings_history"]
        hist_cols = {c: i for i, c in enumerate(next(x for x in payload if x.name == "investment_settings_history").columns, 1)}
        assert ws_hist.cell(4, hist_cols["appetite_amt"]).value is None
        assert ws_hist.cell(4, hist_cols["overinvestment_capacity_amt"]).value is None

        # 3. Verify trade_summary formulas, compatibility, and protection.
        ws_sum = reopened["trade_summary"]
        assert ws_sum.protection.sheet is True
        assert ws_sum.protection.password is None
        assert ws_sum.freeze_panes == "A5"
        sum_rows = {ws_sum.cell(r, 1).value: r for r in range(5, ws_sum.max_row + 1) if ws_sum.cell(r, 1).value}
        assert ws_sum.cell(sum_rows["Visible Transactions"], 3).value == "=SUBTOTAL(103,tbl_transactions[cont_no])"
        net_row = sum_rows["Net Transaction Amount"]
        assert ws_sum.cell(net_row, 4).value == "=SUBTOTAL(109,tbl_transactions[net_amt_trd])"
        assert ws_sum.cell(net_row, 5).value == f'=IF(C{net_row}=0,"",SUBTOTAL(101,tbl_transactions[net_amt_trd]))'
        assert ws_sum.cell(net_row, 6).value == f'=IF(C{net_row}=0,"",SUBTOTAL(104,tbl_transactions[net_amt_trd]))'
        assert ws_sum.cell(net_row, 7).value == f'=IF(C{net_row}=0,"",SUBTOTAL(105,tbl_transactions[net_amt_trd]))'
        err_row = sum_rows["Reconciliation Error (Signed Residual)"]
        assert ws_sum.cell(err_row, 3).value == "=SUBTOTAL(102,tbl_transactions[error])"
        assert ws_sum.cell(err_row, 4).value is None
        assert ws_sum.cell(err_row, 5).value is None
        assert ws_sum.cell(err_row, 6).value == f'=IF(C{err_row}=0,"",SUBTOTAL(104,tbl_transactions[error]))'
        assert ws_sum.cell(err_row, 7).value == f'=IF(C{err_row}=0,"",SUBTOTAL(105,tbl_transactions[error]))'

        buy_net_row = sum_rows["BUY - Net Transaction Amount"]
        assert "SUMPRODUCT(" in ws_sum.cell(buy_net_row, 3).value
        assert "SUBTOTAL(103,OFFSET(" in ws_sum.cell(buy_net_row, 3).value
        assert ws_sum.cell(buy_net_row, 4).value.startswith(f"=IF(C{buy_net_row}=0,0,SUMPRODUCT(")
        assert ws_sum.cell(buy_net_row, 5).value == f'=IF(C{buy_net_row}=0,"",D{buy_net_row}/C{buy_net_row})'
        max_val = ws_sum.cell(buy_net_row, 6).value
        min_val = ws_sum.cell(buy_net_row, 7).value
        assert isinstance(max_val, openpyxl.worksheet.formula.ArrayFormula)
        assert isinstance(min_val, openpyxl.worksheet.formula.ArrayFormula)
        assert "MAX(IF(" in max_val.text
        assert "MIN(IF(" in min_val.text
        # Confirm no legacy non-filter-responsive or Excel-2019-only functions remain.
        for r in range(1, ws_sum.max_row + 1):
            for c in range(1, ws_sum.max_column + 1):
                f_txt = rw._formula_text(ws_sum.cell(r, c).value)
                if f_txt:
                    assert "_xlfn." not in f_txt
                    for forbidden in rw._DISALLOWED_TRADE_SUMMARY_FUNCTIONS:
                        assert forbidden not in f_txt.upper()
        # Non-additive fields must not appear in trade_summary source columns.
        source_cols = {ws_sum.cell(r, 2).value for r in range(5, ws_sum.max_row + 1) if ws_sum.cell(r, 2).value}
        assert not (source_cols & {"id_trd", "id_stk", "qty_trd", "sold_qty", "wap_unit_trd", "brok_unit_trd"})
    finally:
        reopened.close()


def test_refresh_resize_growth_shrink_empty_and_no_duplicate_tables(tmp_path):
    """Verify `create_or_refresh_worksheets` resizes tables cleanly across growth, shrink, and empty."""
    conn = _db(tmp_path / "resize.sqlite")
    try:
        conn.execute("INSERT INTO contracts VALUES (1, 'c1')")
        conn.commit()
        payload_1 = rw.materialize_representations(conn)

        wb = openpyxl.Workbook()
        wb.active.title = "Portfolio"
        rw.create_or_refresh_worksheets(wb, payload_1)
        assert wb["contracts"].tables["tbl_contracts"].ref == "A1:B3"
        assert wb["contracts"].max_row == 3

        # Growth: 1 -> 3 rows.
        conn.execute("INSERT INTO contracts VALUES (2, 'c2')")
        conn.execute("INSERT INTO contracts VALUES (3, 'c3')")
        conn.commit()
        payload_3 = rw.materialize_representations(conn)
        rw.create_or_refresh_worksheets(wb, payload_3)
        assert list(wb["contracts"].tables.keys()) == ["tbl_contracts"]
        assert wb["contracts"].tables["tbl_contracts"].ref == "A1:B5"
        assert wb["contracts"].max_row == 5
        assert wb["contracts"]["A5"].value == "Total"
        assert wb.sheetnames.count("trade_summary") == 1

        # Shrink: 3 -> 1 row.
        conn.execute("DELETE FROM contracts WHERE id > 1")
        conn.commit()
        payload_shrink = rw.materialize_representations(conn)
        rw.create_or_refresh_worksheets(wb, payload_shrink)
        assert list(wb["contracts"].tables.keys()) == ["tbl_contracts"]
        assert wb["contracts"].tables["tbl_contracts"].ref == "A1:B3"
        assert wb["contracts"].max_row == 3
        assert wb["contracts"]["A3"].value == "Total"

        # Become empty: 1 -> 0 rows.
        conn.execute("DELETE FROM contracts")
        conn.commit()
        payload_empty = rw.materialize_representations(conn)
        rw.create_or_refresh_worksheets(wb, payload_empty)
        assert list(wb["contracts"].tables.keys()) == ["tbl_contracts"]
        assert wb["contracts"].tables["tbl_contracts"].ref == "A1:B3"
        assert wb["contracts"].max_row == 3
        assert wb["contracts"]["A2"].value is None
        assert wb["contracts"]["B2"].value is None
        assert wb["contracts"]["A3"].value == "Total"
        rw.verify_worksheets(wb, payload_empty)
    finally:
        conn.close()
        wb.close()


def test_total_row_aggregation_map_exclusions_and_net_differences(tmp_path, monkeypatch):
    """Verify `_TOTAL_ROW_SPECS` excludes non-additive columns and retains signed differences."""
    conn = _full_schema_db(tmp_path / "agg_map.sqlite", monkeypatch)
    try:
        payload = rw.materialize_representations(conn)
    finally:
        conn.close()

    by_name = {item.name: item for item in payload}

    # Explicit exclusions: residuals, IDs, dates, prices, rates, cross-stock qtys, mixed-sign unsigned amounts.
    assert "error" not in rw._TOTAL_ROW_SPECS["transactions"]
    assert "no_of_trades" in rw._TOTAL_ROW_SPECS["contracts"]
    assert rw._TOTAL_ROW_SPECS["contracts"]["no_of_trades"] == "sum"

    excluded_samples = {
        "stocks": {"id_stk", "isin", "face_value", "tick", "is_active", "is_etf", "curr_avg_price", "buy_qty", "sell_qty", "current_qty"},
        "contracts": {"id_cont", "trd_dt", "settle_no", "settle_dt", "net_amt_cont", "net_amt_cont_applicable"},
        "transactions": {"id_trd", "id_stk", "trd_dt", "qty_trd", "wap_unit_trd", "brok_unit_trd", "price_lot_trd", "net_amt_trd", "net_amt_trd_applicable", "error", "sold_qty"},
        "exchange_orders": {"id_eo", "id_trd", "ord_no", "ord_dt", "trd_no", "qty_eo", "rate_eo", "brok_unit_eo", "net_rate_eo", "net_total_eo"},
        "sell_records": {"id_sell", "sell_id_trd", "buy_id_trd", "id_stk", "sell_qty", "sell_dt", "annual_return_percent"},
        "computed_bank": {"id_comp_bt", "comp_bt_dt", "comp_bt_amt", "comp_bt_amt_applicable"},
        "actual_bank": {"id_actu_bt", "actu_bt_dt", "actu_bt_amt"},
        "dividends": {"id_div", "id_stk", "div_percent", "entitled_qty", "per_share_amt"},
        "investment_settings_history": {"id", "appetite_amt", "overinvestment_capacity_amt", "is_backdated"},
    }
    for table_name, disallowed_cols in excluded_samples.items():
        specs = rw._TOTAL_ROW_SPECS[table_name]
        assert not (set(specs) & disallowed_cols)
        assert disallowed_cols.issubset(set(by_name[table_name].columns))

    # Deliberately retained signed net reconciliation differences.
    for table_name, col_name in (
        ("contracts", "difference_cont"),
        ("transactions", "difference_trd"),
        ("computed_bank", "difference_bt"),
    ):
        assert rw._TOTAL_ROW_SPECS[table_name][col_name] == "sum"
        assert (table_name, col_name) in rw._NET_RECONCILIATION_DIFFERENCE_COLS


def test_protection_and_formula_verification_rejects_tampering(tmp_path, monkeypatch):
    """Verify `verify_worksheets` catches tampered protection flags, unlocked cells, passwords, and legacy formulas."""
    conn = _full_schema_db(tmp_path / "tamper.sqlite", monkeypatch)
    try:
        payload = rw.materialize_representations(conn)
    finally:
        conn.close()

    wb = openpyxl.Workbook()
    rw.create_or_refresh_worksheets(wb, payload)
    try:
        rw.verify_worksheets(wb, payload)

        # Tampering with protection flags (restriction turned on for sort or autoFilter) must fail.
        wb["transactions"].protection.sort = True
        with pytest.raises(ValueError, match="Unexpected protection restriction flags"):
            rw.verify_worksheets(wb, payload)
        wb["transactions"].protection.sort = False

        wb["transactions"].protection.autoFilter = True
        with pytest.raises(ValueError, match="Unexpected protection restriction flags"):
            rw.verify_worksheets(wb, payload)
        wb["transactions"].protection.autoFilter = False

        # Disabling any required protection restriction must fail.
        for attr in ("objects", "scenarios", "insertHyperlinks", "pivotTables"):
            assert getattr(wb["transactions"].protection, attr) is True
            setattr(wb["transactions"].protection, attr, False)
            with pytest.raises(ValueError, match=rf"Expected protection restriction\(s\) missing.*{attr}"):
                rw.verify_worksheets(wb, payload)
            setattr(wb["transactions"].protection, attr, True)

        # Unlocked cell on protected worksheet must fail.
        wb["trade_summary"]["A1"].protection = openpyxl.styles.Protection(locked=False)
        with pytest.raises(ValueError, match="Unlocked cell found"):
            rw.verify_worksheets(wb, payload)
        wb["trade_summary"]["A1"].protection = rw._LOCKED_CELL

        # Legacy non-filter-responsive formula in trade_summary must fail.
        ws_sum = wb["trade_summary"]
        buy_net_row = next(
            r for r in range(5, ws_sum.max_row + 1)
            if ws_sum.cell(r, 1).value == "BUY - Net Transaction Amount"
        )
        orig_formula = ws_sum.cell(buy_net_row, 4).value
        ws_sum.cell(buy_net_row, 4, '=SUMIF(tbl_transactions[trade_type_trd],"BUY",tbl_transactions[net_amt_trd])')
        with pytest.raises(ValueError, match="Non-filter-responsive or incompatible function"):
            rw.verify_worksheets(wb, payload)
        ws_sum.cell(buy_net_row, 4, orig_formula)

        # Password protection must fail (tested last since openpyxl password setter hashes non-None values).
        wb["stocks"].protection.password = "secret"
        with pytest.raises(ValueError, match="Unexpected password protection"):
            rw.verify_worksheets(wb, payload)
    finally:
        wb.close()


def _has_win32com() -> bool:
    import importlib.util
    return importlib.util.find_spec("win32com.client") is not None


@pytest.mark.skipif(not _has_win32com(), reason="pywin32 unavailable")
def test_excel_com_formula_evaluation_filtering_edge_cases_and_protection(tmp_path, monkeypatch):
    """Verify Excel COM formula evaluation, AutoFilter recalculation, protection, and table resize."""
    import gc
    import pythoncom
    import win32com.client

    def _export_to_path(conn, xlsx_path, existing_wb=None):
        payload = rw.materialize_representations(conn)
        wb = existing_wb if existing_wb is not None else openpyxl.Workbook()
        if existing_wb is None:
            wb.active.title = "Portfolio"
            wb.create_sheet("Advice_Log")
        rw.create_or_refresh_worksheets(wb, payload)
        wb.save(xlsx_path)
        wb.close()
        rw.restore_empty_string_cells(xlsx_path, payload)
        reopened = openpyxl.load_workbook(xlsx_path, data_only=False)
        try:
            rw.verify_worksheets(reopened, payload)
        finally:
            reopened.close()
        return payload

    def _summary_map(ews_sum):
        out = {}
        last_r = ews_sum.UsedRange.Rows.Count
        for r in range(5, last_r + 1):
            label = ews_sum.Cells(r, 1).Value
            if label:
                out[label] = tuple(ews_sum.Cells(r, c).Value for c in range(3, 8))
        return out

    pythoncom.CoInitialize()
    excel = None
    try:
        try:
            excel = win32com.client.DispatchEx("Excel.Application")
        except Exception as exc:
            pytest.skip(f"Microsoft Excel COM automation unavailable: {exc}")
        excel.Visible = False
        excel.DisplayAlerts = False
        # Scenario 1: Empty tables (empty transactions & sell_records -> no #DIV/0!, #VALUE!, or misleading zeros).
        db_empty = tmp_path / "com_empty.sqlite"
        conn = _full_schema_db(db_empty, monkeypatch)
        conn.execute("DELETE FROM sell_records")
        conn.execute("DELETE FROM transactions")
        conn.commit()
        empty_xlsx = tmp_path / "com_empty.xlsx"
        payload_empty = _export_to_path(conn, empty_xlsx)
        conn.close()
        sr_cols = {c: i for i, c in enumerate(next(x for x in payload_empty if x.name == "sell_records").columns, 1)}

        ewb = excel.Workbooks.Open(str(empty_xlsx.resolve()))
        try:
            excel.CalculateFullRebuild()
            smap = _summary_map(ewb.Sheets("trade_summary"))
            assert smap["Visible Transactions"][0] == 0.0
            assert smap["Net Transaction Amount"] == (0.0, 0.0, "", "", "")
            assert smap["BUY - Net Transaction Amount"] == (0.0, 0.0, "", "", "")
            assert smap["SELL - Net Transaction Amount"] == (0.0, 0.0, "", "", "")
            assert smap["Reconciliation Error (Signed Residual)"] == (0.0, None, None, "", "")
            ews_sr = ewb.Sheets("sell_records")
            assert ews_sr.Cells(3, sr_cols["holding_days"]).Value == ""  # holding_days average on empty sell_records
            assert ews_sr.Cells(3, sr_cols["annual_return_percent"]).Value is None
        finally:
            ewb.Close(SaveChanges=False)
            ewb = None

        # Scenario 2: Single-row BUY-only with zero brokerage (`brok_lot_trd = 0.0`).
        db_single = tmp_path / "com_single.sqlite"
        conn = _full_schema_db(db_single, monkeypatch)
        conn.execute("DELETE FROM sell_records")
        conn.execute("DELETE FROM transactions WHERE id_trd > 1")
        conn.execute("UPDATE transactions SET brok_unit_trd=0.0, brok_lot_trd=0.0 WHERE id_trd=1")
        conn.commit()
        single_xlsx = tmp_path / "com_single.xlsx"
        _export_to_path(conn, single_xlsx)
        conn.close()

        ewb = excel.Workbooks.Open(str(single_xlsx.resolve()))
        try:
            excel.CalculateFullRebuild()
            smap = _summary_map(ewb.Sheets("trade_summary"))
            assert smap["BUY - Total Brokerage"] == (1.0, 0.0, 0.0, 0.0, 0.0)
            assert smap["SELL - Total Brokerage"] == (0.0, 0.0, "", "", "")
            assert smap["BUY - Net Transaction Amount"] == (1.0, 1014.79, 1014.79, 1014.79, 1014.79)
            assert smap["SELL - Net Transaction Amount"] == (0.0, 0.0, "", "", "")
        finally:
            ewb.Close(SaveChanges=False)
            ewb = None

        # Scenario 3: Single-row SELL-only.
        db_sell = tmp_path / "com_sell.sqlite"
        conn = _full_schema_db(db_sell, monkeypatch)
        conn.execute("DELETE FROM sell_records")
        conn.execute("DELETE FROM transactions WHERE id_trd < 3")
        conn.commit()
        sell_xlsx = tmp_path / "com_sell.xlsx"
        _export_to_path(conn, sell_xlsx)
        conn.close()

        ewb = excel.Workbooks.Open(str(sell_xlsx.resolve()))
        try:
            excel.CalculateFullRebuild()
            smap = _summary_map(ewb.Sheets("trade_summary"))
            assert smap["BUY - Gross Lot Value"] == (0.0, 0.0, "", "", "")
            assert smap["SELL - Gross Lot Value"] == (1.0, 1200.0, 1200.0, 1200.0, 1200.0)
        finally:
            ewb.Close(SaveChanges=False)
            ewb = None

        # Scenario 4: Mixed BUY/SELL with zero values, negative signed differences, cancelling `error` residuals,
        # AutoFilter filtering in Excel, protection verification, and refresh after growth/shrinkage.
        db_mixed = tmp_path / "com_mixed.sqlite"
        conn = _full_schema_db(db_mixed, monkeypatch)
        # Adjust net_amt_trd / net_amt_trd_applicable to introduce signed `error` residuals (+0.05 and -0.05)
        # and negative/positive `difference_trd` (-5.00 and +2.00) plus zero brokerage on id_trd=2.
        # Row 1 (BUY, Alpha): price=1000, tax=3.94, chrg=10.85 -> expected net=1014.79; set net_amt_trd=1014.84 (error=+0.05), app=1019.84 (diff=-5.00)
        conn.execute(
            "UPDATE transactions SET net_amt_trd=1014.84, net_amt_trd_applicable=1019.84 WHERE id_trd=1"
        )
        # Row 2 (BUY, Beta): price=2000, brok=0, tax=5.93, chrg=0.85 -> expected net=2006.78; set net_amt_trd=2006.73 (error=-0.05), app=2004.73 (diff=+2.00)
        conn.execute(
            "UPDATE transactions SET brok_unit_trd=0.0, brok_lot_trd=0.0, net_amt_trd=2006.73, net_amt_trd_applicable=2004.73 WHERE id_trd=2"
        )
        # Row 3 (SELL, Alpha): price=1200, tax=3.96, chrg=25.9 -> expected net=1170.14 (error=0.0), app=1170.14 (diff=0.0)
        conn.commit()
        mixed_xlsx = tmp_path / "com_mixed.xlsx"
        payload_mixed = _export_to_path(conn, mixed_xlsx)

        ewb = excel.Workbooks.Open(str(mixed_xlsx.resolve()))
        try:
            excel.CalculateFullRebuild()
            ews_tx = ewb.Sheets("transactions")
            ews_sum = ewb.Sheets("trade_summary")

            # Protection properties and blocked cell edit verified in Excel COM.
            prot = ews_tx.Protection
            assert ews_tx.ProtectContents is True
            assert prot.AllowFiltering is True
            assert prot.AllowSorting is True
            assert prot.AllowFormattingCells is False
            assert prot.AllowInsertingRows is False
            assert prot.AllowDeletingRows is False
            assert ews_tx.EnableSelection == 0  # xlNoRestrictions
            with pytest.raises(Exception):
                ews_tx.Cells(2, 2).Value = "tamper"

            tx_cols = {c: i for i, c in enumerate(next(x for x in payload_mixed if x.name == "transactions").columns, 1)}
            # Total Row: `error` blank, `difference_trd` = -5 + 2 + 0 = -3.0.
            assert ews_tx.Cells(5, tx_cols["error"]).Value is None
            assert ews_tx.Cells(5, tx_cols["difference_trd"]).Value == pytest.approx(-3.0, abs=1e-9)

            smap = _summary_map(ews_sum)
            assert smap["Visible Transactions"][0] == 3.0
            assert smap["Reconciliation Error (Signed Residual)"][0] == 3.0
            assert smap["Reconciliation Error (Signed Residual)"][1] is None
            assert smap["Reconciliation Error (Signed Residual)"][2] is None
            assert smap["Reconciliation Error (Signed Residual)"][3] == pytest.approx(0.05, abs=1e-9)
            assert smap["Reconciliation Error (Signed Residual)"][4] == pytest.approx(-0.05, abs=1e-9)
            assert smap["Net Reconciliation Difference (Signed)"][1] == pytest.approx(-3.0, abs=1e-9)
            assert smap["Net Reconciliation Difference (Signed)"][3] == pytest.approx(2.0, abs=1e-9)
            assert smap["Net Reconciliation Difference (Signed)"][4] == pytest.approx(-5.0, abs=1e-9)
            assert smap["BUY - Total Brokerage"] == (2.0, 10.0, 5.0, 10.0, 0.0)
            assert smap["BUY - Net Transaction Amount"] == (2.0, 3021.57, 1510.785, 2006.73, 1014.84)
            assert smap["SELL - Net Transaction Amount"] == (1.0, 1170.14, 1170.14, 1170.14, 1170.14)

            # Filter tbl_transactions to company_name == "Alpha Industries Ltd" (row 1 BUY + row 3 SELL).
            # Unprotect in COM solely to invoke programmatic ListObject.Range.AutoFilter method, then re-protect.
            ews_tx.Unprotect()
            lo = ews_tx.ListObjects("tbl_transactions")
            lo.Range.AutoFilter(Field=tx_cols["company_name"], Criteria1="Alpha Industries Ltd")
            ews_tx.Protect(AllowFiltering=True, AllowSorting=True)
            excel.CalculateFullRebuild()

            smap_alpha = _summary_map(ews_sum)
            assert smap_alpha["Visible Transactions"][0] == 2.0
            assert smap_alpha["BUY - Total Brokerage"] == (1.0, 10.0, 10.0, 10.0, 10.0)
            assert smap_alpha["BUY - Net Transaction Amount"] == (1.0, 1014.84, 1014.84, 1014.84, 1014.84)
            assert smap_alpha["SELL - Net Transaction Amount"] == (1.0, 1170.14, 1170.14, 1170.14, 1170.14)
            assert smap_alpha["Reconciliation Error (Signed Residual)"][3] == pytest.approx(0.05, abs=1e-9)
            assert smap_alpha["Reconciliation Error (Signed Residual)"][4] == pytest.approx(0.0, abs=1e-9)

            # Filter to SELL only -> BUY must become Count=0, SUM=0, AVG/MAX/MIN="".
            ews_tx.Unprotect()
            lo.AutoFilter.ShowAllData()
            lo.Range.AutoFilter(Field=tx_cols["trade_type_trd"], Criteria1="SELL")
            ews_tx.Protect(AllowFiltering=True, AllowSorting=True)
            excel.CalculateFullRebuild()

            smap_sell = _summary_map(ews_sum)
            assert smap_sell["Visible Transactions"][0] == 1.0
            assert smap_sell["BUY - Net Transaction Amount"] == (0.0, 0.0, "", "", "")
            assert smap_sell["SELL - Net Transaction Amount"] == (1.0, 1170.14, 1170.14, 1170.14, 1170.14)

            # Filter to zero visible rows -> all metrics show Count=0, SUM=0, AVG/MAX/MIN="".
            ews_tx.Unprotect()
            lo.AutoFilter.ShowAllData()
            lo.Range.AutoFilter(Field=tx_cols["company_name"], Criteria1="NoSuchCompany")
            ews_tx.Protect(AllowFiltering=True, AllowSorting=True)
            excel.CalculateFullRebuild()

            smap_none = _summary_map(ews_sum)
            assert smap_none["Visible Transactions"][0] == 0.0
            assert smap_none["BUY - Net Transaction Amount"] == (0.0, 0.0, "", "", "")
            assert smap_none["SELL - Net Transaction Amount"] == (0.0, 0.0, "", "", "")
        finally:
            prot = lo = ews_tx = ews_sum = None
            ewb.Close(SaveChanges=False)
            ewb = None

        # Refresh after shrinkage (delete row 2 -> 2 rows left) and verify Excel recalculates updated Table range.
        conn.execute("DELETE FROM transactions WHERE id_trd=2")
        conn.commit()
        existing = openpyxl.load_workbook(mixed_xlsx)
        _export_to_path(conn, mixed_xlsx, existing_wb=existing)

        ewb = excel.Workbooks.Open(str(mixed_xlsx.resolve()))
        try:
            excel.CalculateFullRebuild()
            smap_shrunk = _summary_map(ewb.Sheets("trade_summary"))
            assert smap_shrunk["Visible Transactions"][0] == 2.0
            assert smap_shrunk["BUY - Net Transaction Amount"] == (1.0, 1014.84, 1014.84, 1014.84, 1014.84)
            assert smap_shrunk["SELL - Net Transaction Amount"] == (1.0, 1170.14, 1170.14, 1170.14, 1170.14)
        finally:
            ewb.Close(SaveChanges=False)
            ewb = None

        # Refresh after growth (insert row 4 -> 3 rows) and verify Excel recalculates grown Table range.
        conn.execute(
            "INSERT INTO transactions (id_trd, id_stk, cont_no, trd_dt, company_name, trade_type_trd, exchange, qty_trd, wap_unit_trd, brok_unit_trd, price_lot_trd, brok_lot_trd, etc_trd, sebi_trd, sell_chrg_trd, gst_trd, stamp_trd, stt_trd, igst_trd, net_amt_trd, etc_trd_applicable, gst_trd_applicable, stt_trd_applicable, net_amt_trd_applicable, sold_qty, note_trd) "
            "VALUES (4, 2, 'C-001', '2026-01-12', 'Beta Corp Ltd', 'BUY', 'NSE', 5, 300.0, 1.0, 1500.0, 5.0, 0.5, 0.05, 0.0, 1.0, 0.5, 1.5, 0.0, 1508.55, 0.5, 1.0, 1.5, 1508.55, 0, 'buy beta 2')"
        )
        conn.commit()
        existing = openpyxl.load_workbook(mixed_xlsx)
        _export_to_path(conn, mixed_xlsx, existing_wb=existing)
        conn.close()

        ewb = excel.Workbooks.Open(str(mixed_xlsx.resolve()))
        try:
            excel.CalculateFullRebuild()
            smap_grown = _summary_map(ewb.Sheets("trade_summary"))
            assert smap_grown["Visible Transactions"][0] == 3.0
            assert smap_grown["BUY - Net Transaction Amount"] == (2.0, 2523.39, 1261.695, 1508.55, 1014.84)
            assert smap_grown["SELL - Net Transaction Amount"] == (1.0, 1170.14, 1170.14, 1170.14, 1170.14)
        finally:
            ewb.Close(SaveChanges=False)
            ewb = None
    finally:
        ews_sr = None
        gc.collect()
        if excel is not None:
            excel.Quit()
            del excel
        gc.collect()
        pythoncom.CoUninitialize()
