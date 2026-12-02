"""Payouts (the approval gate, request shape, test-mode only) and the simulation end to end."""

import json
from datetime import date

import httpx
import pytest

from conftest import NOV
from preflight.engine import audit
from preflight.inputs import RegexExtractor
from preflight.payouts import (
    Ledger,
    RazorpayX,
    execute,
    idempotency_key,
    payout_body,
    plan,
)
from preflight.sim.evaluate import evaluate
from preflight.sim.generate import simulate


def test_payout_body(co):
    ds = co.run([co.line("E1")])
    r = audit(ds, NOV).results[0]
    body = payout_body(NOV, r, "2323230000000000", "CLEAR")
    assert body["amount"] == 56_800 * 100 and body["purpose"] == "salary"
    assert body["mode"] == "IMPS" and body["currency"] == "INR"
    assert body["fund_account"]["bank_account"]["ifsc"] == "HDFC0001234"
    assert body["narration"] == "Salary Nov 2026" and len(body["reference_id"]) <= 40
    assert idempotency_key(NOV, r) == idempotency_key(NOV, r)


def test_held_lines_need_an_approval_that_matches_the_line(co, tmp_path):
    ds = co.run([co.line("E1"), co.line("E1", pf=1_800, net=58_000)])
    result = audit(ds, NOV)
    ledger = Ledger(tmp_path / "approvals.jsonl")
    assert [r.line.row for r in plan(result, ledger).blocked] == [2]
    with pytest.raises(ValueError):
        ledger.add(result.results[1], NOV, "", "")
    ledger.add(result.results[1], NOV, "Priya (Finance)", "PF fixed in next run")
    assert plan(result, ledger).blocked == []
    # Edit the line after approval: the approval no longer applies.
    ds = co.run([co.line("E1"), co.line("E1", pf=1_700, net=58_100)])
    assert [r.line.row for r in plan(audit(ds, NOV), ledger).blocked] == [2]


def test_live_keys_are_refused():
    with pytest.raises(ValueError):
        RazorpayX("rzp_live_abc", "secret")


def test_sending_uses_idempotency_header(co, tmp_path):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "pout_1", "status": "processing"})

    client = RazorpayX("rzp_test_abc", "secret", transport=httpx.MockTransport(handler))
    ds = co.run([co.line("E1"), co.line("E3")])
    out = tmp_path / "sent.jsonl"
    execute(audit(ds, NOV), Ledger(tmp_path / "a.jsonl"), "2323230000000000", out, client)
    assert len(seen) == 2 and all(r.headers["X-Payout-Idempotency"] for r in seen)
    assert seen[0].url == "https://api.razorpay.com/v1/payouts"
    record = json.loads(out.read_text().splitlines()[0])
    assert record["response"]["status"] == "processing"


@pytest.fixture(scope="module")
def sim_root(tmp_path_factory):
    root = tmp_path_factory.mktemp("sim")
    simulate(root, seed=11)
    return root


def test_simulation_rules_catch_every_non_bonus_error(sim_root):
    from preflight.model import Dataset

    ds = Dataset.load(sim_root)
    result = evaluate(sim_root, RegexExtractor(ds.employees), months=[date(2026, 11, 1)])
    non_bonus = {c: v for c, v in result["per_check"].items() if not c.startswith("one_time")}
    assert non_bonus and all(v["planted"] == v.get("caught", 0) for v in non_bonus.values())
    # The rules never hold a clean line; only reading of approvals can cause false alarms.
    assert all(code.startswith("one_time") for code in result["false_holds_by_check"])


def test_simulation_truth_rows_point_at_the_right_employee(sim_root):
    from preflight.model import load_register

    truth = json.loads((sim_root / "truth" / "2026-12.json").read_text())
    lines = load_register(sim_root / "payroll" / "2026-12.csv")
    for t in truth["errors"]:
        assert lines[t["row"] - 1].emp_id == t["emp_id"]
        assert t["impact"] > 0
