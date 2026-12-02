"""Indian statutory payroll rules for FY 2026-27, as fixed code.

The AI never computes anything in this file. Every figure carries the rule it
comes from and the date it took effect; docs/RULES.md lists the sources.

All functions take and return whole rupees for one payroll month.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal


def rupees(value: Decimal) -> int:
    """Round to the nearest rupee, halves up (the usual payroll convention)."""
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def month_start(d: date) -> date:
    return d.replace(day=1)


def month_end(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def days_in_month(d: date) -> int:
    return calendar.monthrange(d.year, d.month)[1]


# --------------------------------------------------------------------------
# Wages under the labour codes (in force from 21 Nov 2025)
# --------------------------------------------------------------------------

def code_wages(basic: int, da: int, total_fixed: int) -> int:
    """Wages for PF under the Code on Social Security, 2020, s.2(88).

    Basic pay plus DA, and if the excluded allowances are more than half of
    total pay, the excess is added back. That makes wages at least 50% of
    total fixed pay. One-time payments are left out (see docs/RULES.md).
    """
    return max(basic + da, rupees(Decimal(total_fixed) / 2))


def meets_wage_rule(basic: int, da: int, total_fixed: int) -> bool:
    """True when basic + DA is already at least half of total fixed pay."""
    return 2 * (basic + da) >= total_fixed


# --------------------------------------------------------------------------
# Provident Fund (employee share)
# --------------------------------------------------------------------------

PF_RATE = Decimal("0.12")
# (effective from, monthly wage ceiling). The ₹25,000 ceiling is S.O. 5109(E)
# dated 17 Sep 2026; the ₹15,000 ceiling applied from 1 Sep 2014.
PF_CEILINGS: tuple[tuple[date, int], ...] = (
    (date(2014, 9, 1), 15_000),
    (date(2026, 9, 17), 25_000),
)


def pf_ceiling_on(d: date) -> int:
    ceiling = PF_CEILINGS[0][1]
    for effective, value in PF_CEILINGS:
        if d >= effective:
            ceiling = value
    return ceiling


def pf_ceiling_for_month(month: date) -> int | None:
    """The ceiling for a whole payroll month, or None if it changed mid-month."""
    first, last = pf_ceiling_on(month_start(month)), pf_ceiling_on(month_end(month))
    return first if first == last else None


def pf_employee(
    basic: int,
    da: int,
    total_fixed: int,
    ceiling: int,
    *,
    use_code_wages: bool = True,
    restrict_to_ceiling: bool = True,
) -> int:
    """Employee PF for the month, on the wages actually earned that month."""
    base = code_wages(basic, da, total_fixed) if use_code_wages else basic + da
    if restrict_to_ceiling:
        base = min(base, ceiling)
    return rupees(Decimal(base) * PF_RATE)


# --------------------------------------------------------------------------
# ESI (employee share)
# --------------------------------------------------------------------------

ESI_WAGE_LIMIT = 21_000
ESI_EMPLOYEE_RATE = Decimal("0.0075")


def contribution_period(month: date) -> tuple[date, date]:
    """ESI contribution periods run 1 Apr - 30 Sep and 1 Oct - 31 Mar."""
    if 4 <= month.month <= 9:
        return date(month.year, 4, 1), date(month.year, 9, 30)
    start_year = month.year if month.month >= 10 else month.year - 1
    return date(start_year, 10, 1), date(start_year + 1, 3, 31)


def esi_covered(monthly_gross_at_period_start: int) -> bool:
    """Coverage is fixed at the start of the period (or on joining).

    An employee who crosses ₹21,000 mid-period stays covered, and keeps
    contributing, until the period ends.
    """
    return monthly_gross_at_period_start <= ESI_WAGE_LIMIT


def esi_employee(gross_earned: int) -> int:
    """0.75% of wages earned, rounded up to the next rupee."""
    return int((Decimal(gross_earned) * ESI_EMPLOYEE_RATE).quantize(
        Decimal("1"), rounding=ROUND_CEILING))


# --------------------------------------------------------------------------
# Professional tax (state slabs, monthly)
# --------------------------------------------------------------------------

PT_STATES = ("MH", "KA", "TS", "DL")


def professional_tax(state: str, gender: str, gross: int, month: date) -> int:
    """Monthly professional tax for the four states this tool supports.

    MH: men nil up to ₹7,500, ₹175 up to ₹10,000, then ₹200; women nil up to
        ₹25,000, then ₹200; ₹300 in February in both top bands.
    KA: nil below ₹25,000, then ₹200 (₹300 in February).
    TS: nil up to ₹15,000, ₹150 up to ₹20,000, then ₹200.
    DL: no professional tax.
    """
    february = month.month == 2
    if state == "MH":
        if gender == "F":
            return 0 if gross <= 25_000 else (300 if february else 200)
        if gross <= 7_500:
            return 0
        if gross <= 10_000:
            return 175
        return 300 if february else 200
    if state == "KA":
        return 0 if gross < 25_000 else (300 if february else 200)
    if state == "TS":
        if gross <= 15_000:
            return 0
        return 150 if gross <= 20_000 else 200
    if state == "DL":
        return 0
    raise ValueError(f"professional tax for state {state!r} is not supported")


# --------------------------------------------------------------------------
# Income tax deducted at source on salary (new regime)
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class TaxRules:
    label: str
    slabs: tuple[tuple[int, Decimal], ...]  # (upper limit of band, rate); last band open
    standard_deduction: int
    rebate_limit: int  # taxable income up to this pays no tax (s.87A)
    cess: Decimal = Decimal("0.04")
    surcharge_from: int = 5_000_000  # above this, out of scope: manual review


FY_2026_27 = TaxRules(
    label="FY 2026-27 new regime",
    slabs=(
        (400_000, Decimal("0")),
        (800_000, Decimal("0.05")),
        (1_200_000, Decimal("0.10")),
        (1_600_000, Decimal("0.15")),
        (2_000_000, Decimal("0.20")),
        (2_400_000, Decimal("0.25")),
        (10**12, Decimal("0.30")),
    ),
    standard_deduction=75_000,
    rebate_limit=1_200_000,
)

# Kept only to explain a common mistake: a payroll still on last-but-one
# year's slabs. The engine never uses it to decide what is correct.
FY_2024_25 = TaxRules(
    label="FY 2024-25 new regime",
    slabs=(
        (300_000, Decimal("0")),
        (700_000, Decimal("0.05")),
        (1_000_000, Decimal("0.10")),
        (1_200_000, Decimal("0.15")),
        (1_500_000, Decimal("0.20")),
        (10**12, Decimal("0.30")),
    ),
    standard_deduction=75_000,
    rebate_limit=700_000,
)


def slab_tax(taxable: int, rules: TaxRules) -> Decimal:
    tax, lower = Decimal(0), 0
    for upper, rate in rules.slabs:
        if taxable > lower:
            tax += Decimal(min(taxable, upper) - lower) * rate
        lower = upper
    return tax


def annual_tax(gross_annual: int, rules: TaxRules = FY_2026_27) -> int | None:
    """Annual tax on salary income, cess included. None above the surcharge line."""
    taxable = max(0, gross_annual - rules.standard_deduction)
    if taxable > rules.surcharge_from:
        return None
    if taxable <= rules.rebate_limit:
        return 0
    tax = slab_tax(taxable, rules)
    # Marginal relief: tax may not exceed the income above the rebate limit.
    tax = min(tax, Decimal(taxable - rules.rebate_limit))
    return rupees(tax * (1 + rules.cess))


def monthly_tds(
    projected_annual_gross: int,
    tds_deducted_so_far: int,
    months_left_including_this: int,
    rules: TaxRules = FY_2026_27,
) -> int | None:
    """This month's TDS: tax still due, spread over the months left in the year."""
    tax = annual_tax(projected_annual_gross, rules)
    if tax is None:
        return None
    return max(0, rupees(Decimal(tax - tds_deducted_so_far) / months_left_including_this))


def fy_start(month: date) -> date:
    return date(month.year if month.month >= 4 else month.year - 1, 4, 1)


def months_left_in_fy(month: date) -> int:
    """Months from this one to March, inclusive."""
    return (3 - month.month) % 12 + 1
