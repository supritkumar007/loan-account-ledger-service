"""Borrower and loan product domain services."""

from __future__ import annotations

import sqlite3
import uuid

from fastapi import HTTPException, status

from app.audit import record_audit_log, utc_now_iso
from app.config import Actor
from app.db import read_conn, write_conn_tx
from app.schemas import BorrowerCreate, LoanProductCreate


def create_borrower(payload: BorrowerCreate, actor: Actor, db_path: str | None = None) -> dict:
    """Create a new borrower and write an immutable audit log entry."""
    borrower_id = f"brw_{uuid.uuid4().hex[:12]}"
    now_iso = utc_now_iso()
    try:
        with write_conn_tx(db_path) as conn:
            conn.execute(
                """
                INSERT INTO borrowers (
                    borrower_id, full_name, phone, kyc_id, branch_code,
                    center_code, group_code, created_by, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    borrower_id,
                    payload.full_name,
                    payload.phone,
                    payload.kyc_id,
                    payload.branch_code,
                    payload.center_code,
                    payload.group_code,
                    actor.actor_id,
                    now_iso,
                ),
            )
            after_state = {
                "borrower_id": borrower_id,
                "full_name": payload.full_name,
                "phone": payload.phone,
                "kyc_id": payload.kyc_id,
                "branch_code": payload.branch_code,
                "center_code": payload.center_code,
                "group_code": payload.group_code,
                "created_by": actor.actor_id,
                "created_at": now_iso,
            }
            record_audit_log(
                conn,
                actor_id=actor.actor_id,
                actor_role=actor.role,
                action="BORROWER_CREATED",
                entity_type="borrower",
                entity_id=borrower_id,
                before_state=None,
                after_state=after_state,
                timestamp=now_iso,
            )
            return after_state
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Borrower with duplicate phone or KYC ID already exists: {exc}",
        ) from exc


def get_borrower(borrower_id: str, db_path: str | None = None) -> dict:
    """Fetch a single borrower by ID."""
    with read_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM borrowers WHERE borrower_id = ?",
            (borrower_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Borrower not found")
    return dict(row)


def list_borrowers(limit: int = 100, offset: int = 0, db_path: str | None = None) -> list[dict]:
    """List borrowers with pagination."""
    with read_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM borrowers ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
    return [dict(r) for r in rows]


def create_product(payload: LoanProductCreate, actor: Actor, db_path: str | None = None) -> dict:
    """Create a configurable loan product."""
    if payload.max_principal_paise < payload.min_principal_paise:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="max_principal_paise must be >= min_principal_paise",
        )
    product_id = f"prd_{uuid.uuid4().hex[:12]}"
    now_iso = utc_now_iso()
    try:
        with write_conn_tx(db_path) as conn:
            conn.execute(
                """
                INSERT INTO loan_products (
                    product_id, product_code, name, interest_method, repayment_frequency,
                    annual_interest_bps, penalty_rate_bps, grace_period_days,
                    min_principal_paise, max_principal_paise, default_tenure, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    product_id,
                    payload.product_code,
                    payload.name,
                    payload.interest_method,
                    payload.repayment_frequency,
                    payload.annual_interest_bps,
                    payload.penalty_rate_bps,
                    payload.grace_period_days,
                    payload.min_principal_paise,
                    payload.max_principal_paise,
                    payload.default_tenure,
                    now_iso,
                ),
            )
            after_state = {
                "product_id": product_id,
                "product_code": payload.product_code,
                "name": payload.name,
                "interest_method": payload.interest_method,
                "repayment_frequency": payload.repayment_frequency,
                "annual_interest_bps": payload.annual_interest_bps,
                "penalty_rate_bps": payload.penalty_rate_bps,
                "grace_period_days": payload.grace_period_days,
                "min_principal_paise": payload.min_principal_paise,
                "max_principal_paise": payload.max_principal_paise,
                "default_tenure": payload.default_tenure,
                "created_at": now_iso,
            }
            record_audit_log(
                conn,
                actor_id=actor.actor_id,
                actor_role=actor.role,
                action="PRODUCT_CREATED",
                entity_type="loan_product",
                entity_id=product_id,
                before_state=None,
                after_state=after_state,
                timestamp=now_iso,
            )
            return after_state
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Loan product code '{payload.product_code}' already exists",
        ) from exc


def list_products(db_path: str | None = None) -> list[dict]:
    """List all loan products."""
    with read_conn(db_path) as conn:
        rows = conn.execute("SELECT * FROM loan_products ORDER BY created_at ASC").fetchall()
    return [dict(r) for r in rows]
