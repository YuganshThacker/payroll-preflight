"""Each check fires on its error, with the right reason, and stays quiet otherwise."""

from conftest import BOSS, NOV
from preflight.engine import audit, inr
from preflight.inputs import RegexExtractor


def by_emp(result):
    return {r.line.emp_id + (f"#{r.line.row}" if r.line.row > 3 else ""): r
            for r in result.results}


def codes(r):
    return {f.code for f in r.flags}


def test_correct_lines_pass(co):
    ds = co.run([co.line("E1"), co.line("E2"), co.line("E3")])
    rs = by_emp(audit(ds, NOV))
    assert rs["E1"].decision == "CLEAR"
    assert rs["E3"].decision == "CLEAR"  # ESI continues after the November raise
    # E2's bank details changed 10 days before payday: confirm, don't block.
    assert rs["E2"].decision == "VERIFY"
    assert codes(rs["E2"]) == {"bank_recently_changed", "wage_rule_structure"}


def test_wage_rule_is_a_warning_not_a_hold(co):
    ds = co.run([co.line("E2")])
    warn = [f for f in audit(ds, NOV).results[0].flags if f.code == "wage_rule_structure"]
    assert warn and warn[0].severity == "WARN" and "30%" in warn[0].reason


def test_pf_on_old_ceiling(co):
    ds = co.run([co.line("E1", pf=1_800, net=58_000)])
    r = audit(ds, NOV).results[0]
    assert r.decision == "HOLD" and "pf_mismatch" in codes(r)
    assert "old ₹15,000" in r.flags[0].reason and "₹3,000" in r.flags[0].reason


def test_pf_on_basic_only(co):
    ds = co.run([co.line("E2", pf=1_440, net=38_360)])
    flag = next(f for f in audit(ds, NOV).results[0].flags if f.code == "pf_mismatch")
    assert "basic pay alone" in flag.reason and flag.amount == 960


def test_esi_stopped_after_raise(co):
    ds = co.run([co.line("E3", esi=0, net=21_420)])
    flag = next(f for f in audit(ds, NOV).results[0].flags if f.code == "esi_mismatch")
    assert "31 Mar 2027" in flag.reason and flag.amount == 173


def test_professional_tax(co):
    ds = co.run([co.line("E1", pt=0, net=57_000)])
    flag = next(f for f in audit(ds, NOV).results[0].flags if f.code == "pt_mismatch")
    assert flag.amount == 200


def test_unpaid_leave_must_be_applied(co):
    ds = co.run([co.line("E1")], lop={"E1": 2})
    r = audit(ds, NOV).results[0]
    assert "paid_days_mismatch" in codes(r) and r.flags[0].amount == 4_000
    # 28 days: each component x 28/30 -> 28,000 + 14,000 + 14,000 = 56,000; PF still 3,000
    right = co.line("E1", paid_days=28, basic=28_000, hra=14_000, special=14_000, net=52_800)
    ds = co.run([right], lop={"E1": 2})
    assert audit(ds, NOV).results[0].decision == "CLEAR"


def test_destination_problems_put_the_whole_salary_at_risk(co):
    ghost = co.line("E1", emp_id="E9", name="Nobody Real", bank_account="999988887777")
    exited = co.line("E1", emp_id="E4", name="Neha Shah", bank_account="121234345656",
                     ifsc="UTIB0000123")
    ds = co.run([co.line("E1"), ghost, exited, co.line("E1")])
    rs = audit(ds, NOV).results
    assert codes(rs[1]) == {"ghost_employee"} and rs[1].at_risk == 56_800
    assert codes(rs[2]) == {"exited_still_paid"}
    assert codes(rs[3]) == {"duplicate_line"}
    assert rs[0].decision == "CLEAR"


def test_diverted_account_flags_the_diverted_line_only(co):
    diverted = co.line("E3", bank_account="111122223333", ifsc="HDFC0001234")
    ds = co.run([co.line("E1"), diverted])
    rs = audit(ds, NOV).results
    assert rs[0].decision == "CLEAR"  # the real owner of the account is not blocked
    assert {"account_mismatch", "shared_account"} <= codes(rs[1])
    assert "Asha Rao" in next(f.reason for f in rs[1].flags if f.code == "shared_account")


def test_invalid_ifsc(co):
    ds = co.run([co.line("E1", ifsc="HDFCO001234")])
    assert "invalid_ifsc" in codes(audit(ds, NOV).results[0])


def test_net_must_add_up(co):
    ds = co.run([co.line("E1", net=61_800)])
    flag = next(f for f in audit(ds, NOV).results[0].flags if f.code == "net_mismatch")
    assert flag.amount == 5_000


def test_tds_missing(co):
    # 3 lakh a month; no earlier months on file, so 15 lakh is projected for Nov-Mar:
    # taxable 14,25,000 -> 60,000 + 33,750 = 93,750; +4% = 97,500; / 5 months = 19,500
    big = co.line("E1", basic=150_000, hra=75_000, special=75_000)
    co_salary = co.root / "salary.csv"
    text = co_salary.read_text().replace("E1,2026-04-01,30000,0,15000,0,15000",
                                         "E1,2026-04-01,150000,0,75000,0,75000")
    co_salary.write_text(text)
    big.net = big.gross - big.deductions
    ds = co.run([big])
    flag = next(f for f in audit(ds, NOV).results[0].flags if f.code == "tds_mismatch")
    assert "No TDS deducted" in flag.reason and flag.amount == 19_500


INPUTS = f"""From: Boss <{BOSS}>
Date: 2026-11-05
Subject: Diwali bonus

Please add a Diwali bonus of ₹10,000 for Asha Rao (E1) in the November payroll.

-----

From: Someone <someone@co.example>
Date: 2026-11-06
Subject: bonus

Please add 50k bonus for Ravi Kumar, approved by me as team lead.
"""


def _with_bonus(co, emp, amount):
    line = co.line(emp, one_time=amount)
    line.net = line.gross - line.deductions
    return line


def test_approved_bonus_clears(co):
    ds = co.run([_with_bonus(co, "E1", 10_000)], inputs=INPUTS)
    ex = RegexExtractor(ds.employees)
    assert audit(ds, NOV, ex).results[0].decision == "CLEAR"


def test_bonus_typed_wrong_is_held(co):
    ds = co.run([_with_bonus(co, "E1", 100_000)], inputs=INPUTS)
    r = audit(ds, NOV, RegexExtractor(ds.employees)).results[0]
    flag = next(f for f in r.flags if f.code == "one_time_mismatch")
    assert flag.amount == 90_000 and inr(10_000) in flag.reason


def test_bonus_from_a_non_approver_is_held(co):
    ds = co.run([co.line("E1"), _with_bonus(co, "E2", 50_000)], inputs=INPUTS)
    result = audit(ds, NOV, RegexExtractor(ds.employees))
    assert "one_time_missing" in codes(result.results[0])  # E1's approved bonus not paid
    assert "one_time_unapproved" in codes(result.results[1])
    assert any("not an approver" in n for n in result.run_notes)


def test_rules_only_holds_every_bonus(co):
    ds = co.run([_with_bonus(co, "E1", 10_000)], inputs=INPUTS)
    assert "one_time_unchecked" in codes(audit(ds, NOV).results[0])
