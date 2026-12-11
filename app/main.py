"""FastAPI application factory and lifespan initialization."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.db import init_db, read_conn
from app.routers.borrowers import router as borrowers_router
from app.routers.ledger_and_admin import audit_router, jobs_router, ledger_router
from app.routers.loans import router as loans_router
from app.routers.products import router as products_router


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="Dvara Loan Account & Double-Entry Ledger Service",
        version="1.0.0",
        description=(
            "Production-oriented microfinance & retail lending core service featuring "
            "integer-paise accounting, FLAT_RATE & REDUCING_BALANCE schedules, "
            "strict double-entry general ledger with derived balances, idempotent & "
            "concurrency-safe repayments, RBAC (loan_officer, manager, auditor), "
            "an immutable audit trail, and EOD overdue accrual jobs."
        ),
        lifespan=lifespan,
    )

    @app.get("/health", tags=["Health"])
    def health_check():
        with read_conn() as conn:
            conn.execute("SELECT 1").fetchone()
        return {"status": "ok", "currency": "INR", "unit": "paise"}

    app.include_router(borrowers_router)
    app.include_router(products_router)
    app.include_router(loans_router)
    app.include_router(ledger_router)
    app.include_router(jobs_router)
    app.include_router(audit_router)

    return app


app = create_app()
