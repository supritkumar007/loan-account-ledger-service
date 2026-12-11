"""
Automated test suite for Loan Account & Double-Entry Ledger Service.

Covers:
1. Money handling (integer paise, ROUND_HALF_UP, flat-rate & reducing-balance schedules).
2. Double-entry ledger balance & derived balance integrity.
3. Idempotent repayment posting (retries return cached result; mismatched payloads return 409).
4. Concurrent parallel repayments via ThreadPoolExecutor leave exact, uncorrupted balances.
5. RBAC enforcement (loan_officer, manager, auditor) & immutable audit trail.
6. Scheduled overdue accrual & penalty job idempotency.
7. Out-of-order repayment arrival detection and ledger balance preservation.
"""

from __future__ import annotations

import os
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import httpx
import uvicorn
from fastapi.testclient import TestClient

from app.db import init_db, read_conn
from app.main import create_app
from app.money import generate_repayment_schedule


class LoanLedgerTestSuite(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmpdir.name) / "test_ledger.db")
        os.environ["LOAN_LEDGER_DB_PATH"] = self.db_path
        init_db(self.db_path)
        self.app = create_app()
        self.client = TestClient(self.app)

        self.officer_headers = {"Authorization": "Bearer officer-token-01"}
        self.manager_headers = {"Authorization": "Bearer manager-token-01"}
        self.auditor_headers = {"Authorization": "Bearer auditor-token-01"}

    def tearDown(self) -> None:
        self.client.close()
        os.environ.pop("LOAN_LEDGER_DB_PATH", None)
        self._tmpdir.cleanup()

    def _seed_borrower_and_products(self) -> tuple[str, dict[str, str]]:
        # Create 3 products as manager
        products = {}
        product_defs = [
            {
                "product_code": "JLG_WEEKLY_TEST",
                "name": "Weekly JLG Group Loan",
                "interest_method": "REDUCING_BALANCE",
                "repayment_frequency": "WEEKLY",
                "annual_interest_bps": 2200,
                "penalty_rate_bps": 1800,
                "grace_period_days": 2,
                "min_principal_paise": 100_000,
                "max_principal_paise": 5_000_000,
                "default_tenure": 12,
            },
            {
                "product_code": "EMI_MONTHLY_TEST",
                "name": "Monthly EMI Loan",
                "interest_method": "REDUCING_BALANCE",
                "repayment_frequency": "MONTHLY",
                "annual_interest_bps": 2400,
                "penalty_rate_bps": 1800,
                "grace_period_days": 3,
                "min_principal_paise": 100_000,
                "max_principal_paise": 20_000_000,
                "default_tenure": 12,
            },
            {
                "product_code": "FLAT_WEEKLY_TEST",
                "name": "Flat-Rate Loan",
                "interest_method": "FLAT_RATE",
                "repayment_frequency": "WEEKLY",
                "annual_interest_bps": 1600,
                "penalty_rate_bps": 1800,
                "grace_period_days": 3,
                "min_principal_paise": 100_000,
                "max_principal_paise": 10_000_000,
                "default_tenure": 10,
            },
        ]
        for pdef in product_defs:
            resp = self.client.post("/api/v1/products", json=pdef, headers=self.manager_headers)
            self.assertEqual(resp.status_code, 201, resp.text)
            products[pdef["product_code"]] = resp.json()["product_id"]

        b_resp = self.client.post(
            "/api/v1/borrowers",
            json={
                "full_name": "Lakshmi Devi",
                "phone": "+91-9876543210",
                "kyc_id": "SYN-KYC-TEST-01",
                "branch_code": "TN-VEL-01",
                "center_code": "CTR-01",
                "group_code": "JLG-01",
            },
            headers=self.officer_headers,
        )
        self.assertEqual(b_resp.status_code, 201, b_resp.text)
        return b_resp.json()["borrower_id"], products

    def _create_and_disburse_loan(
        self, borrower_id: str, product_id: str, principal_paise: int, disb_date: str = "2026-01-05"
    ) -> dict:
        c_resp = self.client.post(
            "/api/v1/loans",
            json={
                "borrower_id": borrower_id,
                "product_id": product_id,
                "principal_paise": principal_paise,
            },
            headers=self.officer_headers,
        )
        self.assertEqual(c_resp.status_code, 201, c_resp.text)
        loan_id = c_resp.json()["loan_id"]

        d_resp = self.client.post(
            f"/api/v1/loans/{loan_id}/disburse",
            json={"disbursement_date": disb_date},
            headers=self.manager_headers,
        )
        self.assertEqual(d_resp.status_code, 200, d_resp.text)
        return d_resp.json()

    def test_schedule_math_exact_paise_reconciliation(self) -> None:
        # Both flat-rate and reducing-balance must sum principal_due == exact principal
        flat = generate_repayment_schedule(
            principal_paise=1_000_003,
            annual_interest_bps=1600,
            tenure_instalments=13,
            interest_method="FLAT_RATE",
            repayment_frequency="WEEKLY",
            disbursement_date=date(2026, 1, 1),
        )
        self.assertEqual(len(flat), 13)
        self.assertEqual(sum(x.principal_due_paise for x in flat), 1_000_003)

        reducing = generate_repayment_schedule(
            principal_paise=2_500_007,
            annual_interest_bps=2400,
            tenure_instalments=12,
            interest_method="REDUCING_BALANCE",
            repayment_frequency="MONTHLY",
            disbursement_date=date(2026, 1, 31),
        )
        self.assertEqual(len(reducing), 12)
        self.assertEqual(sum(x.principal_due_paise for x in reducing), 2_500_007)
        # Verify Feb month-end clamping on first monthly instalment
        self.assertEqual(reducing[0].due_date, "2026-02-28")

    def test_double_entry_ledger_balances_and_full_payoff(self) -> None:
        borrower_id, products = self._seed_borrower_and_products()
        loan = self._create_and_disburse_loan(borrower_id, products["FLAT_WEEKLY_TEST"], 1_000_000)
        loan_id = loan["loan_id"]

        sched = self.client.get(f"/api/v1/loans/{loan_id}/schedule", headers=self.auditor_headers).json()
        total_principal_due = sum(i["principal_due_paise"] for i in sched)
        total_interest_due = sum(i["interest_due_paise"] for i in sched)
        self.assertEqual(total_principal_due, 1_000_000)

        # Pay exact total dues in one repayment
        total_due = total_principal_due + total_interest_due
        r_resp = self.client.post(
            f"/api/v1/loans/{loan_id}/repayments",
            headers={**self.officer_headers, "Idempotency-Key": "payoff-1"},
            json={"amount_paise": total_due, "value_date": "2026-01-12", "payment_channel": "UPI"},
        )
        self.assertEqual(r_resp.status_code, 201, r_resp.text)
        self.assertEqual(r_resp.json()["loan_status_after"], "CLOSED")

        bal = self.client.get(f"/api/v1/loans/{loan_id}/balance", headers=self.auditor_headers).json()
        self.assertEqual(bal["principal_outstanding_paise"], 0)
        self.assertEqual(bal["accrued_interest_outstanding_paise"], 0)
        self.assertEqual(bal["penalty_outstanding_paise"], 0)
        self.assertEqual(bal["total_cash_collected_paise"], total_due)
        self.assertTrue(bal["ledger_balanced"])

        tb = self.client.get("/api/v1/ledger/trial-balance", headers=self.auditor_headers).json()
        self.assertTrue(tb["is_balanced"])
        self.assertEqual(tb["imbalance_paise"], 0)
        self.assertEqual(tb["unbalanced_journal_count"], 0)

    def test_repayment_idempotency_repeat_and_conflict(self) -> None:
        borrower_id, products = self._seed_borrower_and_products()
        loan = self._create_and_disburse_loan(borrower_id, products["EMI_MONTHLY_TEST"], 1_200_000)
        loan_id = loan["loan_id"]

        payload = {"amount_paise": 110_000, "value_date": "2026-02-05", "payment_channel": "NACH"}
        first = self.client.post(
            f"/api/v1/loans/{loan_id}/repayments",
            headers={**self.officer_headers, "Idempotency-Key": "idem-key-101"},
            json=payload,
        )
        self.assertEqual(first.status_code, 201, first.text)
        self.assertFalse(first.json()["idempotent_replay"])

        # Exact retry must return identical repayment_id & journal_id and not double-post
        retry = self.client.post(
            f"/api/v1/loans/{loan_id}/repayments",
            headers={**self.officer_headers, "Idempotency-Key": "idem-key-101"},
            json=payload,
        )
        self.assertEqual(retry.status_code, 201, retry.text)
        self.assertTrue(retry.json()["idempotent_replay"])
        self.assertEqual(retry.json()["repayment_id"], first.json()["repayment_id"])
        self.assertEqual(retry.json()["journal_id"], first.json()["journal_id"])

        # Reusing same Idempotency-Key with different amount must fail with 409 Conflict
        conflict = self.client.post(
            f"/api/v1/loans/{loan_id}/repayments",
            headers={**self.officer_headers, "Idempotency-Key": "idem-key-101"},
            json={**payload, "amount_paise": 120_000},
        )
        self.assertEqual(conflict.status_code, 409)

        # Verify ledger only recorded 110_000 cash collected once
        bal = self.client.get(f"/api/v1/loans/{loan_id}/balance", headers=self.auditor_headers).json()
        self.assertEqual(bal["total_cash_collected_paise"], 110_000)

    def test_concurrent_parallel_repayments_same_loan_safe(self) -> None:
        borrower_id, products = self._seed_borrower_and_products()
        loan = self._create_and_disburse_loan(borrower_id, products["JLG_WEEKLY_TEST"], 2_000_000)
        loan_id = loan["loan_id"]

        # Bind an ephemeral localhost port for a live multi-threaded uvicorn server
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        config = uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="error")
        server = uvicorn.Server(config)
        srv_thread = threading.Thread(target=server.run, daemon=True)
        srv_thread.start()
        try:
            base_url = f"http://127.0.0.1:{port}"
            for _ in range(50):
                try:
                    if httpx.get(f"{base_url}/health", timeout=1.0).status_code == 200:
                        break
                except Exception:
                    time.sleep(0.05)

            # Fire 20 parallel repayments of 50,000 paise (INR 500) each using a barrier
            # so batches collide on the exact same loan at the exact same moment.
            n_requests = 20
            amount_each = 50_000
            barrier = threading.Barrier(10)

            def send_repayment(idx: int):
                if idx < 10:
                    barrier.wait(timeout=5.0)
                with httpx.Client(base_url=base_url, timeout=15.0) as client:
                    return client.post(
                        f"/api/v1/loans/{loan_id}/repayments",
                        headers={
                            "Authorization": "Bearer officer-token-01",
                            "Idempotency-Key": f"parallel-key-{idx}",
                        },
                        json={
                            "amount_paise": amount_each,
                            "value_date": "2026-01-12",
                            "payment_channel": "UPI",
                            "external_ref": f"PAR-{idx}",
                        },
                    )

            with ThreadPoolExecutor(max_workers=10) as pool:
                responses = list(pool.map(send_repayment, range(n_requests)))

            for resp in responses:
                self.assertEqual(resp.status_code, 201, resp.text)

            # Also race 6 concurrent threads with the EXACT SAME Idempotency-Key
            race_barrier = threading.Barrier(6)

            def send_duplicate_race(_idx: int):
                race_barrier.wait(timeout=5.0)
                with httpx.Client(base_url=base_url, timeout=15.0) as client:
                    return client.post(
                        f"/api/v1/loans/{loan_id}/repayments",
                        headers={
                            "Authorization": "Bearer officer-token-01",
                            "Idempotency-Key": "parallel-race-same-key",
                        },
                        json={
                            "amount_paise": 25_000,
                            "value_date": "2026-01-12",
                            "payment_channel": "UPI",
                            "external_ref": "RACE-DUP",
                        },
                    )

            with ThreadPoolExecutor(max_workers=6) as pool:
                race_resps = list(pool.map(send_duplicate_race, range(6)))

            repayment_ids = {r.json()["repayment_id"] for r in race_resps}
            self.assertEqual(len(repayment_ids), 1)
            for r in race_resps:
                self.assertEqual(r.status_code, 201, r.text)
        finally:
            server.should_exit = True
            srv_thread.join(timeout=5.0)

        expected_total_cash = (n_requests * amount_each) + 25_000
        bal = self.client.get(f"/api/v1/loans/{loan_id}/balance", headers=self.auditor_headers).json()
        self.assertEqual(bal["total_cash_collected_paise"], expected_total_cash)
        self.assertTrue(bal["ledger_balanced"])
        self.assertEqual(bal["ledger_debits_paise"], bal["ledger_credits_paise"])

        # Verify exact conservation: principal_paid + interest_recognized + penalty + suspense == cash_collected
        accounted = (
            bal["principal_paid_paise"]
            + bal["total_interest_recognized_paise"]
            + bal["total_penalty_recognized_paise"]
            + bal["suspense_balance_paise"]
        )
        self.assertEqual(accounted, expected_total_cash)

        tb = self.client.get("/api/v1/ledger/trial-balance", headers=self.auditor_headers).json()
        self.assertTrue(tb["is_balanced"])
        self.assertEqual(tb["imbalance_paise"], 0)

    def test_rbac_and_immutable_audit_trail(self) -> None:
        borrower_id, products = self._seed_borrower_and_products()

        # Auditor cannot create borrowers, loans, or repayments (read-only)
        r_aud_b = self.client.post(
            "/api/v1/borrowers",
            json={
                "full_name": "Blocked Borrower",
                "phone": "+91-9000000001",
                "kyc_id": "SYN-BLK-01",
                "branch_code": "TN-VEL-01",
            },
            headers=self.auditor_headers,
        )
        self.assertEqual(r_aud_b.status_code, 403)

        # Loan officer creates loan, but CANNOT disburse (maker-checker) or read audit logs
        c_resp = self.client.post(
            "/api/v1/loans",
            json={
                "borrower_id": borrower_id,
                "product_id": products["JLG_WEEKLY_TEST"],
                "principal_paise": 500_000,
            },
            headers=self.officer_headers,
        )
        self.assertEqual(c_resp.status_code, 201)
        loan_id = c_resp.json()["loan_id"]

        d_off = self.client.post(
            f"/api/v1/loans/{loan_id}/disburse",
            json={"disbursement_date": "2026-01-05"},
            headers=self.officer_headers,
        )
        self.assertEqual(d_off.status_code, 403)

        a_off = self.client.get("/api/v1/audit-logs", headers=self.officer_headers)
        self.assertEqual(a_off.status_code, 403)

        # Manager disburses loan; auditor reads audit logs
        d_mgr = self.client.post(
            f"/api/v1/loans/{loan_id}/disburse",
            json={"disbursement_date": "2026-01-05"},
            headers=self.manager_headers,
        )
        self.assertEqual(d_mgr.status_code, 200)

        logs = self.client.get(
            f"/api/v1/audit-logs?entity_id={loan_id}", headers=self.auditor_headers
        ).json()
        actions = {log["action"] for log in logs}
        self.assertIn("LOAN_CREATED", actions)
        self.assertIn("LOAN_DISBURSED", actions)

        # Database triggers prohibit updating or deleting audit_logs or ledger_lines
        with read_conn(self.db_path) as conn:
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("DELETE FROM audit_logs")
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("UPDATE ledger_lines SET amount_paise = 1")

    def test_overdue_accrual_job_and_out_of_order_repayment(self) -> None:
        borrower_id, products = self._seed_borrower_and_products()
        loan = self._create_and_disburse_loan(
            borrower_id, products["JLG_WEEKLY_TEST"], 1_200_000, disb_date="2026-01-01"
        )
        loan_id = loan["loan_id"]

        # First instalment due 2026-01-08, grace 2 days -> overdue after 2026-01-10
        acr1 = self.client.post(
            "/api/v1/jobs/accrue-overdue",
            json={"as_of_date": "2026-01-12"},
            headers=self.manager_headers,
        )
        self.assertEqual(acr1.status_code, 200, acr1.text)
        self.assertEqual(acr1.json()["instalments_marked_overdue"], 1)
        self.assertGreater(acr1.json()["penalty_accrued_paise"], 0)

        # Re-running same date must be idempotent (0 additional accrual)
        acr2 = self.client.post(
            "/api/v1/jobs/accrue-overdue",
            json={"as_of_date": "2026-01-12"},
            headers=self.manager_headers,
        )
        self.assertEqual(acr2.status_code, 200)
        self.assertEqual(acr2.json()["penalty_accrued_paise"], 0)
        self.assertEqual(acr2.json()["skipped_already_accrued"], 1)

        # Post newer-dated repayment first, then an out-of-order earlier-dated repayment
        r_later = self.client.post(
            f"/api/v1/loans/{loan_id}/repayments",
            headers={**self.officer_headers, "Idempotency-Key": "ooo-later"},
            json={"amount_paise": 60_000, "value_date": "2026-01-15", "payment_channel": "UPI"},
        )
        self.assertEqual(r_later.status_code, 201)
        self.assertFalse(r_later.json()["is_out_of_order"])

        r_earlier = self.client.post(
            f"/api/v1/loans/{loan_id}/repayments",
            headers={**self.officer_headers, "Idempotency-Key": "ooo-earlier"},
            json={"amount_paise": 50_000, "value_date": "2026-01-09", "payment_channel": "BC_AGENT"},
        )
        self.assertEqual(r_earlier.status_code, 201)
        self.assertTrue(r_earlier.json()["is_out_of_order"])

        tb = self.client.get("/api/v1/ledger/trial-balance", headers=self.auditor_headers).json()
        self.assertTrue(tb["is_balanced"])


if __name__ == "__main__":
    unittest.main()
