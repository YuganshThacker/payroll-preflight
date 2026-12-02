"""Payroll inputs: the emails that approve one-time payments.

Bonuses, incentives and joining bonuses arrive as free text ("pls add 25k
Diwali bonus for Neha in Nov"). An extractor turns each message into
instructions; it can be the AI or a keyword/regex baseline. Then fixed rules
decide what is actually approved:

- only messages from an approver on the company list count;
- a name must match exactly one employee (or the message gives the ID);
- the payment month must be this run;
- later messages replace or cancel earlier ones for the same employee.

The extractor only reads. It never decides whether money is approved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from email.utils import parseaddr
from typing import Protocol

from .model import Employee, month_key

KINDS = ("festival_bonus", "performance_bonus", "joining_bonus", "referral_bonus",
         "incentive", "other")
ACTIONS = ("add", "replace", "cancel")


@dataclass(frozen=True)
class Message:
    index: int
    sender: str  # email address, lower-cased
    sent: date | None
    subject: str
    body: str


@dataclass(frozen=True)
class Instruction:
    employee_id: str | None
    employee_name: str | None
    amount: int
    kind: str
    action: str  # add | replace | cancel
    pay_month: str | None  # "YYYY-MM"; None means "this run"
    evidence: str | None = None  # the words in the email this instruction rests on


class Extractor(Protocol):
    name: str

    def extract(self, message: Message, run_month: date) -> list[Instruction]: ...


_SEPARATOR = re.compile(r"^-{5,}\s*$", re.MULTILINE)


def parse_messages(text: str) -> list[Message]:
    """Messages are separated by a line of dashes; each starts with headers."""
    out = []
    for i, block in enumerate(b.strip() for b in _SEPARATOR.split(text)):
        if not block:
            continue
        head, _, body = block.partition("\n\n")
        headers = {}
        for line in head.splitlines():
            key, sep, value = line.partition(":")
            if sep:
                headers[key.strip().lower()] = value.strip()
        sent = None
        if headers.get("date"):
            try:
                sent = date.fromisoformat(headers["date"][:10])
            except ValueError:
                sent = None
        out.append(Message(
            index=i,
            sender=parseaddr(headers.get("from", ""))[1].lower(),
            sent=sent,
            subject=headers.get("subject", ""),
            body=body.strip(),
        ))
    return out


# --------------------------------------------------------------------------
# Rules: from instructions to approved amounts
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Approved:
    emp_id: str
    kind: str
    amount: int
    message_index: int
    sender: str = ""
    sent: date | None = None
    evidence: str | None = None


@dataclass
class InputsOutcome:
    approved: dict[str, int]  # emp_id -> total approved one-time pay this run
    detail: dict[str, list[Approved]]
    notes: list[str] = field(default_factory=list)  # what the rules refused, and why
    refused: dict[str, list[str]] = field(default_factory=dict)  # emp_id -> why, for reasons

    def citation(self, emp_id: str) -> str:
        """Who approved this employee's one-time pay, when, and in what words."""
        parts = []
        for a in self.detail.get(emp_id, []):
            when = f" on {a.sent:%d %b}" if a.sent else ""
            quote = ""
            if a.evidence:
                text = a.evidence if len(a.evidence) <= 110 else a.evidence[:107] + "..."
                quote = f": \u201c{text}\u201d"
            parts.append(f"{a.sender or 'an approver'}{when}{quote}")
        return "; ".join(parts)


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z ]", " ", name.lower())).strip()


class Roster:
    def __init__(self, employees: dict[str, Employee]):
        self.by_id = employees
        self.by_name: dict[str, list[str]] = {}
        for e in employees.values():
            self.by_name.setdefault(_norm(e.name), []).append(e.emp_id)

    def resolve(self, emp_id: str | None, name: str | None) -> tuple[str | None, str]:
        if emp_id:
            eid = emp_id.strip().upper()
            if eid in self.by_id:
                return eid, ""
            return None, f"no employee with ID {emp_id}"
        if name:
            matches = self.by_name.get(_norm(name), [])
            if len(matches) == 1:
                return matches[0], ""
            if not matches:
                return None, f"no employee named {name!r}"
            return None, f"{name!r} matches {len(matches)} employees"
        return None, "no employee named"


def approve(
    messages: list[Message],
    extracted: dict[int, list[Instruction]],
    roster: Roster,
    approvers: tuple[str, ...],
    run_month: date,
) -> InputsOutcome:
    run = month_key(run_month)
    entries: dict[tuple[str, str], Approved] = {}
    notes: list[str] = []
    refused: dict[str, list[str]] = {}

    def refuse(ins: Instruction, why: str) -> None:
        emp_id, _ = roster.resolve(ins.employee_id, ins.employee_name)
        if emp_id:
            refused.setdefault(emp_id, []).append(why)
    ordered = sorted(messages, key=lambda m: (m.sent or date.min, m.index))
    for msg in ordered:
        instructions = extracted.get(msg.index, [])
        if not instructions:
            continue
        if msg.sender not in approvers:
            for ins in instructions:
                who = ins.employee_id or ins.employee_name or "someone"
                notes.append(f"Ignored: {msg.sender or 'unknown sender'} is not an approver "
                             f"(asked for ₹{ins.amount:,} for {who}).")
                refuse(ins, f"A request for ₹{ins.amount:,} came from "
                            f"{msg.sender or 'an unknown sender'}, who is not an approver.")
            continue
        for ins in instructions:
            if ins.pay_month and ins.pay_month != run:
                notes.append(f"Not this run: ₹{ins.amount:,} for "
                             f"{ins.employee_id or ins.employee_name} is for {ins.pay_month}.")
                refuse(ins, f"₹{ins.amount:,} was approved for {ins.pay_month}, not this run.")
                continue
            emp_id, why = roster.resolve(ins.employee_id, ins.employee_name)
            if emp_id is None:
                notes.append(f"Unmatched: ₹{ins.amount:,} instruction ({why}).")
                continue
            key = (emp_id, ins.kind)
            mine = [k for k in entries if k[0] == emp_id]
            if ins.action in ("replace", "cancel") and key not in entries and len(mine) == 1:
                key = mine[0]  # the correction names a different kind; one entry to fix
            if ins.action == "cancel":
                if entries.pop(key, None):
                    refused.setdefault(emp_id, []).append(
                        f"{msg.sender} cancelled it{f' on {msg.sent:%d %b}' if msg.sent else ''}.")
            elif ins.action == "replace" or key not in entries:
                entries[key] = Approved(emp_id, key[1], ins.amount, msg.index, msg.sender,
                                        msg.sent, ins.evidence)
            else:  # a second "add" of the same kind adds up
                prev = entries[key]
                entries[key] = Approved(emp_id, key[1], prev.amount + ins.amount, msg.index,
                                        msg.sender, msg.sent, ins.evidence)
    approved: dict[str, int] = {}
    detail: dict[str, list[Approved]] = {}
    for (emp_id, _), a in entries.items():
        approved[emp_id] = approved.get(emp_id, 0) + a.amount
        detail.setdefault(emp_id, []).append(a)
    return InputsOutcome(approved=approved, detail=detail, notes=notes, refused=refused)


def read_inputs(text: str, extractor: Extractor, roster: Roster, approvers: tuple[str, ...],
                run_month: date) -> InputsOutcome:
    messages = parse_messages(text)
    extracted = {m.index: extractor.extract(m, run_month) for m in messages}
    return approve(messages, extracted, roster, approvers, run_month)


# --------------------------------------------------------------------------
# Baseline extractor: keywords and regular expressions
# --------------------------------------------------------------------------

_AMOUNT = re.compile(
    r"(?:₹|rs\.?|inr)\s*(\d[\d,]*(?:\.\d+)?)\s*(k|lakhs?|lacs?|l)?\b"
    r"|\b(\d[\d,]*(?:\.\d+)?)\s*(k|lakhs?|lacs?)\b"
    r"|\b(\d{1,3}(?:,\d{2,3})+)\b",  # bare grouped figures: 15,000 or 1,20,000
    re.IGNORECASE,
)
_EMP_ID = re.compile(r"\bEMP\d{4}\b", re.IGNORECASE)
_CANCEL = re.compile(r"\b(cancel\w*|don'?t (?:pay|process)|do not (?:pay|process)|"
                     r"withdraw\w*|skip|drop)\b", re.IGNORECASE)
_REPLACE = re.compile(r"\b(correction|corrected|revis\w*|instead|should be|change it to|"
                      r"update(?:d)? (?:the )?amount)\b", re.IGNORECASE)
_KIND_WORDS = (
    ("festival_bonus", re.compile(r"diwali|festival|festive", re.I)),
    ("joining_bonus", re.compile(r"joining|sign[- ]?on", re.I)),
    ("referral_bonus", re.compile(r"referral", re.I)),
    ("incentive", re.compile(r"incentive|commission|sales", re.I)),
    ("performance_bonus", re.compile(r"performance|bonus", re.I)),
)


def _amount_value(number: str, unit: str | None) -> int:
    value = float(number.replace(",", ""))
    unit = (unit or "").lower()
    if unit == "k":
        value *= 1_000
    elif unit.startswith(("lakh", "lac")) or unit == "l":
        value *= 100_000
    return round(value)


_NUMBER_WORDS = {
    **{w: i for i, w in enumerate((
        "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
        "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
        "eighteen", "nineteen"))},
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}
_SCALES = {"hundred": 100, "thousand": 1_000, "lakh": 100_000, "lakhs": 100_000,
           "lac": 100_000, "lacs": 100_000, "crore": 10_000_000, "crores": 10_000_000}


def _word_amounts(text: str) -> set[int]:
    """'one lakh twenty-five thousand' -> 125000. Every run of number words is read."""
    found: set[int] = set()
    total = current = 0
    in_run = False
    for word in re.findall(r"[a-z]+", text.lower()):
        if word in _NUMBER_WORDS:
            current += _NUMBER_WORDS[word]
            in_run = True
        elif word == "hundred" and in_run:
            current *= 100
        elif word in _SCALES and in_run:
            total += max(current, 1) * _SCALES[word]
            current = 0
        elif word == "and" and in_run:
            continue
        else:
            if in_run and total + current:
                found.add(total + current)
            total = current = 0
            in_run = False
    if in_run and total + current:
        found.add(total + current)
    return found


def amounts_in(text: str) -> set[int]:
    """Every rupee figure written in the text: ₹25,000, Rs. 5000, 25k, 1.2 lakh, words."""
    found = {_amount_value(m.group(1) or m.group(3) or m.group(5), m.group(2) or m.group(4))
             for m in _AMOUNT.finditer(text)}
    # Bare figures such as "| 20700", but never a fragment of "7,500" or "1.5".
    found |= {int(n) for n in re.findall(r"(?<![\d,.])\d{3,9}(?![\d,.]\d)", text)}
    return {n for n in found | _word_amounts(text) if n > 0}


class RegexExtractor:
    """A fair keyword baseline: IDs, roster names, amounts, a few action words.

    It works segment by segment (lines and sentences). When a segment has one
    amount and several people, everyone gets that amount; otherwise people and
    amounts pair up in order.
    """

    name = "regex"

    def __init__(self, employees: dict[str, Employee]):
        self._names = sorted({e.name for e in employees.values()}, key=len, reverse=True)
        self._name_re = re.compile(
            r"\b(" + "|".join(re.escape(n) for n in self._names) + r")\b", re.IGNORECASE)

    def extract(self, message: Message, run_month: date) -> list[Instruction]:
        out: list[Instruction] = []
        context_kind = self._kind(message.subject + " " + message.body)
        # Lines and sentences; "Rs." is an abbreviation, not the end of a sentence.
        for segment in re.split(r"\n|(?<=[.!?])(?<![Rr]s\.)\s+", message.body):
            people: list[tuple[int, str | None, str | None]] = []
            for m in _EMP_ID.finditer(segment):
                people.append((m.start(), m.group(0).upper(), None))
            for m in self._name_re.finditer(segment):
                if not any(abs(m.start() - p[0]) < 40 and p[1] for p in people):
                    people.append((m.start(), None, m.group(0)))
            people.sort()
            amounts = [_amount_value(m.group(1) or m.group(3) or m.group(5),
                                     m.group(2) or m.group(4))
                       for m in _AMOUNT.finditer(segment)]
            if not people or not amounts:
                continue
            action = ("cancel" if _CANCEL.search(segment)
                      else "replace" if _REPLACE.search(segment) else "add")
            kind = self._kind(segment) or context_kind or "other"
            pairs = ([(p, amounts[0]) for p in people] if len(amounts) == 1
                     else list(zip(people, amounts, strict=False)))
            for (_, emp_id, name), amount in pairs:
                out.append(Instruction(emp_id, name, amount, kind, action, None,
                                       segment.strip()))
        return out

    @staticmethod
    def _kind(text: str) -> str | None:
        for kind, pattern in _KIND_WORDS:
            if pattern.search(text):
                return kind
        return None


class NoInputs:
    """Rules only: nothing is read, so every one-time payment needs a person."""

    name = "none"

    def extract(self, message: Message, run_month: date) -> list[Instruction]:
        return []
