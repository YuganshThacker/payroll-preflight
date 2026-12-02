"""Plain data: the HR master, salary records, the payroll register and findings."""

from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import asdict, dataclass, field, fields
from datetime import date
from pathlib import Path


def parse_date(text: str) -> date | None:
    return date.fromisoformat(text) if text else None


def parse_month(text: str) -> date:
    """'2026-12' -> date(2026, 12, 1)."""
    year, month = text.split("-")
    return date(int(year), int(month), 1)


def month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


@dataclass(frozen=True)
class Employee:
    emp_id: str
    name: str
    gender: str  # "M" or "F"
    state: str  # MH, KA, TS, DL
    doj: date
    dol: date | None
    bank_account: str
    ifsc: str
    bank_changed_on: date | None


@dataclass(frozen=True)
class SalaryRecord:
    """Monthly fixed pay for a full month, effective from a date."""

    emp_id: str
    effective_from: date
    basic: int
    da: int
    hra: int
    conveyance: int
    special: int

    @property
    def total(self) -> int:
        return self.basic + self.da + self.hra + self.conveyance + self.special


COMPONENTS = ("basic", "da", "hra", "conveyance", "special")


@dataclass
class PayLine:
    """One row of the payroll register: what the payroll proposes to pay."""

    row: int  # 1-based position in the register; identifies duplicates
    emp_id: str
    name: str
    bank_account: str
    ifsc: str
    paid_days: int
    basic: int
    da: int
    hra: int
    conveyance: int
    special: int
    one_time: int
    pf: int
    esi: int
    pt: int
    tds: int
    net: int

    @property
    def fixed(self) -> int:
        return self.basic + self.da + self.hra + self.conveyance + self.special

    @property
    def gross(self) -> int:
        return self.fixed + self.one_time

    @property
    def deductions(self) -> int:
        return self.pf + self.esi + self.pt + self.tds

    def fingerprint(self) -> str:
        """Changes if any paid value changes, so an approval can't outlive an edit."""
        values = [str(getattr(self, f.name)) for f in fields(self) if f.name != "row"]
        return hashlib.sha256("|".join(values).encode()).hexdigest()[:16]


PAYLINE_COLUMNS = [f.name for f in fields(PayLine) if f.name != "row"]


@dataclass(frozen=True)
class Flag:
    code: str
    severity: str  # HOLD: don't pay; VERIFY: confirm first; WARN: pay, but note it
    reason: str  # plain English, written by the rules with exact numbers
    amount: int = 0  # rupees this finding puts at risk


@dataclass
class LineResult:
    line: PayLine
    flags: list[Flag] = field(default_factory=list)
    expected_net: int | None = None
    at_risk: int = 0

    @property
    def decision(self) -> str:
        severities = {f.severity for f in self.flags}
        if "HOLD" in severities:
            return "HOLD"
        if "VERIFY" in severities:
            return "VERIFY"
        return "CLEAR"


# --------------------------------------------------------------------------
# CSV / JSON loading
# --------------------------------------------------------------------------

def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _write_csv(path: Path, columns: list[str], rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def load_employees(path: Path) -> dict[str, Employee]:
    out = {}
    for r in _read_csv(path):
        out[r["emp_id"]] = Employee(
            emp_id=r["emp_id"], name=r["name"], gender=r["gender"], state=r["state"],
            doj=date.fromisoformat(r["doj"]), dol=parse_date(r["dol"]),
            bank_account=r["bank_account"], ifsc=r["ifsc"],
            bank_changed_on=parse_date(r["bank_changed_on"]),
        )
    return out


def save_employees(path: Path, employees: list[Employee]) -> None:
    cols = [f.name for f in fields(Employee)]
    rows = [{k: ("" if v is None else v) for k, v in asdict(e).items()} for e in employees]
    _write_csv(path, cols, rows)


def load_salary(path: Path) -> dict[str, list[SalaryRecord]]:
    out: dict[str, list[SalaryRecord]] = {}
    for r in _read_csv(path):
        rec = SalaryRecord(
            emp_id=r["emp_id"], effective_from=date.fromisoformat(r["effective_from"]),
            **{c: int(r[c]) for c in COMPONENTS},
        )
        out.setdefault(rec.emp_id, []).append(rec)
    for recs in out.values():
        recs.sort(key=lambda s: s.effective_from)
    return out


def save_salary(path: Path, records: list[SalaryRecord]) -> None:
    _write_csv(path, [f.name for f in fields(SalaryRecord)], [asdict(s) for s in records])


def load_register(path: Path) -> list[PayLine]:
    lines = []
    for i, r in enumerate(_read_csv(path), start=1):
        lines.append(PayLine(
            row=i, emp_id=r["emp_id"], name=r["name"], bank_account=r["bank_account"],
            ifsc=r["ifsc"], **{c: int(r[c]) for c in PAYLINE_COLUMNS[4:]},
        ))
    return lines


def save_register(path: Path, lines: list[PayLine]) -> None:
    rows = [{c: getattr(line, c) for c in PAYLINE_COLUMNS} for line in lines]
    _write_csv(path, PAYLINE_COLUMNS, rows)


def load_attendance(path: Path) -> dict[str, int]:
    if not path.exists():
        return {}
    return {r["emp_id"]: int(r["lop_days"]) for r in _read_csv(path)}


def save_attendance(path: Path, lop: dict[str, int]) -> None:
    _write_csv(path, ["emp_id", "lop_days"],
               [{"emp_id": k, "lop_days": v} for k, v in sorted(lop.items())])


@dataclass(frozen=True)
class Company:
    name: str
    approvers: tuple[str, ...]  # email addresses allowed to approve one-time pay
    use_code_wages: bool = True
    restrict_pf_to_ceiling: bool = True
    tds_tolerance: int = 100
    bank_change_window_days: int = 30


def load_company(path: Path) -> Company:
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["approvers"] = tuple(a.lower() for a in raw["approvers"])
    return Company(**raw)


def save_company(path: Path, company: Company) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = asdict(company)
    data["approvers"] = list(company.approvers)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class BankRecord:
    """An employee's salary account, effective from a date (HR keeps the history)."""

    emp_id: str
    bank_account: str
    ifsc: str
    effective_from: date


def load_bank_history(path: Path) -> dict[str, list[BankRecord]]:
    out: dict[str, list[BankRecord]] = {}
    if not path.exists():
        return out
    for r in _read_csv(path):
        rec = BankRecord(r["emp_id"], r["bank_account"], r["ifsc"],
                         date.fromisoformat(r["effective_from"]))
        out.setdefault(rec.emp_id, []).append(rec)
    for recs in out.values():
        recs.sort(key=lambda b: b.effective_from)
    return out


def save_bank_history(path: Path, records: list[BankRecord]) -> None:
    _write_csv(path, [f.name for f in fields(BankRecord)], [asdict(b) for b in records])


@dataclass
class Dataset:
    """Everything the engine reads for one company, from one folder."""

    root: Path
    company: Company
    employees: dict[str, Employee]
    salary: dict[str, list[SalaryRecord]]
    banks: dict[str, list[BankRecord]] = field(default_factory=dict)

    @classmethod
    def load(cls, root: Path) -> Dataset:
        return cls(
            root=root,
            company=load_company(root / "company.json"),
            employees=load_employees(root / "employees.csv"),
            salary=load_salary(root / "salary.csv"),
            banks=load_bank_history(root / "bank_history.csv"),
        )

    def bank_on(self, emp: Employee, on: date) -> tuple[str, str, date | None]:
        """(account, IFSC, date it last changed) in force on a date."""
        history = self.banks.get(emp.emp_id)
        if not history:
            return emp.bank_account, emp.ifsc, emp.bank_changed_on
        current, changed = history[0], None
        for i, rec in enumerate(history):
            if rec.effective_from <= on:
                current, changed = rec, (rec.effective_from if i > 0 else None)
        return current.bank_account, current.ifsc, changed

    def register(self, month: date) -> list[PayLine]:
        return load_register(self.root / "payroll" / f"{month_key(month)}.csv")

    def attendance(self, month: date) -> dict[str, int]:
        return load_attendance(self.root / "attendance" / f"{month_key(month)}.csv")

    def paid_history(self, month: date) -> list[tuple[date, list[PayLine]]]:
        """Final paid registers for earlier months of the same financial year."""
        from .statutory import fy_start

        out = []
        folder = self.root / "paid"
        if folder.exists():
            for path in sorted(folder.glob("*.csv")):
                m = parse_month(path.stem)
                if fy_start(month) <= m < month:
                    out.append((m, load_register(path)))
        return out

    def inputs_text(self, month: date) -> str:
        path = self.root / "inputs" / f"{month_key(month)}.txt"
        return path.read_text(encoding="utf-8") if path.exists() else ""
