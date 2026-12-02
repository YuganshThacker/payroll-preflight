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


# Published list prices, USD per million tokens (input, output). Checked 2 Dec 2026.
PRICES = {"gpt-5-mini": (0.25, 2.00), "claude-opus-5-5": (4.00, 20.00)}


def evaluate_one(data: Path, modes: list[str], out: Path, workers: int = 8,
                 cache_dir: Path | None = None) -> str:
    """Score each reader on one simulated company; write JSON and a markdown table."""
    from .inputs import parse_messages
    from .llm import CachedExtractor, prefetch
    from .sim.evaluate import evaluate, markdown
    from .sim.generate import AUDITED

    ds = Dataset.load(data)
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for mode in modes:
        extractor = make_extractor(mode, ds, cache_dir or out)
        ai = None
        if isinstance(extractor, CachedExtractor):
            jobs = [(m, month) for month in AUDITED
                    for m in parse_messages(ds.inputs_text(month))]
            ai = prefetch(extractor, jobs, workers)
            ai["emails"] = len(jobs)
            price = PRICES.get(ai["model"])
            if price and ai["emails_sent"]:
                usd = (ai["input_tokens"] * price[0] + ai["output_tokens"] * price[1]) / 1e6
                ai["usd_total"] = round(usd, 4)
                ai["usd_per_email"] = round(usd / ai["emails_sent"], 5)
                ai["usd_per_payroll_run"] = round(usd / len(AUDITED), 4)
            stats_path = out / f"ai_run_{mode}.json"
            if ai["emails_sent"] or not stats_path.exists():
                stats_path.write_text(json.dumps(ai, indent=1), encoding="utf-8")
            else:  # everything came from the cache: keep the stats of the paid run
                ai = json.loads(stats_path.read_text(encoding="utf-8"))
        result = evaluate(data, extractor)
        if ai is not None:
            ai["ungrounded_dropped"] = getattr(extractor, "ungrounded", 0)
        result["ai"] = ai
        results.append(result)
        (out / f"eval_{mode}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    table = markdown(results)
    (out / "table.md").write_text(table + "\n", encoding="utf-8")
    return table


def evaluate_seeds(seeds: list[int], modes: list[str], out: Path, workers: int) -> int:
    """A fresh simulated company per seed, so no result rests on one lucky draw."""
    from .sim.evaluate import across_seeds
    from .sim.generate import simulate

    per_seed = {}
    for seed in seeds:
        data = Path("data") / f"seed-{seed}"
        if not (data / "company.json").exists():
            simulate(data, seed)
        evaluate_one(data, modes, out / f"seed-{seed}", workers, cache_dir=out)
        per_seed[seed] = {mode: json.loads((out / f"seed-{seed}" / f"eval_{mode}.json")
                                           .read_text(encoding="utf-8")) for mode in modes}
    table = across_seeds(per_seed, modes)
    (out / "seeds.md").write_text(table + "\n", encoding="utf-8")
    print(table)
    return 0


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
        p.add_argument("--cache", type=Path, default=Path("results"),
                       help="where the AI's recorded answers live (shared with evaluate)")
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
    p.add_argument("--seeds", default="",
                   help="comma-separated seeds: simulate a fresh company for each and score it")
    p.add_argument("--workers", type=int, default=8, help="parallel AI calls")

    args = parser.parse_args(argv)
    load_dotenv()

    if args.cmd == "simulate":
        from .sim.generate import simulate

        print(json.dumps(simulate(args.out, args.seed), indent=1))
        return 0

    if args.cmd == "evaluate":
        seeds = [int(x) for x in args.seeds.split(",")] if args.seeds else []
        if seeds:
            return evaluate_seeds(seeds, args.modes.split(","), args.out, args.workers)
        print(evaluate_one(args.data, args.modes.split(","), args.out, args.workers))
        return 0

    ds = Dataset.load(args.data)
    month = parse_month(args.month)
    extractor = make_extractor(args.inputs, ds, args.cache)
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
