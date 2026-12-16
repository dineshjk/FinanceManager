# -*- coding: utf-8 -*-
# BankMan/bank_db_utils.py

"""
Core Database Operations, Balance Calculations, & Queries for BankMan.

This module centralizes CRUD operations, chronological `balance_after` recalculations,
paired inter-account transfer queries, tax tracking, and sub-ledger persistence for
the BankMan SQLite database (plus StockMan bank-entry bridge queries).

Key Responsibilities:
    • Running Balance Recalculation: Iterates chronologically through `bank_transactions`
      to recompute `balance_after` values and update `accounts.curr_balance`.
    • Polymorphic Sub-Ledger Integration: Coordinates central `bank_transactions` rows with
      specialist tables (`fd_transactions`, `cc_transactions`, `loan_transactions`,
      `ppf_transactions`, `mf_transactions`, `ins_transactions`, `income_tax`).
    • Master & Summary Queries: Provides dropdown loaders and aggregated display queries
      for banks, accounts, budget heads, FDs, credit cards, loans, PPF, MF, and insurance.

Key Functions:
    • `recalculate_account_balances(account_id)`: Recomputes `balance_after` chronologically.
    • `recalculate_all_accounts_balances()`: Recomputes balances across all accounts.
    • `add_bank_transaction_v2(data)`: Inserts a passbook row and linked sub-ledger/tax rows.
    • `db_update_bank_transaction(...)`: Updates a passbook row and cascades linked changes.
"""

import sqlite3
from datetime import date
import os
from Shared.globals import BANK_DB_PATH, STOCK_DB_PATH, get_db_connection


def get_all_banks():
    """Fetches all banks from the database.

    Returns rows of (b_id, name, branch, IFSC, MICR, cust_id) ordered by name.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT b_id, name, branch, IFSC, MICR, cust_id " "FROM banks ORDER BY name"
        )
        return cursor.fetchall()


def get_all_accounts(acct_type: str | None = None) -> list:
    """Return accounts as (ac_id, bank_name, type, ac_number).

    If acct_type is provided, filters the results by the 'type' column
    (e.g., 'CREDIT_CARD', 'SAVINGS').
    Ordered by bank name then account number for display in dropdowns.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        if acct_type:
            cursor.execute(
                "SELECT a.ac_id, b.name, a.type, a.ac_number "
                "FROM accounts a "
                "JOIN banks b ON a.b_id = b.b_id "
                "WHERE a.type = ? "
                "ORDER BY b.name, a.ac_number",
                (acct_type,),
            )
        else:
            cursor.execute(
                "SELECT a.ac_id, b.name, a.type, a.ac_number "
                "FROM accounts a "
                "JOIN banks b ON a.b_id = b.b_id "
                "ORDER BY b.name, a.ac_number"
            )
        return cursor.fetchall()


def db_add_bank(
    name: str,
    branch: str = "",
    ifsc: str = "",
    micr: str = "",
    cust_id: str = "",
) -> None:
    """Insert a new bank record into the ``banks`` table.

    Parameters
    ----------
    name:
        Full legal name of the institution (required, must be non-empty).
    branch:
        Branch name or location; may be empty for online-only institutions.
    ifsc:
        11-character IFSC code assigned by the RBI; stored as TEXT.
    micr:
        9-digit MICR code from cheque leaves; stored as TEXT.
    cust_id:
        Customer ID or User ID for online banking; stored as TEXT.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO banks (name, branch, IFSC, MICR, cust_id)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                name,
                branch or None,
                ifsc.strip() or None,
                micr.strip() or None,
                cust_id.strip() or None,
            ),
        )
        conn.commit()


def db_update_bank(
    b_id: int,
    name: str,
    branch: str | None,
    ifsc: str | None,
    micr: str | None,
    cust_id: str | None = None,
) -> None:
    """Update an existing bank record in the ``banks`` table.

    Parameters
    ----------
    b_id:
        Primary key of the row to update.
    name:
        Full legal name of the institution (required, must be non-empty).
    branch:
        Branch name or location; ``None`` clears the existing value.
    ifsc:
        11-character IFSC code; ``None`` clears the existing value.
    micr:
        9-digit MICR code; ``None`` clears the existing value.
    cust_id:
        Customer ID or User ID; ``None`` clears the existing value.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE banks
               SET name    = ?,
                   branch  = ?,
                   IFSC    = ?,
                   MICR    = ?,
                   cust_id = ?
             WHERE b_id    = ?
            """,
            (
                name,
                branch or None,
                ifsc.strip() if ifsc else None,
                micr.strip() if micr else None,
                cust_id.strip() if cust_id else None,
                b_id,
            ),
        )
        conn.commit()


def get_all_budget_heads() -> list:
    """Return all budget head rows as (bh_id, bh_description, bh_type).

    Results are ordered by type then description, making it easy to
    populate parent-category dropdowns in the UI.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT bh_id, bh_description, bh_type "
            "FROM budget_head "
            "ORDER BY bh_type, bh_description"
        )
        return cursor.fetchall()


def get_budget_heads_with_parents() -> list:
    """Return child budget heads joined with their parent name.

    Each row is: (bh_id, bh_description, bh_type, parent_description).
    Rows without a parent (top-level categories) are excluded.
    Results are ordered by type then parent then child description.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT c.bh_id, c.bh_description, c.bh_type, p.bh_description "
            "FROM budget_head c "
            "JOIN budget_head p ON c.parent_bh_id = p.bh_id "
            "ORDER BY c.bh_type, p.bh_description, c.bh_description"
        )
        return cursor.fetchall()


def get_all_user_descriptions() -> list:
    """Return a list of all unique user descriptions."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT DISTINCT user_desc FROM bank_transactions "
            "WHERE user_desc IS NOT NULL AND user_desc != '' "
            "ORDER BY user_desc"
        )
        return [row[0] for row in cursor.fetchall()]


def add_budget_head(
    description: str,
    bh_type: str,
    parent_bh_id: int | None = None,
) -> None:
    """Insert a new row into the ``budget_head`` table.

    Parameters
    ----------
    description:
        Human-readable label for this budget category (required).
    bh_type:
        Must be ``'INCOME'`` or ``'EXPENSE'`` — enforced by a DB CHECK.
    parent_bh_id:
        ``bh_id`` of the parent row for sub-categories; ``None`` for
        top-level categories.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO budget_head (bh_description, bh_type, parent_bh_id)
            VALUES (?, ?, ?)
            """,
            (description, bh_type, parent_bh_id),
        )
        conn.commit()


def add_account(data):
    """Adds a new account to the accounts table."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        open_dt = data.get("open_dt") or date.today().isoformat()
        curr_balance_dt = data.get("curr_balance_dt") or None
        cursor.execute(
            """
            INSERT INTO accounts
                (b_id, open_dt, ac_number, type, curr_balance,
                 curr_balance_dt, is_joint, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["bank_id"],
                open_dt,
                data["number"],
                data["type"],
                data["balance"],
                curr_balance_dt,
                1 if data["is_joint"] else 0,
                1 if data.get("is_active", True) else 0,
            ),
        )
        conn.commit()


def db_get_all_accounts_for_edit() -> list:
    """Return full account rows for the edit treeview.

    Each row: (ac_id, b_id, bank_name, type, ac_number,
                open_dt, curr_balance, curr_balance_dt, is_joint, is_active)
    Ordered by bank name then account number.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT a.ac_id, a.b_id, b.name, a.type, a.ac_number, "
            "       a.open_dt, a.curr_balance, a.curr_balance_dt, "
            "       a.is_joint, a.is_active "
            "FROM accounts a "
            "JOIN banks b ON a.b_id = b.b_id "
            "ORDER BY b.name, a.ac_number"
        )
        return cursor.fetchall()


def db_update_account(
    ac_id: int,
    b_id: int,
    open_dt: str,
    ac_number: str,
    type_: str,
    curr_balance: float,
    curr_balance_dt: str | None,
    is_joint: int,
    is_active: int,
) -> None:
    """Update an existing row in the ``accounts`` table.

    Parameters
    ----------
    ac_id:
        Primary key of the account to update.
    b_id:
        FK to ``banks.b_id`` — the holding institution.
    open_dt:
        Account opening date in YYYY-MM-DD format.
    ac_number:
        Account number (must remain unique within the same bank).
    type_:
        One of 'SAVINGS', 'CURRENT', 'OVERDRAFT'.
    curr_balance:
        Latest known balance snapshot.
    curr_balance_dt:
        Date of the balance snapshot (YYYY-MM-DD) or None.
    is_joint:
        1 for joint account, 0 for sole ownership.
    is_active:
        1 while account is operational, 0 after closure.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE accounts
               SET b_id            = ?,
                   open_dt         = ?,
                   ac_number       = ?,
                   type            = ?,
                   curr_balance    = ?,
                   curr_balance_dt = ?,
                   is_joint        = ?,
                   is_active       = ?
             WHERE ac_id           = ?
            """,
            (
                b_id,
                open_dt,
                ac_number,
                type_,
                curr_balance,
                curr_balance_dt or None,
                is_joint,
                is_active,
                ac_id,
            ),
        )
        conn.commit()


# ---------------------------------------------------------------------------
# Private sub-ledger helpers (invoked within add_bank_transaction's connection)
# ---------------------------------------------------------------------------


def _insert_fd_sub(
    cursor: sqlite3.Cursor,
    fd_master_id: int,
    account_id: int,
    trans_date: str,
    amount: float,
    drcr: str,
) -> int:
    """Insert into fd_transactions; return the new fd_trans_id."""
    fd_saving = amount if drcr == "CR" else 0.0
    fd_withdrawal = amount if drcr == "DR" else 0.0
    cursor.execute(
        "INSERT INTO fd_transactions"
        " (fd_master_id, account_id, fd_trans_dt,"
        " fd_saving, fd_withdrawal)"
        " VALUES (?, ?, ?, ?, ?)",
        (fd_master_id, account_id, trans_date, fd_saving, fd_withdrawal),
    )
    return cursor.lastrowid


def _insert_cc_sub(
    cursor: sqlite3.Cursor,
    card_master_id: int,
    account_id: int,
    trans_date: str,
    amount: float,
    drcr: str,
    party: str,
) -> int:
    """Insert into cc_transactions; return the new cc_trans_id."""
    expense = amount if drcr == "DR" else 0.0
    cc_credit = amount if drcr == "CR" else 0.0
    cursor.execute(
        "INSERT INTO cc_transactions"
        " (card_master_id, account_id, cc_trans_dt,"
        " party, expense, cc_credit)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            card_master_id,
            account_id,
            trans_date,
            party,
            expense,
            cc_credit,
        ),
    )
    return cursor.lastrowid


def _insert_loan_sub(
    cursor: sqlite3.Cursor,
    loan_master_id: int,
    account_id: int,
    trans_date: str,
    amount: float,
    drcr: str,
) -> int:
    """Insert into loan_transactions; return the new loan_trans_id."""
    loan_credit = amount if drcr == "CR" else 0.0
    loan_payment = amount if drcr == "DR" else 0.0
    cursor.execute(
        "INSERT INTO loan_transactions"
        " (loan_master_id, account_id, loan_trans_dt,"
        " prevailing_interest_rate,"
        " loan_credit, loan_payment, principal_due)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            loan_master_id,
            account_id,
            trans_date,
            0.0,
            loan_credit,
            loan_payment,
            0.0,
        ),
    )
    return cursor.lastrowid


def _insert_ppf_sub(
    cursor: sqlite3.Cursor,
    ppf_master_id: int,
    account_id: int,
    trans_date: str,
    amount: float,
    drcr: str,
) -> int:
    """Insert into ppf_transactions; return the new ppf_trans_id."""
    ppf_saving = amount if drcr == "CR" else 0.0
    ppf_withdrawal = amount if drcr == "DR" else 0.0
    cursor.execute(
        "INSERT INTO ppf_transactions"
        " (ppf_master_id, account_id, ppf_trans_dt,"
        " ppf_saving, ppf_withdrawal, ppf_balance)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            ppf_master_id,
            account_id,
            trans_date,
            ppf_saving,
            ppf_withdrawal,
            0.0,
        ),
    )
    return cursor.lastrowid


def add_bank_transaction(data: dict) -> None:
    """Write a bank_transactions row plus an optional sub-ledger row.

    For FD / CC / LOAN / PPF a row is first inserted into the respective
    specialist table; the resulting primary key becomes ``module_ref_id``
    in ``bank_transactions``.  For STOCK_COMP / STOCK_ACTU / MF the
    ``master_id`` value is stored directly.  For NONE no secondary write
    is performed.

    Parameters (``data`` dict keys)
    --------------------------------
    account_id  : int
    trans_date  : str   – YYYY-MM-DD
    amount      : float
    drcr        : str   – 'DR' or 'CR'
    bank_desc   : str | None  – narration / remarks
    serial_no   : int | None
    pair_id     : int | None
    module_type : str   – 'NONE' | 'FD' | 'CC' | 'LOAN' | 'PPF'
                          | 'STOCK_COMP' | 'STOCK_ACTU' | 'MF'
    master_id   : int | None  – master product PK used by the
                                sub-ledger insert (fd_master_id,
                                card_master_id, etc.)
    """
    account_id = data["account_id"]
    trans_date = data["trans_date"]
    amount = data["amount"]
    drcr = data["drcr"]
    module_type = data.get("module_type", "NONE")
    master_id = data.get("master_id")

    withdrawal_amount = amount if drcr == "DR" else 0.0
    deposit_amount = amount if drcr == "CR" else 0.0

    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")

        module_ref_id: int | None = None
        if module_type == "FD" and master_id is not None:
            module_ref_id = _insert_fd_sub(
                cursor,
                master_id,
                account_id,
                trans_date,
                amount,
                drcr,
            )
        elif module_type == "CC" and master_id is not None:
            party = data.get("bank_desc") or "N/A"
            module_ref_id = _insert_cc_sub(
                cursor,
                master_id,
                account_id,
                trans_date,
                amount,
                drcr,
                party,
            )
        elif module_type == "LOAN" and master_id is not None:
            module_ref_id = _insert_loan_sub(
                cursor,
                master_id,
                account_id,
                trans_date,
                amount,
                drcr,
            )
        elif module_type == "PPF" and master_id is not None:
            module_ref_id = _insert_ppf_sub(
                cursor,
                master_id,
                account_id,
                trans_date,
                amount,
                drcr,
            )
        
        elif module_type == "MF" and master_id is not None:
            cursor.execute(
                "INSERT INTO mf_transactions "
                "(mf_master_id, account_id, mf_trans_dt, mf_description, mf_purchase, mf_redemption) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    master_id,
                    account_id,
                    trans_date,
                    data.get("user_desc") or data.get("bank_desc", ""),
                    withdrawal_amount,
                    deposit_amount,
                )
            )
            module_ref_id = cursor.lastrowid

        elif module_type == "INS" and master_id is not None:
            cursor.execute(
                "INSERT INTO ins_transactions "
                "(ins_master_id, account_id, ins_trans_dt, ins_description, premium_paid, payout_received) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    master_id,
                    account_id,
                    trans_date,
                    data.get("user_desc") or data.get("bank_desc", ""),
                    withdrawal_amount,
                    deposit_amount,
                )
            )
            module_ref_id = cursor.lastrowid

        elif module_type in ("STOCK_COMP", "STOCK_ACTU"):
            module_ref_id = master_id

        cursor.execute(
            "INSERT INTO bank_transactions ("
            "account_id, serial_no, value_date, trans_date,"
            " bank_desc, withdrawal_amount, deposit_amount,"
            " balance_after, pair_id, module_type, module_ref_id"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                account_id,
                data.get("serial_no"),
                trans_date,
                trans_date,
                data.get("bank_desc"),
                withdrawal_amount,
                deposit_amount,
                0.0,
                data.get("pair_id"),
                module_type,
                module_ref_id,
            ),
        )
        new_trans_id = cursor.lastrowid

        # Downstream balance adjustment:
        # If this transaction is entered on an intermediate date, adjust balance_after
        # for all subsequent transactions for the same account to accommodate this entry.
        delta = round(deposit_amount - withdrawal_amount, 2)
        if abs(delta) > 1e-9:
            cursor.execute(
                """
                UPDATE bank_transactions
                   SET balance_after = ROUND(balance_after + ?, 2)
                 WHERE account_id = ?
                   AND trans_id != ?
                   AND (
                         trans_date > ?
                         OR (trans_date = ? AND trans_id > ?)
                       )
                """,
                (delta, account_id, new_trans_id, trans_date, trans_date, new_trans_id),
            )
            data["downstream_adjusted"] = cursor.rowcount
        else:
            data["downstream_adjusted"] = 0

        conn.commit()


# ---------------------------------------------------------------------------
# FD master helpers
# ---------------------------------------------------------------------------


def get_active_fd_masters() -> list:
    """Return active FD master rows as (fd_master_id, fd_number, principal_amount).

    Results are ordered alphabetically by fd_number.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT fd_master_id, fd_number, principal_amount "
            "FROM fd_master "
            "WHERE is_active = 1 "
            "ORDER BY fd_number"
        )
        return cursor.fetchall()


def get_active_ppf_masters() -> list:
    """Return all ppf_master rows ordered by active first.

    Returns rows of (ppf_master_id, ppf_account_number, holder_name, bank_name, is_active).
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT p.ppf_master_id,
                   p.ppf_account_number,
                   p.holder_name,
                   b.name AS bank_name,
                   p.is_active
            FROM   ppf_master p
            JOIN   accounts   a ON a.ac_id = p.account_id
            JOIN   banks      b ON b.b_id  = a.b_id
            ORDER  BY p.is_active DESC, p.open_dt DESC
            """)
        return cursor.fetchall()


def get_fd_principal(fd_master_id: int) -> float | None:
    """Return the remaining principal for the given fd_master_id, or None."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT principal_amount FROM fd_master WHERE fd_master_id = ?",
            (fd_master_id,),
        )
        row = cursor.fetchone()
        if not row:
            return None
        master_principal = float(row[0])
        
        cursor.execute(
            "SELECT SUM(fd_saving), SUM(fd_principal) FROM fd_transactions WHERE fd_master_id = ?",
            (fd_master_id,)
        )
        tx_row = cursor.fetchone()
        if tx_row:
            sum_saving = float(tx_row[0] or 0.0)
            sum_principal = float(tx_row[1] or 0.0)
        else:
            sum_saving = 0.0
            sum_principal = 0.0
            
        if sum_saving > 0:
            total_deposited = sum_saving
        else:
            total_deposited = master_principal
            
        remaining = total_deposited - sum_principal
        return max(0.0, round(remaining, 2))


def db_add_fd_master(data: dict) -> int:
    """Insert a new row into fd_master and return the new fd_master_id.

    data keys: account_id, fd_number, principal_amount, interest_rate,
               open_dt, maturity_dt
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO fd_master "
            "(account_id, fd_number, principal_amount, interest_rate, open_dt, maturity_dt) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                data["account_id"],
                data["fd_number"],
                data["principal_amount"],
                data.get("interest_rate"),
                data["open_dt"],
                data.get("maturity_dt"),
            ),
        )
        conn.commit()
        return cursor.lastrowid


def get_all_fd_masters_for_display() -> list:
    """Return active fd_master rows as
    (fd_master_id[0], fd_number[1], principal_amount[2],
     account_id[3], bank_name[4], interest_rate[5]).
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT fm.fd_master_id, fm.fd_number, fm.principal_amount,
                   fm.account_id, b.name, fm.interest_rate
            FROM fd_master fm
            JOIN accounts a ON a.ac_id = fm.account_id
            JOIN banks b ON b.b_id = a.b_id
            WHERE fm.is_active = 1
            ORDER BY b.name, fm.fd_number
            """)
        return cursor.fetchall()


def db_add_fd_transaction(data: dict) -> int:
    """Insert a new standalone row into fd_transactions; return fd_trans_id.

    data keys
    ---------
    fd_master_id  : int
    account_id    : int
    fd_trans_dt   : str   (YYYY-MM-DD)
    fd_saving     : float (deposit/top-up; default 0.0)
    fd_withdrawal : float (withdrawal/closure; default 0.0)
    fd_principal  : float (principal component; default 0.0)
    fd_int        : float (interest component; default 0.0)
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute(
            """
            INSERT INTO fd_transactions
                (fd_master_id, account_id, fd_trans_dt, fd_description,
                 fd_saving, fd_withdrawal, fd_principal, fd_int)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["fd_master_id"],
                data["account_id"],
                data["fd_trans_dt"],
                data.get("fd_description"),
                float(data.get("fd_saving", 0.0)),
                float(data.get("fd_withdrawal", 0.0)),
                float(data.get("fd_principal", 0.0)),
                float(data.get("fd_int", 0.0)),
            ),
        )
        conn.commit()
        return cursor.lastrowid


# ---------------------------------------------------------------------------
# Transaction helpers for pairing and date defaults
# ---------------------------------------------------------------------------


def get_transactions_for_pairing(
    account_id: int | None = None,
    limit: int = 500,
    exclude_trans_id: int | None = None,
    current_pair_id: int | None = None,
    account_filter_mode: str = "ALL",
    pair_status_filter: str = "ALL",
) -> list:
    """Return bank_transactions eligible for pair_id selection.

    Returns rows of:
    (trans_id, serial_no, trans_date, account_name, bank_desc,
     withdrawal_amount, deposit_amount, entry_type, pair_id, account_id)
    ordered newest-first.

    Parameters
    ----------
    account_id : int, optional
        The current account ID to filter against when account_filter_mode is
        'SAME' or 'OTHER'.
    limit : int, default 500
        Maximum number of rows to return.
    exclude_trans_id : int, optional
        The transaction ID being edited (to prevent self-pairing).
    current_pair_id : int, optional
        The transaction ID already paired with this transaction, so it remains
        selectable/visible even though its pair_id is not NULL.
    account_filter_mode : str, default 'ALL'
        'ALL'   - all accounts.
        'SAME'  - only transactions in account_id.
        'OTHER' - only transactions in other accounts (account_id != account_id).
    pair_status_filter : str, default 'ALL'
        'ALL'      - all transactions (unpaired, existing pairs, and chains).
        'UNPAIRED' - only transactions with pair_id IS NULL or 0.
        'PAIRED'   - only transactions that already have a pair_id.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        where_clauses = []
        params = []

        # 1. Pair status filter
        p_status = (pair_status_filter or "ALL").upper()
        if p_status == "UNPAIRED":
            if current_pair_id is not None:
                if exclude_trans_id is not None:
                    where_clauses.append(
                        "(t.pair_id IS NULL OR t.pair_id = 0 OR t.trans_id = ? OR t.pair_id = ?)"
                    )
                    params.extend([current_pair_id, exclude_trans_id])
                else:
                    where_clauses.append(
                        "(t.pair_id IS NULL OR t.pair_id = 0 OR t.trans_id = ?)"
                    )
                    params.append(current_pair_id)
            elif exclude_trans_id is not None:
                where_clauses.append(
                    "(t.pair_id IS NULL OR t.pair_id = 0 OR t.pair_id = ?)"
                )
                params.append(exclude_trans_id)
            else:
                where_clauses.append("(t.pair_id IS NULL OR t.pair_id = 0)")
        elif p_status == "PAIRED":
            where_clauses.append("(t.pair_id IS NOT NULL AND t.pair_id != 0)")
        # 'ALL': no pair_id restriction; any transaction can be selected as pair target!

        # 2. Exclude self
        if exclude_trans_id is not None:
            where_clauses.append("t.trans_id != ?")
            params.append(exclude_trans_id)

        # 3. Account filter mode
        mode = (account_filter_mode or "ALL").upper()
        if account_id is not None:
            if mode == "SAME":
                where_clauses.append("t.account_id = ?")
                params.append(account_id)
            elif mode == "OTHER":
                where_clauses.append("t.account_id != ?")
                params.append(account_id)

        where_sql = " AND ".join(where_clauses)
        if where_sql:
            where_sql = "WHERE " + where_sql

        query = (
            "SELECT t.trans_id, t.serial_no, t.trans_date, "
            "(b.name || ' [' || a.ac_number || ']') as account_name, "
            "COALESCE(t.bank_desc, '') as bank_desc, "
            "COALESCE(t.withdrawal_amount, 0.0) as withdrawal_amount, "
            "COALESCE(t.deposit_amount, 0.0) as deposit_amount, "
            "COALESCE(t.entry_type, '') as entry_type, "
            "t.pair_id, "
            "t.account_id "
            "FROM bank_transactions t "
            "JOIN accounts a ON t.account_id = a.ac_id "
            "JOIN banks b ON a.b_id = b.b_id "
            f"{where_sql} "
            "ORDER BY t.trans_date DESC, t.trans_id DESC "
            "LIMIT ?"
        )
        params.append(limit)
        cursor.execute(query, params)
        return cursor.fetchall()


def get_last_trans_date(account_id: int):
    """Return the latest trans_date (as a date object) for the account, or None."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT MAX(trans_date) FROM bank_transactions WHERE account_id = ?",
            (account_id,),
        )
        row = cursor.fetchone()
        if row and row[0]:
            return date.fromisoformat(row[0])
        return None


def get_last_cc_trans_date(card_master_id: int):
    """Return the latest cc_trans_dt (as a date object) for the card, or None."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT MAX(cc_trans_dt) FROM cc_transactions WHERE card_master_id = ?",
            (card_master_id,),
        )
        row = cursor.fetchone()
        if row and row[0]:
            return date.fromisoformat(row[0])
        return None


def get_last_serial_no(account_id: int) -> int | None:
    """Return the maximum serial_no stored for the account, or None if absent."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT MAX(CAST(serial_no AS INTEGER)) FROM bank_transactions WHERE account_id = ? AND serial_no IS NOT NULL AND serial_no != ''",
            (account_id,),
        )
        row = cursor.fetchone()
        return row[0] if row and row[0] is not None else None


def get_last_balance(account_id: int) -> float | None:
    """Return the balance_after of the most recent transaction for the account, or None."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT balance_after FROM bank_transactions
            WHERE account_id = ?
            ORDER BY trans_date DESC, trans_id DESC
            LIMIT 1
            """,
            (account_id,),
        )
        row = cursor.fetchone()
        return float(row[0]) if row and row[0] is not None else None


def get_account_curr_balance(account_id: int) -> float | None:
    """Return curr_balance from the accounts table, or None."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT curr_balance FROM accounts WHERE ac_id = ?", (account_id,)
        )
        row = cursor.fetchone()
        return float(row[0]) if row and row[0] is not None else None


def get_balance_before_date(
    account_id: int, trans_date: str, before_trans_id: int | None = None
) -> float:
    """Return the running balance of account_id immediately preceding the given date.

    If before_trans_id is provided, returns the balance immediately preceding that transaction
    (useful when multiple transactions exist on the same date).
    If no prior transactions exist, returns the account's opening curr_balance from accounts table.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        if before_trans_id is not None:
            cursor.execute(
                """
                SELECT balance_after FROM bank_transactions
                WHERE account_id = ?
                  AND (trans_date < ? OR (trans_date = ? AND trans_id < ?))
                ORDER BY trans_date DESC, trans_id DESC
                LIMIT 1
                """,
                (account_id, trans_date, trans_date, before_trans_id),
            )
        else:
            cursor.execute(
                """
                SELECT balance_after FROM bank_transactions
                WHERE account_id = ?
                  AND trans_date <= ?
                ORDER BY trans_date DESC, trans_id DESC
                LIMIT 1
                """,
                (account_id, trans_date),
            )
        row = cursor.fetchone()
        if row is not None and row[0] is not None:
            return float(row[0])

        cursor.execute(
            "SELECT curr_balance FROM accounts WHERE ac_id = ?",
            (account_id,),
        )
        acct_row = cursor.fetchone()
        return float(acct_row[0]) if acct_row and acct_row[0] is not None else 0.0


def recalculate_account_balances(account_id: int) -> dict:
    """Recalculate balance_after for all transactions of account_id in chronological order.

    Starting from the account's opening curr_balance in accounts table,
    walks through all bank_transactions ordered by (trans_date ASC, trans_id ASC),
    and updates balance_after = prev_balance + deposit_amount - withdrawal_amount.

    Returns a dict with:
      - account_id: int
      - total_rows: int
      - rows_updated: int
      - opening_balance: float
      - final_balance: float
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT curr_balance FROM accounts WHERE ac_id = ?",
            (account_id,),
        )
        acct_row = cursor.fetchone()
        opening_balance = float(acct_row[0]) if acct_row and acct_row[0] is not None else 0.0

        cursor.execute(
            """
            SELECT trans_id, trans_date, withdrawal_amount, deposit_amount, balance_after
            FROM bank_transactions
            WHERE account_id = ?
            ORDER BY trans_date ASC, trans_id ASC
            """,
            (account_id,),
        )
        rows = cursor.fetchall()
        running = opening_balance
        rows_updated = 0

        for trans_id, trans_date, withdrawal, deposit, stored_balance in rows:
            w = float(withdrawal or 0.0)
            d = float(deposit or 0.0)
            expected = round(running + d - w, 2)
            if stored_balance is None or abs(float(stored_balance) - expected) > 1e-6:
                cursor.execute(
                    "UPDATE bank_transactions SET balance_after = ? WHERE trans_id = ?",
                    (expected, trans_id),
                )
                rows_updated += 1
            running = expected

        conn.commit()

        return {
            "account_id": account_id,
            "total_rows": len(rows),
            "rows_updated": rows_updated,
            "opening_balance": opening_balance,
            "final_balance": running,
        }


def recalculate_all_accounts_balances() -> list[dict]:
    """Recalculate balances for all accounts in the database."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT ac_id FROM accounts ORDER BY ac_id")
        acct_ids = [r[0] for r in cursor.fetchall()]
    return [recalculate_account_balances(aid) for aid in acct_ids]


def get_last_used_account_id() -> int | None:
    """Return the account_id from the most recent bank transaction, or None."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT account_id FROM bank_transactions "
            "ORDER BY trans_date DESC, trans_id DESC LIMIT 1"
        )
        row = cursor.fetchone()
        return row[0] if row else None


def get_single_ppf_master_id() -> int | None:
    """Return the ppf_master_id when exactly one row exists in ppf_master, else None."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT ppf_master_id FROM ppf_master")
        rows = cursor.fetchall()
        if len(rows) == 1:
            return rows[0][0]
        return None


def get_all_ppf_masters() -> list:
    """Return all ppf_master rows as
    (ppf_master_id, ppf_account_number, holder_name, open_dt, maturity_dt,
     is_active, bank_name, ac_number, account_id).

    Joins accounts + banks for display.  Ordered by open_dt ascending.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT p.ppf_master_id,
                   p.ppf_account_number,
                   p.holder_name,
                   p.open_dt,
                   p.maturity_dt,
                   p.is_active,
                   b.name  AS bank_name,
                   a.ac_number,
                   p.account_id
            FROM   ppf_master p
            JOIN   accounts   a ON a.ac_id = p.account_id
            JOIN   banks      b ON b.b_id  = a.b_id
            ORDER  BY p.open_dt
            """)
        return cursor.fetchall()


def db_add_ppf_master(data: dict) -> int:
    """Insert a new row into ppf_master and return the new ppf_master_id.

    data keys
    ---------
    account_id          : int
    ppf_account_number  : str
    holder_name         : str
    open_dt             : str  (YYYY-MM-DD)
    maturity_dt         : str  (YYYY-MM-DD)
    is_active           : int  (1 = active, 0 = closed; default 1)
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute(
            """
            INSERT INTO ppf_master
                (account_id, ppf_account_number, holder_name,
                 open_dt, maturity_dt, is_active)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                data["account_id"],
                data["ppf_account_number"],
                data["holder_name"],
                data["open_dt"],
                data["maturity_dt"],
                int(data.get("is_active", 1)),
            ),
        )
        conn.commit()
        return cursor.lastrowid


def add_card_master(data: dict) -> int:
    """Insert a new row into card_master and return the new card_master_id.

    data keys
    ---------
    account_id        : int   (FK → accounts.ac_id)
    card_name         : str   (e.g. "HDFC Regalia")
    card_number       : str   (store last 4 digits for security)
    credit_limit      : float (approved limit in INR)
    billing_cycle_day : int   (1–31, day the statement is generated)
    is_active         : int   (1 = active, 0 = cancelled; default 1)
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute(
            """
            INSERT INTO card_master
                (account_id, card_name, card_number,
                 credit_limit, billing_cycle_day, is_active)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                data["account_id"],
                data["card_name"],
                data["card_number"],
                float(data["credit_limit"]),
                int(data["billing_cycle_day"]),
                int(data.get("is_active", 1)),
            ),
        )
        conn.commit()
        return cursor.lastrowid


def get_all_card_masters() -> list:
    """Return active card_master rows as
    (card_master_id[0], card_name[1], card_number[2],
     account_id[3], bank_name[4], ac_number[5]).
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT cm.card_master_id, cm.card_name, cm.card_number,
                   cm.account_id, b.name, a.ac_number
            FROM card_master cm
            JOIN accounts a ON a.ac_id = cm.account_id
            JOIN banks b ON b.b_id = a.b_id
            WHERE cm.is_active = 1
            ORDER BY b.name, cm.card_name
            """)
        return cursor.fetchall()


def db_add_cc_transaction(data: dict) -> int:
    """Insert a new row into cc_transactions and return cc_trans_id.

    data keys
    ---------
    card_master_id  : int
    account_id      : int
    cc_trans_dt     : str  (YYYY-MM-DD)
    party           : str  (merchant / description)
    expense         : float (charge; 0.0 for payments)
    cc_credit       : float (payment/cashback; 0.0 for purchases)
    bh_id           : int | None
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute(
            """
            INSERT INTO cc_transactions
                (card_master_id, account_id, cc_trans_dt, party,
                 expense, cc_credit, bh_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["card_master_id"],
                data["account_id"],
                data["cc_trans_dt"],
                data["party"],
                float(data.get("expense", 0.0)),
                float(data.get("cc_credit", 0.0)),
                data.get("bh_id"),
            ),
        )
        conn.commit()
        return cursor.lastrowid


def get_last_ppf_balance(ppf_master_id: int) -> float:
    """Return the ppf_balance of the most recent ppf_transactions row, or 0.0."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT ppf_balance FROM ppf_transactions
            WHERE ppf_master_id = ?
            ORDER BY ppf_trans_dt DESC, ppf_trans_id DESC
            LIMIT 1
            """,
            (ppf_master_id,),
        )
        row = cursor.fetchone()
        return float(row[0]) if row and row[0] is not None else 0.0


# ---------------------------------------------------------------------------
# Loan master helpers
# ---------------------------------------------------------------------------


def db_add_loan_master(data: dict) -> int:
    """Insert a new row into loan_master; return the new loan_master_id.

    data keys
    ---------
    account_id          : int
    loan_type           : str  (e.g. 'HOME LOAN', 'PERSONAL LOAN')
    loan_account_number : str
    principal_amount    : float
    interest_rate       : float
    emi_amount          : float
    start_dt            : str  (YYYY-MM-DD)
    end_dt              : str  (YYYY-MM-DD)
    is_active           : int  (1 = active, 0 = closed; default 1)
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute(
            """
            INSERT INTO loan_master
                (account_id, loan_type, loan_account_number,
                 principal_amount, interest_rate, emi_amount,
                 start_dt, end_dt, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["account_id"],
                data["loan_type"],
                data["loan_account_number"],
                float(data["principal_amount"]),
                float(data["interest_rate"]),
                float(data["emi_amount"]),
                data["start_dt"],
                data["end_dt"],
                int(data.get("is_active", 1)),
            ),
        )
        conn.commit()
        return cursor.lastrowid


def get_all_loan_masters_for_display() -> list:
    """Return active loan_master rows as
    (loan_master_id[0], loan_type[1], loan_account_number[2],
     principal_amount[3], account_id[4], bank_name[5], interest_rate[6]).
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT lm.loan_master_id, lm.loan_type, lm.loan_account_number,
                   lm.principal_amount, lm.account_id, b.name, lm.interest_rate
            FROM loan_master lm
            JOIN accounts a ON a.ac_id = lm.account_id
            JOIN banks b ON b.b_id = a.b_id
            WHERE lm.is_active = 1
            ORDER BY b.name, lm.loan_type
            """)
        return cursor.fetchall()


def db_get_all_loan_masters_for_edit() -> list:
    """Return ALL loan_master rows (active + closed) for the edit treeview.

    Each row:
    (loan_master_id, account_id, bank_name, ac_number,
     loan_type, loan_account_number, principal_amount,
     interest_rate, emi_amount, start_dt, end_dt, is_active)
    Ordered by bank name then loan type.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT lm.loan_master_id, lm.account_id, "
            "       b.name, a.ac_number, "
            "       lm.loan_type, lm.loan_account_number, "
            "       lm.principal_amount, lm.interest_rate, "
            "       lm.emi_amount, lm.start_dt, lm.end_dt, lm.is_active "
            "FROM loan_master lm "
            "JOIN accounts a ON a.ac_id = lm.account_id "
            "JOIN banks    b ON b.b_id  = a.b_id "
            "ORDER BY b.name, lm.loan_type, lm.loan_account_number"
        )
        return cursor.fetchall()


def db_update_loan_master(
    loan_master_id: int,
    account_id: int,
    loan_type: str,
    loan_account_number: str,
    principal_amount: float,
    interest_rate: float,
    emi_amount: float,
    start_dt: str,
    end_dt: str,
    is_active: int,
) -> None:
    """Update an existing row in the ``loan_master`` table.

    Parameters
    ----------
    loan_master_id:
        Primary key of the row to update.
    account_id:
        FK to ``accounts.ac_id`` — the EMI debit account.
    loan_type:
        Product category string (e.g. 'HOME LOAN').
    loan_account_number:
        Bank-assigned loan reference number (must remain globally unique).
    principal_amount:
        Original sanctioned loan amount in INR.
    interest_rate:
        Annual interest rate at origination (%, e.g. 8.5).
    emi_amount:
        Fixed monthly instalment amount in INR.
    start_dt:
        Disbursement / first EMI date in YYYY-MM-DD format.
    end_dt:
        Scheduled final EMI / closure date in YYYY-MM-DD format.
    is_active:
        1 while outstanding, 0 after full closure.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE loan_master
               SET account_id          = ?,
                   loan_type           = ?,
                   loan_account_number = ?,
                   principal_amount    = ?,
                   interest_rate       = ?,
                   emi_amount          = ?,
                   start_dt            = ?,
                   end_dt              = ?,
                   is_active           = ?
             WHERE loan_master_id      = ?
            """,
            (
                account_id,
                loan_type,
                loan_account_number,
                float(principal_amount),
                float(interest_rate),
                float(emi_amount),
                start_dt,
                end_dt,
                int(is_active),
                loan_master_id,
            ),
        )
        conn.commit()


def get_last_loan_principal_due(loan_master_id: int) -> float:
    """Return the principal_due of the most recent loan_transactions row.

    Falls back to loan_master.principal_amount when no transactions exist.
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT principal_due FROM loan_transactions
            WHERE loan_master_id = ?
            ORDER BY loan_trans_dt DESC, loan_trans_id DESC
            LIMIT 1
            """,
            (loan_master_id,),
        )
        row = cursor.fetchone()
        if row and row[0] is not None:
            return float(row[0])
        # Fall back to the original sanctioned principal
        cursor.execute(
            "SELECT principal_amount FROM loan_master WHERE loan_master_id = ?",
            (loan_master_id,),
        )
        mrow = cursor.fetchone()
        return float(mrow[0]) if mrow else 0.0


def db_add_loan_transaction(data: dict) -> int:
    """Insert a new row into loan_transactions; return loan_trans_id.

    data keys
    ---------
    loan_master_id           : int
    account_id               : int
    loan_trans_dt            : str   (YYYY-MM-DD)
    loan_description         : str | None
    prevailing_interest_rate : float
    loan_credit              : float (default 0.0)
    principal                : float (default 0.0)
    interest                 : float (default 0.0)
    charges                  : float (default 0.0)
    loan_payment             : float (default 0.0)
    principal_due            : float
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute(
            """
            INSERT INTO loan_transactions
                (loan_master_id, account_id, loan_trans_dt,
                 loan_description, prevailing_interest_rate,
                 loan_credit, principal, interest, charges,
                 loan_payment, principal_due)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["loan_master_id"],
                data["account_id"],
                data["loan_trans_dt"],
                data.get("loan_description") or None,
                float(data["prevailing_interest_rate"]),
                float(data.get("loan_credit", 0.0)),
                float(data.get("principal", 0.0)),
                float(data.get("interest", 0.0)),
                float(data.get("charges", 0.0)),
                float(data.get("loan_payment", 0.0)),
                float(data["principal_due"]),
            ),
        )
        conn.commit()
        return cursor.lastrowid


def db_add_ppf_transaction(data: dict) -> int:
    """Insert a standalone row into ppf_transactions; return ppf_trans_id.

    Use this for PPF events that have no corresponding bank statement line
    (e.g. interest credits, balance corrections).  For events triggered by
    a bank withdrawal/deposit, use add_bank_transaction_v2 with
    module_type='PPF' instead.

    data keys
    ---------
    ppf_master_id   : int
    account_id      : int
    ppf_trans_dt    : str  (YYYY-MM-DD)
    ppf_description : str | None
    ppf_saving      : float  (default 0.0)
    ppf_withdrawal  : float  (default 0.0)
    ppf_balance     : float
    """
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute(
            """
            INSERT INTO ppf_transactions
                (ppf_master_id, account_id, ppf_trans_dt,
                 ppf_description, ppf_saving, ppf_withdrawal, ppf_balance)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["ppf_master_id"],
                data["account_id"],
                data["ppf_trans_dt"],
                data.get("ppf_description") or None,
                float(data.get("ppf_saving", 0.0)),
                float(data.get("ppf_withdrawal", 0.0)),
                float(data["ppf_balance"]),
            ),
        )
        conn.commit()
        return cursor.lastrowid


# ---------------------------------------------------------------------------
# Income Tax helpers
# ---------------------------------------------------------------------------


def calculate_fy_ay(date_str: str) -> tuple[str, str]:
    """Calculate Indian Financial Year (FY) and Assessment Year (AY) from YYYY-MM-DD.

    Example:
        '2026-06-15' -> ('2026-27', '2027-28')
        '2026-02-10' -> ('2025-26', '2026-27')
    """
    try:
        parts = date_str.split("-")
        year = int(parts[0])
        month = int(parts[1])
        if month >= 4:
            fy = f"{year}-{str(year + 1)[-2:]}"
            ay = f"{year + 1}-{str(year + 2)[-2:]}"
        else:
            fy = f"{year - 1}-{str(year)[-2:]}"
            ay = f"{year}-{str(year + 1)[-2:]}"
        return fy, ay
    except Exception:
        return "", ""


def infer_tax_section(
    bh_name: str | None = None,
    is_direct_it: bool = False,
    is_deposit: bool = True,
) -> str:
    """Infer common tax section / category based on budget head and context.

    192        - Salary & Pension
    194        - Dividend
    194A       - Bank / FD Interest
    REFUND     - Direct IT refund
    DIRECT_TAX - Advance / Self-Assessment Tax
    TDS        - General TDS
    """
    if is_direct_it:
        return "REFUND" if is_deposit else "DIRECT_TAX"
    if bh_name:
        b_lower = bh_name.lower()
        if "interest" in b_lower:
            return "194A"
        if "dividend" in b_lower:
            return "194"
        if "pension" in b_lower or "salary" in b_lower:
            return "192"
    return "TDS"


def get_income_tax_for_trans(trans_id: int) -> dict | None:
    """Fetch linked income_tax row for a bank transaction, if any."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT tax_id, tax_date, source_type, source_ref_id, trans_id, "
            "tax_amount, refund_amount, financial_year, assessment_year, "
            "tax_section, remarks "
            "FROM income_tax WHERE trans_id = ?",
            (trans_id,),
        )
        row = cursor.fetchone()
        if not row:
            return None
        return {
            "tax_id": row[0],
            "tax_date": row[1],
            "source_type": row[2],
            "source_ref_id": row[3],
            "trans_id": row[4],
            "tax_amount": row[5],
            "refund_amount": row[6],
            "financial_year": row[7],
            "assessment_year": row[8],
            "tax_section": row[9],
            "remarks": row[10],
        }


# ---------------------------------------------------------------------------
# New-signature transaction writer (v2)
# ---------------------------------------------------------------------------


def add_bank_transaction_v2(data: dict) -> int:
    """Write bank_transactions plus an optional fd_transactions row atomically.

    This is the full-field version that accepts withdrawal_amount and
    deposit_amount separately (no drcr flag), separate value_date / trans_date,
    and cheque_no / bh_id.  For FD entries the caller pre-computes
    fd_saving / fd_withdrawal / fd_principal / fd_int.

    Required data keys
    ------------------
    account_id        : int
    serial_no         : str | None
    value_date        : str  (YYYY-MM-DD)
    trans_date        : str  (YYYY-MM-DD)
    cheque_no         : str | None
    bank_desc         : str | None
    withdrawal_amount : float
    deposit_amount    : float
    balance_after     : float
    pair_id           : int | None
    bh_id             : int | None
    module_type       : str  ('NONE' | 'FD' | 'CC' | 'LOAN' | 'PPF' | ...)
    master_id         : int | None

    Additional keys when module_type == 'FD'
    -----------------------------------------
    fd_saving      : float
    fd_withdrawal  : float
    fd_principal   : float
    fd_int         : float

    Returns
    -------
    int — the newly created trans_id.
    """
    account_id = data["account_id"]
    serial_no = data.get("serial_no")
    value_date = data["value_date"]
    trans_date = data["trans_date"]
    cheque_no = data.get("cheque_no")
    bank_desc = data.get("bank_desc")
    withdrawal_amount = float(data.get("withdrawal_amount", 0.0))
    deposit_amount = float(data.get("deposit_amount", 0.0))
    balance_after = float(data.get("balance_after", 0.0))
    pair_id_raw = data.get("pair_id")
    pair_id: int | None = None
    if pair_id_raw is not None and str(pair_id_raw).strip() != "":
        try:
            pair_id = int(pair_id_raw)
        except (ValueError, TypeError):
            pair_id = None
    bh_id = data.get("bh_id")
    module_type = data.get("module_type", "NONE")
    master_id = data.get("master_id")
    entry_type = data.get("entry_type", "INCOME")

    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")

        module_ref_id: int | None = None

        if module_type == "FD" and master_id is not None:
            cursor.execute(
                "INSERT INTO fd_transactions "
                "(fd_master_id, account_id, fd_trans_dt, "
                "fd_saving, fd_withdrawal, fd_principal, fd_int) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    master_id,
                    account_id,
                    trans_date,
                    float(data.get("fd_saving", 0.0)),
                    float(data.get("fd_withdrawal", 0.0)),
                    float(data.get("fd_principal", 0.0)),
                    float(data.get("fd_int", 0.0)),
                ),
            )
            module_ref_id = cursor.lastrowid

        elif module_type == "CC" and master_id is not None:
            if withdrawal_amount > 0:
                # Bank withdrawal = CC bill payment → credit the CC account
                module_ref_id = _insert_cc_sub(
                    cursor,
                    master_id,
                    account_id,
                    trans_date,
                    withdrawal_amount,
                    "CR",
                    "",
                )
            else:
                party = bank_desc or "N/A"
                module_ref_id = _insert_cc_sub(
                    cursor,
                    master_id,
                    account_id,
                    trans_date,
                    deposit_amount,
                    "DR",
                    party,
                )

        elif module_type == "LOAN" and master_id is not None:
            amt = withdrawal_amount if withdrawal_amount > 0 else deposit_amount
            drcr = "DR" if withdrawal_amount > 0 else "CR"
            module_ref_id = _insert_loan_sub(
                cursor,
                master_id,
                account_id,
                trans_date,
                amt,
                drcr,
            )

        elif module_type == "PPF" and master_id is not None:
            ppf_saving = float(data.get("ppf_saving", 0.0))
            ppf_withdrawal = float(data.get("ppf_withdrawal", 0.0))
            ppf_description = data.get("ppf_description") or ""
            ppf_balance_val = float(data.get("ppf_balance", 0.0))
            if ppf_saving == 0.0 and ppf_withdrawal == 0.0:
                # Fallback for callers that don't pass explicit ppf fields
                amt = withdrawal_amount if withdrawal_amount > 0 else deposit_amount
                if withdrawal_amount > 0:
                    ppf_saving = amt
                else:
                    ppf_withdrawal = amt
            cursor.execute(
                "INSERT INTO ppf_transactions"
                " (ppf_master_id, account_id, ppf_trans_dt,"
                " ppf_description, ppf_saving, ppf_withdrawal, ppf_balance)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    master_id,
                    account_id,
                    trans_date,
                    ppf_description,
                    ppf_saving,
                    ppf_withdrawal,
                    ppf_balance_val,
                ),
            )
            module_ref_id = cursor.lastrowid

        
        elif module_type == "MF" and master_id is not None:
            cursor.execute(
                "INSERT INTO mf_transactions "
                "(mf_master_id, account_id, mf_trans_dt, mf_description, mf_purchase, mf_redemption) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    master_id,
                    account_id,
                    trans_date,
                    data.get("user_desc") or bank_desc,
                    withdrawal_amount,
                    deposit_amount,
                )
            )
            module_ref_id = cursor.lastrowid

        elif module_type == "INS" and master_id is not None:
            cursor.execute(
                "INSERT INTO ins_transactions "
                "(ins_master_id, account_id, ins_trans_dt, ins_description, premium_paid, payout_received) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    master_id,
                    account_id,
                    trans_date,
                    data.get("user_desc") or bank_desc,
                    withdrawal_amount,
                    deposit_amount,
                )
            )
            module_ref_id = cursor.lastrowid

        elif module_type in ("STOCK_COMP", "STOCK_ACTU"):
            module_ref_id = master_id

        cursor.execute(
            "INSERT INTO bank_transactions ("
            "account_id, serial_no, value_date, trans_date, cheque_no,"
            " bank_desc, user_desc, withdrawal_amount, deposit_amount,"
            " balance_after, pair_id, bh_id, module_type, module_ref_id, entry_type"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                account_id,
                serial_no,
                value_date,
                trans_date,
                cheque_no,
                bank_desc,
                data.get("user_desc"),
                withdrawal_amount,
                deposit_amount,
                balance_after,
                pair_id,
                bh_id,
                module_type,
                module_ref_id,
                entry_type,
            ),
        )
        new_trans_id = cursor.lastrowid

        # Downstream balance adjustment:
        # If this transaction is entered on an intermediate date, adjust balance_after
        # for all subsequent transactions for the same account to accommodate this entry.
        delta = round(deposit_amount - withdrawal_amount, 2)
        if abs(delta) > 1e-9:
            cursor.execute(
                """
                UPDATE bank_transactions
                   SET balance_after = ROUND(balance_after + ?, 2)
                 WHERE account_id = ?
                   AND trans_id != ?
                   AND (
                         trans_date > ?
                         OR (trans_date = ? AND trans_id > ?)
                       )
                """,
                (delta, account_id, new_trans_id, trans_date, trans_date, new_trans_id),
            )
            data["downstream_adjusted"] = cursor.rowcount
        else:
            data["downstream_adjusted"] = 0

        # Reciprocal pair link: link partner back only if partner has no existing pair_id
        if pair_id is not None:
            cursor.execute(
                "UPDATE bank_transactions SET pair_id = ? WHERE trans_id = ? AND (pair_id IS NULL OR pair_id = 0)",
                (new_trans_id, pair_id),
            )

        # Income Tax linkage
        is_direct_it = bool(data.get("is_direct_it", False))
        tds_amount = float(data.get("tds_amount", 0.0) or 0.0)
        if is_direct_it:
            tax_amt = withdrawal_amount if withdrawal_amount > 0 else 0.0
            ref_amt = deposit_amount if deposit_amount > 0 else 0.0
            fy, ay = calculate_fy_ay(trans_date)
            tax_sec = data.get("tax_section") or ("REFUND" if ref_amt > 0 else "DIRECT_TAX")
            cursor.execute(
                "INSERT INTO income_tax ("
                "tax_date, source_type, source_ref_id, trans_id, tax_amount, refund_amount, "
                "financial_year, assessment_year, tax_section, remarks"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    trans_date,
                    "BANK",
                    new_trans_id,
                    new_trans_id,
                    tax_amt,
                    ref_amt,
                    fy,
                    ay,
                    tax_sec,
                    data.get("tax_remarks") or data.get("user_desc") or bank_desc,
                ),
            )
        elif tds_amount > 0.0:
            fy, ay = calculate_fy_ay(trans_date)
            tax_sec = data.get("tax_section") or infer_tax_section(data.get("bh_name"), False, True)
            cursor.execute(
                "INSERT INTO income_tax ("
                "tax_date, source_type, source_ref_id, trans_id, tax_amount, refund_amount, "
                "financial_year, assessment_year, tax_section, remarks"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    trans_date,
                    "BANK",
                    new_trans_id,
                    new_trans_id,
                    tds_amount,
                    0.0,
                    fy,
                    ay,
                    tax_sec,
                    data.get("tax_remarks") or data.get("user_desc") or bank_desc,
                ),
            )

        conn.commit()
        return new_trans_id


def db_update_bank_transaction(
    trans_id: int,
    *,
    serial_no: int | None,
    value_date: str,
    trans_date: str,
    cheque_no: str | None,
    bank_desc: str | None,
    user_desc: str | None,
    withdrawal_amount: float,
    deposit_amount: float,
    balance_after: float,
    pair_id: int | None,
    bh_id: int | None,
    module_type: str | None,
    module_ref_id: int | None,
    entry_type: str,
    old_withdrawal: float,
    old_deposit: float,
    old_trans_date: str,
    old_pair_id: int | None,
    old_module_type: str | None,
    old_module_ref_id: int | None,
    account_id: int,
    is_direct_it: bool = False,
    tds_amount: float = 0.0,
    tax_section: str | None = None,
    tax_remarks: str | None = None,
    bh_name: str | None = None,
) -> dict:
    """Update a bank_transactions row and apply all cascading effects.

    Returns a dict describing every cascade action that was taken so the
    caller can display a meaningful confirmation message.

    Cascade 1 — Downstream balance chain
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    If the net amount changes (deposit − withdrawal ≠ old net), every
    subsequent row for the same account (same ``account_id``, later
    ``trans_date`` or same date with higher ``trans_id``) has its
    ``balance_after`` adjusted by the same delta.

    Cascade 2 — Pair partner synchronisation
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    * If ``pair_id`` is cleared (was set, now None): the old partner row's
      ``pair_id`` is also set to NULL so neither side has a dangling link.
    * If ``pair_id`` is changed to a new value: the old partner is unlinked
      and the new partner's ``pair_id`` is set to ``trans_id``.

    Cascade 3 — Sub-ledger row synchronisation
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    When the row has a linked sub-ledger entry (``module_type`` ∈ FD / CC /
    LOAN / PPF) identified by ``module_ref_id``, the sub-ledger row's
    date field and primary amount field are updated to reflect changes to
    ``trans_date``, ``withdrawal_amount`` and ``deposit_amount``.

    Sub-ledger date columns
        FD   → ``fd_transactions.fd_trans_dt``
        CC   → ``cc_transactions.cc_trans_dt``
        LOAN → ``loan_transactions.loan_trans_dt``
        PPF  → ``ppf_transactions.ppf_trans_dt``

    Sub-ledger amount columns (mapped from bank debit/credit direction):
        FD   → ``fd_saving`` (deposit side) / ``fd_withdrawal`` (withdrawal side)
        CC   → ``expense`` (withdrawal side) / ``cc_credit`` (deposit side)
        LOAN → ``loan_payment`` (withdrawal side) / ``loan_credit`` (deposit side)
        PPF  → ``ppf_saving`` (deposit side) / ``ppf_withdrawal`` (withdrawal side)

    CC sub-ledger ``bh_id`` is also updated to match the bank row.

    If ``module_type`` changed (e.g. from FD to NONE, or FD to CC), the
    *old* sub-ledger link is left untouched — removing entries in another
    product's ledger is too destructive to do silently.  The cascade summary
    will note this so the user can fix it manually.
    """
    old_net = (old_deposit or 0.0) - (old_withdrawal or 0.0)
    new_net = (deposit_amount or 0.0) - (withdrawal_amount or 0.0)
    adjustment = round(new_net - old_net, 10)

    cascades: dict = {
        "balance_rows_adjusted": 0,
        "old_pair_unlinked": False,
        "new_pair_linked": False,
        "subledger_updated": False,
        "subledger_module": None,
        "subledger_module_changed": False,
    }

    # Normalise: treat empty string or None as 'NONE'
    new_module = module_type or "NONE"
    old_module = old_module_type or "NONE"

    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()

        # ── 1. Update the main bank_transactions row ──────────────────────
        cursor.execute(
            """
            UPDATE bank_transactions
               SET serial_no         = ?,
                   value_date        = ?,
                   trans_date        = ?,
                   cheque_no         = ?,
                   bank_desc         = ?,
                   user_desc         = ?,
                   withdrawal_amount = ?,
                   deposit_amount    = ?,
                   balance_after     = ?,
                   pair_id           = ?,
                   bh_id             = ?,
                   module_type       = ?,
                   module_ref_id     = ?,
                   entry_type        = ?
             WHERE trans_id          = ?
            """,
            (
                serial_no,
                value_date,
                trans_date,
                cheque_no or None,
                bank_desc or None,
                user_desc or None,
                withdrawal_amount,
                deposit_amount,
                balance_after,
                pair_id,
                bh_id,
                new_module,
                module_ref_id,
                entry_type,
                trans_id,
            ),
        )

        # ── Cascade 1: Downstream balance recalculation ───────────────────
        # Anchor the downstream sweep on the *old* date so that rows that
        # fall between old_trans_date and trans_date are also adjusted when
        # the date itself moved.
        anchor_date = min(old_trans_date, trans_date)
        if abs(adjustment) > 1e-9:
            cursor.execute(
                """
                UPDATE bank_transactions
                   SET balance_after = balance_after + ?
                 WHERE account_id = ?
                   AND trans_id  != ?
                   AND (
                         trans_date > ?
                         OR (trans_date = ? AND trans_id > ?)
                       )
                """,
                (adjustment, account_id, trans_id, anchor_date, anchor_date, trans_id),
            )
            cascades["balance_rows_adjusted"] = cursor.rowcount

        # ── Cascade 2: Pair partner synchronisation ───────────────────────
        if old_pair_id != pair_id:
            # Unlink the old partner (if any) so it no longer has a
            # dangling pair_id pointing at this row.
            if old_pair_id is not None:
                cursor.execute(
                    "UPDATE bank_transactions SET pair_id = NULL "
                    "WHERE trans_id = ? AND pair_id = ?",
                    (old_pair_id, trans_id),
                )
                if cursor.rowcount:
                    cascades["old_pair_unlinked"] = True

            # Link the new partner (if any) back to this row only if partner has no existing pair_id.
            if pair_id is not None:
                cursor.execute(
                    "UPDATE bank_transactions SET pair_id = ? "
                    "WHERE trans_id = ? AND (pair_id IS NULL OR pair_id = 0)",
                    (trans_id, pair_id),
                )
                if cursor.rowcount:
                    cascades["new_pair_linked"] = True

        # ── Cascade 3: Sub-ledger row synchronisation ─────────────────────
        # Only sync when module_type is unchanged and a valid ref exists.
        if new_module and new_module == old_module and module_ref_id:
            date_changed = trans_date != old_trans_date
            amount_changed = abs(adjustment) > 1e-9

            if new_module == "FD":
                if date_changed:
                    cursor.execute(
                        "UPDATE fd_transactions SET fd_trans_dt = ? "
                        "WHERE fd_trans_id = ?",
                        (trans_date, module_ref_id),
                    )
                if amount_changed:
                    cursor.execute(
                        "UPDATE fd_transactions "
                        "   SET fd_saving     = ?, "
                        "       fd_withdrawal = ? "
                        " WHERE fd_trans_id   = ?",
                        (deposit_amount, withdrawal_amount, module_ref_id),
                    )
                if date_changed or amount_changed:
                    cascades["subledger_updated"] = True
                    cascades["subledger_module"] = "FD"

            elif new_module == "CC":
                if date_changed:
                    cursor.execute(
                        "UPDATE cc_transactions SET cc_trans_dt = ? "
                        "WHERE cc_trans_id = ?",
                        (trans_date, module_ref_id),
                    )
                if amount_changed:
                    cursor.execute(
                        "UPDATE cc_transactions "
                        "   SET expense   = ?, "
                        "       cc_credit = ? "
                        " WHERE cc_trans_id = ?",
                        (withdrawal_amount, deposit_amount, module_ref_id),
                    )
                # Always sync bh_id to keep CC category in step.
                cursor.execute(
                    "UPDATE cc_transactions SET bh_id = ? " "WHERE cc_trans_id = ?",
                    (bh_id, module_ref_id),
                )
                if date_changed or amount_changed:
                    cascades["subledger_updated"] = True
                    cascades["subledger_module"] = "CC"

            elif new_module == "LOAN":
                if date_changed:
                    cursor.execute(
                        "UPDATE loan_transactions SET loan_trans_dt = ? "
                        "WHERE loan_trans_id = ?",
                        (trans_date, module_ref_id),
                    )
                if amount_changed:
                    cursor.execute(
                        "UPDATE loan_transactions "
                        "   SET loan_payment = ?, "
                        "       loan_credit  = ? "
                        " WHERE loan_trans_id = ?",
                        (withdrawal_amount, deposit_amount, module_ref_id),
                    )
                if date_changed or amount_changed:
                    cascades["subledger_updated"] = True
                    cascades["subledger_module"] = "LOAN"

            elif new_module == "PPF":
                if date_changed:
                    cursor.execute(
                        "UPDATE ppf_transactions SET ppf_trans_dt = ? "
                        "WHERE ppf_trans_id = ?",
                        (trans_date, module_ref_id),
                    )
                if amount_changed:
                    cursor.execute(
                        "UPDATE ppf_transactions "
                        "   SET ppf_saving     = ?, "
                        "       ppf_withdrawal = ? "
                        " WHERE ppf_trans_id   = ?",
                        (deposit_amount, withdrawal_amount, module_ref_id),
                    )
                if date_changed or amount_changed:
                    cascades["subledger_updated"] = True
                    cascades["subledger_module"] = "PPF"

            elif new_module == "MF":
                if date_changed:
                    cursor.execute(
                        "UPDATE mf_transactions SET mf_trans_dt = ? "
                        "WHERE mf_trans_id = ?",
                        (trans_date, module_ref_id),
                    )
                if amount_changed:
                    cursor.execute(
                        "UPDATE mf_transactions "
                        "   SET mf_purchase   = ?, "
                        "       mf_redemption = ? "
                        " WHERE mf_trans_id   = ?",
                        (withdrawal_amount, deposit_amount, module_ref_id),
                    )
                if date_changed or amount_changed:
                    cascades["subledger_updated"] = True
                    cascades["subledger_module"] = "MF"

            elif new_module == "INS":
                if date_changed:
                    cursor.execute(
                        "UPDATE ins_transactions SET ins_trans_dt = ? "
                        "WHERE ins_trans_id = ?",
                        (trans_date, module_ref_id),
                    )
                if amount_changed:
                    cursor.execute(
                        "UPDATE ins_transactions "
                        "   SET premium_paid    = ?, "
                        "       payout_received = ? "
                        " WHERE ins_trans_id    = ?",
                        (withdrawal_amount, deposit_amount, module_ref_id),
                    )
                if date_changed or amount_changed:
                    cascades["subledger_updated"] = True
                    cascades["subledger_module"] = "INS"


        elif (old_module and old_module != new_module) and old_module_ref_id:
            # Module type was changed — cannot safely modify the old
            # sub-ledger row automatically.
            cascades["subledger_module_changed"] = True

        # Cascade 4 — Income Tax synchronization
        cursor.execute("SELECT tax_id FROM income_tax WHERE trans_id = ?", (trans_id,))
        tax_row = cursor.fetchone()
        existing_tax_id = tax_row[0] if tax_row else None

        if is_direct_it:
            tax_amt = withdrawal_amount if withdrawal_amount > 0 else 0.0
            ref_amt = deposit_amount if deposit_amount > 0 else 0.0
            fy, ay = calculate_fy_ay(trans_date)
            sec = tax_section or ("REFUND" if ref_amt > 0 else "DIRECT_TAX")
            rem = tax_remarks or user_desc or bank_desc
            if existing_tax_id:
                cursor.execute(
                    "UPDATE income_tax SET tax_date = ?, tax_amount = ?, refund_amount = ?, "
                    "financial_year = ?, assessment_year = ?, tax_section = ?, remarks = ? "
                    "WHERE tax_id = ?",
                    (trans_date, tax_amt, ref_amt, fy, ay, sec, rem, existing_tax_id),
                )
            else:
                cursor.execute(
                    "INSERT INTO income_tax ("
                    "tax_date, source_type, source_ref_id, trans_id, tax_amount, refund_amount, "
                    "financial_year, assessment_year, tax_section, remarks"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (trans_date, "BANK", trans_id, trans_id, tax_amt, ref_amt, fy, ay, sec, rem),
                )
            cascades["tax_updated"] = True
        elif tds_amount > 0.0:
            fy, ay = calculate_fy_ay(trans_date)
            sec = tax_section or infer_tax_section(bh_name, False, True)
            rem = tax_remarks or user_desc or bank_desc
            if existing_tax_id:
                cursor.execute(
                    "UPDATE income_tax SET tax_date = ?, tax_amount = ?, refund_amount = 0.0, "
                    "financial_year = ?, assessment_year = ?, tax_section = ?, remarks = ? "
                    "WHERE tax_id = ?",
                    (trans_date, tds_amount, fy, ay, sec, rem, existing_tax_id),
                )
            else:
                cursor.execute(
                    "INSERT INTO income_tax ("
                    "tax_date, source_type, source_ref_id, trans_id, tax_amount, refund_amount, "
                    "financial_year, assessment_year, tax_section, remarks"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (trans_date, "BANK", trans_id, trans_id, tds_amount, 0.0, fy, ay, sec, rem),
                )
            cascades["tax_updated"] = True
        else:
            if existing_tax_id:
                cursor.execute("DELETE FROM income_tax WHERE tax_id = ?", (existing_tax_id,))
                cascades["tax_removed"] = True

        conn.commit()

    return cascades


def db_add_rewards_points(data: dict) -> int:
    """Insert a new statement-level reward points record."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute(
            """
            INSERT INTO rewards_points
                (account_id, card_master_id, statement_dt, points_earned, points_redeemed)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                data["account_id"],
                data["card_master_id"],
                data["statement_dt"],
                data["points_earned"],
                data["points_redeemed"],
            ),
        )
        conn.commit()
        return cursor.lastrowid


# Add more functions here for other tables as needed.


# ---------------------------------------------------------------------------
# StockMan integration helpers
# ---------------------------------------------------------------------------


def get_stock_computed_bank_entries() -> list:
    """Return StockMan ``computed_bank`` rows ordered newest first, or ``[]``."""
    if not os.path.exists(STOCK_DB_PATH):
        return []
    try:
        with get_db_connection(STOCK_DB_PATH) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id_comp_bt, comp_bt_dt, comp_bt_type, comp_bt_amt, cont_no, comp_bt_desc "
                "FROM computed_bank ORDER BY comp_bt_dt DESC, id_comp_bt DESC"
            )
            return cursor.fetchall()
    except sqlite3.Error:
        return []


def get_stock_actual_bank_entries() -> list:
    """Return StockMan ``actual_bank`` rows ordered newest first, or ``[]``."""
    if not os.path.exists(STOCK_DB_PATH):
        return []
    try:
        with get_db_connection(STOCK_DB_PATH) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id_actu_bt, actu_bt_dt, actu_bt_type, actu_bt_amt, actu_bt_desc "
                "FROM actual_bank ORDER BY actu_bt_dt DESC, id_actu_bt DESC"
            )
            return cursor.fetchall()
    except sqlite3.Error:
        return []


def db_add_stock_actual_bank(actu_bt_dt: str, actu_bt_type: str, actu_bt_amt: float, actu_bt_desc: str) -> int:
    """Insert a row into StockMan's ``actual_bank`` table and return its row ID."""
    with get_db_connection(STOCK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO actual_bank (actu_bt_dt, actu_bt_type, actu_bt_amt, actu_bt_desc) VALUES (?, ?, ?, ?)",
            (actu_bt_dt, actu_bt_type, actu_bt_amt, actu_bt_desc)
        )
        conn.commit()
        return cursor.lastrowid


# ---------------------------------------------------------------------------
# MF master helpers
# ---------------------------------------------------------------------------


def get_active_mf_masters() -> list:
    """Return active ``mf_master`` rows ordered by AMC and scheme name."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT mf_master_id, amc_name, rta_name, folio_number, scheme_name "
            "FROM mf_master WHERE is_active = 1 ORDER BY amc_name, scheme_name"
        )
        return cursor.fetchall()


def db_add_mf_master(data: dict) -> int:
    """Insert a new ``mf_master`` record and return ``mf_master_id``."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute(
            "INSERT INTO mf_master (account_id, amc_name, rta_name, folio_number, scheme_name, is_active) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (data["account_id"], data["amc_name"], data["rta_name"], data["folio_number"], data["scheme_name"], int(data.get("is_active", 1)))
        )
        conn.commit()
        return cursor.lastrowid


def get_distinct_mf_amc_names() -> list[str]:
    """Return a sorted list of unique AMC names from mf_master."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT DISTINCT amc_name FROM mf_master "
            "WHERE amc_name IS NOT NULL AND TRIM(amc_name) != '' "
            "ORDER BY amc_name COLLATE NOCASE"
        )
        return [row[0] for row in cursor.fetchall()]


def get_distinct_mf_rta_names() -> list[str]:
    """Return a sorted list of unique RTA names from mf_master."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT DISTINCT rta_name FROM mf_master "
            "WHERE rta_name IS NOT NULL AND TRIM(rta_name) != '' "
            "ORDER BY rta_name COLLATE NOCASE"
        )
        return [row[0] for row in cursor.fetchall()]


def get_distinct_mf_folio_numbers() -> list[str]:
    """Return a sorted list of unique folio numbers from mf_master."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT DISTINCT folio_number FROM mf_master "
            "WHERE folio_number IS NOT NULL AND TRIM(folio_number) != '' "
            "ORDER BY folio_number COLLATE NOCASE"
        )
        return [row[0] for row in cursor.fetchall()]


# ---------------------------------------------------------------------------
# INS master helpers
# ---------------------------------------------------------------------------


def get_active_ins_masters() -> list:
    """Return active ``ins_master`` rows ordered by company and policy number."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT ins_master_id, company_name, ins_category, policy_number, plan_name, proposer_name, assured_item, premium_amount "
            "FROM ins_master WHERE is_active = 1 ORDER BY company_name, policy_number"
        )
        return cursor.fetchall()


def db_add_ins_master(data: dict) -> int:
    """Insert a new ``ins_master`` record and return ``ins_master_id``."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute(
            "INSERT INTO ins_master (account_id, company_name, ins_category, policy_number, plan_name, proposer_name, assured_item, sum_assured, premium_amount, start_dt, maturity_dt, is_active) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (data["account_id"], data["company_name"], data["ins_category"], data["policy_number"], data["plan_name"], data["proposer_name"], data["assured_item"], data.get("sum_assured"), float(data.get("premium_amount", 0.0)), data["start_dt"], data.get("maturity_dt"), int(data.get("is_active", 1)))
        )
        conn.commit()
        return cursor.lastrowid


# ---------------------------------------------------------------------------
# MF / INS Summary queries for overview UI
# ---------------------------------------------------------------------------

def get_mf_summary_for_display() -> list:
    """Return aggregated Mutual Fund portfolio summary rows for display."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            '''
            SELECT m.mf_master_id, m.amc_name, m.rta_name, m.folio_number, m.scheme_name,
                   b.name || ' [' || a.ac_number || ']' AS bank_acct,
                   COALESCE(SUM(t.mf_purchase), 0.0) AS total_invested,
                   COALESCE(SUM(t.mf_redemption), 0.0) AS total_redeemed,
                   m.is_active
            FROM mf_master m
            JOIN accounts a ON a.ac_id = m.account_id
            JOIN banks b ON b.b_id = a.b_id
            LEFT JOIN mf_transactions t ON t.mf_master_id = m.mf_master_id
            GROUP BY m.mf_master_id
            ORDER BY m.amc_name, m.scheme_name
            '''
        )
        return cursor.fetchall()


def get_ins_summary_for_display() -> list:
    """Return aggregated Insurance Policy summary rows for display."""
    with get_db_connection(BANK_DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            '''
            SELECT i.ins_master_id, i.company_name, i.ins_category, i.policy_number,
                   i.plan_name, i.proposer_name, i.assured_item, i.premium_amount,
                   i.start_dt, COALESCE(i.maturity_dt, '—'),
                   COALESCE(SUM(t.premium_paid), 0.0) AS total_premium_paid,
                   COALESCE(SUM(t.payout_received), 0.0) AS total_payout_received,
                   i.is_active
            FROM ins_master i
            JOIN accounts a ON a.ac_id = i.account_id
            JOIN banks b ON b.b_id = a.b_id
            LEFT JOIN ins_transactions t ON t.ins_master_id = i.ins_master_id
            GROUP BY i.ins_master_id
            ORDER BY i.ins_category, i.company_name, i.policy_number
            '''
        )
        return cursor.fetchall()


def get_all_mf_masters_for_display() -> list:
    """Return active ``mf_master`` dicts with formatted ``display_label`` strings."""
    with get_db_connection(BANK_DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT m.mf_master_id, m.folio_number, m.scheme_name, m.amc_name, m.rta_name,
                   b.name AS ac_name, a.ac_number
            FROM mf_master m
            JOIN accounts a ON a.ac_id = m.account_id
            JOIN banks b ON b.b_id = a.b_id
            WHERE m.is_active = 1
            ORDER BY m.amc_name, m.scheme_name
            """
        )
        rows = cursor.fetchall()
        results = []
        for r in rows:
            d = dict(r)
            d["display_label"] = f"{d['amc_name']} | {d['scheme_name']} [Folio: {d['folio_number']}]"
            results.append(d)
        return results


def get_all_ins_masters_for_display() -> list:
    """Return active ``ins_master`` dicts with formatted ``display_label`` strings."""
    with get_db_connection(BANK_DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT i.ins_master_id, i.account_id, i.policy_number, i.plan_name, i.company_name,
                   b.name AS ac_name, a.ac_number, i.premium_amount
            FROM ins_master i
            JOIN accounts a ON a.ac_id = i.account_id
            JOIN banks b ON b.b_id = a.b_id
            WHERE i.is_active = 1
            ORDER BY i.company_name, i.plan_name
            """
        )
        rows = cursor.fetchall()
        results = []
        for r in rows:
            d = dict(r)
            prem = d.get("premium_amount")
            prem_str = f" | Prem: ₹{float(prem or 0):,.2f}" if prem is not None else ""
            d["display_label"] = f"{d['company_name']} - {d['plan_name']} [Pol: {d['policy_number']}]{prem_str}"
            results.append(d)
        return results


def db_add_mf_transaction(data: dict) -> int:
    """Insert a standalone row into ``mf_transactions`` and return its ID."""
    with get_db_connection(BANK_DB_PATH) as conn:
        try:
            cursor = conn.cursor()
            cursor.execute("PRAGMA foreign_keys = ON;")
            cursor.execute(
                """
                INSERT INTO mf_transactions (
                    mf_master_id, account_id, mf_trans_dt, mf_description,
                    mf_purchase, mf_redemption, units, nav
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data["mf_master_id"],
                    data["account_id"],
                    data["mf_trans_dt"],
                    data["mf_description"],
                    data["mf_purchase"],
                    data["mf_redemption"],
                    data["units"],
                    data["nav"]
                )
            )
            transaction_id = cursor.lastrowid
            conn.commit()
            return transaction_id
        except Exception:
            conn.rollback()
            raise

def db_add_ins_transaction(data: dict) -> int:
    """Insert a standalone row into ``ins_transactions`` and return its ID."""
    with get_db_connection(BANK_DB_PATH) as conn:
        try:
            cursor = conn.cursor()
            cursor.execute("PRAGMA foreign_keys = ON;")
            cursor.execute(
                """
                INSERT INTO ins_transactions (
                    ins_master_id, account_id, ins_trans_dt, ins_description,
                    premium_paid, payout_received
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    data["ins_master_id"],
                    data["account_id"],
                    data["ins_trans_dt"],
                    data["ins_description"],
                    data["premium_paid"],
                    data["payout_received"]
                )
            )
            transaction_id = cursor.lastrowid
            conn.commit()
            return transaction_id
        except Exception:
            conn.rollback()
            raise
