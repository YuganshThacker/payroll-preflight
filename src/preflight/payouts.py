"""From audit decisions to RazorpayX payouts, with a person in the loop.

- CLEAR lines are paid.
- HOLD and VERIFY lines are paid only after a named person approves that exact
  line. The approval stores the line's fingerprint, so editing the line after
  approval voids it.
- WARN does not block payment.

Payouts use the RazorpayX composite payout API (POST /v1/payouts with an inline
fund account). The default is a dry run that writes the exact request bodies.
Sending needs test-mode keys: a live key is refused.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from .engine import AuditResult
from .model import LineResult, month_key

PAYOUTS_URL = "https://api.razorpay.com/v1/payouts"
IMPS_LIMIT = 500_000  # rupees; above this, NEFT


@dataclass(frozen=True)
class Approval:
    month: str
    emp_id: str
    row: int
    fingerprint: str
    approver: str
    reason: str
    at: str


class Ledger:
    """Append-only approvals file: who released which held line, and why."""

    def __init__(self, path: Path):
        self.path = path

    def all(self) -> list[Approval]:
        if not self.path.exists():
            return []
        return [Approval(**json.loads(line)) for line in
                self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def add(self, result: LineResult, month: date, approver: str, reason: str) -> Approval:
        if not approver.strip() or not reason.strip():
            raise ValueError("an approval needs the approver's name and a reason")
        approval = Approval(
            month=month_key(month), emp_id=result.line.emp_id, row=result.line.row,
            fingerprint=result.line.fingerprint(), approver=approver.strip(),
            reason=reason.strip(), at=datetime.now(UTC).isoformat(timespec="seconds"),
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(approval)) + "\n")
        return approval

    def releases(self, result: LineResult, month: date) -> Approval | None:
        for a in reversed(self.all()):
            if (a.month == month_key(month) and a.row == result.line.row
                    and a.emp_id == result.line.emp_id
                    and a.fingerprint == result.line.fingerprint()):
                return a
        return None


def idempotency_key(month: date, result: LineResult) -> str:
    """Same month, employee, amount and account -> same key -> paid at most once."""
    line = result.line
    raw = f"{month_key(month)}|{line.emp_id}|{line.net}|{line.bank_account}|{line.ifsc}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _safe(text: str, allowed: str, limit: int) -> str:
    return re.sub(f"[^{allowed}]", " ", text)[:limit].strip()


def payout_body(month: date, result: LineResult, account_number: str,
                decision: str) -> dict[str, Any]:
    line = result.line
    return {
        "account_number": account_number,
        "amount": line.net * 100,  # paise
        "currency": "INR",
        "mode": "IMPS" if line.net <= IMPS_LIMIT else "NEFT",
        "purpose": "salary",
        "fund_account": {
            "account_type": "bank_account",
            "bank_account": {
                "name": _safe(line.name, r"a-zA-Z0-9 '\-_/().", 120),
                "ifsc": line.ifsc,
                "account_number": line.bank_account,
            },
            "contact": {
                "name": _safe(line.name, r"a-zA-Z0-9 '\-_/().", 50),
                "type": "employee",
                "reference_id": line.emp_id,
            },
        },
        "queue_if_low_balance": True,
        "reference_id": f"{month_key(month)}-{line.emp_id}"[:40],
        "narration": _safe(f"Salary {month:%b %Y}", "a-zA-Z0-9 ", 30),
        "notes": {"preflight": decision, "row": str(line.row)},
    }


@dataclass
class PayoutPlan:
    to_pay: list[tuple[LineResult, str]]  # (result, "CLEAR" or "APPROVED")
    blocked: list[LineResult]

    @property
    def total(self) -> int:
        return sum(r.line.net for r, _ in self.to_pay)


def plan(audit: AuditResult, ledger: Ledger) -> PayoutPlan:
    to_pay, blocked = [], []
    for r in audit.results:
        if r.decision == "CLEAR":
            to_pay.append((r, "CLEAR"))
        elif ledger.releases(r, audit.month):
            to_pay.append((r, "APPROVED"))
        else:
            blocked.append(r)
    return PayoutPlan(to_pay, blocked)


class RazorpayX:
    """Minimal RazorpayX client. Test mode only."""

    def __init__(self, key_id: str, key_secret: str, transport: Any = None):
        if not key_id.startswith("rzp_test_"):
            raise ValueError("refusing a non-test RazorpayX key: this tool only sends in "
                             "test mode")
        import httpx

        self.client = httpx.Client(auth=(key_id, key_secret), timeout=30.0,
                                   transport=transport)

    @classmethod
    def from_env(cls) -> RazorpayX:
        return cls(os.environ["RAZORPAYX_KEY_ID"], os.environ["RAZORPAYX_KEY_SECRET"])

    def create_payout(self, body: dict[str, Any], key: str) -> dict[str, Any]:
        response = self.client.post(PAYOUTS_URL, json=body,
                                    headers={"X-Payout-Idempotency": key})
        response.raise_for_status()
        result: dict[str, Any] = response.json()
        return result


def execute(audit: AuditResult, ledger: Ledger, account_number: str, out: Path,
            client: RazorpayX | None = None) -> PayoutPlan:
    """Write every request (dry run), or send them when a client is given."""
    payout_plan = plan(audit, ledger)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for result, decision in payout_plan.to_pay:
            body = payout_body(audit.month, result, account_number, decision)
            key = idempotency_key(audit.month, result)
            record: dict[str, Any] = {"idempotency_key": key, "request": body}
            if client is not None:
                response = client.create_payout(body, key)
                record["response"] = {k: response.get(k) for k in ("id", "status", "utr")}
            fh.write(json.dumps(record) + "\n")
    return payout_plan
