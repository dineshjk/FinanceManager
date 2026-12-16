# -*- coding: utf-8 -*-
# tests/test_local_settings_and_s109.py
"""
Tests for Local User Settings, Bank Import Dialog Resolution, & Hygiene Checks.

This test suite verifies `Shared.local_settings` path resolution and validation,
`BankMan.bank_import_excel` file-dialog default integration, `finance_dashboard`
background wiring in an isolated subprocess, generic BankMan seeding, and repository
AST/sanitisation/README checks.

Key Scenarios Tested:
    • `local_settings` defaults, APPDATA/home fallback, path expansion, and safe error handling.
    • `merge_missing_local_settings` preserving existing keys and rejecting corrupt JSON.
    • `resolve_bank_import_dialog_options` and mocked `import_from_excel` staging inserts.
    • Dashboard background resolution, BankMan budget-head seeding, AST parse, and hygiene checks.
"""

import ast
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys

import openpyxl
import pytest

from Shared import local_settings


REPO_ROOT = Path(__file__).resolve().parent.parent


def test_local_settings_absent_returns_defaults(tmp_path, monkeypatch):
    """Verify `load_local_settings` returns None defaults when no settings file exists."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    loaded = local_settings.load_local_settings(project_root=tmp_path)
    assert loaded == {
        "bank_import_default_path": None,
        "dashboard_background_image": None,
    }


def test_local_settings_path_appdata_and_fallback(tmp_path, monkeypatch):
    """Verify `get_local_settings_path` uses `%APPDATA%` when set and `~/.config` otherwise."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert local_settings.get_local_settings_path() == (
        tmp_path / "Roaming" / "FinanceManager" / "settings.json"
    )
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "Home"))
    assert local_settings.get_local_settings_path() == (
        tmp_path / "Home" / ".config" / "FinanceManager" / "settings.json"
    )


def test_local_settings_valid_expands_env_tilde_and_relative_image(tmp_path, monkeypatch):
    """Verify `load_local_settings` expands `~`, env vars, and relative paths and drops unknown keys."""
    fake_home = tmp_path / "user_home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.delenv("HOMEDRIVE", raising=False)
    monkeypatch.delenv("HOMEPATH", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("FM_TEST_DIR", str(tmp_path / "env_dir"))

    settings_file = tmp_path / "settings.json"
    settings_file.write_text(
        json.dumps(
            {
                "bank_import_default_path": "~/Statements/sample.xlsx",
                "dashboard_background_image": "Pics/custom_bg.png",
                "unknown_extra_key": {"keep": True},
            }
        ),
        encoding="utf-8",
    )

    loaded = local_settings.load_local_settings(
        settings_file, project_root=tmp_path
    )
    expected_tilde_path = os.path.normpath(
        str(fake_home / "Statements" / "sample.xlsx")
    )
    assert loaded["bank_import_default_path"] == expected_tilde_path
    assert loaded["dashboard_background_image"] == os.path.normpath(
        str(tmp_path / "Pics" / "custom_bg.png")
    )
    assert "unknown_extra_key" not in loaded

    settings_env = tmp_path / "settings_env.json"
    settings_env.write_text(
        json.dumps(
            {
                "bank_import_default_path": "%FM_TEST_DIR%/book.xlsm",
                "dashboard_background_image": "%FM_TEST_DIR%/wall.jpg",
            }
        ),
        encoding="utf-8",
    )
    loaded_env = local_settings.load_local_settings(
        settings_env, project_root=tmp_path
    )
    assert loaded_env["bank_import_default_path"] == str(
        tmp_path / "env_dir" / "book.xlsm"
    )
    assert loaded_env["dashboard_background_image"] == str(
        tmp_path / "env_dir" / "wall.jpg"
    )


@pytest.mark.parametrize(
    "payload",
    [
        "{not valid json",
        json.dumps(["wrong", "root", "type"]),
        json.dumps("scalar_root"),
        json.dumps(
            {
                "bank_import_default_path": 12345,
                "dashboard_background_image": "   ",
            }
        ),
        json.dumps(
            {
                "bank_import_default_path": "",
                "dashboard_background_image": ["bad"],
            }
        ),
    ],
)
def test_local_settings_invalid_inputs_fail_safely_without_leaking_values(
    tmp_path, caplog, capsys, payload
):
    """Verify malformed JSON or invalid field types fall back to defaults with no output/warnings."""
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(payload, encoding="utf-8")

    import warnings

    caplog.clear()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        loaded = local_settings.load_local_settings(settings_file, project_root=tmp_path)
    assert loaded == {
        "bank_import_default_path": None,
        "dashboard_background_image": None,
    }
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    assert caplog.text == ""
    for w in caught:
        msg = str(w.message)
        assert "12345" not in msg
        assert "bad" not in msg


def test_merge_missing_local_settings_preserves_existing_and_refuses_corrupt(tmp_path):
    """Verify `merge_missing_local_settings` keeps existing keys and rejects corrupt JSON."""
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(
        json.dumps(
            {
                "bank_import_default_path": "C:/user/chosen.xlsx",
                "custom_note": "preserve-me",
            }
        ),
        encoding="utf-8",
    )

    local_settings.merge_missing_local_settings(
        {
            "bank_import_default_path": "C:/migrated/should_not_overwrite.xlsx",
            "dashboard_background_image": "Pics/bg.jpg",
        },
        settings_path=settings_file,
    )
    merged = json.loads(settings_file.read_text(encoding="utf-8"))
    assert merged["bank_import_default_path"] == "C:/user/chosen.xlsx"
    assert merged["dashboard_background_image"] == "Pics/bg.jpg"
    assert merged["custom_note"] == "preserve-me"

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{bad json", encoding="utf-8")
    with pytest.raises(ValueError):
        local_settings.merge_missing_local_settings(
            {"bank_import_default_path": "C:/a.xlsx"}, settings_path=corrupt
        )
    assert corrupt.read_text(encoding="utf-8") == "{bad json"


def test_bank_import_dialog_resolution_and_mocked_import(tmp_path, monkeypatch):
    """Verify `resolve_bank_import_dialog_options` and mocked `import_from_excel` staging flow."""
    from BankMan import bank_import_excel

    fake_home = tmp_path / "home"
    docs_dir = fake_home / "Documents"
    docs_dir.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    stmt_dir = tmp_path / "statements"
    stmt_dir.mkdir()
    stmt_file = stmt_dir / "sample_passbook.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(
        [
            "General Serial",
            "Value Date",
            "Transaction Date",
            "Cheque Number",
            "Transaction Remarks",
            "Withdrawal Amount",
            "Deposit Amount",
            "Balance (INR )",
            "User Remark",
        ]
    )
    ws.append([1, "2026-01-10", "2026-01-10", "", "Test Entry", 100.0, 0.0, 900.0, "Note"])
    wb.save(stmt_file)
    wb.close()

    # 1. File path in local settings -> parent as initialdir, basename as initialfile
    settings_file = tmp_path / "appdata" / "FinanceManager" / "settings.json"
    settings_file.parent.mkdir(parents=True)
    settings_file.write_text(
        json.dumps({"bank_import_default_path": str(stmt_file)}),
        encoding="utf-8",
    )
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))

    assert local_settings.resolve_bank_import_dialog_options() == (
        str(stmt_dir),
        "sample_passbook.xlsx",
    )

    # 2. Directory path in local settings -> directory as initialdir, no initialfile
    settings_file.write_text(
        json.dumps({"bank_import_default_path": str(stmt_dir)}),
        encoding="utf-8",
    )
    assert local_settings.resolve_bank_import_dialog_options() == (str(stmt_dir), None)

    # 3. Unusable path -> Documents fallback
    settings_file.write_text(
        json.dumps({"bank_import_default_path": str(tmp_path / "no_such_dir" / "x.xlsx")}),
        encoding="utf-8",
    )
    assert local_settings.resolve_bank_import_dialog_options() == (str(docs_dir), None)

    # 4. Explicit default_path overrides local settings
    explicit = tmp_path / "explicit_dir" / "explicit.xlsm"
    assert local_settings.resolve_bank_import_dialog_options(str(explicit)) == (
        str(tmp_path / "explicit_dir"),
        "explicit.xlsm",
    )

    # 5. Cancellation and staging import behaviour with isolated DB and mocked dialog
    db_path = tmp_path / "isolated_bank.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE bank_transactions (
            id INTEGER PRIMARY KEY,
            account_id INTEGER,
            trans_date TEXT,
            withdrawal_amount REAL,
            deposit_amount REAL,
            balance_after REAL
        )
        """
    )
    conn.commit()
    conn.close()

    dialog_calls = []
    info_calls = []

    def fake_cancel(**kwargs):
        dialog_calls.append(kwargs)
        return ""

    monkeypatch.setattr(bank_import_excel.filedialog, "askopenfilename", fake_cancel)
    monkeypatch.setattr(
        bank_import_excel.messagebox,
        "showinfo",
        lambda title, msg: info_calls.append((title, msg)),
    )
    assert bank_import_excel.import_from_excel(str(db_path)) is None
    assert dialog_calls[-1]["initialdir"] == str(docs_dir)
    assert "initialfile" not in dialog_calls[-1]

    def fake_select(**kwargs):
        dialog_calls.append(kwargs)
        return str(stmt_file)

    monkeypatch.setattr(bank_import_excel.filedialog, "askopenfilename", fake_select)
    inserted = bank_import_excel.import_from_excel(
        str(db_path), account_id=2, default_path=str(stmt_file)
    )
    assert inserted == 1
    assert dialog_calls[-1]["initialdir"] == str(stmt_dir)
    assert dialog_calls[-1]["initialfile"] == "sample_passbook.xlsx"
    assert info_calls and "Imported 1 new rows" in info_calls[-1][1]

    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT account_id, bank_desc, withdrawal_amount, is_processed FROM bank_transactions_staging"
        ).fetchall()
    finally:
        conn.close()
    assert rows == [(2, "Test Entry", 100.0, 0)]


def test_dashboard_background_resolution_and_main_wiring(tmp_path, monkeypatch):
    """Verify `resolve_dashboard_background_image` and `finance_dashboard.main` config wiring."""
    pics = tmp_path / "Pics"
    pics.mkdir()
    settings_file = tmp_path / "appdata" / "FinanceManager" / "settings.json"
    settings_file.parent.mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))

    # Missing config and no generic images -> None (plain theme)
    assert (
        local_settings.resolve_dashboard_background_image(
            pics_dir=pics, project_root=tmp_path
        )
        is None
    )

    # Configured missing path -> falls back to generic dashboard_bg.jpg if present
    settings_file.write_text(
        json.dumps({"dashboard_background_image": "Pics/missing.jpg"}),
        encoding="utf-8",
    )
    generic_jpg = pics / "dashboard_bg.jpg"
    generic_jpg.write_bytes(b"stub")
    assert local_settings.resolve_dashboard_background_image(
        pics_dir=pics, project_root=tmp_path
    ) == str(generic_jpg)

    # Configured existing image takes precedence over generic fallback
    custom_img = pics / "selected_wall.png"
    custom_img.write_bytes(b"stub2")
    settings_file.write_text(
        json.dumps({"dashboard_background_image": "Pics/selected_wall.png"}),
        encoding="utf-8",
    )
    assert local_settings.resolve_dashboard_background_image(
        pics_dir=pics, project_root=tmp_path
    ) == str(custom_img)

    # Run finance_dashboard import and main() wiring in an isolated subprocess so
    # Shared.globals import-time logging, log-directory creation, and
    # socket.getaddrinfo patching cannot contaminate the pytest process or repo logs.
    real_log_dir = REPO_ROOT / "log"
    real_log_file = real_log_dir / "stock_portfolio.log"
    log_dir_existed_before = real_log_dir.exists()
    log_file_stat_before = (
        (real_log_file.stat().st_size, real_log_file.stat().st_mtime_ns)
        if real_log_file.exists()
        else None
    )
    orig_getaddrinfo = socket.getaddrinfo

    child_log_dir = tmp_path / "child_log"
    child_script = """
import logging
import os
from pathlib import Path

repo_root = Path(os.environ["FM_TEST_REPO_ROOT"])
child_log_dir = Path(os.environ["FM_TEST_CHILD_LOG_DIR"])
child_log_dir.mkdir(parents=True, exist_ok=True)
real_log_dir_norm = os.path.normcase(os.path.abspath(str(repo_root / "log")))
custom_img = os.environ["FM_TEST_CUSTOM_IMG"]

orig_makedirs = os.makedirs
orig_basic_config = logging.basicConfig
orig_file_handler_init = logging.FileHandler.__init__


def _is_real_log_path(raw_path):
    if not raw_path:
        return False
    norm = os.path.normcase(os.path.abspath(os.fspath(raw_path)))
    return norm == real_log_dir_norm or norm.startswith(real_log_dir_norm + os.sep)


def _guarded_makedirs(name, mode=0o777, exist_ok=False):
    if _is_real_log_path(name):
        return orig_makedirs(str(child_log_dir), mode=mode, exist_ok=True)
    return orig_makedirs(name, mode=mode, exist_ok=exist_ok)


def _guarded_file_handler_init(self, filename, mode="a", encoding=None, delay=False, errors=None):
    if _is_real_log_path(filename):
        filename = str(child_log_dir / "isolated_dashboard_test.log")
    return orig_file_handler_init(
        self, filename, mode=mode, encoding=encoding, delay=delay, errors=errors
    )


def _guarded_basic_config(**kwargs):
    filename = kwargs.get("filename")
    if filename and _is_real_log_path(filename):
        kwargs = dict(kwargs)
        kwargs["filename"] = str(child_log_dir / "isolated_dashboard_test.log")
    return orig_basic_config(**kwargs)


os.makedirs = _guarded_makedirs
logging.FileHandler.__init__ = _guarded_file_handler_init
logging.basicConfig = _guarded_basic_config

import finance_dashboard

for handler in list(logging.getLogger().handlers):
    if isinstance(handler, logging.FileHandler):
        assert not _is_real_log_path(getattr(handler, "baseFilename", "")), (
            f"Unexpected real log handler opened: {getattr(handler, 'baseFilename', '')!r}"
        )

captured_configs = []


class FakeRoot:
    def lift(self):
        pass

    def attributes(self, *args):
        pass

    def after_idle(self, *args):
        pass

    def focus_force(self):
        pass

    def bind_all(self, *args):
        pass

    def bind(self, *args):
        pass

    def destroy(self):
        pass

    def mainloop(self):
        pass


finance_dashboard.tk.Tk = FakeRoot
finance_dashboard.create_menu_window = lambda cfg: captured_configs.append(dict(cfg))

finance_dashboard.resolve_dashboard_background_image = lambda pics_dir=None: None
finance_dashboard.main()
assert "bg_image" not in captured_configs[-1]

finance_dashboard.resolve_dashboard_background_image = lambda pics_dir=None: custom_img
finance_dashboard.main()
assert captured_configs[-1]["bg_image"] == custom_img

for handler in list(logging.getLogger().handlers):
    try:
        handler.close()
    except Exception:
        pass
"""

    env = os.environ.copy()
    extra_site_paths = [
        p for p in sys.path if p and "site-packages" in p.lower()
    ]
    env["PYTHONPATH"] = os.pathsep.join([str(REPO_ROOT), *extra_site_paths])
    env["FM_TEST_REPO_ROOT"] = str(REPO_ROOT)
    env["FM_TEST_CHILD_LOG_DIR"] = str(child_log_dir)
    env["FM_TEST_CUSTOM_IMG"] = str(custom_img)

    proc = subprocess.run(
        [sys.executable, "-B", "-c", child_script],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, (
        f"Isolated dashboard subprocess failed (exit={proc.returncode}).\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert socket.getaddrinfo is orig_getaddrinfo
    assert real_log_dir.exists() is log_dir_existed_before
    if log_file_stat_before is not None:
        assert (real_log_file.stat().st_size, real_log_file.stat().st_mtime_ns) == log_file_stat_before
    else:
        assert not real_log_file.exists()


def test_bankman_fresh_seed_generic_and_existing_db_preserved(tmp_path, monkeypatch):
    """Verify `setup_bankman_database` seeds generic budget heads and preserves existing ones."""
    from Shared import globals as shared_globals
    from BankMan import bank_database_setup as bank_schema

    iso_db = tmp_path / "isolated_banks.db"
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(shared_globals, "BANK_DB_PATH", str(iso_db))
    monkeypatch.setattr(bank_schema, "BANK_DB_PATH", str(iso_db))

    ok, msg = bank_schema.setup_bankman_database(None)
    assert ok is True, msg
    assert iso_db.exists()

    conn = sqlite3.connect(iso_db)
    try:
        heads = [
            r[0]
            for r in conn.execute("SELECT bh_description FROM budget_head").fetchall()
        ]
        assert "Electricity" in heads
        assert all("MGVCL" not in h for h in heads)

        # _seed_default_budget_heads does not reseed when rows already exist
        count_before = conn.execute("SELECT COUNT(*) FROM budget_head").fetchone()[0]
        bank_schema._seed_default_budget_heads(conn.cursor())
        count_after = conn.execute("SELECT COUNT(*) FROM budget_head").fetchone()[0]
        assert count_after == count_before

        # Simulate legacy/existing category name and verify setup_bankman_database preserves it
        conn.execute(
            "UPDATE budget_head SET bh_description = ? WHERE bh_description = ?",
            ("Custom Existing Utility", "Electricity"),
        )
        conn.commit()
    finally:
        conn.close()

    ok_existing, msg_existing = bank_schema.setup_bankman_database(None)
    assert ok_existing is True, msg_existing

    conn = sqlite3.connect(iso_db)
    try:
        heads_after = [
            r[0]
            for r in conn.execute("SELECT bh_description FROM budget_head").fetchall()
        ]
    finally:
        conn.close()
    assert "Custom Existing Utility" in heads_after
    assert "Electricity" not in heads_after


def test_bankman_external_budget_heads_seed_and_fallback(tmp_path, monkeypatch):
    """Verify external budget_heads_seed.json overrides defaults cleanly and falls back safely."""
    from Shared import globals as shared_globals
    from BankMan import bank_database_setup as bank_schema

    appdata_dir = tmp_path / "appdata"
    cfg_dir = appdata_dir / "FinanceManager"
    cfg_dir.mkdir(parents=True)
    seed_file = cfg_dir / "budget_heads_seed.json"
    seed_file.write_text(
        json.dumps(
            [
                {"parent": "Custom External Income", "type": "INCOME", "children": ["Custom Grant"]},
                {"parent": "Custom External Expense", "type": "EXPENSE", "children": ["Custom Utility"]},
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("APPDATA", str(appdata_dir))
    ext_db = tmp_path / "ext_seed.db"
    monkeypatch.setattr(shared_globals, "BANK_DB_PATH", str(ext_db))
    monkeypatch.setattr(bank_schema, "BANK_DB_PATH", str(ext_db))

    ok, msg = bank_schema.setup_bankman_database(None)
    assert ok is True, msg
    conn = sqlite3.connect(ext_db)
    try:
        heads = [r[0] for r in conn.execute("SELECT bh_description FROM budget_head").fetchall()]
    finally:
        conn.close()
    assert heads == ["Custom External Income", "Custom Grant", "Custom External Expense", "Custom Utility"]

    # Invalid JSON seed falls back cleanly to generic built-in categories
    seed_file.write_text("{corrupt json", encoding="utf-8")
    fallback_db = tmp_path / "fallback_seed.db"
    monkeypatch.setattr(shared_globals, "BANK_DB_PATH", str(fallback_db))
    monkeypatch.setattr(bank_schema, "BANK_DB_PATH", str(fallback_db))

    ok_fb, msg_fb = bank_schema.setup_bankman_database(None)
    assert ok_fb is True, msg_fb
    conn_fb = sqlite3.connect(fallback_db)
    try:
        fb_heads = [r[0] for r in conn_fb.execute("SELECT bh_description FROM budget_head").fetchall()]
    finally:
        conn_fb.close()
    assert "Salary" in fb_heads
    assert "Electricity" in fb_heads
    assert "Solar Power Sales" not in fb_heads
    assert "Exam Work" not in fb_heads


def test_all_production_modules_parse_with_ast():
    """Verify every production `.py` module parses cleanly via `ast.parse`."""
    prod_dirs = (
        REPO_ROOT / "Shared",
        REPO_ROOT / "BankMan",
        REPO_ROOT / "StockMan",
    )
    py_files = [REPO_ROOT / "finance_dashboard.py"]
    for d in prod_dirs:
        py_files.extend(sorted(d.glob("*.py")))

    assert len(py_files) >= 140
    for path in py_files:
        source = path.read_text(encoding="utf-8")
        ast.parse(source, filename=str(path))


def test_sanitised_targets_and_readme_checks():
    """Verify target files contain no personal identifiers and README/docstrings match symbols."""
    targets = [
        REPO_ROOT / "Shared" / "local_settings.py",
        REPO_ROOT / "Shared" / "globals.py",
        REPO_ROOT / "Shared" / "google_drive_sync.py",
        REPO_ROOT / "finance_dashboard.py",
        REPO_ROOT / "BankMan" / "bank_import_excel.py",
        REPO_ROOT / "BankMan" / "bank_database_setup.py",
        REPO_ROOT / "BankMan" / "banks_add.py",
        REPO_ROOT / "BankMan" / "accounts_add.py",
        REPO_ROOT / "BankMan" / "bank_transactions_add.py",
        REPO_ROOT / "BankMan" / "budget_head_add.py",
        REPO_ROOT / "BankMan" / "mf_transactions_add.py",
        REPO_ROOT / "BankMan" / "ins_transactions_add.py",
        REPO_ROOT / "BankMan" / "manage_ins.py",
        REPO_ROOT / "StockMan" / "data_manager.py",
        REPO_ROOT / "StockMan" / "maint_menu.py",
        REPO_ROOT / "StockMan" / "drive_sync.py",
        REPO_ROOT / "StockMan" / "stock_database_setup.py",
        REPO_ROOT / "StockMan" / "reporting_utils.py",
        REPO_ROOT / "README.md",
    ]
    forbidden_patterns = (
        re.compile(r"C:\\Data\\Personal", re.IGNORECASE),
        re.compile(r"C:/Data/Personal", re.IGNORECASE),
        re.compile(r"MGVCL"),
        re.compile(r"Vallabh Vidyanagar"),
        re.compile(r"State Bank of India"),
        re.compile(r"ICICI Shared"),
        re.compile(r"My Home"),
        re.compile(r"Friends & Family Ledger"),
        re.compile(r"\bPaytm\b"),
        re.compile(r"\bReverseEntry\b"),
        re.compile(r"Account 1234"),
        re.compile(r"ICICI Direct"),
        re.compile(r"Zerodha|Jhaveri|ICICI Sec"),
    )
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for pat in forbidden_patterns:
            assert not pat.search(text), f"Forbidden pattern {pat.pattern!r} in {path}"

    # Verify finance_dashboard.py references only generic dashboard_bg filenames
    dash_text = (REPO_ROOT / "finance_dashboard.py").read_text(encoding="utf-8")
    jpg_png_refs = set(re.findall(r"[A-Za-z0-9_]+\.(?:jpg|png)", dash_text))
    assert jpg_png_refs == {"dashboard_bg.jpg", "dashboard_bg.png"}

    # Verify README requirements
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "python -m pip install -r requirements.txt" in readme
    assert "api_key.txt" in readme
    assert "GEMINI_API_KEY" in readme and "GEMINI_API_KEYS" in readme
    assert "MFMan" in readme and "InsMan" in readme
    assert "BankMan" in readme and "StockMan" in readme and "Shared" in readme
    assert "settings.json" in readme
    assert "gemini-2.5-flash" not in readme
    assert "institutional-grade" not in readme.lower()

    # Verify corrected docstring symbol checks on key modules
    for mod_path, expected_syms in (
        (REPO_ROOT / "StockMan" / "data_manager.py", ("should_download_data", "mark_download_complete", "download_watchlist_data")),
        (REPO_ROOT / "BankMan" / "mf_transactions_add.py", ("add_mf_transaction_main",)),
        (REPO_ROOT / "BankMan" / "ins_transactions_add.py", ("add_ins_transaction_main",)),
        (REPO_ROOT / "BankMan" / "manage_ins.py", ("show_ins_main_menu",)),
        (REPO_ROOT / "StockMan" / "maint_menu.py", ("show_maint_menu_modal",)),
        (REPO_ROOT / "BankMan" / "budget_head_add.py", ("add_account_type_main",)),
    ):
        tree = ast.parse(mod_path.read_text(encoding="utf-8"))
        defs = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        doc = ast.get_docstring(tree) or ""
        for sym in expected_syms:
            assert sym in defs
            assert sym in doc
