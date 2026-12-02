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
from preflight.llm import (
    CachedExtractor,
    ClaudeExtractor,
    OpenAIExtractor,
    parse_output,
    prefetch,
)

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

EMAIL = "Please add a Diwali bonus of ₹25,000 for Asha Rao (E1) in the November payroll."


def item(name, amount, evidence, kind="festival_bonus", emp_id=None):
    return {"employee_id": emp_id, "employee_name": name, "amount": amount, "kind": kind,
            "action": "add", "pay_month": None, "evidence": evidence}


GOOD = json.dumps({"instructions": [
    item("Asha Rao", 25000, "Diwali bonus of ₹25,000 for Asha Rao", emp_id="E1"),
    item("Ravi Kumar", -5, "x"),  # negative amount: dropped
    item("Imran Khan", 9000, "x", kind="lottery"),  # unknown kind: dropped
]})


def test_parse_output_keeps_only_valid_items():
    out, dropped = parse_output(GOOD)
    assert dropped == 0
    assert len(out) == 1 and out[0].amount == 25_000 and out[0].employee_id == "E1"
    assert out[0].evidence == "Diwali bonus of ₹25,000 for Asha Rao"


def test_a_list_quote_with_gaps_is_grounded_but_not_a_made_up_one():
    email = "Approved: Diwali bonus of Rs. 5000 each for EMP0373, Kavya Verma and Asha Rao."
    good = json.dumps({"instructions": [
        item("Kavya Verma", 5000, "Diwali bonus of Rs. 5000 each for Kavya Verma"),
        item("Asha Rao", 5000, "Rs. 5000 each for Kavya Verma"),  # real words, wrong person
        item("Asha Rao", 50000, "Rs. 50000 each for Asha Rao"),  # figure not in the email
        item("Asha Rao", 5000, "each for Asha Rao Diwali"),  # words out of order
    ]})
    out, dropped = parse_output(good, email)
    assert [i.employee_name for i in out] == ["Kavya Verma"] and dropped == 3


def test_an_amount_and_a_name_cannot_be_stitched_across_sentences():
    email = "Diwali bonus ₹5,000 for Asha Rao. Kavya Verma's CTC is ₹14,50,000 per annum."
    text = json.dumps({"instructions": [
        item("Kavya Verma", 5000, "₹5,000 for Asha Rao. Kavya Verma"),  # verbatim: allowed
        item("Kavya Verma", 5000, "₹5,000 for Kavya Verma"),  # gap spans two sentences
    ]})
    out, dropped = parse_output(text, email)
    assert len(out) == 1 and dropped == 1


def test_the_approved_amount_must_be_written_in_the_quote():
    email = "Please add a referral bonus of ₹50,000 for Asha Rao in the October payroll."
    text = json.dumps({"instructions": [
        item("Asha Rao", 500000, "referral bonus of ₹50,000 for Asha Rao"),  # misread x10
        item("Asha Rao", 50000, "referral bonus of ₹50,000 for Asha Rao"),
    ]})
    out, dropped = parse_output(text, email)
    assert [i.amount for i in out] == [50_000] and dropped == 1


def test_amounts_in_text():
    from preflight.inputs import amounts_in

    assert amounts_in("Rs 7,500/-") == {7_500}
    assert amounts_in("forty-five thousand rupees, not Rs 62,000/-") == {45_000, 62_000}
    assert amounts_in("one lakh twenty thousand") == {120_000}
    assert amounts_in("₹1.2 lakh or 25k or | 20700") == {120_000, 25_000, 20_700}


def test_a_quote_not_in_the_email_is_dropped():
    made_up = json.dumps({"instructions": [
        item("Asha Rao", 25000, "diwali  bonus of ₹25,000\nfor ASHA RAO"),  # same words: kept
        item("Ravi Kumar", 50000, "₹50,000 retention bonus for Ravi Kumar"),  # not there
        item("Imran Khan", 9000, ""),  # no quote at all
    ]})
    out, dropped = parse_output(made_up, EMAIL)
    assert [i.employee_name for i in out] == ["Asha Rao"] and dropped == 2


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
    ex = ClaudeExtractor(client=fake)
    out = ex.extract(msg(0, EMAIL), NOV)
    assert [i.employee_name for i in out] == ["Asha Rao"]
    sent = fake.seen
    assert sent["model"] == "claude-opus-5-5"
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert "evidence" in sent["output_config"]["format"]["schema"]["properties"][
        "instructions"]["items"]["required"]
    assert sent["output_config"]["effort"] == "low"
    assert sent["fallbacks"] == "default"
    assert "2026-11" in sent["messages"][0]["content"]
    assert ex.calls == 1 and ex.input_tokens == 300


def test_claude_refusal_extracts_nothing():
    fake = FakeAnthropic("", stop="refusal")
    assert ClaudeExtractor(client=fake).extract(msg(0, EMAIL), NOV) == []


def fake_openai(content, seen=None):
    message = SimpleNamespace(content=content)
    response = SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")],
                               usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1))

    def create(**kwargs):
        if seen is not None:
            seen.update(kwargs)
        return response

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def test_openai_extractor():
    seen = {}
    out = OpenAIExtractor(client=fake_openai(GOOD, seen), model="gpt-5-mini").extract(
        msg(0, EMAIL), NOV)
    assert len(out) == 1
    assert seen["reasoning_effort"] == "low"
    assert seen["response_format"]["json_schema"]["strict"] is True


def test_cache_avoids_a_second_call(tmp_path):
    inner = ClaudeExtractor(client=FakeAnthropic(GOOD))
    cached = CachedExtractor(inner, tmp_path / "c.json")
    first = cached.extract(msg(0, EMAIL), NOV)
    again = CachedExtractor(inner, tmp_path / "c.json").extract(msg(0, EMAIL), NOV)
    assert first == again and inner.calls == 1


def test_a_cancellation_may_carry_no_amount():
    text = json.dumps({"instructions": [
        {**item("Asha Rao", 0, "cancel the bonus for Asha Rao"), "action": "cancel"},
        item("Ravi Kumar", 0, "bonus for Ravi Kumar"),  # an add with no amount: dropped
    ]})
    out, _ = parse_output(text, "Please cancel the bonus for Asha Rao. A bonus for Ravi Kumar")
    assert [(i.employee_name, i.action, i.amount) for i in out] == [("Asha Rao", "cancel", 0)]


def test_prefetch_runs_in_parallel_and_fails_safe(tmp_path):
    answer = json.dumps(
        {"instructions": [item("Asha Rao", 1000, "₹1,000 for Asha Rao", kind="incentive")]})

    class Flaky:
        name, model = "flaky", "m"
        input_tokens = output_tokens = 0

        def raw(self, message, run_month):
            if "boom" in message.body:
                raise RuntimeError("network down")
            return answer

    cached = CachedExtractor(Flaky(), tmp_path / "c.json")
    stats = prefetch(cached, [(msg(i, f"mail {i}: ₹1,000 for Asha Rao"), NOV) for i in range(5)]
                     + [(msg(9, "boom"), NOV)], workers=4)
    assert stats["emails_sent"] == 6 and stats["failures"] == 1
    assert len(cached.extract(msg(2, "mail 2: ₹1,000 for Asha Rao"), NOV)) == 1
    # A failed call is not cached, so the next run asks again.
    assert cached.key(msg(9, "boom"), NOV) not in cached.cache
