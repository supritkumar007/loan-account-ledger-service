"""Double-entry ledger engine and derived balance queries."""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from typing import Iterable

from app.audit import utc_now_iso


class UnbalancedJournalError(ValueError):
    """Raised when a journal entry's debits do not equal its credits."""


@dataclass(frozen=True)
class LedgerLeg:
    """Single debit or credit leg of a double-entry journal."""

    account_code: str
    side: str  # 'DEBIT' or 'CREDIT'
    amount_paise: int


def post_journal_entry(
    conn: sqlite3.Connection,
    *,
    loan_id: str,
    txn_type: str,
    reference_id: str,
    value_date: str,
    posted_by: str,
    description: str,
    legs: Iterable[LedgerLeg],
    posted_at: str | None = None,
) -> str:
    """
    Validate and atomically insert a balanced double-entry journal.

    Enforces:
    - At least 2 legs
    - Every leg has strictly positive integer paise
    - SUM(DEBIT) == SUM(CREDIT)
    """
    leg_list = [leg for leg in legs if leg.amount_paise > 0]
    if len(leg_list) < 2:
        raise UnbalancedJournalError("A double-entry journal requires at least two positive legs")

    debit_sum = sum(l.amount_paise for l in leg_list if l.side == "DEBIT")
    credit_sum = sum(l.amount_paise for l in leg_list if l.side == "CREDIT")
    if debit_sum != credit_sum or debit_sum <= 0:
        raise UnbalancedJournalError(
            f"Unbalanced journal for {txn_type} ({reference_id}): "
            f"debits={debit_sum} != credits={credit_sum}"
        )

    for leg in leg_list:
        if leg.side not in ("DEBIT", "CREDIT"):
            raise ValueError(f"Invalid ledger side: {leg.side}")

    journal_id = f"jrn_{uuid.uuid4().hex[:16]}"
    now_iso = posted_at or utc_now_iso()

    conn.execute(
        """
        INSERT INTO journal_entries (
            journal_id, loan_id, txn_type, reference_id,
            value_date, posted_at, posted_by, description
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (journal_id, loan_id, txn_type, reference_id, value_date, now_iso, posted_by, description),
    )

    for leg in leg_list:
        conn.execute(
            """
            INSERT INTO ledger_lines (
                line_id, journal_id, loan_id, account_code, side, amount_paise, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"ln_{uuid.uuid4().hex[:16]}",
                journal_id,
                loan_id,
                leg.account_code,
                leg.side,
                leg.amount_paise,
                now_iso,
            ),
        )

    return journal_id


def derive_loan_balances(conn: sqlite3.Connection, loan_id: str) -> dict[str, int]:
    """
    Derive all loan account balances directly from `ledger_lines` aggregation.
    No balance is ever read from a stored mutable balance column.
    """
    rows = conn.execute(
        """
        SELECT
            account_code,
            COALESCE(SUM(CASE WHEN side = 'DEBIT' THEN amount_paise ELSE 0 END), 0) AS debits,
            COALESCE(SUM(CASE WHEN side = 'CREDIT' THEN amount_paise ELSE 0 END), 0) AS credits
        FROM ledger_lines
        WHERE loan_id = ?
        GROUP BY account_code
        """,
        (loan_id,),
    ).fetchall()

    acct = {r["account_code"]: (int(r["debits"]), int(r["credits"])) for r in rows}

    def net_debit(code: str) -> int:
        d, c = acct.get(code, (0, 0))
        return d - c

    def net_credit(code: str) -> int:
        d, c = acct.get(code, (0, 0))
        return c - d

    principal_disbursed = acct.get("1110", (0, 0))[0]
    principal_paid = acct.get("1110", (0, 0))[1]
    principal_outstanding = net_debit("1110")

    accrued_interest_outstanding = net_debit("1120")
    penalty_outstanding = net_debit("1130")
    suspense_credit_balance = net_credit("2110")

    total_interest_income = net_credit("4110")
    total_penalty_income = net_credit("4120")
    total_cash_collected = acct.get("1010", (0, 0))[0]

    # Also verify loan-level ledger equation: total debits == total credits
    total_debits = sum(v[0] for v in acct.values())
    total_credits = sum(v[1] for v in acct.values())

    return {
        "principal_disbursed_paise": principal_disbursed,
        "principal_paid_paise": principal_paid,
        "principal_outstanding_paise": principal_outstanding,
        "accrued_interest_outstanding_paise": accrued_interest_outstanding,
        "penalty_outstanding_paise": penalty_outstanding,
        "suspense_balance_paise": suspense_credit_balance,
        "total_interest_recognized_paise": total_interest_income,
        "total_penalty_recognized_paise": total_penalty_income,
        "total_cash_collected_paise": total_cash_collected,
        "total_outstanding_dues_paise": (
            principal_outstanding + accrued_interest_outstanding + penalty_outstanding
        ),
        "ledger_debits_paise": total_debits,
        "ledger_credits_paise": total_credits,
        "ledger_balanced": total_debits == total_credits,
    }


def get_trial_balance(conn: sqlite3.Connection) -> dict:
    """Compute system-wide double-entry Trial Balance across all accounts."""
    rows = conn.execute(
        """
        SELECT
            la.account_code,
            la.account_name,
            la.account_type,
            la.normal_side,
            COALESCE(SUM(CASE WHEN ll.side = 'DEBIT' THEN ll.amount_paise ELSE 0 END), 0) AS total_debit_paise,
            COALESCE(SUM(CASE WHEN ll.side = 'CREDIT' THEN ll.amount_paise ELSE 0 END), 0) AS total_credit_paise
        FROM ledger_accounts la
        LEFT JOIN ledger_lines ll ON ll.account_code = la.account_code
        GROUP BY la.account_code, la.account_name, la.account_type, la.normal_side
        ORDER BY la.account_code
        """
    ).fetchall()

    accounts = []
    grand_debit = 0
    grand_credit = 0
    for r in rows:
        d = int(r["total_debit_paise"])
        c = int(r["total_credit_paise"])
        grand_debit += d
        grand_credit += c
        net = (d - c) if r["normal_side"] == "DEBIT" else (c - d)
        accounts.append(
            {
                "account_code": r["account_code"],
                "account_name": r["account_name"],
                "account_type": r["account_type"],
                "normal_side": r["normal_side"],
                "total_debit_paise": d,
                "total_credit_paise": c,
                "net_balance_paise": net,
            }
        )

    unbalanced_journals = conn.execute(
        """
        SELECT journal_id
        FROM ledger_lines
        GROUP BY journal_id
        HAVING SUM(CASE WHEN side = 'DEBIT' THEN amount_paise ELSE 0 END)
            != SUM(CASE WHEN side = 'CREDIT' THEN amount_paise ELSE 0 END)
        """
    ).fetchall()

    return {
        "accounts": accounts,
        "grand_total_debit_paise": grand_debit,
        "grand_total_credit_paise": grand_credit,
        "imbalance_paise": grand_debit - grand_credit,
        "is_balanced": (grand_debit == grand_credit) and (len(unbalanced_journals) == 0),
        "unbalanced_journal_count": len(unbalanced_journals),
    }
