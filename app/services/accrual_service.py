"""Scheduled EOD job for overdue instalment marking, interest recognition, and penalty accrual."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from fastapi import HTTPException, status

from app.audit import record_audit_log, utc_now_iso
from app.config import Actor
from app.db import write_conn_tx
from app.ledger import LedgerLeg, post_journal_entry
from app.money import compute_daily_penalty_paise


def run_overdue_accrual(
    as_of_date_str: str,
    actor: Actor,
    db_path: str | None = None,
) -> dict:
    """
    Accrue scheduled interest on matured instalments and daily penalties on overdue
    instalments as of `as_of_date_str` (YYYY-MM-DD).

    Idempotency:
    Uses `accrual_log` with `UNIQUE(loan_id, instalment_id, accrual_date)` so
    re-running the job for the same `as_of_date` never double-accrues.
    """
    try:
        as_of_date = date.fromisoformat(as_of_date_str)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid as_of_date format; expected YYYY-MM-DD",
        ) from exc

    as_of_iso = as_of_date.isoformat()
    now_iso = utc_now_iso()

    instalments_marked_overdue = 0
    total_interest_accrued = 0
    total_penalty_accrued = 0
    journals_posted = 0
    skipped_already_accrued = 0

    with write_conn_tx(db_path) as conn:
        candidates = conn.execute(
            """
            SELECT
                rs.*,
                l.penalty_rate_bps,
                l.grace_period_days
            FROM repayment_schedules rs
            JOIN loans l ON l.loan_id = rs.loan_id
            WHERE l.status = 'ACTIVE'
              AND rs.status IN ('PENDING', 'PARTIAL', 'OVERDUE')
              AND rs.due_date <= ?
            ORDER BY rs.loan_id ASC, rs.instalment_no ASC
            """,
            (as_of_iso,),
        ).fetchall()

        for row in candidates:
            inst = dict(row)
            loan_id = inst["loan_id"]
            instalment_id = inst["instalment_id"]

            already = conn.execute(
                """
                SELECT accrual_id FROM accrual_log
                WHERE loan_id = ? AND instalment_id = ? AND accrual_date = ?
                """,
                (loan_id, instalment_id, as_of_iso),
            ).fetchone()
            if already is not None:
                skipped_already_accrued += 1
                continue

            due_dt = date.fromisoformat(inst["due_date"])
            grace_cutoff = due_dt + timedelta(days=int(inst["grace_period_days"]))
            is_overdue = as_of_date > grace_cutoff

            unpaid_principal = max(0, int(inst["principal_due_paise"]) - int(inst["principal_paid_paise"]))
            unaccrued_interest = max(
                0, int(inst["interest_due_paise"]) - int(inst["interest_accrued_paise"])
            )

            daily_penalty = 0
            if is_overdue and unpaid_principal > 0:
                daily_penalty = compute_daily_penalty_paise(
                    unpaid_principal, int(inst["penalty_rate_bps"])
                )

            if is_overdue and inst["status"] != "OVERDUE":
                conn.execute(
                    "UPDATE repayment_schedules SET status = 'OVERDUE' WHERE instalment_id = ?",
                    (instalment_id,),
                )
                instalments_marked_overdue += 1

            journal_id: str | None = None
            if unaccrued_interest > 0:
                j_int = post_journal_entry(
                    conn,
                    loan_id=loan_id,
                    txn_type="INTEREST_ACCRUAL",
                    reference_id=f"{instalment_id}:{as_of_iso}",
                    value_date=as_of_iso,
                    posted_by=actor.actor_id,
                    description=f"Interest accrual on {loan_id} inst #{inst['instalment_no']} as of {as_of_iso}",
                    legs=[
                        LedgerLeg("1120", "DEBIT", unaccrued_interest),
                        LedgerLeg("4110", "CREDIT", unaccrued_interest),
                    ],
                    posted_at=now_iso,
                )
                journal_id = j_int
                journals_posted += 1
                total_interest_accrued += unaccrued_interest
                conn.execute(
                    """
                    UPDATE repayment_schedules
                    SET interest_accrued_paise = interest_accrued_paise + ?
                    WHERE instalment_id = ?
                    """,
                    (unaccrued_interest, instalment_id),
                )

            if daily_penalty > 0:
                j_pen = post_journal_entry(
                    conn,
                    loan_id=loan_id,
                    txn_type="PENALTY_ACCRUAL",
                    reference_id=f"{instalment_id}:{as_of_iso}",
                    value_date=as_of_iso,
                    posted_by=actor.actor_id,
                    description=f"Overdue penalty on {loan_id} inst #{inst['instalment_no']} for {as_of_iso}",
                    legs=[
                        LedgerLeg("1130", "DEBIT", daily_penalty),
                        LedgerLeg("4120", "CREDIT", daily_penalty),
                    ],
                    posted_at=now_iso,
                )
                journal_id = j_pen
                journals_posted += 1
                total_penalty_accrued += daily_penalty
                conn.execute(
                    """
                    UPDATE repayment_schedules
                    SET penalty_due_paise = penalty_due_paise + ?
                    WHERE instalment_id = ?
                    """,
                    (daily_penalty, instalment_id),
                )

            conn.execute(
                """
                INSERT INTO accrual_log (
                    accrual_id, loan_id, instalment_id, accrual_date,
                    interest_accrued_paise, penalty_accrued_paise, journal_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"acr_{uuid.uuid4().hex[:12]}",
                    loan_id,
                    instalment_id,
                    as_of_iso,
                    unaccrued_interest,
                    daily_penalty,
                    journal_id,
                    now_iso,
                ),
            )

        summary = {
            "as_of_date": as_of_iso,
            "instalments_marked_overdue": instalments_marked_overdue,
            "interest_accrued_paise": total_interest_accrued,
            "penalty_accrued_paise": total_penalty_accrued,
            "journals_posted": journals_posted,
            "skipped_already_accrued": skipped_already_accrued,
        }

        record_audit_log(
            conn,
            actor_id=actor.actor_id,
            actor_role=actor.role,
            action="EOD_ACCRUAL_EXECUTED",
            entity_type="accrual_job",
            entity_id=as_of_iso,
            before_state=None,
            after_state=summary,
            timestamp=now_iso,
        )

        return summary
