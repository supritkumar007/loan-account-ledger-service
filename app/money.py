"""Monetary arithmetic in integer paise using Decimal ROUND_HALF_UP."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP, getcontext

# High intermediate precision for periodic rate powers before final paise rounding
getcontext().prec = 28


def round_half_up(value: Decimal) -> int:
    """Round a Decimal to the nearest whole paisa using ROUND_HALF_UP."""
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def paise_to_inr_str(paise: int) -> str:
    """Format integer paise as an exact INR string (e.g., 12345 -> '123.45')."""
    sign = "-" if paise < 0 else ""
    abs_p = abs(paise)
    return f"{sign}{abs_p // 100}.{abs_p % 100:02d}"


def add_months(start: date, months: int) -> date:
    """Add calendar months, clamping to month-end when necessary."""
    month_idx = start.month - 1 + months
    year = start.year + month_idx // 12
    month = month_idx % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(start.day, last_day))


def compute_due_date(disbursement_date: date, frequency: str, instalment_no: int) -> date:
    """Calculate the due date for instalment `instalment_no` (1-indexed)."""
    if frequency == "WEEKLY":
        return disbursement_date + timedelta(days=7 * instalment_no)
    if frequency == "MONTHLY":
        return add_months(disbursement_date, instalment_no)
    raise ValueError(f"Unsupported repayment frequency: {frequency}")


@dataclass(frozen=True)
class ScheduleLine:
    """Computed repayment schedule line in integer paise."""

    instalment_no: int
    due_date: str
    principal_due_paise: int
    interest_due_paise: int


def generate_repayment_schedule(
    principal_paise: int,
    annual_interest_bps: int,
    tenure_instalments: int,
    interest_method: str,
    repayment_frequency: str,
    disbursement_date: date,
) -> list[ScheduleLine]:
    """
    Generate a deterministic repayment schedule in whole paise.

    Supports both FLAT_RATE and REDUCING_BALANCE schedules.
    Uses ROUND_HALF_UP for all intermediate rounding and reconciles any
    sub-paisa remainder into the final instalment so SUM(principal_due) equals
    the sanctioned principal exactly.
    """
    if principal_paise <= 0:
        raise ValueError("principal_paise must be positive")
    if tenure_instalments <= 0:
        raise ValueError("tenure_instalments must be positive")
    if annual_interest_bps < 0:
        raise ValueError("annual_interest_bps cannot be negative")

    periods_per_year = 52 if repayment_frequency == "WEEKLY" else 12
    lines: list[ScheduleLine] = []

    if interest_method == "FLAT_RATE":
        total_interest = round_half_up(
            Decimal(principal_paise)
            * Decimal(annual_interest_bps)
            * Decimal(tenure_instalments)
            / Decimal(10000 * periods_per_year)
        )
        base_principal = principal_paise // tenure_instalments
        base_interest = total_interest // tenure_instalments

        principal_sum = 0
        interest_sum = 0
        for idx in range(1, tenure_instalments + 1):
            if idx < tenure_instalments:
                p_due = base_principal
                i_due = base_interest
            else:
                p_due = principal_paise - principal_sum
                i_due = total_interest - interest_sum
            principal_sum += p_due
            interest_sum += i_due
            due_dt = compute_due_date(disbursement_date, repayment_frequency, idx)
            lines.append(
                ScheduleLine(
                    instalment_no=idx,
                    due_date=due_dt.isoformat(),
                    principal_due_paise=p_due,
                    interest_due_paise=i_due,
                )
            )
        return lines

    if interest_method == "REDUCING_BALANCE":
        if annual_interest_bps == 0:
            base_principal = principal_paise // tenure_instalments
            principal_sum = 0
            for idx in range(1, tenure_instalments + 1):
                p_due = base_principal if idx < tenure_instalments else (principal_paise - principal_sum)
                principal_sum += p_due
                due_dt = compute_due_date(disbursement_date, repayment_frequency, idx)
                lines.append(
                    ScheduleLine(
                        instalment_no=idx,
                        due_date=due_dt.isoformat(),
                        principal_due_paise=p_due,
                        interest_due_paise=0,
                    )
                )
            return lines

        rate = Decimal(annual_interest_bps) / Decimal(10000 * periods_per_year)
        factor = (Decimal(1) + rate) ** tenure_instalments
        emi_paise = round_half_up(Decimal(principal_paise) * rate * factor / (factor - Decimal(1)))

        remaining_principal = principal_paise
        for idx in range(1, tenure_instalments + 1):
            i_due = round_half_up(Decimal(remaining_principal) * rate)
            if idx == tenure_instalments:
                p_due = remaining_principal
            else:
                p_due = max(0, min(remaining_principal, emi_paise - i_due))
            remaining_principal -= p_due
            due_dt = compute_due_date(disbursement_date, repayment_frequency, idx)
            lines.append(
                ScheduleLine(
                    instalment_no=idx,
                    due_date=due_dt.isoformat(),
                    principal_due_paise=p_due,
                    interest_due_paise=i_due,
                )
            )
        return lines

    raise ValueError(f"Unsupported interest_method: {interest_method}")


def compute_daily_penalty_paise(unpaid_principal_paise: int, penalty_rate_bps: int) -> int:
    """Compute one day's overdue penalty in integer paise using ROUND_HALF_UP."""
    if unpaid_principal_paise <= 0 or penalty_rate_bps <= 0:
        return 0
    return round_half_up(
        Decimal(unpaid_principal_paise) * Decimal(penalty_rate_bps) / Decimal(10000 * 365)
    )
