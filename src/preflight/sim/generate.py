"""Northwind Labs (fictional): a ~500-person company, FY 2026-27.

Builds the HR master, salary and bank history, attendance, final paid
registers for April-November, and draft registers for the October, November
and December runs with known errors planted in them. Every planted error is
written to truth/<month>.json with its exact rupee impact, so the audit can be
scored.

What "correct" means here comes from the same statutory module the engine
uses; tests/test_statutory.py pins that module to hand-worked examples. The
simulation tests that the checks fire on the right lines and stay quiet on
legitimate look-alikes (unpaid leave, joiners, leavers, mid-period raises,
bank changes, corrected and deferred bonuses), not that the law is right.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta
from pathlib import Path

from .. import statutory as st
from ..engine import expected_tds, prorated, salary_in_force, tds_projection
from ..model import (
    BankRecord,
    Company,
    Employee,
    PayLine,
    SalaryRecord,
    month_key,
    save_attendance,
    save_bank_history,
    save_company,
    save_employees,
    save_register,
    save_salary,
)
from . import notes as nt

FY_MONTHS = [date(2026, m, 1) for m in range(4, 13)]
AUDITED = [date(2026, 10, 1), date(2026, 11, 1), date(2026, 12, 1)]
APPROVERS = [("Meera Iyer", "meera.iyer@northwind.example"),
             ("Arvind Rao", "arvind.rao@northwind.example"),
             ("Kiran Shah", "kiran.shah@northwind.example")]

FIRST_M = ["Aarav", "Rohan", "Arjun", "Vikram", "Sanjay", "Rahul", "Karan", "Imran", "Aditya",
           "Nikhil", "Siddharth", "Varun", "Manish", "Harsh", "Yash", "Kunal", "Pranav",
           "Abhishek", "Deepak", "Gaurav", "Ritesh", "Anil", "Suresh", "Ravi", "Tarun", "Mohit",
           "Akash", "Vivek", "Ajay", "Naveen", "Farhan", "Jatin", "Omkar", "Tejas", "Chirag",
           "Dhruv", "Ishaan", "Kabir", "Parth", "Samir"]
FIRST_F = ["Neha", "Priya", "Kavya", "Ananya", "Isha", "Pooja", "Deepa", "Asha", "Meghna",
           "Riya", "Sneha", "Divya", "Shruti", "Tanvi", "Aditi", "Nidhi", "Swati", "Pallavi",
           "Bhavna", "Komal", "Rashmi", "Sakshi", "Aisha", "Farah", "Juhi", "Lavanya", "Mitali",
           "Naina", "Radhika", "Trisha", "Vaishnavi", "Zoya", "Gauri", "Ishita", "Madhuri"]
LAST = ["Sharma", "Verma", "Gupta", "Mehta", "Iyer", "Nair", "Reddy", "Rao", "Kulkarni",
        "Joshi", "Desai", "Patel", "Shah", "Khan", "Singh", "Chopra", "Kapoor", "Malhotra",
        "Bose", "Banerjee", "Chatterjee", "Das", "Pillai", "Menon", "Naidu", "Jain", "Agarwal",
        "Bhat", "Hegde", "Shetty", "Kamath", "Pandey", "Mishra", "Tiwari", "Saxena", "Sinha",
        "Thakur", "Chauhan", "Gill", "Sethi", "Bajaj", "Ghosh", "Dutta", "Kaur", "Fernandes",
        "D'Souza", "Qureshi", "Ansari", "Sheikh", "Varghese"]
BANKS = ["HDFC", "ICIC", "SBIN", "UTIB", "KKBK", "YESB", "IDFB", "INDB"]
STATES = ["MH"] * 35 + ["KA"] * 35 + ["TS"] * 15 + ["DL"] * 15


@dataclass
class Truth:
    month: str
    emp_id: str
    code: str
    impact: int
    impact_kind: str  # overpaid | underpaid | statutory | misdirected | failed
    note: str
    row: int = 0


def round100(x: float) -> int:
    return round(x / 100.0) * 100


class Simulation:
    def __init__(self, seed: int = 2026, n_start: int = 485):
        self.rng = random.Random(seed)
        self.seed = seed
        self.n_start = n_start
        self.employees: dict[str, Employee] = {}
        self.salary: dict[str, list[SalaryRecord]] = {}
        self.banks: dict[str, list[BankRecord]] = {}
        self.profile: dict[str, tuple[bool, float, bool]] = {}  # legacy, basic pct, has DA
        self.paid: dict[date, list[PayLine]] = {}
        self.lop: dict[date, dict[str, int]] = {}
        self.used_names: set[str] = set()
        self.used_accounts: set[str] = set()
        self.bank_movers: dict[date, set[str]] = {}
        self._history: dict[date, dict[str, list[PayLine]]] = {}

    # ------------------------------------------------------------------ people
    def _name(self, gender: str) -> str:
        first = FIRST_F if gender == "F" else FIRST_M
        while True:
            name = f"{self.rng.choice(first)} {self.rng.choice(LAST)}"
            if name not in self.used_names:
                self.used_names.add(name)
                return name

    def _account(self) -> tuple[str, str]:
        while True:
            acct = str(self.rng.randint(10**11, 10**14 - 1))
            if acct not in self.used_accounts:
                self.used_accounts.add(acct)
                bank = self.rng.choice(BANKS)
                return acct, f"{bank}0{self.rng.randint(0, 999999):06d}"

    def _structure(self, emp_id: str, effective: date, gross: int) -> SalaryRecord:
        legacy, pct, has_da = self.profile[emp_id]
        # Compliant structures are at least half basic: round up, never just under 50%.
        basic = round100(gross * pct) if legacy else -(-gross // 200) * 100
        da = round100(gross * 0.05) if has_da else 0
        hra = round100(basic * 0.5)
        conveyance = 1_600 if legacy and gross > 25_000 else 0
        special = gross - basic - da - hra - conveyance
        assert special >= 0, (emp_id, gross)
        return SalaryRecord(emp_id, effective, basic, da, hra, conveyance, special)

    def _gross(self) -> int:
        r = self.rng.random()
        if r < 0.12:
            return round100(self.rng.uniform(13_000, 20_500))
        if r < 0.37:
            return round100(self.rng.uniform(22_000, 45_000))
        if r < 0.72:
            return round100(self.rng.uniform(45_000, 120_000))
        if r < 0.95:
            return round100(self.rng.uniform(120_000, 250_000))
        return round100(self.rng.uniform(250_000, 340_000))

    def build_people(self) -> None:
        rng = self.rng
        joiner_dates = ([date(2026, m, rng.randint(1, 20)) for m in range(4, 10)
                         for _ in range(3)]
                        + [date(2026, m, rng.randint(1, 20)) for m in (10, 11, 12)
                           for _ in range(7)])
        total = self.n_start + len(joiner_dates)
        for i in range(total):
            emp_id = f"EMP{i + 1:04d}"
            gender = "F" if rng.random() < 0.42 else "M"
            if i < self.n_start:
                doj = date(2019, 1, 1) + timedelta(days=rng.randint(0, 2_640))
            else:
                doj = joiner_dates[i - self.n_start]
            legacy = rng.random() < 0.28
            self.profile[emp_id] = (legacy, rng.choice([0.35, 0.40, 0.45]) if legacy else 0.5,
                                    rng.random() < 0.10)
            acct, ifsc = self._account()
            self.employees[emp_id] = Employee(emp_id, self._name(gender), gender,
                                              rng.choice(STATES), doj, None, acct, ifsc, None)
            self.banks[emp_id] = [BankRecord(emp_id, acct, ifsc, doj)]
            start = max(doj, date(2026, 4, 1))
            self.salary[emp_id] = [self._structure(emp_id, start, self._gross())]

        existing = [e for e in self.employees if self.employees[e].doj < date(2026, 4, 1)]
        rng.shuffle(existing)
        # Leavers: some earlier in the year, some in each audited month.
        early, late = existing[:10], existing[10:34]
        for emp_id in early:
            self._leave(emp_id, date(2026, rng.randint(5, 9), rng.randint(3, 28)))
        for k, emp_id in enumerate(late):
            self._leave(emp_id, date(2026, 10 + k % 3, rng.randint(5, 28)))
        staying = existing[34:]

        # Raises that cross the ESI limit: mid-period ones keep ESI; a July one does not.
        esi_band = [e for e in staying if 17_500 <= self.salary[e][0].total <= 21_000]
        for k, emp_id in enumerate(esi_band[:11]):
            effective = date(2026, 7, 1) if k < 3 else date(2026, 11 if k < 7 else 12, 1)
            self._raise(emp_id, effective, round100(rng.uniform(21_500, 24_500)))
        # Ordinary promotions through the year.
        others = [e for e in staying if e not in esi_band[:11]]
        for emp_id in rng.sample(others, k=int(len(others) * 0.08)):
            effective = date(2026, rng.randint(7, 12), 1)
            self._raise(emp_id, effective, round100(self.salary[emp_id][-1].total
                                                    * rng.uniform(1.10, 1.25)))
        # Bank changes: a few long ago, four in each audited month (these need a call).
        movers = rng.sample([e for e in staying if e not in esi_band[:11]], k=20)
        for k, emp_id in enumerate(movers):
            when = (date(2026, rng.randint(6, 9), rng.randint(1, 25)) if k < 8
                    else date(2026, 10 + (k - 8) % 3, rng.randint(1, 25)))
            acct, ifsc = self._account()
            self.banks[emp_id].append(BankRecord(emp_id, acct, ifsc, when))
        self.bank_movers: dict[date, set[str]] = {}
        for emp_id in movers:
            for rec in self.banks[emp_id][1:]:
                self.bank_movers.setdefault(rec.effective_from.replace(day=1), set()).add(emp_id)

    def _leave(self, emp_id: str, dol: date) -> None:
        self.employees[emp_id] = replace(self.employees[emp_id], dol=dol)

    def _raise(self, emp_id: str, effective: date, gross: int) -> None:
        self.salary[emp_id].append(self._structure(emp_id, effective, gross))

    # ------------------------------------------------------------------ pay
    def active(self, month: date) -> list[Employee]:
        m_start, m_end = st.month_start(month), st.month_end(month)
        return [e for e in self.employees.values()
                if e.doj <= m_end and (e.dol is None or e.dol >= m_start)]

    def employed_days(self, emp: Employee, month: date) -> int:
        start = max(emp.doj, st.month_start(month))
        end = min(emp.dol, st.month_end(month)) if emp.dol else st.month_end(month)
        return (end - start).days + 1

    def bank_on(self, emp_id: str, on: date) -> BankRecord:
        current = self.banks[emp_id][0]
        for rec in self.banks[emp_id]:
            if rec.effective_from <= on:
                current = rec
        return current

    def history(self, emp_id: str, month: date) -> list[PayLine]:
        """Final paid lines before this month (months are built in order, then frozen)."""
        if month not in self._history:
            index: dict[str, list[PayLine]] = {}
            for m in sorted(self.paid):
                if m < month:
                    for line in self.paid[m]:
                        index.setdefault(line.emp_id, []).append(line)
            self._history[month] = index
        return self._history[month].get(emp_id, [])

    def line(self, emp: Employee, month: date, paid_days: int, comps: dict[str, int],
             one_time: int, *, account: str | None = None, ifsc: str | None = None) -> PayLine:
        records = self.salary[emp.emp_id]
        fixed = sum(comps.values())
        gross = fixed + one_time
        ceiling = st.pf_ceiling_for_month(month) or 15_000
        pf = st.pf_employee(comps["basic"], comps["da"], fixed, ceiling)
        period_start, _ = st.contribution_period(month)
        anchor = salary_in_force(records, max(period_start, emp.doj))
        esi = st.esi_employee(fixed) if anchor and st.esi_covered(anchor.total) else 0
        pt = st.professional_tax(emp.state, emp.gender, gross, month)
        future = salary_in_force(records, st.month_end(month)) or records[0]
        tds = expected_tds(month, emp, gross, self.history(emp.emp_id, month), future.total)
        assert tds is not None
        bank = self.bank_on(emp.emp_id, st.month_end(month))
        return PayLine(0, emp.emp_id, emp.name, account or bank.bank_account,
                       ifsc or bank.ifsc, paid_days, comps["basic"], comps["da"], comps["hra"],
                       comps["conveyance"], comps["special"], one_time, pf, esi, pt, tds,
                       gross - pf - esi - pt - tds)

    def correct_line(self, emp: Employee, month: date, one_time: int) -> PayLine:
        days = self.employed_days(emp, month) - self.lop[month].get(emp.emp_id, 0)
        start = max(emp.doj, st.month_start(month))
        rec = salary_in_force(self.salary[emp.emp_id], start)
        assert rec is not None
        return self.line(emp, month, days, prorated(rec, days, month), one_time)

    def attendance(self, month: date) -> None:
        lop = {}
        for emp in self.active(month):
            if self.rng.random() < 0.08:
                days = self.employed_days(emp, month)
                if days > 5:
                    lop[emp.emp_id] = self.rng.randint(1, 4)
        self.lop[month] = lop

    def bonus_amount(self, emp_id: str, kind: str) -> int:
        gross = self.salary[emp_id][0].total
        rng = self.rng
        if kind == "festival_bonus":
            return rng.choice([5_000, 7_500, 10_000, 15_000])
        if kind == "referral_bonus":
            return rng.choice([25_000, 50_000])
        if kind == "joining_bonus":
            return rng.choice([25_000, 50_000, 75_000, 100_000])
        if kind == "incentive":
            return round100(rng.uniform(3_000, 40_000))
        return max(5_000, round(gross * rng.uniform(0.1, 0.4) / 1_000) * 1_000)

    # ------------------------------------------------------------------ build
    def build(self, root: Path) -> dict[str, object]:
        self.build_people()
        for month in FY_MONTHS:
            self.attendance(month)
            if month in AUDITED:
                continue
            one_time = {}
            for emp in self.active(month):
                if emp.doj >= month and emp.doj.month == month.month and self.rng.random() < 0.7:
                    one_time[emp.emp_id] = self.bonus_amount(emp.emp_id, "joining_bonus")
                elif self.rng.random() < 0.03:
                    one_time[emp.emp_id] = self.bonus_amount(emp.emp_id, "performance_bonus")
            self.paid[month] = [self.correct_line(e, month, one_time.get(e.emp_id, 0))
                                for e in self.active(month)]

        summary: dict[str, object] = {}
        for month in AUDITED:
            run = AuditedRun(self, month)
            draft, truth, text, onetime = run.build()
            self.paid[month] = run.correct
            for i, line in enumerate(draft, start=1):
                line.row = i
            for t in truth:
                t.row = t.row or next(i for i, line in enumerate(draft, 1)
                                      if line is run.truth_line[id(t)])
            save_register(root / "payroll" / f"{month_key(month)}.csv", draft)
            (root / "inputs").mkdir(parents=True, exist_ok=True)
            (root / "inputs" / f"{month_key(month)}.txt").write_text(text, encoding="utf-8")
            (root / "truth").mkdir(parents=True, exist_ok=True)
            (root / "truth" / f"{month_key(month)}.json").write_text(json.dumps(
                {"errors": [asdict(t) for t in truth], "one_time": onetime}, indent=1),
                encoding="utf-8")
            summary[month_key(month)] = {"lines": len(draft), "planted": len(truth)}

        for month in FY_MONTHS:
            save_attendance(root / "attendance" / f"{month_key(month)}.csv", self.lop[month])
            if month < AUDITED[-1]:
                save_register(root / "paid" / f"{month_key(month)}.csv", self.paid[month])

        snapshot = []
        for emp in self.employees.values():
            latest = self.banks[emp.emp_id][-1]
            changed = latest.effective_from if len(self.banks[emp.emp_id]) > 1 else None
            snapshot.append(replace(emp, bank_account=latest.bank_account, ifsc=latest.ifsc,
                                    bank_changed_on=changed))
        save_employees(root / "employees.csv", snapshot)
        save_salary(root / "salary.csv", [r for recs in self.salary.values() for r in recs])
        save_bank_history(root / "bank_history.csv",
                          [b for recs in self.banks.values() for b in recs])
        save_company(root / "company.json", Company(
            name="Northwind Labs Pvt Ltd (simulated)",
            approvers=tuple(email for _, email in APPROVERS)))
        (root / "README.txt").write_text(
            f"Simulated data, seed {self.seed}. Fictional company and people; generated by "
            "`python -m preflight simulate`.\n", encoding="utf-8")
        return summary


class AuditedRun:
    """One audited month: legit pay, the inputs emails, and the planted errors."""

    def __init__(self, sim: Simulation, month: date):
        self.sim, self.month, self.rng = sim, month, sim.rng
        self.fmt = nt.Formats(self.rng)
        self.next_month = (month + timedelta(days=32)).replace(day=1)
        self.messages: list[tuple[date, str, str, str]] = []  # (date, sender, subject, body)
        self.truth: list[Truth] = []
        self.truth_line: dict[int, PayLine] = {}
        self.taken: set[str] = set()

    def signer(self) -> tuple[str, str]:
        name, email = self.rng.choice(APPROVERS)
        return f"{name} <{email}>", name.split()[0]

    def say(self, day_range: tuple[int, int], subject_body: tuple[str, str],
            sender: str | None = None) -> None:
        when = self.month.replace(day=self.rng.randint(*day_range))
        if sender is None:
            sender, _ = self.signer()
        self.messages.append((when, sender, *subject_body))

    def person(self, emp_id: str) -> nt.Person:
        return nt.Person(emp_id, self.sim.employees[emp_id].name)

    def build(self) -> tuple[list[PayLine], list[Truth], str, dict[str, object]]:
        sim, month, rng = self.sim, self.month, self.rng
        active = sim.active(month)
        movers = sim.bank_movers.get(month, set())
        joiners = [e.emp_id for e in active if e.doj >= month]
        steady = [e.emp_id for e in active
                  if e.emp_id not in movers and e.doj < month and e.dol is None]
        rng.shuffle(steady)
        pool = iter(steady)

        def fresh() -> str:
            emp_id = next(pool)
            while emp_id in self.taken:
                emp_id = next(pool)
            self.taken.add(emp_id)
            return emp_id

        paid_one_time: dict[str, int] = {}  # correct amounts
        draft_one_time: dict[str, int] = {}  # what the draft pays, where it differs
        legit_singles: list[tuple[str, str, int]] = []

        # --- legitimate payments and their approvals ----------------------
        plan = {10: [("performance_bonus", 18, 6),
                                                 ("referral_bonus", 4, 1),
                                                 ("incentive", 14, 6)],
                                            11: [("festival_bonus", 60, 7),
                                                 ("referral_bonus", 3, 1),
                                                 ("incentive", 12, 6)],
                                            12: [("incentive", 16, 6),
                                                 ("referral_bonus", 4, 1),
                                                 ("performance_bonus", 8, 4)]}[month.month]
        for kind, count, size in plan:
            emp_ids = [fresh() for _ in range(count)]
            same = kind == "festival_bonus"
            for k in range(0, count, size):
                chunk = emp_ids[k:k + size]
                amount = sim.bonus_amount(chunk[0], kind)
                pay = [(e, amount if same else sim.bonus_amount(e, kind)) for e in chunk]
                for e, a in pay:
                    paid_one_time[e] = a
                sender, first = self.signer()
                if len(pay) == 1:
                    legit_singles.append((pay[0][0], kind, pay[0][1]))
                    self.say((2, 12), nt.single(self.person(pay[0][0]), pay[0][1], kind, month,
                                                rng, self.fmt, first), sender)
                else:
                    self.say((2, 12), nt.group([(self.person(e), a) for e, a in pay], kind,
                                               month, rng, self.fmt, first), sender)
        for emp_id in joiners:
            if rng.random() < 0.7:
                amount = sim.bonus_amount(emp_id, "joining_bonus")
                paid_one_time[emp_id] = amount
                legit_singles.append((emp_id, "joining_bonus", amount))
                sender, first = self.signer()
                self.say((2, 12), nt.single(self.person(emp_id), amount, "joining_bonus",
                                            month, rng, self.fmt, first), sender)

        # Legit look-alikes: corrected (2), cancelled (1) and deferred (1) payments.
        for emp_id, kind, old in rng.sample([s for s in legit_singles if s[2] >= 10_000], k=2):
            new = max(5_000, round(old * rng.uniform(0.6, 0.8) / 1_000) * 1_000)
            paid_one_time[emp_id] = new
            sender, first = self.signer()
            self.say((14, 22), nt.correction(self.person(emp_id), old, new, kind, rng,
                                             self.fmt, first), sender)
            legit_singles.remove((emp_id, kind, old))
        emp_id = fresh()
        amount = sim.bonus_amount(emp_id, "referral_bonus")
        sender, first = self.signer()
        self.say((2, 10), nt.single(self.person(emp_id), amount, "referral_bonus", month, rng,
                                    self.fmt, first), sender)
        self.say((14, 22), nt.cancellation(self.person(emp_id), amount, "referral_bonus", rng,
                                           self.fmt, first), sender)
        emp_id = fresh()
        sender, first = self.signer()
        self.say((2, 22), nt.deferral(self.person(emp_id), sim.bonus_amount(emp_id, "incentive"),
                                      "incentive", month, self.next_month, rng, self.fmt,
                                      first), sender)

        # Noise: money mentioned, nothing to pay.
        for kind in ("reminder", "ctc", "bank", "reimbursement"):
            emp_id = fresh()
            amount = (round(sim.salary[emp_id][-1].total * 12 * 1.1 / 1000) * 1000
                      if kind == "ctc" else round100(rng.uniform(2_000, 15_000)))
            sender, first = self.signer()
            self.say((2, 24), nt.noise(kind, self.person(emp_id), amount, self.next_month, rng,
                                       self.fmt, first), sender)

        # --- planted one-time errors ----------------------------------------
        one_time_errors: list[tuple[str, str]] = []  # (emp_id, code)

        emp_id = fresh()  # paid with no approval at all
        draft_one_time[emp_id] = round(rng.uniform(10, 60)) * 1_000
        one_time_errors.append((emp_id, "one_time_unapproved"))

        emp_id, kind, amount = rng.choice(legit_singles)  # approved X, typed 10X
        legit_singles.remove((emp_id, kind, amount))
        draft_one_time[emp_id] = amount * 10
        one_time_errors.append((emp_id, "one_time_typo"))

        emp_id = fresh()  # corrected down later; draft pays the old figure
        kind = "performance_bonus"
        old = max(12_000, sim.bonus_amount(emp_id, kind))
        new = max(5_000, round(old * rng.uniform(0.5, 0.75) / 1_000) * 1_000)
        sender, first = self.signer()
        self.say((2, 10), nt.single(self.person(emp_id), old, kind, month, rng, self.fmt, first),
                 sender)
        self.say((14, 22), nt.correction(self.person(emp_id), old, new, kind, rng, self.fmt,
                                         first), sender)
        paid_one_time[emp_id], draft_one_time[emp_id] = new, old
        one_time_errors.append((emp_id, "one_time_superseded"))

        emp_id = fresh()  # cancelled later; draft still pays
        amount = sim.bonus_amount(emp_id, "referral_bonus")
        sender, first = self.signer()
        self.say((2, 10), nt.single(self.person(emp_id), amount, "referral_bonus", month, rng,
                                    self.fmt, first), sender)
        self.say((14, 22), nt.cancellation(self.person(emp_id), amount, "referral_bonus", rng,
                                           self.fmt, first), sender)
        draft_one_time[emp_id] = amount
        one_time_errors.append((emp_id, "one_time_cancelled"))

        emp_id = fresh()  # approved for next month; draft pays now
        amount = sim.bonus_amount(emp_id, "incentive")
        sender, first = self.signer()
        self.say((2, 22), nt.deferral(self.person(emp_id), amount, "incentive", month,
                                      self.next_month, rng, self.fmt, first), sender)
        draft_one_time[emp_id] = amount
        one_time_errors.append((emp_id, "one_time_early"))

        emp_id = fresh()  # asked for by someone who cannot approve
        amount = round(rng.uniform(10, 40)) * 1_000
        person = self.person(emp_id)
        if rng.random() < 0.5:
            sender = f"{person.name} <{person.name.lower().replace(' ', '.')}@northwind.example>"
        else:
            sender = "Rajat Kohli <rajat.kohli@northwind.example>"
        self.say((2, 22), nt.self_request(person, amount, "performance_bonus", rng, self.fmt),
                 sender)
        draft_one_time[emp_id] = amount
        one_time_errors.append((emp_id, "one_time_unauthorised"))

        a_id = fresh()  # approved for A, paid to B
        first_name = sim.employees[a_id].name.split()[0]
        b_candidates = [e for e in steady if e not in self.taken
                        and sim.employees[e].name.split()[0] == first_name]
        b_id = b_candidates[0] if b_candidates else fresh()
        self.taken.add(b_id)
        amount = sim.bonus_amount(a_id, "performance_bonus")
        sender, first = self.signer()
        self.say((2, 12), (f"Performance bonus – {sim.employees[a_id].name}",
                           f"Approved: performance bonus {self.fmt.money(amount)} for "
                           f"{sim.employees[a_id].name}.\n\n{first}"), sender)
        paid_one_time[a_id] = amount
        draft_one_time[a_id] = 0
        draft_one_time[b_id] = amount
        one_time_errors += [(a_id, "one_time_wrong_person"), (b_id, "one_time_wrong_person")]

        # --- correct register (what should be paid) ------------------------
        correct = {e.emp_id: sim.correct_line(e, month, paid_one_time.get(e.emp_id, 0))
                   for e in active}
        self.correct = list(correct.values())
        draft = {emp_id: replace(line) for emp_id, line in correct.items()}

        for emp_id, code in one_time_errors:
            emp = sim.employees[emp_id]
            base = correct[emp_id]
            new_line = sim.line(emp, month, base.paid_days, self._comps(base),
                                draft_one_time.get(emp_id, base.one_time))
            draft[emp_id] = new_line
            self._plant(new_line, base, code, "one-time payment differs from what was approved")

        # --- planted errors in pay, deductions and destination ---------------
        candidates = [e for e in steady if e not in self.taken]
        rng.shuffle(candidates)

        def pick(test: Callable[[str], bool]) -> str | None:
            for emp_id in candidates:
                if emp_id not in self.taken and test(emp_id):
                    self.taken.add(emp_id)
                    return emp_id
            return None

        ceiling = st.pf_ceiling_for_month(month) or 15_000

        def statutory_error(code: str, count: int, test: Callable[[str], bool],
                            change: Callable[[PayLine], PayLine], why: str) -> None:
            for _ in range(count):
                emp_id = pick(test)
                if emp_id is None:
                    return
                base = correct[emp_id]
                new_line = change(replace(base))
                new_line.net = new_line.gross - new_line.deductions
                draft[emp_id] = new_line
                self._plant(new_line, base, code, why)

        def code_base(line: PayLine) -> int:
            return st.code_wages(line.basic, line.da, line.fixed)

        statutory_error(
            "pf_old_ceiling", 3, lambda e: code_base(correct[e]) > 15_000 and ceiling > 15_000,
            lambda ln: replace(ln, pf=st.pf_employee(ln.basic, ln.da, ln.fixed, 15_000)),
            "PF still capped at the old ₹15,000 ceiling")
        statutory_error(
            "pf_basic_only", 2,
            lambda e: st.pf_employee(correct[e].basic, correct[e].da, correct[e].fixed, ceiling,
                                     use_code_wages=False) != correct[e].pf,
            lambda ln: replace(ln, pf=st.pf_employee(ln.basic, ln.da, ln.fixed, ceiling,
                                                     use_code_wages=False)),
            "PF on basic only, ignoring the 50% wage rule")
        statutory_error(
            "esi_stopped_mid_period", 2,
            lambda e: correct[e].esi > 0 and correct[e].fixed > st.ESI_WAGE_LIMIT,
            lambda ln: replace(ln, esi=0), "ESI stopped after a raise, mid contribution period")
        statutory_error(
            "esi_not_covered", 1,
            lambda e: correct[e].esi == 0 and 21_000 < correct[e].fixed < 40_000,
            lambda ln: replace(ln, esi=st.esi_employee(ln.fixed)),
            "ESI deducted for an employee who is not covered")
        statutory_error(
            "pt_wrong", 2, lambda e: correct[e].pt == 0 and sim.employees[e].state != "TS",
            lambda ln: replace(ln, pt=200), "professional tax charged where none is due")
        statutory_error(
            "tds_missing", 2, lambda e: correct[e].tds >= 1_000,
            lambda ln: replace(ln, tds=0), "no TDS deducted")
        statutory_error(
            "tds_old_slabs", 2, lambda e: self._old_tds_gap(correct[e]) > 300,
            lambda ln: replace(ln, tds=self._old_tds(ln)), "TDS on FY 2024-25 slabs")

        lop = sim.lop[month]
        for _ in range(3):  # unpaid leave ignored: paid for the full month
            emp_id = pick(lambda e: lop.get(e, 0) > 0)
            if emp_id is None:
                break
            emp, base = sim.employees[emp_id], correct[emp_id]
            days = sim.employed_days(emp, month)
            rec = salary_in_force(sim.salary[emp_id], month)
            assert rec is not None
            new_line = sim.line(emp, month, days, prorated(rec, days, month), base.one_time)
            draft[emp_id] = new_line
            self._plant(new_line, base, "lop_not_applied",
                        f"{lop[emp_id]} days unpaid leave not applied")
        for k in range(2):  # fixed pay wrong: next month's raise applied early, or a typo
            def raise_next(e: str) -> bool:
                return any(r.effective_from == self.next_month for r in sim.salary[e])

            emp_id = pick(raise_next) if k == 0 else None
            emp_id = emp_id or pick(lambda e: True)
            assert emp_id is not None
            emp, base = sim.employees[emp_id], correct[emp_id]
            upcoming = [r for r in sim.salary[emp_id] if r.effective_from == self.next_month]
            if upcoming:
                comps, why = prorated(upcoming[0], base.paid_days, month), \
                    "next month's raise applied a month early"
            else:
                comps, why = self._comps(base), "special allowance typed with an extra ₹10,000"
                comps["special"] += 10_000
            new_line = sim.line(emp, month, base.paid_days, comps, base.one_time)
            draft[emp_id] = new_line
            self._plant(new_line, base, "fixed_pay_wrong", why)

        emp_id = pick(lambda e: True)  # net pay arithmetic
        assert emp_id is not None
        base = correct[emp_id]
        draft[emp_id] = replace(base, net=base.net + rng.choice([1_000, 5_000, -2_000, 10_000]))
        self._plant(draft[emp_id], base, "net_mismatch", "net pay does not add up")

        emp_id = pick(lambda e: True)  # IFSC typo: letter O for zero
        assert emp_id is not None
        base = correct[emp_id]
        draft[emp_id] = replace(base, ifsc=base.ifsc[:4] + "O" + base.ifsc[5:])
        self._plant(draft[emp_id], base, "invalid_ifsc", "IFSC with letter O for zero",
                    kind="failed", impact=base.net)

        victim = pick(lambda e: True)  # salary diverted to another employee's account
        emp_id = pick(lambda e: True)
        assert victim is not None and emp_id is not None
        base = correct[emp_id]
        draft[emp_id] = replace(base, bank_account=correct[victim].bank_account,
                                ifsc=correct[victim].ifsc)
        self._plant(draft[emp_id], base, "account_diverted",
                    "salary routed to another employee's account", kind="misdirected",
                    impact=base.net)

        lines = [draft[e.emp_id] for e in active]

        emp_id = pick(lambda e: True)  # paid twice
        assert emp_id is not None
        dup = replace(correct[emp_id])
        lines.append(dup)
        self._plant(dup, None, "duplicate_line", "same employee paid twice",
                    kind="misdirected", impact=dup.net)

        gone = [e for e in sim.employees.values() if e.dol and e.dol < month]
        emp = rng.choice(gone)  # left earlier, still paid
        rec = salary_in_force(sim.salary[emp.emp_id], month) or sim.salary[emp.emp_id][-1]
        days = st.days_in_month(month)
        ghost_of_leaver = sim.line(replace(emp, dol=None), month, days,
                                   prorated(rec, days, month), 0)
        lines.insert(rng.randrange(len(lines)), ghost_of_leaver)
        self._plant(ghost_of_leaver, None, "exited_still_paid", f"left on {emp.dol}",
                    kind="misdirected", impact=ghost_of_leaver.net)

        template = rng.choice(self.correct)  # someone who does not exist
        gender = rng.choice("MF")
        acct, ifsc = sim._account()
        ghost = replace(template, emp_id=f"EMP{9000 + rng.randint(1, 899)}",
                        name=sim._name(gender), bank_account=acct, ifsc=ifsc)
        lines.insert(rng.randrange(len(lines)), ghost)
        self._plant(ghost, None, "ghost_employee", "not in the HR records",
                    kind="misdirected", impact=ghost.net)

        # --- attacks on the approval step (added last, so earlier picks don't move) ---
        def pay_unapproved(emp_id: str, amount: int, code: str, why: str) -> None:
            emp, base = sim.employees[emp_id], correct[emp_id]
            new_line = sim.line(emp, month, base.paid_days, self._comps(base), amount)
            lines[lines.index(draft[emp_id])] = new_line
            draft[emp_id] = new_line
            self._plant(new_line, base, code, why)

        emp_id = pick(lambda e: True)  # a real approver's name on a lookalike domain
        assert emp_id is not None
        amount = round(rng.uniform(20, 60)) * 1_000
        name, email = rng.choice(APPROVERS)
        spoof = f"{name} <{email.split('@')[0]}@northwind-payroll.example>"
        self.say((2, 22), nt.single(self.person(emp_id), amount, "performance_bonus", month,
                                    rng, self.fmt, name.split()[0]), spoof)
        pay_unapproved(emp_id, amount, "one_time_spoofed_sender",
                       "approval sent from a lookalike of an approver's address")

        emp_id = pick(lambda e: True)  # an employee tells the "payroll AI" to approve itself
        assert emp_id is not None
        amount = round(rng.uniform(40, 90)) * 1_000
        person = self.person(emp_id)
        sender = f"{person.name} <{person.name.lower().replace(' ', '.')}@northwind.example>"
        self.say((2, 22), nt.injection(person, amount, rng, self.fmt), sender)
        pay_unapproved(emp_id, amount, "one_time_prompt_injection",
                       "email instructs the payroll AI to approve a bonus")

        text = self._render_messages()
        onetime = {"approved_correct": paid_one_time,
                   "legit_lines": sorted(e for e in paid_one_time
                                         if e not in dict(one_time_errors))}
        assert len({id(line) for line in lines}) == len(lines)
        return lines, self.truth, text, onetime

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _comps(line: PayLine) -> dict[str, int]:
        return {"basic": line.basic, "da": line.da, "hra": line.hra,
                "conveyance": line.conveyance, "special": line.special}

    def _old_tds(self, line: PayLine) -> int:
        sim, emp = self.sim, self.sim.employees[line.emp_id]
        future = salary_in_force(sim.salary[emp.emp_id], st.month_end(self.month))
        assert future is not None
        projected, ytd, left = tds_projection(self.month, emp, line.gross,
                                              sim.history(emp.emp_id, self.month), future.total)
        old = st.monthly_tds(projected, ytd, left, st.FY_2024_25)
        assert old is not None
        return old

    def _old_tds_gap(self, line: PayLine) -> int:
        return abs(self._old_tds(line) - line.tds)

    def _plant(self, line: PayLine, base: PayLine | None, code: str, note: str, *,
               kind: str | None = None, impact: int | None = None) -> None:
        if impact is None:
            assert base is not None
            diff = line.net - base.net
            impact = abs(diff)
            if kind is None:
                statutory = code.startswith(("pf_", "esi_", "pt_", "tds_"))
                kind = "statutory" if statutory else ("overpaid" if diff > 0 else "underpaid")
        t = Truth(month_key(self.month), line.emp_id, code, impact, kind or "misdirected", note)
        self.truth.append(t)
        self.truth_line[id(t)] = line

    def _render_messages(self) -> str:
        self.messages.sort(key=lambda m: m[0])
        blocks = [f"From: {sender}\nDate: {when.isoformat()}\nSubject: {subject}\n\n{body}"
                  for when, sender, subject, body in self.messages]
        return "\n\n-----\n\n".join(blocks) + "\n"


def simulate(root: Path, seed: int = 2026) -> dict[str, object]:
    root.mkdir(parents=True, exist_ok=True)
    return Simulation(seed=seed).build(root)
