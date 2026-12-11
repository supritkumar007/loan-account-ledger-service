"""Pydantic v2 request and response schemas for the Loan Account & Ledger Service."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class BorrowerCreate(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=120, examples=["Lakshmi Devi"])
    phone: str = Field(..., min_length=8, max_length=20, examples=["+91-9840011223"])
    kyc_id: str = Field(..., min_length=4, max_length=40, examples=["AADHAAR-SYN-0001"])
    branch_code: str = Field(..., min_length=2, max_length=20, examples=["TN-VEL-01"])
    center_code: str | None = Field(default=None, max_length=20, examples=["CTR-04"])
    group_code: str | None = Field(default=None, max_length=20, examples=["JLG-09"])


class BorrowerOut(BaseModel):
    borrower_id: str
    full_name: str
    phone: str
    kyc_id: str
    branch_code: str
    center_code: str | None
    group_code: str | None
    created_by: str
    created_at: str


class LoanProductCreate(BaseModel):
    product_code: str = Field(..., min_length=2, max_length=32, examples=["JLG_WEEKLY_52"])
    name: str = Field(..., min_length=3, max_length=120, examples=["Weekly JLG Group Loan (52W)"])
    interest_method: Literal["FLAT_RATE", "REDUCING_BALANCE"]
    repayment_frequency: Literal["WEEKLY", "MONTHLY"]
    annual_interest_bps: int = Field(..., ge=0, le=10000, examples=[2200])
    penalty_rate_bps: int = Field(..., ge=0, le=10000, examples=[1800])
    grace_period_days: int = Field(default=3, ge=0, le=60)
    min_principal_paise: int = Field(..., gt=0, examples=[500000])
    max_principal_paise: int = Field(..., gt=0, examples=[5000000])
    default_tenure: int = Field(..., gt=0, le=360, examples=[52])


class LoanProductOut(BaseModel):
    product_id: str
    product_code: str
    name: str
    interest_method: str
    repayment_frequency: str
    annual_interest_bps: int
    penalty_rate_bps: int
    grace_period_days: int
    min_principal_paise: int
    max_principal_paise: int
    default_tenure: int
    created_at: str


class LoanCreate(BaseModel):
    borrower_id: str = Field(..., examples=["brw_1234abcd"])
    product_id: str = Field(..., examples=["prd_jlg_weekly"])
    principal_paise: int = Field(..., gt=0, description="Sanctioned principal in whole paise", examples=[2000000])
    tenure_instalments: int | None = Field(default=None, gt=0, le=360, examples=[52])


class LoanDisburseRequest(BaseModel):
    disbursement_date: str | None = Field(
        default=None,
        description="ISO date YYYY-MM-DD (defaults to current UTC date)",
        examples=["2026-01-05"],
    )


class LoanOut(BaseModel):
    loan_id: str
    borrower_id: str
    product_id: str
    principal_paise: int
    annual_interest_bps: int
    interest_method: str
    repayment_frequency: str
    tenure_instalments: int
    penalty_rate_bps: int
    grace_period_days: int
    status: str
    disbursement_date: str | None
    created_by: str
    disbursed_by: str | None
    created_at: str
    updated_at: str


class ScheduleInstalmentOut(BaseModel):
    instalment_id: str
    loan_id: str
    instalment_no: int
    due_date: str
    principal_due_paise: int
    interest_due_paise: int
    penalty_due_paise: int
    interest_accrued_paise: int
    principal_paid_paise: int
    interest_paid_paise: int
    penalty_paid_paise: int
    status: str
    last_paid_at: str | None


class LoanBalanceOut(BaseModel):
    loan_id: str
    status: str
    principal_disbursed_paise: int
    principal_paid_paise: int
    principal_outstanding_paise: int
    accrued_interest_outstanding_paise: int
    penalty_outstanding_paise: int
    suspense_balance_paise: int
    total_interest_recognized_paise: int
    total_penalty_recognized_paise: int
    total_cash_collected_paise: int
    total_outstanding_dues_paise: int
    ledger_debits_paise: int
    ledger_credits_paise: int
    ledger_balanced: bool


class RepaymentRequest(BaseModel):
    amount_paise: int = Field(..., gt=0, description="Repayment amount in whole paise", examples=[45000])
    value_date: str | None = Field(
        default=None,
        description="Economic effective date YYYY-MM-DD (defaults to today)",
        examples=["2026-01-12"],
    )
    payment_channel: Literal["CASH", "UPI", "NACH", "NEFT", "BC_AGENT"] = "CASH"
    external_ref: str | None = Field(default=None, max_length=80, examples=["UPI-REF-99182"])
    idempotency_key: str | None = Field(
        default=None,
        max_length=128,
        description="Optional fallback if Idempotency-Key HTTP header is omitted",
    )


class RepaymentOut(BaseModel):
    repayment_id: str
    loan_id: str
    journal_id: str
    idempotency_key: str
    amount_paise: int
    payment_channel: str
    external_ref: str | None
    value_date: str
    posted_at: str
    is_out_of_order: bool
    allocated_principal_paise: int
    allocated_interest_paise: int
    allocated_penalty_paise: int
    allocated_suspense_paise: int
    loan_status_after: str
    idempotent_replay: bool = False


class AccrualRunRequest(BaseModel):
    as_of_date: str = Field(..., description="Business EOD date YYYY-MM-DD", examples=["2026-02-01"])


class AccrualRunOut(BaseModel):
    as_of_date: str
    instalments_marked_overdue: int
    interest_accrued_paise: int
    penalty_accrued_paise: int
    journals_posted: int
    skipped_already_accrued: int


class AuditLogOut(BaseModel):
    audit_id: str
    timestamp: str
    actor_id: str
    actor_role: str
    action: str
    entity_type: str
    entity_id: str
    before_state: dict[str, Any] | None
    after_state: dict[str, Any] | None
    metadata: dict[str, Any] | None
