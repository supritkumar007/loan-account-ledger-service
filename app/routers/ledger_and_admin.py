"""General Ledger Trial Balance, Scheduled Jobs, and Audit Trail routers."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.auth import require_roles
from app.config import Actor
from app.db import read_conn
from app.ledger import get_trial_balance
from app.schemas import AccrualRunOut, AccrualRunRequest, AuditLogOut
from app.services import accrual_service

ledger_router = APIRouter(prefix="/api/v1/ledger", tags=["General Ledger"])
jobs_router = APIRouter(prefix="/api/v1/jobs", tags=["Scheduled Jobs"])
audit_router = APIRouter(prefix="/api/v1/audit-logs", tags=["Audit Trail"])


@ledger_router.get("/trial-balance")
def read_trial_balance(
    actor: Actor = Depends(require_roles("manager", "auditor")),
):
    """Compute system-wide double-entry Trial Balance from `ledger_lines` (manager/auditor)."""
    with read_conn() as conn:
        return get_trial_balance(conn)


@jobs_router.post("/accrue-overdue", response_model=AccrualRunOut)
def trigger_overdue_accrual(
    payload: AccrualRunRequest,
    actor: Actor = Depends(require_roles("manager")),
):
    """Run the EOD overdue interest & penalty accrual job for `as_of_date` (manager only)."""
    return accrual_service.run_overdue_accrual(payload.as_of_date, actor)


@audit_router.get("", response_model=list[AuditLogOut])
def list_audit_logs(
    entity_type: str | None = Query(default=None),
    entity_id: str | None = Query(default=None),
    action: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    actor: Actor = Depends(require_roles("manager", "auditor")),
):
    """Query the immutable audit trail (manager and auditor only)."""
    import json

    clauses: list[str] = []
    params: list = []
    if entity_type:
        clauses.append("entity_type = ?")
        params.append(entity_type)
    if entity_id:
        clauses.append("entity_id = ?")
        params.append(entity_id)
    if action:
        clauses.append("action = ?")
        params.append(action)

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.extend([limit, offset])

    with read_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM audit_logs {where_sql} ORDER BY timestamp DESC, rowid DESC LIMIT ? OFFSET ?",
            params,
        ).fetchall()

    results = []
    for r in rows:
        d = dict(r)
        d["before_state"] = json.loads(d["before_state"]) if d["before_state"] else None
        d["after_state"] = json.loads(d["after_state"]) if d["after_state"] else None
        d["metadata"] = json.loads(d["metadata"]) if d["metadata"] else None
        results.append(d)
    return results
