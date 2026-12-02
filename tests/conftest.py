"""A four-person company for November 2026, with figures worked by hand."""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from preflight.model import (
    Company,
    Dataset,
    Employee,
    PayLine,
    SalaryRecord,
    save_attendance,
    save_company,
    save_employees,
    save_register,
    save_salary,
)

NOV = date(2026, 11, 1)
BOSS = "boss@co.example"

EMPLOYEES = [
    Employee("E1", "Asha Rao", "F", "MH", date(2024, 1, 1), None, "111122223333", "HDFC0001234",
             None),
    Employee("E2", "Ravi Kumar", "M", "KA", date(2023, 6, 1), None, "444455556666", "ICIC0004567",
             date(2026, 11, 20)),
    Employee("E3", "Imran Khan", "M", "TS", date(2022, 2, 1), None, "777788889999", "SBIN0012345",
             None),
    Employee("E4", "Neha Shah", "F", "DL", date(2021, 3, 1), date(2026, 10, 15), "121234345656",
             "UTIB0000123", None),
]
SALARY = [
    SalaryRecord("E1", date(2026, 4, 1), 30_000, 0, 15_000, 0, 15_000),   # 60,000, basic 50%
    SalaryRecord("E2", date(2026, 4, 1), 12_000, 0, 6_000, 0, 22_000),    # 40,000, basic 30%
    SalaryRecord("E3", date(2026, 4, 1), 9_500, 0, 4_750, 0, 4_750),      # 19,000: ESI covered
    SalaryRecord("E3", date(2026, 11, 1), 11_500, 0, 5_750, 0, 5_750),    # raise to 23,000
    SalaryRecord("E4", date(2026, 4, 1), 25_000, 0, 12_500, 0, 12_500),
]

# Correct November lines, worked by hand:
# E1: PF 12% of min(30,000, 25,000) = 3,000; no ESI; PT MH 200; TDS 0 (3 lakh projected)
# E2: wages = max(12,000, 40,000 / 2) = 20,000 -> PF 2,400; PT KA 200
# E3: PF 12% of 11,500 = 1,380; ESI 0.75% of 23,000 = 172.5 -> 173 (still covered:
#     19,000 at the start of the Oct-Mar period); PT TS 200
CORRECT = {
    "E1": PayLine(0, "E1", "Asha Rao", "111122223333", "HDFC0001234", 30, 30_000, 0, 15_000, 0,
                  15_000, 0, 3_000, 0, 200, 0, 56_800),
    "E2": PayLine(0, "E2", "Ravi Kumar", "444455556666", "ICIC0004567", 30, 12_000, 0, 6_000, 0,
                  22_000, 0, 2_400, 0, 200, 0, 37_400),
    "E3": PayLine(0, "E3", "Imran Khan", "777788889999", "SBIN0012345", 30, 11_500, 0, 5_750, 0,
                  5_750, 0, 1_380, 173, 200, 0, 21_247),
}


class Company4:
    def __init__(self, root: Path):
        self.root = root
        save_company(root / "company.json", Company(name="Test Co", approvers=(BOSS,)))
        save_employees(root / "employees.csv", EMPLOYEES)
        save_salary(root / "salary.csv", SALARY)

    def run(self, lines: list[PayLine], *, lop: dict[str, int] | None = None,
            inputs: str = "") -> Dataset:
        save_register(self.root / "payroll" / "2026-11.csv", lines)
        save_attendance(self.root / "attendance" / "2026-11.csv", lop or {})
        (self.root / "inputs").mkdir(exist_ok=True)
        (self.root / "inputs" / "2026-11.txt").write_text(inputs, encoding="utf-8")
        return Dataset.load(self.root)

    @staticmethod
    def line(who: str, **changes: int | str) -> PayLine:
        return replace(CORRECT[who], **changes)


@pytest.fixture
def co(tmp_path: Path) -> Company4:
    return Company4(tmp_path)
