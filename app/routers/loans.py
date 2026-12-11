"""Loan origination, disbursement, schedules, balances, and repayments endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query, status

from app.auth import require_roles
from app.config import Actor
from app.schemas import (
    LoanBalanceOut,
    LoanCreate,
    LoanDisburseRequest,
    LoanOut,
    RepaymentOut,
    RepaymentRequest,
    ScheduleInstalmentOut,
)
from app.services import loan_service, repayment_service

router = APIRouter(prefix="/api/v1/loans", tags=["Loans & Repayments"])


@router.post("", response_model=LoanOut, status_code=status.HTTP_201_CREATED)
def create_loan(
    payload: LoanCreate,
    actor: Actor = Depends(require_roles("loan_officer", "manager")),
):
    """Originate a new loan application in PENDING status."""
    return loan_service.create_loan(payload, actor)


@router.get("", response_model=list[LoanOut])
def list_loans(
    borrower_id: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    actor: Actor = Depends(require_roles("loan_officer", "manager", "auditor")),
):
    """List loans with optional borrower or status filters."""
    return loan_service.list_loans(
        borrower_id=borrower_id,
        status_filter=status_filter,
        limit=limit,
        offset=offset,
    )


@router.get("/{loan_id}", response_model=LoanOut)
def get_loan(
    loan_id: str,
    actor: Actor = Depends(require_roles("loan_officer", "manager", "auditor")),
):
    """Get loan account metadata."""
    return loan_service.get_loan(loan_id)


@router.post("/{loan_id}/disburse", response_model=LoanOut)
def disburse_loan(
    loan_id: str,
    payload: LoanDisburseRequest | None = None,
    actor: Actor = Depends(require_roles("manager")),
):
    """
    Disburse a PENDING loan (manager only - maker/checker control).

    Generates the repayment schedule and posts balanced disbursement ledger entries.
    """
    disb_date = payload.disbursement_date if payload else None
    return loan_service.disburse_loan(loan_id, disb_date, actor)


@router.get("/{loan_id}/schedule", response_model=list[ScheduleInstalmentOut])
def get_schedule(
    loan_id: str,
    actor: Actor = Depends(require_roles("loan_officer", "manager", "auditor")),
):
    """View instalment-by-instalment repayment schedule."""
    return loan_service.get_loan_schedule(loan_id)


@router.get("/{loan_id}/balance", response_model=LoanBalanceOut)
def get_balance(
    loan_id: str,
    actor: Actor = Depends(require_roles("loan_officer", "manager", "auditor")),
):
    """View loan balances derived dynamically from double-entry ledger lines."""
    return loan_service.get_loan_balance(loan_id)


@router.get("/{loan_id}/ledger")
def get_loan_ledger(
    loan_id: str,
    actor: Actor = Depends(require_roles("loan_officer", "manager", "auditor")),
):
    """View full double-entry journal entries and ledger lines for a loan."""
    return loan_service.get_loan_ledger(loan_id)


@router.post("/{loan_id}/repayments", response_model=RepaymentOut, status_code=status.HTTP_201_CREATED)
def post_repayment(
    loan_id: str,
    payload: RepaymentRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: Actor = Depends(require_roles("loan_officer", "manager")),
):
    """
    Post an idempotent, concurrency-safe loan repayment.

    Requires `Idempotency-Key` header (or `idempotency_key` body field).
    """
    return repayment_service.post_repayment(loan_id, payload, idempotency_key, actor)
