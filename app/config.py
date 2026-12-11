"""Application configuration, RBAC token directory, and Chart of Accounts seeds."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = str(BASE_DIR / "loan_ledger.db")
SCHEMA_PATH = BASE_DIR / "schema.sql"


def get_db_path() -> str:
    """Return configured SQLite database file path."""
    return os.environ.get("LOAN_LEDGER_DB_PATH", DEFAULT_DB_PATH)


@dataclass(frozen=True)
class Actor:
    """Authenticated API actor with RBAC role."""

    actor_id: str
    role: str
    full_name: str


# Seeded demo tokens for REST API, Postman collection, and RBAC tests.
# In production, replace with JWT / OIDC / KMS-backed API key validation.
AUTH_TOKENS: dict[str, Actor] = {
    "officer-token-01": Actor(
        actor_id="usr_officer_01",
        role="loan_officer",
        full_name="Ananya Sharma (Field Loan Officer)",
    ),
    "officer-token-02": Actor(
        actor_id="usr_officer_02",
        role="loan_officer",
        full_name="Karthik Raja (Field Loan Officer)",
    ),
    "manager-token-01": Actor(
        actor_id="usr_manager_01",
        role="manager",
        full_name="Priya Nair (Branch Manager)",
    ),
    "auditor-token-01": Actor(
        actor_id="usr_auditor_01",
        role="auditor",
        full_name="Vikram Iyer (Internal Auditor)",
    ),
}

CHART_OF_ACCOUNTS: tuple[tuple[str, str, str, str], ...] = (
    ("1010", "CASH_BANK", "ASSET", "DEBIT"),
    ("1110", "LOAN_PRINCIPAL_RECEIVABLE", "ASSET", "DEBIT"),
    ("1120", "INTEREST_RECEIVABLE", "ASSET", "DEBIT"),
    ("1130", "PENALTY_RECEIVABLE", "ASSET", "DEBIT"),
    ("2110", "BORROWER_SUSPENSE", "LIABILITY", "CREDIT"),
    ("4110", "INTEREST_INCOME", "INCOME", "CREDIT"),
    ("4120", "PENALTY_INCOME", "INCOME", "CREDIT"),
)
