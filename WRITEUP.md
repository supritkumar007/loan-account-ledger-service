# Write-Up: Loan Account & Double-Entry Ledger Service

## 1. Data Model & Money Handling

The service models the lending lifecycle across eleven normalized relational tables in [`schema.sql`](schema.sql): `borrowers`, `loan_products`, `loans`, `repayment_schedules`, `ledger_accounts` (Chart of Accounts), `journal_entries`, `ledger_lines`, `repayments`, `idempotency_records`, `accrual_log`, and `audit_logs`.

- **Integer Paise Representation:** Every monetary amount is stored as a 64-bit signed integer (`INTEGER` in SQLite / `BIGINT` in PostgreSQL) representing **whole paise** (₹1.00 = 100 paise). Floating-point types (`FLOAT`/`REAL`) are prohibited across both schema and application arithmetic to eliminate binary representation drift.
- **Rounding & Remainder Reconciliation:** All rate-based calculations—reducing-balance EMI computation, flat-rate total interest, and daily overdue penalties—use `decimal.Decimal` (28-digit intermediate precision) rounded to whole paise via **`ROUND_HALF_UP`** (`0.5` paise rounds away from zero). To guarantee zero rounding leakage across multi-instalment schedules, the **final instalment** absorbs any sub-paisa principal/interest remainder (`principal_paise - sum(earlier_principals)`), ensuring $\sum \text{principal\_due} = \text{sanctioned\_principal}$ down to the single paisa.
- **Derived Balances (Double-Entry Invariant):** The `loans` table stores zero mutable balance columns. Principal outstanding (`1110`), accrued interest receivable (`1120`), penalty receivable (`1130`), borrower suspense (`2110`), and recognized income (`4110`, `4120`) are derived strictly by SQL `SUM` aggregation over immutable `ledger_lines`. Every `journal_entries` record enforces `SUM(DEBIT) == SUM(CREDIT)` before commit, and SQLite `BEFORE UPDATE` / `BEFORE DELETE` triggers make `ledger_lines` and `audit_logs` append-only at the engine layer.

---

## 2. Idempotency, Concurrency Control & Governance

- **Idempotent Repayments:** Clients provide an `Idempotency-Key` HTTP header (or `idempotency_key` body field). The service computes a canonical SHA-256 hash of `(loan_id, amount_paise, value_date, payment_channel, external_ref)` and queries `idempotency_records` keyed by `(idempotency_key, endpoint)` **inside the same ACID transaction** as the repayment posting.
  - Matching key + matching hash returns the persisted `201` JSON payload (`idempotent_replay: true`) without creating duplicate ledger lines or altering schedule state.
  - Matching key + mismatched payload hash fails fast with `409 Conflict`, preventing silent key reuse across distinct transactions.
- **Concurrency Safety:** Write operations acquire a per-database `threading.RLock` paired with SQLite WAL mode and **`BEGIN IMMEDIATE`** exclusive write transactions (`app/db.py`). This serializes concurrent read-modify-write cycles on `repayment_schedules` and `ledger_lines` for the same loan, preventing lost updates, mid-transaction `SQLITE_BUSY` deadlocks, and double-allocation of the same instalment. In the automated test suite, 20 parallel HTTP repayments plus a 6-thread simultaneous identical-key race against a live multi-threaded `uvicorn` server completed with exact balance conservation (`total_cash_collected == principal_paid + interest_recognized + penalty_recognized + suspense`).
- **RBAC & Audit Trail:** Bearer-token RBAC enforces maker-checker segregation across `loan_officer` (borrowers, loan origination, repayments), `manager` (product config, loan disbursement approval, EOD accrual runs, GL/audit views), and `auditor` (strictly read-only across schedules, ledgers, trial balance, and audit logs). Every state change writes a `before_state` / `after_state` JSON snapshot to `audit_logs` within the committing transaction.

---

## 3. Results of the 5,000-Event Synthetic Replay

Using [`scripts/generate_data.py`](scripts/generate_data.py) (`seed=42`) and [`scripts/replay_events.py`](scripts/replay_events.py), we generated invented portfolio data and replayed all 5,000 events alongside 16 periodic EOD accrual checkpoints:

| Metric | Observed Result |
| :--- | :--- |
| **Synthetic Portfolio** | **240** borrowers, **3** loan products (`JLG_WEEKLY_24`, `EMI_MONTHLY_12`, `FLAT_AGRI_24`), **300** disbursed loans (244 active, 56 closed) |
| **Repayment Events Processed** | **5,000** total (**4,400** unique postings; **₹1,04,24,630.00** / `1,042,463,000` paise collected) |
| **Duplicate Events Handled** | **600** deliberate duplicates detected via `idempotency_records` and safely skipped |
| **Out-of-Order Events Handled** | **897** events arriving with `value_date < latest_posted_value_date` flagged (`is_out_of_order=1`) and posted deterministically |
| **Scheduled EOD Accruals** | **16** checkpoints; **4,563** instalments marked overdue; **60,397,105** paise interest & **761,871** paise penalty accrued; repeat-date run skipped **1,893** records with **0** paise double-accrued |
| **Trial Balance Verification** | **23,419** journals / **52,622** ledger lines — Total Debits = **2,236,621,976** paise, Total Credits = **2,236,621,976** paise (**0 paise imbalance**, `0` unbalanced journals) |

---

## 4. What Would Be Done Differently With More Time

With additional time, I would make two architectural upgrades: (1) **migrate from SQLite `BEGIN IMMEDIATE` to PostgreSQL with per-loan row-level locking (`SELECT ... FOR UPDATE` on the parent `loans` row)** so concurrent repayments on *different* loans execute truly in parallel across multiple API workers without sharing a database-wide write lock; and (2) **implement retroactive value-date re-computation** so that when a backdated offline field collection arrives out-of-order after an EOD penalty run, the system automatically posts a compensating reversal journal for any unearned penalty accrued between the true `value_date` and the arrival timestamp rather than only flagging `is_out_of_order`.
