"""
Synthetic dataset generator for Loan Account & Ledger Service.

Generates 100% invented data:
- 3 loan products (Weekly JLG Group, Monthly Reducing-Balance EMI, Flat-Rate Loan)
- 240 borrowers (>= 200 required)
- 300 loans across the 3 products
- 5,000 repayment events including deliberate duplicates and out-of-order arrivals
"""

from __future__ import annotations

import json
import random
from datetime import date, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
OUTPUT_PATH = BASE_DIR / "data" / "synthetic_dataset.json"

FIRST_NAMES = (
    "Lakshmi", "Kavitha", "Meena", "Revathi", "Deepa", "Anitha", "Priya", "Sita",
    "Radha", "Geetha", "Valli", "Saranya", "Nandini", "Bhavani", "Kamala", "Uma",
    "Ramesh", "Suresh", "Murugan", "Karthik", "Prakash", "Arjun", "Manoj", "Vijay",
)
LAST_NAMES = (
    "Devi", "Narayanan", "Subramanian", "Krishnan", "Sundaram", "Patel", "Rao",
    "Reddy", "Nair", "Gowda", "Behera", "Mohanty", "Kumari", "Selvam", "Pillai",
)
BRANCHES = ("TN-VEL-01", "TN-THJ-02", "KA-MYS-03", "OR-CUT-04")
CHANNELS = ("CASH", "UPI", "BC_AGENT", "NACH", "NEFT")


def generate_dataset(seed: int = 42) -> dict:
    rng = random.Random(seed)

    products = [
        {
            "product_code": "JLG_WEEKLY_24",
            "name": "Weekly JLG Group Loan (24 Weeks)",
            "interest_method": "REDUCING_BALANCE",
            "repayment_frequency": "WEEKLY",
            "annual_interest_bps": 2200,
            "penalty_rate_bps": 1800,
            "grace_period_days": 2,
            "min_principal_paise": 500_000,
            "max_principal_paise": 5_000_000,
            "default_tenure": 24,
        },
        {
            "product_code": "EMI_MONTHLY_12",
            "name": "Monthly Micro-Enterprise EMI Loan (12 Months)",
            "interest_method": "REDUCING_BALANCE",
            "repayment_frequency": "MONTHLY",
            "annual_interest_bps": 2400,
            "penalty_rate_bps": 1800,
            "grace_period_days": 3,
            "min_principal_paise": 1_000_000,
            "max_principal_paise": 20_000_000,
            "default_tenure": 12,
        },
        {
            "product_code": "FLAT_AGRI_24",
            "name": "Flat-Rate Agri & Livestock Loan (24 Weeks)",
            "interest_method": "FLAT_RATE",
            "repayment_frequency": "WEEKLY",
            "annual_interest_bps": 1600,
            "penalty_rate_bps": 1800,
            "grace_period_days": 3,
            "min_principal_paise": 500_000,
            "max_principal_paise": 10_000_000,
            "default_tenure": 24,
        },
    ]

    # 240 invented borrowers
    borrowers = []
    for i in range(1, 241):
        branch = BRANCHES[(i - 1) % len(BRANCHES)]
        center_no = ((i - 1) // 10) % 6 + 1
        group_no = ((i - 1) // 5) % 4 + 1
        borrowers.append(
            {
                "client_ref": f"BRW-{i:04d}",
                "full_name": f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}",
                "phone": f"+91-90000{i:05d}",
                "kyc_id": f"SYN-KYC-{i:05d}",
                "branch_code": branch,
                "center_code": f"CTR-{center_no:02d}",
                "group_code": f"JLG-{group_no:02d}",
            }
        )

    # 300 loans across the 240 borrowers and 3 products
    loans = []
    base_disb = date(2026, 1, 1)
    for idx in range(1, 301):
        borrower_ref = borrowers[(idx - 1) % len(borrowers)]["client_ref"]
        product = products[(idx - 1) % len(products)]
        if product["product_code"] == "JLG_WEEKLY_24":
            principal = rng.choice([1_500_000, 2_000_000, 2_500_000, 3_000_000])
        elif product["product_code"] == "EMI_MONTHLY_12":
            principal = rng.choice([3_000_000, 5_000_000, 7_500_000, 10_000_000])
        else:
            principal = rng.choice([1_200_000, 1_800_000, 2_400_000, 3_600_000])

        disb_date = base_disb + timedelta(days=rng.randint(0, 15))
        loans.append(
            {
                "loan_ref": f"LN-{idx:04d}",
                "borrower_ref": borrower_ref,
                "product_code": product["product_code"],
                "principal_paise": principal,
                "tenure_instalments": product["default_tenure"],
                "disbursement_date": disb_date.isoformat(),
            }
        )

    # Build 4,400 unique chronological repayment events across the 300 loans
    # Then inject out-of-order arrivals and 600 deliberate duplicates -> total 5,000 events.
    unique_target = 4400
    duplicate_target = 600
    assert unique_target + duplicate_target == 5000

    unique_events = []
    per_loan_counter: dict[str, int] = {ln["loan_ref"]: 0 for ln in loans}

    for seq in range(1, unique_target + 1):
        ln = loans[(seq - 1) % len(loans)]
        loan_ref = ln["loan_ref"]
        per_loan_counter[loan_ref] += 1
        inst_step = per_loan_counter[loan_ref]

        disb_dt = date.fromisoformat(ln["disbursement_date"])
        if ln["product_code"] == "EMI_MONTHLY_12":
            nominal_dt = disb_dt + timedelta(days=30 * inst_step)
        else:
            nominal_dt = disb_dt + timedelta(days=7 * inst_step)

        # Mix of on-time, slightly late (overdue trigger), and slightly early value_dates
        jitter_days = rng.choices([0, 1, 4, 6, -1], weights=[55, 15, 15, 10, 5])[0]
        val_dt = nominal_dt + timedelta(days=jitter_days)

        # Realistic instalment-sized payment (plus occasional partial payment)
        approx_inst = ln["principal_paise"] // ln["tenure_instalments"]
        multiplier = rng.choices([1.0, 0.5, 1.08], weights=[75, 15, 10])[0]
        amt_paise = max(10_000, int(round(approx_inst * multiplier / 100) * 100))

        idem_key = f"syn-rep-{seq:05d}"
        unique_events.append(
            {
                "event_seq": seq,
                "loan_ref": loan_ref,
                "idempotency_key": idem_key,
                "amount_paise": amt_paise,
                "value_date": val_dt.isoformat(),
                "payment_channel": rng.choice(CHANNELS),
                "external_ref": f"EXT-{seq:06d}",
                "is_synthetic_duplicate": False,
            }
        )

    # Sort chronologically first so we can deliberately inject per-loan out-of-order arrivals
    unique_events.sort(key=lambda e: (e["value_date"], e["event_seq"]))

    # Inject genuine per-loan out-of-order arrivals:
    # Swap an earlier event with a later event on the SAME loan so the earlier
    # value_date genuinely arrives AFTER a later value_date has already posted.
    by_loan: dict[str, list[int]] = {}
    for pos, ev in enumerate(unique_events):
        by_loan.setdefault(ev["loan_ref"], []).append(pos)

    events_stream = list(unique_events)
    out_of_order_injected = 0
    for positions in by_loan.values():
        if len(positions) >= 4:
            p_a, p_b = positions[1], positions[2]
            if events_stream[p_a]["value_date"] < events_stream[p_b]["value_date"]:
                events_stream[p_a], events_stream[p_b] = events_stream[p_b], events_stream[p_a]
                out_of_order_injected += 1
        if len(positions) >= 8:
            p_c, p_d = positions[5], positions[7]
            if events_stream[p_c]["value_date"] < events_stream[p_d]["value_date"]:
                events_stream[p_c], events_stream[p_d] = events_stream[p_d], events_stream[p_c]
                out_of_order_injected += 1

    # Inject 600 deliberate duplicate events (exact idempotency_key + payload retries)
    dup_sources = rng.choices(unique_events, k=duplicate_target)
    for dup in dup_sources:
        dup_copy = dict(dup)
        dup_copy["is_synthetic_duplicate"] = True
        insert_pos = rng.randint(0, len(events_stream))
        events_stream.insert(insert_pos, dup_copy)

    # Ensure duplicates always appear AFTER at least one copy of the original event
    seen_keys: set[str] = set()
    ordered_final: list[dict] = []
    deferred_dups: list[dict] = []
    for ev in events_stream:
        k = ev["idempotency_key"]
        if ev["is_synthetic_duplicate"]:
            if k in seen_keys:
                ordered_final.append(ev)
            else:
                deferred_dups.append(ev)
        else:
            seen_keys.add(k)
            ordered_final.append(ev)
            # Release any deferred duplicates whose original just appeared
            still_waiting = []
            for d in deferred_dups:
                if d["idempotency_key"] == k:
                    ordered_final.append(d)
                else:
                    still_waiting.append(d)
            deferred_dups = still_waiting
    ordered_final.extend(deferred_dups)

    assert len(ordered_final) == 5000, f"Expected 5000 events, got {len(ordered_final)}"

    return {
        "metadata": {
            "seed": seed,
            "borrower_count": len(borrowers),
            "product_count": len(products),
            "loan_count": len(loans),
            "total_repayment_events": len(ordered_final),
            "unique_repayment_events": unique_target,
            "deliberate_duplicate_events": duplicate_target,
            "deliberate_out_of_order_swaps": out_of_order_injected,
        },
        "products": products,
        "borrowers": borrowers,
        "loans": loans,
        "repayment_events": ordered_final,
    }


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    dataset = generate_dataset(seed=42)
    OUTPUT_PATH.write_text(json.dumps(dataset, indent=2), encoding="utf-8")
    print(f"Generated synthetic dataset at {OUTPUT_PATH}")
    print(json.dumps(dataset["metadata"], indent=2))


if __name__ == "__main__":
    main()
