"""Inputs: the approval rules, the regex baseline, and the AI adapters (no network)."""

import json
from datetime import date
from types import SimpleNamespace

from conftest import BOSS, EMPLOYEES
from preflight.inputs import (
    Instruction,
    Message,
    RegexExtractor,
    Roster,
    approve,
    parse_messages,
)
from preflight.llm import CachedExtractor, ClaudeExtractor, OpenAIExtractor, parse_output

NOV = date(2026, 11, 1)
EMPS = {e.emp_id: e for e in EMPLOYEES}


def msg(i, body, sender=BOSS, day=5):
    return Message(i, sender, date(2026, 11, day), "s", body)


def ins(name, amount, action="add", kind="performance_bonus", pay_month=None, emp_id=None):
    return Instruction(emp_id, name, amount, kind, action, pay_month)


def test_parse_messages():
    text = ("From: Boss <boss@co.example>\nDate: 2026-11-05\nSubject: Hi\n\nBody one\n\n-----\n\n"
            "From: x@y.z\nDate: 2026-11-06\nSubject: Two\n\nBody two")
    ms = parse_messages(text)
    assert [m.sender for m in ms] == ["boss@co.example", "x@y.z"]
    assert ms[0].sent == date(2026, 11, 5) and ms[1].body == "Body two"


class TestApprovalRules:
    roster = Roster(EMPS)

    def run(self, messages, extracted):
        return approve(messages, extracted, self.roster, (BOSS,), NOV)

    def test_later_correction_replaces(self):
        out = self.run([msg(0, "", day=3), msg(1, "", day=9)],
                       {0: [ins("Asha Rao", 25_000)], 1: [ins("Asha Rao", 20_000, "replace")]})
        assert out.approved == {"E1": 20_000}

    def test_order_is_by_date_not_position(self):
        out = self.run([msg(0, "", day=9), msg(1, "", day=3)],
                       {0: [ins("Asha Rao", 20_000, "replace")], 1: [ins("Asha Rao", 25_000)]})
        assert out.approved == {"E1": 20_000}

    def test_cancel_removes(self):
        out = self.run([msg(0, "", day=3), msg(1, "", day=9)],
                       {0: [ins("Asha Rao", 25_000)], 1: [ins("Asha Rao", 25_000, "cancel")]})
        assert out.approved == {}

    def test_correction_with_a_different_kind_still_applies(self):
        out = self.run([msg(0, "", day=3), msg(1, "", day=9)],
                       {0: [ins("Asha Rao", 25_000, kind="festival_bonus")],
                        1: [ins("Asha Rao", 20_000, "replace", kind="performance_bonus")]})
        assert out.approved == {"E1": 20_000}

    def test_two_payments_add_up(self):
        out = self.run([msg(0, "")], {0: [ins("Asha Rao", 5_000, kind="referral_bonus"),
                                          ins("Asha Rao", 18_000)]})
        assert out.approved == {"E1": 23_000}

    def test_non_approver_is_ignored(self):
        out = self.run([msg(0, "", sender="someone@co.example")], {0: [ins("Asha Rao", 9_000)]})
        assert out.approved == {} and "not an approver" in out.notes[0]

    def test_next_month_is_not_this_run(self):
        out = self.run([msg(0, "")], {0: [ins("Asha Rao", 9_000, pay_month="2026-12")]})
        assert out.approved == {} and "2026-12" in out.notes[0]

    def test_unknown_or_partial_names_do_not_match(self):
        out = self.run([msg(0, "")], {0: [ins("Asha", 9_000), ins("Nobody", 1_000)]})
        assert out.approved == {} and len(out.notes) == 2

    def test_id_wins(self):
        out = self.run([msg(0, "")], {0: [ins(None, 9_000, emp_id="e3")]})
        assert out.approved == {"E3": 9_000}


class TestRegexBaseline:
    ex = RegexExtractor(EMPS)

    def amounts(self, body):
        return [(i.employee_name or i.employee_id, i.amount, i.action)
                for i in self.ex.extract(msg(0, body), NOV)]

    def test_formats(self):
        assert self.amounts("Bonus ₹25,000 for Asha Rao") == [("Asha Rao", 25_000, "add")]
        assert self.amounts("bonus 25k for Asha Rao") == [("Asha Rao", 25_000, "add")]
        assert self.amounts("1.2 lakh bonus, Asha Rao") == [("Asha Rao", 120_000, "add")]
        assert self.amounts("Rs. 7500 for Asha Rao") == [("Asha Rao", 7_500, "add")]
        assert self.amounts("- Asha Rao: 1,20,000") == [("Asha Rao", 120_000, "add")]

    def test_each(self):
        got = self.amounts("₹10,000 each for Asha Rao, Ravi Kumar and Imran Khan.")
        assert [g[1] for g in got] == [10_000] * 3

    def test_lines_pair_up(self):
        got = self.amounts("- Asha Rao: 12,400\n- Ravi Kumar: 8,150")
        assert got == [("Asha Rao", 12_400, "add"), ("Ravi Kumar", 8_150, "add")]

    def test_actions(self):
        assert self.amounts("Correction: Asha Rao's bonus should be ₹20,000")[0][2] == "replace"
        assert self.amounts("Don't process Asha Rao's ₹5,000 bonus")[0][2] == "cancel"

    def test_known_weakness_words_are_missed(self):
        assert self.amounts("a joining bonus of fifty thousand rupees for Asha Rao") == []


# --- AI adapters, with fake clients ------------------------------------------

GOOD = json.dumps({"instructions": [
    {"employee_id": "E1", "employee_name": "Asha Rao", "amount": 25000, "kind": "festival_bonus",
     "action": "add", "pay_month": None},
    {"employee_id": None, "employee_name": "Ravi Kumar", "amount": -5, "kind": "incentive",
     "action": "add", "pay_month": None},  # negative: dropped
    {"employee_id": None, "employee_name": "Imran Khan", "amount": 9000, "kind": "lottery",
     "action": "add", "pay_month": None},  # unknown kind: dropped
]})


def test_parse_output_keeps_only_valid_items():
    out = parse_output(GOOD)
    assert len(out) == 1 and out[0].amount == 25_000 and out[0].employee_id == "E1"


class FakeAnthropic:
    def __init__(self, text, stop="end_turn"):
        self.seen = {}
        block = SimpleNamespace(type="text", text=text)
        response = SimpleNamespace(content=[block], stop_reason=stop,
                                   usage=SimpleNamespace(input_tokens=300, output_tokens=60))

        def create(**kwargs):
            self.seen = kwargs
            return response

        self.beta = SimpleNamespace(messages=SimpleNamespace(create=create))


def test_claude_extractor_request_shape():
    fake = FakeAnthropic(GOOD)
    out = ClaudeExtractor(client=fake).extract(msg(0, "body"), NOV)
    assert [i.employee_name for i in out] == ["Asha Rao"]
    sent = fake.seen
    assert sent["model"] == "claude-opus-5-5"
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert sent["output_config"]["effort"] == "low"
    assert sent["fallbacks"] == "default"
    assert "2026-11" in sent["messages"][0]["content"]


def test_claude_refusal_extracts_nothing():
    fake = FakeAnthropic("", stop="refusal")
    assert ClaudeExtractor(client=fake).extract(msg(0, "body"), NOV) == []


def test_openai_extractor():
    message = SimpleNamespace(content=GOOD)
    response = SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")],
                               usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1))
    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kw: response)))
    assert len(OpenAIExtractor(client=fake).extract(msg(0, "body"), NOV)) == 1


def test_cache_avoids_a_second_call(tmp_path):
    fake = FakeAnthropic(GOOD)
    inner = ClaudeExtractor(client=fake)
    cached = CachedExtractor(inner, tmp_path / "c.json")
    first = cached.extract(msg(0, "body"), NOV)
    again = CachedExtractor(inner, tmp_path / "c.json").extract(msg(0, "body"), NOV)
    assert first == again and inner.calls == 1
