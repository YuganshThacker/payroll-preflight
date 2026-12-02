"""Command line: simulate, audit, approve, payouts, evaluate."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

from .engine import AuditResult, audit, inr
from .inputs import Extractor, NoInputs, RegexExtractor
from .model import Dataset, month_key, parse_month


def load_dotenv(path: Path = Path(".env")) -> None:
    """KEY=value lines; an already-exported variable wins. No dependency needed."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            value = value.strip().strip('"').strip("'")
            if value:
                os.environ.setdefault(key.strip(), value)


def make_extractor(mode: str, ds: Dataset, cache_dir: Path) -> Extractor:
    if mode == "none":
        return NoInputs()
    if mode == "regex":
        return RegexExtractor(ds.employees)
    from .llm import CachedExtractor, ClaudeExtractor, OpenAIExtractor

    inner = ClaudeExtractor() if mode == "claude" else OpenAIExtractor()
    model = inner.model.replace("/", "_")
    return CachedExtractor(inner, cache_dir / f"extractions_{mode}_{model}.json")  # type: ignore[return-value]


def write_outputs(result: AuditResult, out: Path) -> Path:
    from .report import render

    folder = out / month_key(result.month)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.html").write_text(render(result), encoding="utf-8")
    decisions = [{
        "row": r.line.row, "emp_id": r.line.emp_id, "name": r.line.name,
        "net": r.line.net, "decision": r.decision, "at_risk": r.at_risk,
        "fingerprint": r.line.fingerprint(), "flags": [asdict(f) for f in r.flags],
    } for r in result.results]
    (folder / "decisions.json").write_text(json.dumps(
        {"month": month_key(result.month), "extractor": result.extractor,
         "notes": result.run_notes, "lines": decisions}, indent=1), encoding="utf-8")
    return folder


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="preflight", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("simulate", help="build the simulated company with planted errors")
    p.add_argument("--out", type=Path, default=Path("data/northwind"))
    p.add_argument("--seed", type=int, default=2026)

    for name in ("audit", "approve", "payouts"):
        p = sub.add_parser(name)
        p.add_argument("--data", type=Path, default=Path("data/northwind"))
        p.add_argument("--month", required=True, help="YYYY-MM")
        p.add_argument("--inputs", choices=["none", "regex", "claude", "openai"],
                       default="regex")
        p.add_argument("--out", type=Path, default=Path("out"))
        if name == "approve":
            p.add_argument("--row", type=int, required=True)
            p.add_argument("--by", required=True, help="approver's name")
            p.add_argument("--reason", required=True)
        if name == "payouts":
            p.add_argument("--send", action="store_true",
                           help="send to RazorpayX (test keys only); default is a dry run")

    p = sub.add_parser("evaluate", help="score the audit against the planted errors")
    p.add_argument("--data", type=Path, default=Path("data/northwind"))
    p.add_argument("--modes", default="none,regex")
    p.add_argument("--out", type=Path, default=Path("results"))

    args = parser.parse_args(argv)
    load_dotenv()

    if args.cmd == "simulate":
        from .sim.generate import simulate

        print(json.dumps(simulate(args.out, args.seed), indent=1))
        return 0

    if args.cmd == "evaluate":
        from .sim.evaluate import evaluate, markdown

        ds = Dataset.load(args.data)
        results = []
        for mode in args.modes.split(","):
            extractor = make_extractor(mode, ds, args.out)
            result = evaluate(args.data, extractor)
            results.append(result)
            (args.out).mkdir(parents=True, exist_ok=True)
            (args.out / f"eval_{mode}.json").write_text(json.dumps(result, indent=1),
                                                        encoding="utf-8")
        table = markdown(results)
        (args.out / "table.md").write_text(table + "\n", encoding="utf-8")
        print(table)
        return 0

    ds = Dataset.load(args.data)
    month = parse_month(args.month)
    extractor = make_extractor(args.inputs, ds, args.out)
    result = audit(ds, month, extractor)

    if args.cmd == "audit":
        folder = write_outputs(result, args.out)
        held, verify = result.by_decision("HOLD"), result.by_decision("VERIFY")
        print(f"{result.company_name}, {month:%B %Y}: {len(result.results)} lines, "
              f"{inr(result.total_net)} net")
        print(f"  ready to pay: {len(result.by_decision('CLEAR'))}")
        print(f"  held: {len(held)} ({inr(sum(r.at_risk for r in held))} at risk)")
        print(f"  confirm first: {len(verify)}")
        print(f"  report: {folder / 'report.html'}")
        return 0

    from .payouts import Ledger, RazorpayX, execute, plan

    ledger = Ledger(args.data / "approvals.jsonl")
    if args.cmd == "approve":
        match = [r for r in result.results if r.line.row == args.row]
        if not match:
            print(f"no row {args.row} in the {args.month} register", file=sys.stderr)
            return 1
        if match[0].decision == "CLEAR":
            print("that line is already clear; nothing to approve")
            return 0
        a = ledger.add(match[0], month, args.by, args.reason)
        print(f"released row {a.row} ({a.emp_id}) by {a.approver}: {a.reason}")
        return 0

    # payouts
    client = RazorpayX.from_env() if args.send else None
    account = os.environ.get("RAZORPAYX_ACCOUNT_NUMBER", "0000000000000000")
    path = args.out / month_key(month) / ("payouts_sent.jsonl" if args.send
                                          else "payouts_dry_run.jsonl")
    payout_plan = execute(result, ledger, account, path, client)
    blocked = plan(result, ledger).blocked
    print(f"{len(payout_plan.to_pay)} payouts, {inr(payout_plan.total)}"
          f" -> {path}{'' if args.send else ' (dry run; nothing sent)'}")
    print(f"{len(blocked)} held lines not paid until fixed or approved")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
