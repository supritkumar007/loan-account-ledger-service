"""Borrower management endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status

from app.auth import require_roles
from app.config import Actor
from app.schemas import BorrowerCreate, BorrowerOut
from app.services import borrower_service

router = APIRouter(prefix="/api/v1/borrowers", tags=["Borrowers"])


@router.post("", response_model=BorrowerOut, status_code=status.HTTP_201_CREATED)
def create_borrower(
    payload: BorrowerCreate,
    actor: Actor = Depends(require_roles("loan_officer", "manager")),
):
    """Register a new borrower (loan_officer or manager)."""
    return borrower_service.create_borrower(payload, actor)


@router.get("", response_model=list[BorrowerOut])
def list_borrowers(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    actor: Actor = Depends(require_roles("loan_officer", "manager", "auditor")),
):
    """List registered borrowers."""
    return borrower_service.list_borrowers(limit=limit, offset=offset)


@router.get("/{borrower_id}", response_model=BorrowerOut)
def get_borrower(
    borrower_id: str,
    actor: Actor = Depends(require_roles("loan_officer", "manager", "auditor")),
):
    """Fetch a borrower profile by ID."""
    return borrower_service.get_borrower(borrower_id)
