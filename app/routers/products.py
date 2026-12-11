"""Loan product configuration endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status

from app.auth import require_roles
from app.config import Actor
from app.schemas import LoanProductCreate, LoanProductOut
from app.services import borrower_service

router = APIRouter(prefix="/api/v1/products", tags=["Loan Products"])


@router.post("", response_model=LoanProductOut, status_code=status.HTTP_201_CREATED)
def create_product(
    payload: LoanProductCreate,
    actor: Actor = Depends(require_roles("manager")),
):
    """Create a loan product (manager only)."""
    return borrower_service.create_product(payload, actor)


@router.get("", response_model=list[LoanProductOut])
def list_products(
    actor: Actor = Depends(require_roles("loan_officer", "manager", "auditor")),
):
    """List configured loan products."""
    return borrower_service.list_products()
