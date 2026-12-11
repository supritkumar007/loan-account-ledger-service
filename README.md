# Loan Account & Double-Entry Ledger Service

A production-oriented core lending & general-ledger microservice built with **FastAPI**, **SQLite (WAL + `BEGIN IMMEDIATE`)**, **integer-paise (`ROUND_HALF_UP`) accounting**, **strict double-entry bookkeeping**, **idempotent & concurrency-safe repayments**, **role-based access control (RBAC)**, an **immutable audit trail**, and a **scheduled EOD overdue accrual job**.

---

## Project Structure

- [schema.sql](schema.sql) — Normalized DDL with `INTEGER` paise storage and append-only triggers on `ledger_lines` & `audit_logs`
- [app/main.py](app/main.py) — FastAPI application entrypoint
- [app/money.py](app/money.py) — Integer paise arithmetic, `Decimal` `ROUND_HALF_UP`, and `FLAT_RATE` / `REDUCING_BALANCE` schedule generators
- [app/ledger.py](app/ledger.py) — Double-entry Chart of Accounts, balanced journal posting, and derived Trial Balance queries
- [app/services/](app/services/) — Domain services for borrowers, products, loans, idempotent repayments, and overdue accruals
- [scripts/generate_data.py](scripts/generate_data.py) — Generates 240 invented borrowers, 3 loan products, 300 loans, and 5,000 repayment events (including duplicates and out-of-order arrivals)
- [scripts/replay_events.py](scripts/replay_events.py) — Replays all 5,000 events with periodic EOD accrual runs and verifies 0-paise Trial Balance
- [scripts/export_docs.py](scripts/export_docs.py) — Exports OpenAPI 3.1 YAML/JSON and Postman v2.1 collection
- [docs/](docs/) — `openapi.yaml`, `openapi.json`, `postman_collection.json`, and `replay_report.json`
- [tests/test_loan_ledger.py](tests/test_loan_ledger.py) — Automated test suite (ledger balance, idempotency, parallel concurrency, RBAC, accrual)
- [WRITEUP.md](WRITEUP.md) — Concise 1-page architectural & replay write-up

---

## Quickstart

### 1. Run the API Server
```powershell
python -m pip install -r requirements.txt
uvicorn app.main:app --reload
```
Interactive Swagger UI is available at `http://127.0.0.1:8000/docs`.

### 2. Pre-Seeded RBAC Bearer Tokens
| Role | Token | Permissions |
| :--- | :--- | :--- |
| `loan_officer` | `officer-token-01` | Create/view borrowers, originate loans, view schedules/balances, post repayments |
| `manager` | `manager-token-01` | All operational actions + create products, disburse loans (maker-checker), run EOD accrual, view GL trial balance & audit logs |
| `auditor` | `auditor-token-01` | Strictly read-only across borrowers, loans, schedules, ledgers, trial balance, and audit logs |

### 3. Run Automated Tests
```powershell
python -m unittest discover -s tests -v
```

### 4. Generate Synthetic Data & Run 5,000-Event Replay
```powershell
python scripts/generate_data.py
python scripts/replay_events.py
```

### 5. Export OpenAPI & Postman Collection
```powershell
python scripts/export_docs.py
```
