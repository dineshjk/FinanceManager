# -*- coding: utf-8 -*-
# tests/test_s1d01_account_selection.py
"""
Unit Tests for S1D-01 Bank Account Label Resolution & Selection Gating.

This test suite verifies `BankMan.bank_transactions_add._resolve_account_label`
and `_selected_account_id` against synthetic account label-to-ID mappings.

Key Scenarios Tested:
    • Preserving valid saved account labels and falling back to stored account IDs.
    • Returning `None` for unknown labels/IDs and gating unresolved selections.
"""

from BankMan.bank_transactions_add import (
    _resolve_account_label,
    _selected_account_id,
)


ACCOUNTS = {
    "Synthetic Alpha [A-001]": 101,
    "Synthetic Beta [B-002]": 202,
}


def test_valid_saved_account_label_is_preserved():
    """Verify a valid `preferred_label` takes precedence over `account_id`."""
    assert _resolve_account_label(
        ACCOUNTS, preferred_label="Synthetic Beta [B-002]", account_id=101
    ) == "Synthetic Beta [B-002]"


def test_valid_stored_account_id_resolves_when_label_is_unavailable():
    """Verify a valid `account_id` resolves its label when `preferred_label` is omitted."""
    assert _resolve_account_label(ACCOUNTS, account_id=202) == "Synthetic Beta [B-002]"


def test_unresolved_preferences_leave_selection_blank():
    """Verify missing or unknown account preferences resolve to `None`."""
    assert _resolve_account_label(ACCOUNTS) is None
    assert _resolve_account_label(
        ACCOUNTS, preferred_label="Unknown account", account_id=999
    ) is None


def test_staged_account_id_maps_directly_and_unknown_id_stays_unresolved():
    """Verify staged `account_id` maps when known and returns `None` when missing/unknown."""
    assert _resolve_account_label(ACCOUNTS, account_id=101) == "Synthetic Alpha [A-001]"
    assert _resolve_account_label(ACCOUNTS, account_id=None) is None
    assert _resolve_account_label(ACCOUNTS, account_id=999) is None


def test_save_and_import_account_gate_rejects_unresolved_selection():
    """Verify `_selected_account_id` returns `None` for blank or unknown labels and IDs otherwise."""
    assert _selected_account_id(None, ACCOUNTS) is None
    assert _selected_account_id("Unknown account", ACCOUNTS) is None
    assert _selected_account_id("Synthetic Beta [B-002]", ACCOUNTS) == 202
