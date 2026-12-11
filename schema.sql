-- =============================================================================
-- Loan Account & Double-Entry Ledger Service Schema (SQLite / ANSI SQL)
-- All monetary amounts are stored as 64-bit signed integers in whole PAISE
-- (1 INR = 100 paise). Floating-point types are strictly prohibited.
-- =============================================================================

PRAGMA foreign_keys = ON;

-- 1. Borrowers
CREATE TABLE IF NOT EXISTS borrowers (
    borrower_id       TEXT PRIMARY KEY,
    full_name         TEXT NOT NULL,
    phone             TEXT NOT NULL UNIQUE,
    kyc_id            TEXT NOT NULL UNIQUE,
    branch_code       TEXT NOT NULL,
    center_code       TEXT,
    group_code        TEXT,
    created_by        TEXT NOT NULL,
    created_at        TEXT NOT NULL
);

-- 2. Loan Products (Weekly JLG Group, Monthly EMI, Flat-Rate)
CREATE TABLE IF NOT EXISTS loan_products (
    product_id            TEXT PRIMARY KEY,
    product_code          TEXT NOT NULL UNIQUE,
    name                  TEXT NOT NULL,
    interest_method       TEXT NOT NULL CHECK (interest_method IN ('FLAT_RATE', 'REDUCING_BALANCE')),
    repayment_frequency   TEXT NOT NULL CHECK (repayment_frequency IN ('WEEKLY', 'MONTHLY')),
    annual_interest_bps   INTEGER NOT NULL CHECK (annual_interest_bps >= 0),
    penalty_rate_bps      INTEGER NOT NULL CHECK (penalty_rate_bps >= 0),
    grace_period_days     INTEGER NOT NULL DEFAULT 0 CHECK (grace_period_days >= 0),
    min_principal_paise   INTEGER NOT NULL CHECK (min_principal_paise > 0),
    max_principal_paise   INTEGER NOT NULL CHECK (max_principal_paise >= min_principal_paise),
    default_tenure        INTEGER NOT NULL CHECK (default_tenure > 0),
    created_at            TEXT NOT NULL
);

-- 3. Loans (No mutable balance columns; balances are strictly derived from ledger_lines)
CREATE TABLE IF NOT EXISTS loans (
    loan_id               TEXT PRIMARY KEY,
    borrower_id           TEXT NOT NULL REFERENCES borrowers(borrower_id),
    product_id            TEXT NOT NULL REFERENCES loan_products(product_id),
    principal_paise       INTEGER NOT NULL CHECK (principal_paise > 0),
    annual_interest_bps   INTEGER NOT NULL CHECK (annual_interest_bps >= 0),
    interest_method       TEXT NOT NULL CHECK (interest_method IN ('FLAT_RATE', 'REDUCING_BALANCE')),
    repayment_frequency   TEXT NOT NULL CHECK (repayment_frequency IN ('WEEKLY', 'MONTHLY')),
    tenure_instalments    INTEGER NOT NULL CHECK (tenure_instalments > 0),
    penalty_rate_bps      INTEGER NOT NULL CHECK (penalty_rate_bps >= 0),
    grace_period_days     INTEGER NOT NULL DEFAULT 0 CHECK (grace_period_days >= 0),
    status                TEXT NOT NULL CHECK (status IN ('PENDING', 'ACTIVE', 'CLOSED', 'WRITTEN_OFF')),
    disbursement_date     TEXT,
    created_by            TEXT NOT NULL,
    disbursed_by          TEXT,
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_loans_borrower ON loans(borrower_id);
CREATE INDEX IF NOT EXISTS idx_loans_status ON loans(status);

-- 4. Repayment Schedules
CREATE TABLE IF NOT EXISTS repayment_schedules (
    instalment_id         TEXT PRIMARY KEY,
    loan_id               TEXT NOT NULL REFERENCES loans(loan_id),
    instalment_no         INTEGER NOT NULL CHECK (instalment_no > 0),
    due_date              TEXT NOT NULL,
    principal_due_paise   INTEGER NOT NULL CHECK (principal_due_paise >= 0),
    interest_due_paise    INTEGER NOT NULL CHECK (interest_due_paise >= 0),
    penalty_due_paise     INTEGER NOT NULL DEFAULT 0 CHECK (penalty_due_paise >= 0),
    interest_accrued_paise INTEGER NOT NULL DEFAULT 0 CHECK (interest_accrued_paise >= 0),
    principal_paid_paise  INTEGER NOT NULL DEFAULT 0 CHECK (principal_paid_paise >= 0),
    interest_paid_paise   INTEGER NOT NULL DEFAULT 0 CHECK (interest_paid_paise >= 0),
    penalty_paid_paise    INTEGER NOT NULL DEFAULT 0 CHECK (penalty_paid_paise >= 0),
    status                TEXT NOT NULL CHECK (status IN ('PENDING', 'PARTIAL', 'PAID', 'OVERDUE')),
    last_paid_at          TEXT,
    UNIQUE (loan_id, instalment_no)
);

CREATE INDEX IF NOT EXISTS idx_schedules_loan ON repayment_schedules(loan_id, instalment_no);
CREATE INDEX IF NOT EXISTS idx_schedules_due ON repayment_schedules(due_date, status);

-- 5. Double-Entry Chart of Accounts
CREATE TABLE IF NOT EXISTS ledger_accounts (
    account_code          TEXT PRIMARY KEY,
    account_name          TEXT NOT NULL UNIQUE,
    account_type          TEXT NOT NULL CHECK (account_type IN ('ASSET', 'LIABILITY', 'INCOME', 'EXPENSE', 'EQUITY')),
    normal_side           TEXT NOT NULL CHECK (normal_side IN ('DEBIT', 'CREDIT'))
);

-- 6. Journal Entries (Header per balanced financial transaction)
CREATE TABLE IF NOT EXISTS journal_entries (
    journal_id            TEXT PRIMARY KEY,
    loan_id               TEXT NOT NULL REFERENCES loans(loan_id),
    txn_type              TEXT NOT NULL CHECK (txn_type IN ('DISBURSEMENT', 'REPAYMENT', 'INTEREST_ACCRUAL', 'PENALTY_ACCRUAL', 'ADJUSTMENT')),
    reference_id          TEXT NOT NULL,
    value_date            TEXT NOT NULL,
    posted_at             TEXT NOT NULL,
    posted_by             TEXT NOT NULL,
    description           TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_journal_loan ON journal_entries(loan_id, value_date);

-- 7. Ledger Lines (Double-entry debit and credit legs)
CREATE TABLE IF NOT EXISTS ledger_lines (
    line_id               TEXT PRIMARY KEY,
    journal_id            TEXT NOT NULL REFERENCES journal_entries(journal_id),
    loan_id               TEXT NOT NULL REFERENCES loans(loan_id),
    account_code          TEXT NOT NULL REFERENCES ledger_accounts(account_code),
    side                  TEXT NOT NULL CHECK (side IN ('DEBIT', 'CREDIT')),
    amount_paise          INTEGER NOT NULL CHECK (amount_paise > 0),
    created_at            TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ledger_lines_loan_acct ON ledger_lines(loan_id, account_code);
CREATE INDEX IF NOT EXISTS idx_ledger_lines_journal ON ledger_lines(journal_id);

-- 8. Repayments (Operational record linked 1:1 to a journal entry)
CREATE TABLE IF NOT EXISTS repayments (
    repayment_id          TEXT PRIMARY KEY,
    loan_id               TEXT NOT NULL REFERENCES loans(loan_id),
    journal_id            TEXT NOT NULL UNIQUE REFERENCES journal_entries(journal_id),
    idempotency_key       TEXT NOT NULL,
    amount_paise          INTEGER NOT NULL CHECK (amount_paise > 0),
    payment_channel       TEXT NOT NULL,
    external_ref          TEXT,
    value_date            TEXT NOT NULL,
    posted_at             TEXT NOT NULL,
    is_out_of_order       INTEGER NOT NULL DEFAULT 0 CHECK (is_out_of_order IN (0, 1)),
    allocated_principal_paise INTEGER NOT NULL DEFAULT 0,
    allocated_interest_paise  INTEGER NOT NULL DEFAULT 0,
    allocated_penalty_paise   INTEGER NOT NULL DEFAULT 0,
    allocated_suspense_paise  INTEGER NOT NULL DEFAULT 0,
    posted_by             TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_repayments_loan_valdate ON repayments(loan_id, value_date);

-- 9. Idempotency Records (Claimed inside same ACID transaction as repayment)
CREATE TABLE IF NOT EXISTS idempotency_records (
    idempotency_key       TEXT NOT NULL,
    endpoint              TEXT NOT NULL,
    request_hash          TEXT NOT NULL,
    status_code           INTEGER NOT NULL,
    response_body         TEXT NOT NULL,
    created_at            TEXT NOT NULL,
    PRIMARY KEY (idempotency_key, endpoint)
);

-- 10. Overdue Accrual Log (Ensures scheduled accrual job is idempotent per instalment per date)
CREATE TABLE IF NOT EXISTS accrual_log (
    accrual_id            TEXT PRIMARY KEY,
    loan_id               TEXT NOT NULL REFERENCES loans(loan_id),
    instalment_id         TEXT NOT NULL REFERENCES repayment_schedules(instalment_id),
    accrual_date          TEXT NOT NULL,
    interest_accrued_paise INTEGER NOT NULL DEFAULT 0,
    penalty_accrued_paise  INTEGER NOT NULL DEFAULT 0,
    journal_id            TEXT REFERENCES journal_entries(journal_id),
    created_at            TEXT NOT NULL,
    UNIQUE (loan_id, instalment_id, accrual_date)
);

-- 11. Immutable Audit Trail
CREATE TABLE IF NOT EXISTS audit_logs (
    audit_id              TEXT PRIMARY KEY,
    timestamp             TEXT NOT NULL,
    actor_id              TEXT NOT NULL,
    actor_role            TEXT NOT NULL CHECK (actor_role IN ('loan_officer', 'manager', 'auditor', 'system')),
    action                TEXT NOT NULL,
    entity_type           TEXT NOT NULL,
    entity_id             TEXT NOT NULL,
    before_state          TEXT,
    after_state           TEXT,
    metadata              TEXT
);

CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_logs(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_logs(timestamp);

-- Prevent mutation or deletion of audit_logs (append-only enforcement)
CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_update
BEFORE UPDATE ON audit_logs
BEGIN
    SELECT RAISE(ABORT, 'audit_logs is append-only: updates are prohibited');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_delete
BEFORE DELETE ON audit_logs
BEGIN
    SELECT RAISE(ABORT, 'audit_logs is append-only: deletes are prohibited');
END;

-- Prevent mutation or deletion of ledger_lines (immutable financial ledger)
CREATE TRIGGER IF NOT EXISTS trg_ledger_lines_no_update
BEFORE UPDATE ON ledger_lines
BEGIN
    SELECT RAISE(ABORT, 'ledger_lines is immutable: updates are prohibited');
END;

CREATE TRIGGER IF NOT EXISTS trg_ledger_lines_no_delete
BEFORE DELETE ON ledger_lines
BEGIN
    SELECT RAISE(ABORT, 'ledger_lines is immutable: deletes are prohibited');
END;
