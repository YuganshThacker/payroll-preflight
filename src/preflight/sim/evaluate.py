"""Score an audit against the planted errors in a simulated dataset.

A planted error counts as caught when its line is not cleared for payment
(HOLD or VERIFY). A false alarm is a HOLD on a line with nothing planted.
VERIFY on a clean line (a bank change, by design) is counted separately as a
verification request, not as a false alarm.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from ..engine import audit, inr
from ..inputs import Extractor
from ..model import Dataset, month_key
from .generate import AUDITED

MONEY_KINDS = ("overpaid", "underpaid", "statutory", "misdirected")


def evaluate(root: Path, extractor: Extractor, months: list[date] | None = None) -> dict[str, Any]:
    ds = Dataset.load(root)
    months = months or AUDITED
    per_code: dict[str, Counter[str]] = defaultdict(Counter)
    totals: Counter[str] = Counter()
    rupees: Counter[str] = Counter()
    false_holds: Counter[str] = Counter()
    false_examples: list[str] = []
    missed: list[dict[str, Any]] = []
    one_time: Counter[str] = Counter()
    for month in months:
        truth = json.loads((root / "truth" / f"{month_key(month)}.json").read_text("utf-8"))
        planted = {t["row"]: t for t in truth["errors"]}
        legit = set(truth["one_time"]["legit_lines"])
        result = audit(ds, month, extractor)
        totals["lines"] += len(result.results)
        for r in result.results:
            decision, row = r.decision, r.line.row
            if decision != "CLEAR":
                totals["review"] += 1
            t = planted.get(row)
            if t is not None:
                totals["planted"] += 1
                per_code[t["code"]]["planted"] += 1
                rupees[f"planted_{t['impact_kind']}"] += t["impact"]
                if decision != "CLEAR":
                    totals["caught"] += 1
                    per_code[t["code"]]["caught"] += 1
                    rupees[f"caught_{t['impact_kind']}"] += t["impact"]
                else:
                    missed.append({"month": t["month"], "emp_id": t["emp_id"],
                                   "code": t["code"], "impact": t["impact"]})
                if t["code"].startswith("one_time"):
                    one_time["bad_lines"] += 1
                    one_time["bad_caught"] += decision != "CLEAR"
                    if decision == "CLEAR":
                        one_time["rupees_leaked"] += t["impact"]
                continue
            if decision == "HOLD":
                totals["false_holds"] += 1
                for f in r.flags:
                    if f.severity == "HOLD":
                        false_holds[f.code] += 1
                if len(false_examples) < 12:
                    first = next(f for f in r.flags if f.severity == "HOLD")
                    false_examples.append(f"{month_key(month)} {r.line.emp_id}: {first.reason}")
            elif decision == "VERIFY":
                totals["verify_requests"] += 1
            if r.line.emp_id in legit and r.line.one_time > 0:
                one_time["legit_lines"] += 1
                one_time["legit_cleared"] += decision == "CLEAR"
    money_planted = sum(rupees[f"planted_{k}"] for k in MONEY_KINDS)
    money_caught = sum(rupees[f"caught_{k}"] for k in MONEY_KINDS)
    calls = getattr(getattr(extractor, "inner", extractor), "calls", None)
    return {
        "extractor": extractor.name,
        "months": [month_key(m) for m in months],
        "lines": totals["lines"],
        "planted": totals["planted"],
        "caught": totals["caught"],
        "catch_rate": round(totals["caught"] / totals["planted"], 4) if totals["planted"] else 0,
        "rupees_wrong_planted": money_planted,
        "rupees_wrong_caught": money_caught,
        "failed_transfers_planted": per_code["invalid_ifsc"]["planted"],
        "rupees_by_kind": {k: {"planted": rupees[f"planted_{k}"], "caught": rupees[f"caught_{k}"]}
                           for k in (*MONEY_KINDS, "failed")},
        "false_holds": totals["false_holds"],
        "false_holds_by_check": dict(false_holds.most_common()),
        "false_hold_examples": false_examples,
        "verify_requests": totals["verify_requests"],
        "lines_to_review": totals["review"],
        "review_share": round(totals["review"] / totals["lines"], 4) if totals["lines"] else 0,
        "one_time": dict(one_time),
        "per_check": {code: dict(c) for code, c in sorted(per_code.items())},
        "missed": missed,
        "model_calls": calls,
    }


def markdown(results: list[dict[str, Any]]) -> str:
    """A side-by-side table for docs/RESULTS.md."""
    def inr_lakh(n: int) -> str:
        return f"₹{n / 100_000:.2f} lakh"

    cols = [r["extractor"] for r in results]
    rows = [
        ("Payslip lines checked", lambda r: f"{r['lines']:,}"),
        ("Planted errors caught", lambda r: f"{r['caught']} / {r['planted']}"),
        ("Wrong money stopped", lambda r: f"{inr_lakh(r['rupees_wrong_caught'])} of "
                                          f"{inr_lakh(r['rupees_wrong_planted'])}"),
        ("False alarms (held, nothing wrong)", lambda r: str(r["false_holds"])),
        ("Lines a person must look at", lambda r: f"{r['lines_to_review']} "
                                                  f"({100 * r['review_share']:.1f}%)"),
        ("Legit one-time payments cleared",
         lambda r: f"{r['one_time'].get('legit_cleared', 0)} / "
                   f"{r['one_time'].get('legit_lines', 0)}"),
        ("Bad one-time payments caught",
         lambda r: f"{r['one_time'].get('bad_caught', 0)} / {r['one_time'].get('bad_lines', 0)}"),
        ("One-time money that slipped through",
         lambda r: inr(r["one_time"].get("rupees_leaked", 0))),
        ("AI cost per payroll run",
         lambda r: f"${r['ai']['usd_per_payroll_run']:.3f}" if (r.get("ai") or {}).get(
             "usd_per_payroll_run") is not None else "–"),
        ("AI quotes not found in the email (dropped)",
         lambda r: str(r["ai"]["ungrounded_dropped"]) if r.get("ai") else "–"),
    ]
    out = ["| | " + " | ".join(cols) + " |", "|---|" + "---|" * len(cols)]
    for label, fn in rows:
        out.append(f"| {label} | " + " | ".join(fn(r) for r in results) + " |")
    return "\n".join(out)


def across_seeds(per_seed: dict[int, dict[str, dict[str, Any]]], modes: list[str]) -> str:
    """One row per seed and reader, plus totals: the stability check."""
    out = ["| Seed | Reader | Errors caught | False alarms | Review share | "
           "Bad bonuses caught | Bonus money that slipped through |",
           "|---|---|---|---|---|---|---|"]
    totals: dict[str, Counter[str]] = {m: Counter() for m in modes}
    for seed, results in per_seed.items():
        for mode in modes:
            r = results[mode]
            ot = r["one_time"]
            t = totals[mode]
            t["caught"] += r["caught"]
            t["planted"] += r["planted"]
            t["false"] += r["false_holds"]
            t["review"] += r["lines_to_review"]
            t["lines"] += r["lines"]
            t["bad_caught"] += ot.get("bad_caught", 0)
            t["bad"] += ot.get("bad_lines", 0)
            t["leaked"] += ot.get("rupees_leaked", 0)
            out.append(f"| {seed} | {mode} | {r['caught']} / {r['planted']} | {r['false_holds']} "
                       f"| {100 * r['review_share']:.1f}% | {ot.get('bad_caught', 0)} / "
                       f"{ot.get('bad_lines', 0)} | {inr(ot.get('rupees_leaked', 0))} |")
    for mode in modes:
        t = totals[mode]
        out.append(f"| **all** | **{mode}** | **{t['caught']} / {t['planted']}** | "
                   f"**{t['false']}** | **{100 * t['review'] / t['lines']:.1f}%** | "
                   f"**{t['bad_caught']} / {t['bad']}** | **{inr(t['leaked'])}** |")
    return "\n".join(out)