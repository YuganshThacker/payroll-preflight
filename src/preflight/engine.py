"""The preflight audit: every line of a payroll register, checked before payday.

Each check is a fixed rule with an exact reason. Severity decides what happens:
HOLD (don't pay until fixed or approved), VERIFY (confirm with the employee
first) and WARN (pay, but the structure needs attention).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from . import statutory as st
from .inputs import Extractor, InputsOutcome, NoInputs, Roster, _norm, read_inputs
from .model import COMPONENTS, Dataset, Employee, Flag, LineResult, PayLine, SalaryRecord

IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
ACCOUNT = re.compile(r"^\d{9,18}$")

# Findings where the money would go to the wrong place, not just the wrong amount.
DESTINATION = {"ghost_employee", "duplicate_line", "exited_still_paid", "not_yet_joined",
               "account_mismatch", "shared_account", "invalid_ifsc", "invalid_account",
               "name_mismatch", "bank_recently_changed"}


def inr(n: int) -> str:
    """Indian digit grouping: 1234567 -> ₹12,34,567."""
    sign, s = ("-" if n < 0 else ""), str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return f"{sign}₹{s}"


def mask(account: str) -> str:
    return "…" + account[-4:] if len(account) >= 4 else account


def salary_in_force(records: list[SalaryRecord], on: date) -> SalaryRecord | None:
    current = None
    for rec in records:
        if rec.effective_from <= on:
            current = rec
    return current


def esi_is_covered(records: list[SalaryRecord], emp: Employee, month: date) -> bool:
    period_start, _ = st.contribution_period(month)
    rec = salary_in_force(records, max(period_start, emp.doj))
    return rec is not None and st.esi_covered(rec.total)


def tds_projection(month: date, emp: Employee, line_gross: int, history: list[PayLine],
                   future_monthly_fixed: int) -> tuple[int, int, int]:
    """(projected annual gross, TDS deducted so far, months left including this one).

    Income so far comes from the final paid registers; the future assumes the
    current salary continues to March, unless the employee leaves this month.
    """
    ytd_gross = sum(h.gross for h in history)
    ytd_tds = sum(h.tds for h in history)
    leaving = emp.dol is not None and emp.dol <= st.month_end(month)
    months_after = 0 if leaving else st.months_left_in_fy(month) - 1
    projected = ytd_gross + line_gross + months_after * future_monthly_fixed
    return projected, ytd_tds, months_after + 1


def expected_tds(month: date, emp: Employee, line_gross: int, history: list[PayLine],
                 future_monthly_fixed: int, rules: st.TaxRules = st.FY_2026_27) -> int | None:
    """Tax still due this year, spread over the months left (new regime)."""
    projected, ytd_tds, months_left = tds_projection(month, emp, line_gross, history,
                                                     future_monthly_fixed)
    return st.monthly_tds(projected, ytd_tds, months_left, rules)


def prorated(rec: SalaryRecord, paid_days: int, month: date) -> dict[str, int]:
    d = st.days_in_month(month)
    return {c: st.rupees(Decimal(getattr(rec, c) * paid_days) / d) for c in COMPONENTS}


@dataclass
class AuditResult:
    month: date
    company_name: str
    extractor: str
    results: list[LineResult]
    inputs: InputsOutcome | None
    run_notes: list[str] = field(default_factory=list)

    def by_decision(self, decision: str) -> list[LineResult]:
        return [r for r in self.results if r.decision == decision]

    @property
    def total_net(self) -> int:
        return sum(r.line.net for r in self.results)

    def warnings(self) -> list[LineResult]:
        return [r for r in self.results if any(f.severity == "WARN" for f in r.flags)]


def audit(ds: Dataset, month: date, extractor: Extractor | None = None) -> AuditResult:
    extractor = extractor or NoInputs()
    cfg = ds.company
    lines = ds.register(month)
    lop = ds.attendance(month)
    m_start, m_end = st.month_start(month), st.month_end(month)
    days = st.days_in_month(month)

    history: dict[str, list[PayLine]] = {}
    for _, paid in ds.paid_history(month):
        for h in paid:
            history.setdefault(h.emp_id, []).append(h)

    inputs: InputsOutcome | None = None
    if not isinstance(extractor, NoInputs):
        inputs = read_inputs(ds.inputs_text(month), extractor, Roster(ds.employees),
                             cfg.approvers, month)

    owners: dict[str, list[PayLine]] = {}
    for line in lines:
        owners.setdefault(line.bank_account, []).append(line)

    def recently_changed(emp: Employee | None) -> bool:
        if emp is None:
            return False
        changed = ds.bank_on(emp, m_end)[2]
        return bool(changed and 0 <= (m_end - changed).days <= cfg.bank_change_window_days)

    seen: dict[str, int] = {}
    results: list[LineResult] = []
    for line in lines:
        res = LineResult(line)
        results.append(res)
        flags = res.flags
        emp = ds.employees.get(line.emp_id)

        # --- who is being paid -------------------------------------------
        if line.emp_id in seen:
            flags.append(Flag("duplicate_line", "HOLD",
                              f"Paid twice: row {seen[line.emp_id]} already pays {line.name} "
                              f"({line.emp_id}) this month.", line.net))
            continue
        seen[line.emp_id] = line.row
        if emp is None:
            flags.append(Flag("ghost_employee", "HOLD",
                              f"{line.emp_id} ({line.name}) is not in the HR records. "
                              f"{inr(line.net)} would go to account {mask(line.bank_account)}.",
                              line.net))
            continue
        if _norm(line.name) != _norm(emp.name):
            flags.append(Flag("name_mismatch", "HOLD",
                              f"Name on the payroll ({line.name}) differs from HR ({emp.name}).",
                              line.net))
        if emp.dol and emp.dol < m_start:
            flags.append(Flag("exited_still_paid", "HOLD",
                              f"Left on {emp.dol:%d %b %Y} but is still in this run "
                              f"({inr(line.net)}).", line.net))
            continue
        if emp.doj > m_end:
            flags.append(Flag("not_yet_joined", "HOLD",
                              f"Joins on {emp.doj:%d %b %Y}, after this run.", line.net))
            continue

        # --- where the money goes ----------------------------------------
        if not IFSC.match(line.ifsc):
            flags.append(Flag("invalid_ifsc", "HOLD",
                              f"IFSC '{line.ifsc}' is not a valid code (4 letters, a 0, "
                              f"then 6 letters or digits); the transfer would fail.", line.net))
        if not ACCOUNT.match(line.bank_account):
            flags.append(Flag("invalid_account", "HOLD",
                              f"Account number '{line.bank_account}' is not 9-18 digits.",
                              line.net))
        hr_account, _, changed = ds.bank_on(emp, m_end)
        if line.bank_account != hr_account:
            flags.append(Flag("account_mismatch", "HOLD",
                              f"Pays account {mask(line.bank_account)}, but HR has "
                              f"{mask(hr_account)} for {emp.name}.", line.net))
        sharing = owners.get(line.bank_account, [])
        if len({s.emp_id for s in sharing}) > 1:
            def suspicious(other: PayLine) -> bool:
                e = ds.employees.get(other.emp_id)
                return (e is None or other.bank_account != ds.bank_on(e, m_end)[0]
                        or recently_changed(e))

            flagged = [s for s in sharing if suspicious(s)] or sharing
            if line in flagged:
                others = sorted({s.name for s in sharing if s.emp_id != line.emp_id})
                flags.append(Flag("shared_account", "HOLD",
                                  f"Account {mask(line.bank_account)} also receives salary for "
                                  f"{', '.join(others)}.", line.net))
        if recently_changed(emp) and line.bank_account == hr_account and changed:
            flags.append(Flag("bank_recently_changed", "VERIFY",
                              f"Bank details changed on {changed:%d %b}, "
                              f"{(m_end - changed).days} days before payday. Confirm with "
                              f"the employee on a known number before paying.", line.net))

        # --- how much: fixed pay -----------------------------------------
        start = max(emp.doj, m_start)
        end = min(emp.dol, m_end) if emp.dol else m_end
        unpaid = lop.get(emp.emp_id, 0)
        expected_days = (end - start).days + 1 - unpaid
        records = ds.salary.get(emp.emp_id, [])
        rec = salary_in_force(records, start)
        if rec is None:
            flags.append(Flag("no_salary_record", "HOLD",
                              "No salary record in force for this month.", line.net))
            continue
        expected = prorated(rec, expected_days, month)
        expected_fixed = sum(expected.values())
        if line.paid_days != expected_days:
            why = []
            if unpaid:
                why.append(f"{unpaid} day{'s' if unpaid > 1 else ''} unpaid leave")
            if start > m_start:
                why.append(f"joined {start:%d %b}")
            if end < m_end:
                why.append(f"leaves {end:%d %b}")
            detail = f" ({', '.join(why)})" if why else ""
            flags.append(Flag("paid_days_mismatch", "HOLD",
                              f"Paid for {line.paid_days} of {days} days; attendance and HR "
                              f"dates give {expected_days}{detail}. Fixed pay "
                              f"{inr(line.fixed)} should be {inr(expected_fixed)}.",
                              abs(line.fixed - expected_fixed)))
        elif any(abs(getattr(line, c) - expected[c]) > 1 for c in COMPONENTS):
            flags.append(Flag("fixed_pay_mismatch", "HOLD",
                              f"Fixed pay {inr(line.fixed)} does not match the salary record "
                              f"in force from {rec.effective_from:%d %b %Y}: "
                              f"{inr(expected_fixed)} for {expected_days} days.",
                              abs(line.fixed - expected_fixed)))

        # --- how much: one-time pay ----------------------------------------
        if inputs is None:
            if line.one_time:
                flags.append(Flag("one_time_unchecked", "HOLD",
                                  f"{inr(line.one_time)} one-time payment: inputs were not "
                                  f"read, so the approval needs checking by hand.",
                                  line.one_time))
        else:
            approved = inputs.approved.get(emp.emp_id, 0)
            if line.one_time != approved:
                cite = inputs.citation(emp.emp_id)
                source = f" Approval: {cite}" + ("" if cite.endswith("\u201d") else ".") \
                    if cite else ""
                refused = " ".join(inputs.refused.get(emp.emp_id, []))
                if approved == 0:
                    flags.append(Flag("one_time_unapproved", "HOLD",
                                      f"{inr(line.one_time)} one-time payment has no approval "
                                      f"from an approver in this month's inputs."
                                      + (f" {refused}" if refused else ""), line.one_time))
                elif line.one_time == 0:
                    flags.append(Flag("one_time_missing", "HOLD",
                                      f"{inr(approved)} was approved for this month but is not "
                                      f"in the run.{source}", approved))
                else:
                    flags.append(Flag("one_time_mismatch", "HOLD",
                                      f"Approved {inr(approved)}, but the payroll pays "
                                      f"{inr(line.one_time)}.{source}",
                                      abs(line.one_time - approved)))

        # --- statutory deductions, on the earnings as reported -------------
        ceiling = st.pf_ceiling_for_month(month)
        if ceiling is None:
            flags.append(Flag("pf_ceiling_changed", "VERIFY",
                              "The PF wage ceiling changed during this month; check PF by hand."))
        else:
            exp_pf = st.pf_employee(line.basic, line.da, line.fixed, ceiling,
                                    use_code_wages=cfg.use_code_wages,
                                    restrict_to_ceiling=cfg.restrict_pf_to_ceiling)
            if abs(line.pf - exp_pf) > 1:
                flags.append(Flag("pf_mismatch", "HOLD",
                                  _pf_reason(line, exp_pf, ceiling, cfg.use_code_wages),
                                  abs(line.pf - exp_pf)))

        covered = esi_is_covered(records, emp, month)
        exp_esi = st.esi_employee(line.fixed) if covered else 0
        if abs(line.esi - exp_esi) > 1:
            period_start, period_end = st.contribution_period(month)
            if covered and line.esi == 0:
                why = (f"ESI not deducted. Pay was within ₹21,000 when the contribution period "
                       f"began, so ESI continues until {period_end:%d %b %Y} even after a "
                       f"raise. Due: {inr(exp_esi)}.")
            elif not covered and line.esi:
                why = (f"ESI of {inr(line.esi)} deducted, but pay was above ₹21,000 when the "
                       f"contribution period began on {period_start:%d %b %Y}, so this "
                       f"employee is not covered.")
            else:
                why = f"ESI {inr(line.esi)} should be {inr(exp_esi)} (0.75% of fixed pay)."
            flags.append(Flag("esi_mismatch", "HOLD", why, abs(line.esi - exp_esi)))

        exp_pt = st.professional_tax(emp.state, emp.gender, line.gross, month)
        if line.pt != exp_pt:
            flags.append(Flag("pt_mismatch", "HOLD",
                              f"Professional tax {inr(line.pt)} should be {inr(exp_pt)} "
                              f"({emp.state}, {'woman' if emp.gender == 'F' else 'man'}, "
                              f"gross {inr(line.gross)}).", abs(line.pt - exp_pt)))

        future = salary_in_force(records, m_end) or rec
        exp_tds = expected_tds(month, emp, line.gross, history.get(emp.emp_id, []), future.total)
        if exp_tds is None:
            flags.append(Flag("tds_manual", "VERIFY",
                              "Income is above ₹50 lakh; surcharge applies. Check TDS by hand."))
        elif abs(line.tds - exp_tds) > cfg.tds_tolerance:
            flags.append(Flag("tds_mismatch", "HOLD",
                              _tds_reason(month, emp, line, exp_tds, history.get(emp.emp_id, []),
                                          future.total),
                              abs(line.tds - exp_tds)))

        # --- the arithmetic itself ----------------------------------------
        if abs(line.gross - line.deductions - line.net) > 1:
            flags.append(Flag("net_mismatch", "HOLD",
                              f"Net pay {inr(line.net)} does not equal gross {inr(line.gross)} "
                              f"minus deductions {inr(line.deductions)} "
                              f"(= {inr(line.gross - line.deductions)}).",
                              abs(line.net - (line.gross - line.deductions))))

        # --- structure (pay, but tell finance) ------------------------------
        if future and not st.meets_wage_rule(future.basic, future.da, future.total):
            flags.append(Flag("wage_rule_structure", "WARN",
                              f"Basic + DA is {100 * (future.basic + future.da) // future.total}%"
                              f" of fixed pay; the labour codes count wages as at least 50%, "
                              f"which raises the PF and gratuity base."))

    for r in results:
        money = [f for f in r.flags if f.severity in ("HOLD", "VERIFY")]
        if any(f.code in DESTINATION for f in money):
            r.at_risk = r.line.net
        else:
            r.at_risk = min(r.line.net, sum(f.amount for f in money)) if money else 0

    notes = list(inputs.notes) if inputs else []
    if inputs:
        in_run = {line.emp_id for line in lines}
        for emp_id, amount in sorted(inputs.approved.items()):
            if emp_id not in in_run:
                notes.append(f"Approved {inr(amount)} for {emp_id}, who is not in this run.")
    return AuditResult(month=month, company_name=cfg.name, extractor=extractor.name,
                       results=results, inputs=inputs, run_notes=notes)


def _pf_reason(line: PayLine, expected: int, ceiling: int, code_wages: bool) -> str:
    old = st.pf_employee(line.basic, line.da, line.fixed, 15_000, use_code_wages=code_wages)
    basic_only = st.pf_employee(line.basic, line.da, line.fixed, ceiling, use_code_wages=False)
    wages = min(st.code_wages(line.basic, line.da, line.fixed) if code_wages
                else line.basic + line.da, ceiling)
    if ceiling != 15_000 and line.pf == old and old != expected:
        return (f"PF {inr(line.pf)} is capped at the old ₹15,000 wage ceiling. The ceiling "
                f"is ₹25,000 from 17 Sep 2026, so PF is {inr(expected)}.")
    if code_wages and line.pf == basic_only and basic_only != expected:
        return (f"PF {inr(line.pf)} is on basic pay alone. Under the labour codes, wages are "
                f"at least half of fixed pay ({inr(wages)}), so PF is {inr(expected)}.")
    return f"PF {inr(line.pf)} should be {inr(expected)} (12% of {inr(wages)})."


def _tds_reason(month: date, emp: Employee, line: PayLine, expected: int,
                history: list[PayLine], future_fixed: int) -> str:
    if line.tds == 0:
        return f"No TDS deducted; {inr(expected)} is due this month under the new regime."
    projected, ytd_tds, months_left = tds_projection(month, emp, line.gross, history,
                                                     future_fixed)
    old = st.monthly_tds(projected, ytd_tds, months_left, st.FY_2024_25)
    if old is not None and abs(line.tds - old) <= 1:
        return (f"TDS {inr(line.tds)} matches FY 2024-25 slabs. Under FY 2026-27 slabs "
                f"(nil up to ₹12 lakh taxable) it is {inr(expected)}.")
    return (f"TDS {inr(line.tds)} should be {inr(expected)} (projected income "
            f"{inr(projected)}, {inr(ytd_tds)} already deducted this year).")
