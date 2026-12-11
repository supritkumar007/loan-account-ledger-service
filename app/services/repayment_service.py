"""Idempotent, concurrency-safe loan repayment service."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date, datetime, timezone

from fastapi import HTTPException, status

from app.audit import record_audit_log, utc_now_iso
from app.config import Actor
from app.db import write_conn_tx
from app.ledger import LedgerLeg, derive_loan_balances, post_journal_entry
from app.schemas import RepaymentRequest


def _hash_repayment_request(loan_id: str, payload: RepaymentRequest) -> str:
    canonical = json.dumps(
        {
            "loan_id": loan_id,
            "amount_paise": payload.amount_paise,
            "value_date": payload.value_date,
            "payment_channel": payload.payment_channel,
            "external_ref": payload.external_ref,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def post_repayment(
    loan_id: str,
    payload: RepaymentRequest,
    idempotency_key: str | None,
    actor: Actor,
    db_path: str | None = None,
) -> dict:
    """
    Post a repayment to a loan atomically, idempotently, and concurrency-safely.

    - Enforces idempotency via `idempotency_records` inside the same `BEGIN IMMEDIATE`
      transaction as schedule allocation and ledger posting.
    - Detects out-of-order arrivals (`value_date < latest_posted_value_date` for loan).
    - Allocates funds across unpaid schedule buckets in deterministic waterfall order:
      Penalties -> Interest -> Principal -> Borrower Suspense (if overpaid).
    """
    effective_key = (idempotency_key or payload.idempotency_key or "").strip()
    if not effective_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key header (or idempotency_key field) is required",
        )

    if payload.value_date:
        try:
            val_date = date.fromisoformat(payload.value_date).isoformat()
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid value_date format; expected YYYY-MM-DD",
            ) from exc
    else:
        val_date = datetime.now(timezone.utc).date().isoformat()

    endpoint_key = f"POST:/api/v1/loans/{loan_id}/repayments"
    request_hash = _hash_repayment_request(loan_id, payload)
    now_iso = utc_now_iso()

    with write_conn_tx(db_path) as conn:
        # 1. Idempotency check inside exclusive write transaction
        existing_idem = conn.execute(
            """
            SELECT request_hash, status_code, response_body
            FROM idempotency_records
            WHERE idempotency_key = ? AND endpoint = ?
            """,
            (effective_key, endpoint_key),
        ).fetchone()
        if existing_idem is not None:
            if existing_idem["request_hash"] != request_hash:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency-Key was already used with a different repayment payload",
                )
            cached = json.loads(existing_idem["response_body"])
            cached["idempotent_replay"] = True
            return cached

        # 2. Load and validate loan
        loan_row = conn.execute("SELECT * FROM loans WHERE loan_id = ?", (loan_id,)).fetchone()
        if loan_row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Loan not found")
        loan_before = dict(loan_row)

        if loan_before["status"] in ("PENDING", "WRITTEN_OFF"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot post repayment to loan in status '{loan_before['status']}'",
            )

        # 3. Out-of-order arrival detection
        max_vd_row = conn.execute(
            "SELECT MAX(value_date) AS max_vd FROM repayments WHERE loan_id = ?",
            (loan_id,),
        ).fetchone()
        latest_value_date = max_vd_row["max_vd"] if max_vd_row else None
        is_out_of_order = 1 if (latest_value_date is not None and val_date < latest_value_date) else 0

        # 4. Deterministic waterfall allocation across schedule instalments
        schedules = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM repayment_schedules WHERE loan_id = ? ORDER BY instalment_no ASC",
                (loan_id,),
            ).fetchall()
        ]

        remaining = int(payload.amount_paise)
        total_penalty_paid = 0
        total_accrued_interest_paid = 0
        total_unaccrued_interest_paid = 0
        total_principal_paid = 0

        # Track per-instalment mutations
        dirty_indices: set[int] = set()

        # Pass 1: Clear penalties oldest-first
        for idx, inst in enumerate(schedules):
            if remaining <= 0:
                break
            penalty_unpaid = inst["penalty_due_paise"] - inst["penalty_paid_paise"]
            if penalty_unpaid > 0:
                pay_pen = min(remaining, penalty_unpaid)
                inst["penalty_paid_paise"] += pay_pen
                remaining -= pay_pen
                total_penalty_paid += pay_pen
                dirty_indices.add(idx)

        # Pass 2: Clear interest then principal instalment-by-instalment
        for idx, inst in enumerate(schedules):
            if remaining <= 0:
                break
            int_unpaid = inst["interest_due_paise"] - inst["interest_paid_paise"]
            if int_unpaid > 0:
                pay_int = min(remaining, int_unpaid)
                accrued_unpaid = max(0, inst["interest_accrued_paise"] - inst["interest_paid_paise"])
                from_accrued = min(pay_int, accrued_unpaid)
                from_unaccrued = pay_int - from_accrued

                inst["interest_paid_paise"] += pay_int
                inst["interest_accrued_paise"] = max(
                    inst["interest_accrued_paise"], inst["interest_paid_paise"]
                )
                remaining -= pay_int
                total_accrued_interest_paid += from_accrued
                total_unaccrued_interest_paid += from_unaccrued
                dirty_indices.add(idx)

            if remaining <= 0:
                break

            prin_unpaid = inst["principal_due_paise"] - inst["principal_paid_paise"]
            if prin_unpaid > 0:
                pay_prin = min(remaining, prin_unpaid)
                inst["principal_paid_paise"] += pay_prin
                remaining -= pay_prin
                total_principal_paid += pay_prin
                dirty_indices.add(idx)

        # Pass 3: Any overpayment beyond total scheduled dues goes to Borrower Suspense
        allocated_suspense = remaining
        total_interest_paid = total_accrued_interest_paid + total_unaccrued_interest_paid

        # Persist updated schedule instalments
        for idx in sorted(dirty_indices):
            inst = schedules[idx]
            fully_paid = (
                inst["penalty_paid_paise"] >= inst["penalty_due_paise"]
                and inst["interest_paid_paise"] >= inst["interest_due_paise"]
                and inst["principal_paid_paise"] >= inst["principal_due_paise"]
            )
            if fully_paid:
                new_status = "PAID"
            elif inst["status"] == "OVERDUE":
                new_status = "OVERDUE"
            elif (
                inst["penalty_paid_paise"] > 0
                or inst["interest_paid_paise"] > 0
                or inst["principal_paid_paise"] > 0
            ):
                new_status = "PARTIAL"
            else:
                new_status = inst["status"]

            inst["status"] = new_status
            conn.execute(
                """
                UPDATE repayment_schedules
                SET penalty_paid_paise = ?,
                    interest_paid_paise = ?,
                    interest_accrued_paise = ?,
                    principal_paid_paise = ?,
                    status = ?,
                    last_paid_at = ?
                WHERE instalment_id = ?
                """,
                (
                    inst["penalty_paid_paise"],
                    inst["interest_paid_paise"],
                    inst["interest_accrued_paise"],
                    inst["principal_paid_paise"],
                    new_status,
                    now_iso,
                    inst["instalment_id"],
                ),
            )

        # 5. Post balanced double-entry journal
        repayment_id = f"rep_{uuid.uuid4().hex[:12]}"
        legs = [LedgerLeg("1010", "DEBIT", int(payload.amount_paise))]
        if total_penalty_paid > 0:
            legs.append(LedgerLeg("1130", "CREDIT", total_penalty_paid))
        if total_accrued_interest_paid > 0:
            legs.append(LedgerLeg("1120", "CREDIT", total_accrued_interest_paid))
        if total_unaccrued_interest_paid > 0:
            legs.append(LedgerLeg("4110", "CREDIT", total_unaccrued_interest_paid))
        if total_principal_paid > 0:
            legs.append(LedgerLeg("1110", "CREDIT", total_principal_paid))
        if allocated_suspense > 0:
            legs.append(LedgerLeg("2110", "CREDIT", allocated_suspense))

        journal_id = post_journal_entry(
            conn,
            loan_id=loan_id,
            txn_type="REPAYMENT",
            reference_id=repayment_id,
            value_date=val_date,
            posted_by=actor.actor_id,
            description=f"Repayment {repayment_id} via {payload.payment_channel}",
            legs=legs,
            posted_at=now_iso,
        )

        # 6. Check if loan is fully settled (derived balances + schedule)
        derived = derive_loan_balances(conn, loan_id)
        all_paid = all(inst["status"] == "PAID" for inst in schedules)
        loan_status_after = loan_before["status"]
        if (
            all_paid
            and derived["principal_outstanding_paise"] == 0
            and derived["accrued_interest_outstanding_paise"] == 0
            and derived["penalty_outstanding_paise"] == 0
            and loan_before["status"] == "ACTIVE"
        ):
            loan_status_after = "CLOSED"
            conn.execute(
                "UPDATE loans SET status = 'CLOSED', updated_at = ? WHERE loan_id = ?",
                (now_iso, loan_id),
            )

        # 7. Insert operational repayment row
        conn.execute(
            """
            INSERT INTO repayments (
                repayment_id, loan_id, journal_id, idempotency_key, amount_paise,
                payment_channel, external_ref, value_date, posted_at, is_out_of_order,
                allocated_principal_paise, allocated_interest_paise,
                allocated_penalty_paise, allocated_suspense_paise, posted_by
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                repayment_id,
                loan_id,
                journal_id,
                effective_key,
                int(payload.amount_paise),
                payload.payment_channel,
                payload.external_ref,
                val_date,
                now_iso,
                is_out_of_order,
                total_principal_paid,
                total_interest_paid,
                total_penalty_paid,
                allocated_suspense,
                actor.actor_id,
            ),
        )

        response_obj = {
            "repayment_id": repayment_id,
            "loan_id": loan_id,
            "journal_id": journal_id,
            "idempotency_key": effective_key,
            "amount_paise": int(payload.amount_paise),
            "payment_channel": payload.payment_channel,
            "external_ref": payload.external_ref,
            "value_date": val_date,
            "posted_at": now_iso,
            "is_out_of_order": bool(is_out_of_order),
            "allocated_principal_paise": total_principal_paid,
            "allocated_interest_paise": total_interest_paid,
            "allocated_penalty_paise": total_penalty_paid,
            "allocated_suspense_paise": allocated_suspense,
            "loan_status_after": loan_status_after,
            "idempotent_replay": False,
        }

        # 8. Record immutable audit log
        record_audit_log(
            conn,
            actor_id=actor.actor_id,
            actor_role=actor.role,
            action="REPAYMENT_POSTED",
            entity_type="loan",
            entity_id=loan_id,
            before_state={"status": loan_before["status"]},
            after_state={"status": loan_status_after, "derived_balances": derived},
            metadata={
                "repayment_id": repayment_id,
                "journal_id": journal_id,
                "idempotency_key": effective_key,
                "value_date": val_date,
                "is_out_of_order": bool(is_out_of_order),
                "latest_prior_value_date": latest_value_date,
            },
            timestamp=now_iso,
        )

        # 9. Persist idempotency record
        conn.execute(
            """
            INSERT INTO idempotency_records (
                idempotency_key, endpoint, request_hash, status_code, response_body, created_at
            )
            VALUES (?, ?, ?, 201, ?, ?)
            """,
            (
                effective_key,
                endpoint_key,
                request_hash,
                json.dumps(response_obj, sort_keys=True),
                now_iso,
            ),
        )

        return response_obj
