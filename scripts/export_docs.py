"""Export OpenAPI 3.x specification (YAML & JSON) and Postman v2.1 collection."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.main import create_app

DOCS_DIR = BASE_DIR / "docs"


def export_openapi() -> dict:
    app = create_app()
    spec = app.openapi()
    spec.setdefault("components", {}).setdefault("securitySchemes", {})["BearerAuth"] = {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "API Token",
        "description": (
            "Role-based Bearer tokens: "
            "`officer-token-01` (loan_officer), "
            "`manager-token-01` (manager), "
            "`auditor-token-01` (auditor)."
        ),
    }
    spec["security"] = [{"BearerAuth": []}]

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    (DOCS_DIR / "openapi.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
    (DOCS_DIR / "openapi.yaml").write_text(
        yaml.safe_dump(spec, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return spec


def _pm_request(
    name: str,
    method: str,
    path: str,
    token_var: str | None = "officerToken",
    body: dict | None = None,
    extra_headers: list[dict] | None = None,
    test_script: list[str] | None = None,
) -> dict:
    headers: list[dict] = []
    if body is not None:
        headers.append({"key": "Content-Type", "value": "application/json"})
    if extra_headers:
        headers.extend(extra_headers)

    raw_url = "{{baseUrl}}" + path
    path_parts = [p for p in path.split("?")[0].split("/") if p]
    query_parts = []
    if "?" in path:
        for pair in path.split("?", 1)[1].split("&"):
            k, v = pair.split("=", 1)
            query_parts.append({"key": k, "value": v})

    url_obj: dict = {
        "raw": raw_url,
        "host": ["{{baseUrl}}"],
        "path": path_parts,
    }
    if query_parts:
        url_obj["query"] = query_parts

    req: dict = {
        "method": method,
        "header": headers,
        "url": url_obj,
    }
    if token_var:
        req["auth"] = {
            "type": "bearer",
            "bearer": [{"key": "token", "value": f"{{{{{token_var}}}}}", "type": "string"}],
        }
    else:
        req["auth"] = {"type": "noauth"}

    if body is not None:
        req["body"] = {
            "mode": "raw",
            "raw": json.dumps(body, indent=2),
            "options": {"raw": {"language": "json"}},
        }

    item: dict = {"name": name, "request": req}
    if test_script:
        item["event"] = [
            {
                "listen": "test",
                "script": {"type": "text/javascript", "exec": test_script},
            }
        ]
    return item


def export_postman_collection() -> dict:
    collection = {
        "info": {
            "name": "Dvara Loan Account & Double-Entry Ledger Service",
            "_postman_id": "dvara-loan-ledger-v1",
            "description": (
                "Postman collection for the Loan Account & Double-Entry Ledger Service. "
                "Supports integer-paise accounting, flat-rate & reducing-balance schedules, "
                "idempotent repayments, RBAC (loan_officer, manager, auditor), and EOD accruals."
            ),
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "variable": [
            {"key": "baseUrl", "value": "http://127.0.0.1:8000"},
            {"key": "officerToken", "value": "officer-token-01"},
            {"key": "managerToken", "value": "manager-token-01"},
            {"key": "auditorToken", "value": "auditor-token-01"},
            {"key": "productId", "value": ""},
            {"key": "borrowerId", "value": ""},
            {"key": "loanId", "value": ""},
        ],
        "item": [
            {
                "name": "01 - Health & Products",
                "item": [
                    _pm_request("Health Check", "GET", "/health", token_var=None),
                    _pm_request(
                        "Create Loan Product (Manager)",
                        "POST",
                        "/api/v1/products",
                        token_var="managerToken",
                        body={
                            "product_code": "JLG_WEEKLY_24",
                            "name": "Weekly JLG Group Loan (24 Weeks)",
                            "interest_method": "REDUCING_BALANCE",
                            "repayment_frequency": "WEEKLY",
                            "annual_interest_bps": 2200,
                            "penalty_rate_bps": 1800,
                            "grace_period_days": 2,
                            "min_principal_paise": 500000,
                            "max_principal_paise": 5000000,
                            "default_tenure": 24,
                        },
                        test_script=[
                            "if (pm.response.code === 201) {",
                            "  pm.collectionVariables.set('productId', pm.response.json().product_id);",
                            "}",
                        ],
                    ),
                    _pm_request("List Loan Products", "GET", "/api/v1/products", token_var="officerToken"),
                ],
            },
            {
                "name": "02 - Borrowers",
                "item": [
                    _pm_request(
                        "Create Borrower (Loan Officer)",
                        "POST",
                        "/api/v1/borrowers",
                        token_var="officerToken",
                        body={
                            "full_name": "Lakshmi Devi",
                            "phone": "+91-9840011223",
                            "kyc_id": "SYN-KYC-DEMO-001",
                            "branch_code": "TN-VEL-01",
                            "center_code": "CTR-04",
                            "group_code": "JLG-09",
                        },
                        test_script=[
                            "if (pm.response.code === 201) {",
                            "  pm.collectionVariables.set('borrowerId', pm.response.json().borrower_id);",
                            "}",
                        ],
                    ),
                    _pm_request("List Borrowers", "GET", "/api/v1/borrowers", token_var="officerToken"),
                    _pm_request("Get Borrower by ID", "GET", "/api/v1/borrowers/{{borrowerId}}", token_var="auditorToken"),
                ],
            },
            {
                "name": "03 - Loans & Schedules",
                "item": [
                    _pm_request(
                        "Create Loan Application (Loan Officer)",
                        "POST",
                        "/api/v1/loans",
                        token_var="officerToken",
                        body={
                            "borrower_id": "{{borrowerId}}",
                            "product_id": "{{productId}}",
                            "principal_paise": 2000000,
                            "tenure_instalments": 24,
                        },
                        test_script=[
                            "if (pm.response.code === 201) {",
                            "  pm.collectionVariables.set('loanId', pm.response.json().loan_id);",
                            "}",
                        ],
                    ),
                    _pm_request(
                        "Disburse Loan (Manager Maker-Checker)",
                        "POST",
                        "/api/v1/loans/{{loanId}}/disburse",
                        token_var="managerToken",
                        body={"disbursement_date": "2026-01-05"},
                    ),
                    _pm_request("Get Loan Details", "GET", "/api/v1/loans/{{loanId}}", token_var="officerToken"),
                    _pm_request("View Repayment Schedule", "GET", "/api/v1/loans/{{loanId}}/schedule", token_var="officerToken"),
                    _pm_request("View Derived Loan Balance", "GET", "/api/v1/loans/{{loanId}}/balance", token_var="auditorToken"),
                    _pm_request("View Loan Double-Entry Ledger", "GET", "/api/v1/loans/{{loanId}}/ledger", token_var="auditorToken"),
                ],
            },
            {
                "name": "04 - Repayments & Idempotency",
                "item": [
                    _pm_request(
                        "Post Repayment (First Attempt)",
                        "POST",
                        "/api/v1/loans/{{loanId}}/repayments",
                        token_var="officerToken",
                        extra_headers=[{"key": "Idempotency-Key", "value": "demo-rep-0001"}],
                        body={
                            "amount_paise": 95000,
                            "value_date": "2026-01-12",
                            "payment_channel": "UPI",
                            "external_ref": "UPI-DEMO-991",
                        },
                    ),
                    _pm_request(
                        "Retry Same Repayment (Idempotent Replay)",
                        "POST",
                        "/api/v1/loans/{{loanId}}/repayments",
                        token_var="officerToken",
                        extra_headers=[{"key": "Idempotency-Key", "value": "demo-rep-0001"}],
                        body={
                            "amount_paise": 95000,
                            "value_date": "2026-01-12",
                            "payment_channel": "UPI",
                            "external_ref": "UPI-DEMO-991",
                        },
                    ),
                ],
            },
            {
                "name": "05 - Scheduled Jobs, GL & Audit Trail",
                "item": [
                    _pm_request(
                        "Run EOD Overdue Accrual Job (Manager)",
                        "POST",
                        "/api/v1/jobs/accrue-overdue",
                        token_var="managerToken",
                        body={"as_of_date": "2026-01-20"},
                    ),
                    _pm_request(
                        "Get System-Wide Trial Balance (Auditor)",
                        "GET",
                        "/api/v1/ledger/trial-balance",
                        token_var="auditorToken",
                    ),
                    _pm_request(
                        "Query Immutable Audit Trail (Auditor)",
                        "GET",
                        "/api/v1/audit-logs?limit=50",
                        token_var="auditorToken",
                    ),
                ],
            },
        ],
    }

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    (DOCS_DIR / "postman_collection.json").write_text(
        json.dumps(collection, indent=2),
        encoding="utf-8",
    )
    return collection


if __name__ == "__main__":
    export_openapi()
    export_postman_collection()
    print(f"Exported OpenAPI specs and Postman collection to {DOCS_DIR}")
