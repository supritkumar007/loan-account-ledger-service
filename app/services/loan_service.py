"""Loan origination, disbursement, schedule generation, and derived balance views."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from fastapi import HTTPException, status

from app.audit import record_audit_log, utc_now_iso
from app.config import Actor
from app.db import read_conn, write_conn_tx
from app.ledger import LedgerLeg, derive_loan_balances, post_journal_entry
from app.money import generate_repayment_schedule
from app.schemas import LoanCreate


def create_loan(payload: LoanCreate, actor: Actor, db_path: str | None = None) -> dict:
    """Originate a new loan in PENDING status."""
    now_iso = utc_now_iso()
    with write_conn_tx(db_path) as conn:
        borrower = conn.execute(
            "SELECT borrower_id FROM borrowers WHERE borrower_id = ?",
            (payload.borrower_id,),
        ).fetchone()
        if borrower is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Borrower not found")

        product = conn.execute(
            "SELECT * FROM loan_products WHERE product_id = ?",
            (payload.product_id,),
        ).fetchone()
        if product is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Loan product not found")

        if not (product["min_principal_paise"] <= payload.principal_paise <= product["max_principal_paise"]):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"principal_paise must be between {product['min_principal_paise']} "
                    f"and {product['max_principal_paise']} for product {product['product_code']}"
                ),
            )

        tenure = payload.tenure_instalments or int(product["default_tenure"])
        loan_id = f"ln_{uuid.uuid4().hex[:12]}"

        conn.execute(
            """
            INSERT INTO loans (
                loan_id, borrower_id, product_id, principal_paise, annual_interest_bps,
                interest_method, repayment_frequency, tenure_instalments,
                penalty_rate_bps, grace_period_days, status, disbursement_date,
                created_by, disbursed_by, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', NULL, ?, NULL, ?, ?)
            """,
            (
                loan_id,
                payload.borrower_id,
                payload.product_id,
                payload.principal_paise,
                product["annual_interest_bps"],
                product["interest_method"],
                product["repayment_frequency"],
                tenure,
                product["penalty_rate_bps"],
                product["grace_period_days"],
                actor.actor_id,
                now_iso,
                now_iso,
            ),
        )
        loan_dict = dict(
            conn.execute("SELECT * FROM loans WHERE loan_id = ?", (loan_id,)).fetchone()
        )
        record_audit_log(
            conn,
            actor_id=actor.actor_id,
            actor_role=actor.role,
            action="LOAN_CREATED",
            entity_type="loan",
            entity_id=loan_id,
            before_state=None,
            after_state=loan_dict,
            timestamp=now_iso,
        )
        return loan_dict


def disburse_loan(
    loan_id: str,
    disbursement_date_str: str | None,
    actor: Actor,
    db_path: str | None = None,
) -> dict:
    """
    Disburse a PENDING loan:
    1. Generate deterministic repayment schedule (FLAT_RATE or REDUCING_BALANCE).
    2. Post balanced double-entry disbursement journal:
       DR 1110 LOAN_PRINCIPAL_RECEIVABLE / CR 1010 CASH_BANK.
    3. Transition loan status to ACTIVE and record audit trail.
    """
    if disbursement_date_str:
        try:
            disb_date = date.fromisoformat(disbursement_date_str)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid disbursement_date format; expected YYYY-MM-DD",
            ) from exc
    else:
        disb_date = datetime.now(timezone.utc).date()

    now_iso = utc_now_iso()

    with write_conn_tx(db_path) as conn:
        loan_row = conn.execute("SELECT * FROM loans WHERE loan_id = ?", (loan_id,)).fetchone()
        if loan_row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Loan not found")

        loan_before = dict(loan_row)
        if loan_before["status"] != "PENDING":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot disburse loan in status '{loan_before['status']}'",
            )

        schedule_lines = generate_repayment_schedule(
            principal_paise=int(loan_before["principal_paise"]),
            annual_interest_bps=int(loan_before["annual_interest_bps"]),
            tenure_instalments=int(loan_before["tenure_instalments"]),
            interest_method=loan_before["interest_method"],
            repayment_frequency=loan_before["repayment_frequency"],
            disbursement_date=disb_date,
        )

        for item in schedule_lines:
            conn.execute(
                """
                INSERT INTO repayment_schedules (
                    instalment_id, loan_id, instalment_no, due_date,
                    principal_due_paise, interest_due_paise, penalty_due_paise,
                    interest_accrued_paise, principal_paid_paise, interest_paid_paise,
                    penalty_paid_paise, status, last_paid_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, 0, 0, 0, 'PENDING', NULL)
                """,
                (
                    f"ins_{uuid.uuid4().hex[:12]}",
                    loan_id,
                    item.instalment_no,
                    item.due_date,
                    item.principal_due_paise,
                    item.interest_due_paise,
                ),
            )

        journal_id = post_journal_entry(
            conn,
            loan_id=loan_id,
            txn_type="DISBURSEMENT",
            reference_id=loan_id,
            value_date=disb_date.isoformat(),
            posted_by=actor.actor_id,
            description=f"Loan disbursement for {loan_id}",
            legs=[
                LedgerLeg("1110", "DEBIT", int(loan_before["principal_paise"])),
                LedgerLeg("1010", "CREDIT", int(loan_before["principal_paise"])),
            ],
            posted_at=now_iso,
        )

        conn.execute(
            """
            UPDATE loans
            SET status = 'ACTIVE',
                disbursement_date = ?,
                disbursed_by = ?,
                updated_at = ?
            WHERE loan_id = ?
            """,
            (disb_date.isoformat(), actor.actor_id, now_iso, loan_id),
        )

        loan_after = dict(conn.execute("SELECT * FROM loans WHERE loan_id = ?", (loan_id,)).fetchone())
        record_audit_log(
            conn,
            actor_id=actor.actor_id,
            actor_role=actor.role,
            action="LOAN_DISBURSED",
            entity_type="loan",
            entity_id=loan_id,
            before_state=loan_before,
            after_state=loan_after,
            metadata={
                "journal_id": journal_id,
                "instalments_generated": len(schedule_lines),
                "total_scheduled_interest_paise": sum(x.interest_due_paise for x in schedule_lines),
            },
            timestamp=now_iso,
        )
        return loan_after


def get_loan(loan_id: str, db_path: str | None = None) -> dict:
    """Fetch loan details."""
    with read_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM loans WHERE loan_id = ?", (loan_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Loan not found")
    return dict(row)


def list_loans(
    borrower_id: str | None = None,
    status_filter: str | None = None,
    limit: int = 100,
    offset: int = 0,
    db_path: str | None = None,
) -> list[dict]:
    """List loans with optional borrower or status filter."""
    clauses: list[str] = []
    params: list = []
    if borrower_id:
        clauses.append("borrower_id = ?")
        params.append(borrower_id)
    if status_filter:
        clauses.append("status = ?")
        params.append(status_filter)
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.extend([limit, offset])
    with read_conn(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM loans {where_sql} ORDER BY created_at DESC LIMIT ? OFFSET ?",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_loan_schedule(loan_id: str, db_path: str | None = None) -> list[dict]:
    """Return ordered repayment schedule for a loan."""
    with read_conn(db_path) as conn:
        loan = conn.execute("SELECT loan_id FROM loans WHERE loan_id = ?", (loan_id,)).fetchone()
        if loan is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Loan not found")
        rows = conn.execute(
            "SELECT * FROM repayment_schedules WHERE loan_id = ? ORDER BY instalment_no ASC",
            (loan_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_loan_balance(loan_id: str, db_path: str | None = None) -> dict:
    """Return derived ledger balances for a loan."""
    with read_conn(db_path) as conn:
        loan = conn.execute("SELECT loan_id, status FROM loans WHERE loan_id = ?", (loan_id,)).fetchone()
        if loan is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Loan not found")
        balances = derive_loan_balances(conn, loan_id)
        return {"loan_id": loan_id, "status": loan["status"], **balances}


def get_loan_ledger(loan_id: str, db_path: str | None = None) -> list[dict]:
    """Return all journal entries and their double-entry ledger lines for a loan."""
    with read_conn(db_path) as conn:
        loan = conn.execute("SELECT loan_id FROM loans WHERE loan_id = ?", (loan_id,)).fetchone()
        if loan is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Loan not found")
        journals = conn.execute(
            "SELECT * FROM journal_entries WHERE loan_id = ? ORDER BY posted_at ASC, rowid ASC",
            (loan_id,),
        ).fetchall()
        lines = conn.execute(
            """
            SELECT ll.*, la.account_name
            FROM ledger_lines ll
            JOIN ledger_accounts la ON la.account_code = ll.account_code
            WHERE ll.loan_id = ?
            ORDER BY ll.created_at ASC, ll.rowid ASC
            """,
            (loan_id,),
        ).fetchall()

    lines_by_journal: dict[str, list[dict]] = {}
    for ln in lines:
        d = dict(ln)
        lines_by_journal.setdefault(d["journal_id"], []).append(d)

    result = []
    for j in journals:
        jd = dict(j)
        jd["lines"] = lines_by_journal.get(jd["journal_id"], [])
        result.append(jd)
    return result
