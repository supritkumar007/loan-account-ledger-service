"""
5,000-event synthetic replay runner with scheduled EOD accrual checkpoints.

Replays all 240 borrowers, 3 loan products, 300 loans, and 5,000 repayment
events (with deliberate duplicates and out-of-order arrivals) through the
service layer, executes periodic EOD overdue accrual jobs, and verifies that
the double-entry Trial Balance balances to 0 paise imbalance.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.config import AUTH_TOKENS
from app.db import init_db, read_conn
from app.ledger import get_trial_balance
from app.schemas import BorrowerCreate, LoanCreate, LoanProductCreate, RepaymentRequest
from app.services import accrual_service, borrower_service, loan_service, repayment_service
from scripts.generate_data import OUTPUT_PATH as DATASET_PATH, generate_dataset

REPLAY_DB_PATH = str(BASE_DIR / "data" / "replay_ledger.db")
REPORT_PATH = BASE_DIR / "docs" / "replay_report.json"


def run_replay(dataset_path: Path = DATASET_PATH, db_path: str = REPLAY_DB_PATH) -> dict:
    start_ts = time.perf_counter()

    if not dataset_path.exists():
        dataset_path.parent.mkdir(parents=True, exist_ok=True)
        dataset = generate_dataset(seed=42)
        dataset_path.write_text(json.dumps(dataset, indent=2), encoding="utf-8")
    else:
        dataset = json.loads(dataset_path.read_text(encoding="utf-8"))

    # Fresh replay DB
    for suffix in ("", "-wal", "-shm"):
        p = Path(db_path + suffix)
        if p.exists():
            p.unlink()

    init_db(db_path)

    officer = AUTH_TOKENS["officer-token-01"]
    manager = AUTH_TOKENS["manager-token-01"]

    # 1. Seed 3 products (manager)
    product_map: dict[str, str] = {}
    for p in dataset["products"]:
        created = borrower_service.create_product(LoanProductCreate(**p), manager, db_path=db_path)
        product_map[p["product_code"]] = created["product_id"]

    # 2. Seed 240 borrowers (loan_officer)
    borrower_map: dict[str, str] = {}
    for b in dataset["borrowers"]:
        payload = BorrowerCreate(
            full_name=b["full_name"],
            phone=b["phone"],
            kyc_id=b["kyc_id"],
            branch_code=b["branch_code"],
            center_code=b["center_code"],
            group_code=b["group_code"],
        )
        created = borrower_service.create_borrower(payload, officer, db_path=db_path)
        borrower_map[b["client_ref"]] = created["borrower_id"]

    # 3. Originate & disburse 300 loans
    loan_map: dict[str, str] = {}
    for ln in dataset["loans"]:
        created = loan_service.create_loan(
            LoanCreate(
                borrower_id=borrower_map[ln["borrower_ref"]],
                product_id=product_map[ln["product_code"]],
                principal_paise=ln["principal_paise"],
                tenure_instalments=ln["tenure_instalments"],
            ),
            officer,
            db_path=db_path,
        )
        disbursed = loan_service.disburse_loan(
            created["loan_id"], ln["disbursement_date"], manager, db_path=db_path
        )
        loan_map[ln["loan_ref"]] = disbursed["loan_id"]

    # 4. Replay 5,000 repayment events + periodic EOD overdue accrual runs
    unique_posted = 0
    duplicates_handled = 0
    out_of_order_handled = 0
    total_repayment_paise_applied = 0
    accrual_runs = 0
    accrual_interest_paise = 0
    accrual_penalty_paise = 0
    instalments_marked_overdue = 0

    next_accrual_dt = date(2026, 1, 15)
    events = dataset["repayment_events"]

    for idx, ev in enumerate(events, start=1):
        # Advance scheduled EOD accrual checkpoints in lockstep with stream business dates
        ev_date = date.fromisoformat(ev["value_date"])
        while ev_date > next_accrual_dt and accrual_runs < 15:
            acr = accrual_service.run_overdue_accrual(
                next_accrual_dt.isoformat(), manager, db_path=db_path
            )
            accrual_runs += 1
            accrual_interest_paise += acr["interest_accrued_paise"]
            accrual_penalty_paise += acr["penalty_accrued_paise"]
            instalments_marked_overdue += acr["instalments_marked_overdue"]
            next_accrual_dt += timedelta(days=10)

        res = repayment_service.post_repayment(
            loan_id=loan_map[ev["loan_ref"]],
            payload=RepaymentRequest(
                amount_paise=ev["amount_paise"],
                value_date=ev["value_date"],
                payment_channel=ev["payment_channel"],
                external_ref=ev["external_ref"],
                idempotency_key=ev["idempotency_key"],
            ),
            idempotency_key=ev["idempotency_key"],
            actor=officer,
            db_path=db_path,
        )

        if res["idempotent_replay"]:
            duplicates_handled += 1
        else:
            unique_posted += 1
            total_repayment_paise_applied += res["amount_paise"]
            if res["is_out_of_order"]:
                out_of_order_handled += 1

    # Final EOD accrual pass + idempotency re-run check on the final date
    final_acr = accrual_service.run_overdue_accrual(
        next_accrual_dt.isoformat(), manager, db_path=db_path
    )
    accrual_runs += 1
    accrual_interest_paise += final_acr["interest_accrued_paise"]
    accrual_penalty_paise += final_acr["penalty_accrued_paise"]
    instalments_marked_overdue += final_acr["instalments_marked_overdue"]

    # Re-run same date to verify accrual idempotency (should accrue 0 additional paise)
    repeat_acr = accrual_service.run_overdue_accrual(
        next_accrual_dt.isoformat(), manager, db_path=db_path
    )

    with read_conn(db_path) as conn:
        trial_balance = get_trial_balance(conn)
        journal_count = conn.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0]
        ledger_line_count = conn.execute("SELECT COUNT(*) FROM ledger_lines").fetchone()[0]
        audit_count = conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
        closed_loans = conn.execute("SELECT COUNT(*) FROM loans WHERE status = 'CLOSED'").fetchone()[0]
        active_loans = conn.execute("SELECT COUNT(*) FROM loans WHERE status = 'ACTIVE'").fetchone()[0]

    elapsed_sec = round(time.perf_counter() - start_ts, 3)

    report = {
        "elapsed_seconds": elapsed_sec,
        "entities": {
            "products": len(product_map),
            "borrowers": len(borrower_map),
            "loans_total": len(loan_map),
            "loans_active": active_loans,
            "loans_closed": closed_loans,
        },
        "replay_events": {
            "total_events_processed": len(events),
            "unique_repayments_posted": unique_posted,
            "duplicate_events_handled": duplicates_handled,
            "out_of_order_events_handled": out_of_order_handled,
            "total_repayment_paise_applied": total_repayment_paise_applied,
        },
        "scheduled_accrual_job": {
            "accrual_checkpoints_executed": accrual_runs,
            "instalments_marked_overdue": instalments_marked_overdue,
            "total_interest_accrued_paise": accrual_interest_paise,
            "total_penalty_accrued_paise": accrual_penalty_paise,
            "idempotent_repeat_run_skipped": repeat_acr["skipped_already_accrued"],
            "idempotent_repeat_run_penalty_paise": repeat_acr["penalty_accrued_paise"],
        },
        "ledger_verification": {
            "journal_entries": journal_count,
            "ledger_lines": ledger_line_count,
            "audit_log_entries": audit_count,
            "grand_total_debit_paise": trial_balance["grand_total_debit_paise"],
            "grand_total_credit_paise": trial_balance["grand_total_credit_paise"],
            "imbalance_paise": trial_balance["imbalance_paise"],
            "unbalanced_journal_count": trial_balance["unbalanced_journal_count"],
            "is_balanced": trial_balance["is_balanced"],
            "accounts": trial_balance["accounts"],
        },
    }

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    result = run_replay()
    print(json.dumps(result, indent=2))
