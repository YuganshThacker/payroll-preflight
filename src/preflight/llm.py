"""The AI extractor: reads one payroll-input email, returns instructions.

Its output is a JSON-schema-checked list. It does not see the payroll, does
not know what was paid, and cannot approve anything: inputs.approve() and the
engine's rules do that. Providers are imported lazily, so the rest of the tool
runs without any SDK installed.
"""

from __future__ import annotations

import json
import os
from datetime import date
from typing import Any

from .inputs import ACTIONS, KINDS, Instruction, Message
from .model import month_key

SYSTEM = """You read payroll-input emails for an Indian company's payroll team.
Extract every instruction to pay, change or cancel a one-time payment (bonus,
incentive, joining bonus, referral bonus) for a named employee.

Rules:
- One instruction per employee per payment. "₹10,000 each for A, B and C" is three.
- amount: whole rupees as an integer. "25k" = 25000, "1.2 lakh" = 120000,
  "fifty thousand" = 50000.
- action: "add" for a new payment; "replace" when the email corrects or changes
  an amount given earlier (use the new amount); "cancel" when a payment should
  not be made.
- pay_month: the month the payment should be paid in, as YYYY-MM, when the email
  says it should be paid in a different month than the run; otherwise null.
- employee_id: the ID exactly as written (like EMP0123) or null.
  employee_name: the full name exactly as written, or null.
- Ignore salaries, CTC figures, revised pay already updated in the HR system,
  reimbursements, reminders and anything that is not a one-time payment.
- If the email has nothing to pay, return an empty list."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "instructions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "employee_id": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "employee_name": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "amount": {"type": "integer"},
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "action": {"type": "string", "enum": list(ACTIONS)},
                    "pay_month": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                },
                "required": ["employee_id", "employee_name", "amount", "kind", "action",
                             "pay_month"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["instructions"],
    "additionalProperties": False,
}


def _prompt(message: Message, run_month: date) -> str:
    return (f"Payroll run month: {month_key(run_month)}\n"
            f"Email date: {message.sent.isoformat() if message.sent else 'unknown'}\n"
            f"Subject: {message.subject}\n\n{message.body}")


def parse_output(text: str) -> list[Instruction]:
    """Validate the model's JSON; anything malformed is dropped, never guessed."""
    data = json.loads(text)
    out = []
    for item in data.get("instructions", []):
        amount = item.get("amount")
        if not isinstance(amount, int) or amount <= 0:
            continue
        if item.get("kind") not in KINDS or item.get("action") not in ACTIONS:
            continue
        pay_month = item.get("pay_month")
        if pay_month is not None and not (isinstance(pay_month, str) and len(pay_month) == 7):
            pay_month = None
        out.append(Instruction(
            employee_id=item.get("employee_id") or None,
            employee_name=item.get("employee_name") or None,
            amount=amount, kind=item["kind"], action=item["action"], pay_month=pay_month,
        ))
    return out


class ClaudeExtractor:
    """Claude via the Anthropic SDK, with structured outputs.

    Model: claude-opus-5-5 by default (PREFLIGHT_CLAUDE_MODEL overrides). Effort
    is "low": this is a short extraction, not open-ended reasoning. Server-side
    fallbacks are on, so a declined request is retried on another model inside
    the same call.
    """

    name = "claude"

    def __init__(self, client: Any = None, model: str | None = None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        self.client = client
        self.model = model or os.environ.get("PREFLIGHT_CLAUDE_MODEL", "claude-opus-5-5")
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    def extract(self, message: Message, run_month: date) -> list[Instruction]:
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=4000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=SYSTEM,
            messages=[{"role": "user", "content": _prompt(message, run_month)}],
            output_config={"effort": "low",
                           "format": {"type": "json_schema", "schema": SCHEMA}},
        )
        self.calls += 1
        usage = getattr(response, "usage", None)
        if usage is not None:
            self.input_tokens += getattr(usage, "input_tokens", 0) or 0
            self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        if response.stop_reason in ("refusal", "max_tokens"):
            return []  # nothing extracted -> any related payment stays held
        text = next((b.text for b in response.content if b.type == "text"), "")
        return parse_output(text) if text else []


class OpenAIExtractor:
    """OpenAI chat completions with a strict JSON schema."""

    name = "openai"

    def __init__(self, client: Any = None, model: str | None = None):
        if client is None:
            import openai

            client = openai.OpenAI()
        self.client = client
        self.model = model or os.environ.get("PREFLIGHT_OPENAI_MODEL", "gpt-5-mini")
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    def extract(self, message: Message, run_month: date) -> list[Instruction]:
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": SYSTEM},
                      {"role": "user", "content": _prompt(message, run_month)}],
            response_format={"type": "json_schema", "json_schema": {
                "name": "payroll_inputs", "strict": True, "schema": SCHEMA}},
        )
        self.calls += 1
        usage = getattr(response, "usage", None)
        if usage is not None:
            self.input_tokens += getattr(usage, "prompt_tokens", 0) or 0
            self.output_tokens += getattr(usage, "completion_tokens", 0) or 0
        choice = response.choices[0]
        if choice.finish_reason != "stop" or not choice.message.content:
            return []
        return parse_output(choice.message.content)


class CachedExtractor:
    """Wraps an extractor and remembers answers on disk, keyed by message text.

    Lets the evaluation be re-run, and audited, without paying for the same
    call twice. The cache file is plain JSON and is committed with the results.
    """

    def __init__(self, inner: Any, path: os.PathLike[str] | str):
        from pathlib import Path

        self.inner = inner
        self.name = inner.name
        self.path = Path(path)
        self.cache: dict[str, list[dict[str, Any]]] = (
            json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {})
        self.hits = 0

    def _key(self, message: Message, run_month: date) -> str:
        import hashlib

        payload = f"{getattr(self.inner, 'model', '')}|{_prompt(message, run_month)}"
        return hashlib.sha256(payload.encode()).hexdigest()[:24]

    def extract(self, message: Message, run_month: date) -> list[Instruction]:
        key = self._key(message, run_month)
        if key in self.cache:
            self.hits += 1
            return [Instruction(**i) for i in self.cache[key]]
        result = self.inner.extract(message, run_month)
        self.cache[key] = [i.__dict__ for i in result]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.cache, indent=1, sort_keys=True), encoding="utf-8")
        return result
