"""
Standalone scheduled job runner for EOD overdue interest & penalty accrual.

Usage:
  # Single EOD run for a target business date (defaults to today UTC)
  python scripts/run_accrual_job.py --as-of-date 2026-02-01

  # Recurring daemon mode (runs every N seconds, e.g. daily via cron or loop)
  python scripts/run_accrual_job.py --interval-seconds 86400
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.config import Actor, get_db_path
from app.db import init_db
from app.services.accrual_service import run_overdue_accrual

SYSTEM_JOB_ACTOR = Actor(
    actor_id="sys_eod_scheduler",
    role="system",
    full_name="Scheduled EOD Accrual Job",
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run EOD overdue interest & penalty accrual job.")
    parser.add_argument(
        "--as-of-date",
        default=None,
        help="Target business date YYYY-MM-DD (defaults to current UTC date)",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Optional SQLite DB path override (defaults to LOAN_LEDGER_DB_PATH or ./loan_ledger.db)",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=0,
        help="If > 0, run continuously every N seconds as a background scheduler loop.",
    )
    args = parser.parse_args()

    db_path = args.db_path or get_db_path()
    init_db(db_path)

    while True:
        target_date = args.as_of_date or datetime.now(timezone.utc).date().isoformat()
        result = run_overdue_accrual(target_date, SYSTEM_JOB_ACTOR, db_path=db_path)
        print(json.dumps(result, indent=2))
        if args.interval_seconds <= 0:
            break
        time.sleep(args.interval_seconds)


if __name__ == "__main__":
    main()
