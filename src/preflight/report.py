"""One self-contained HTML page per run: what to fix before payday, and why."""

from __future__ import annotations

import html
from collections import Counter

from .engine import AuditResult, inr
from .model import LineResult

LABELS = {
    "ghost_employee": "Not in HR records",
    "duplicate_line": "Paid twice",
    "exited_still_paid": "Left, still paid",
    "not_yet_joined": "Not yet joined",
    "account_mismatch": "Account differs from HR",
    "shared_account": "Account shared with another employee",
    "invalid_ifsc": "Invalid IFSC",
    "invalid_account": "Invalid account number",
    "name_mismatch": "Name differs from HR",
    "bank_recently_changed": "Bank details just changed",
    "paid_days_mismatch": "Wrong paid days",
    "fixed_pay_mismatch": "Fixed pay wrong",
    "no_salary_record": "No salary record",
    "one_time_unchecked": "One-time pay unchecked",
    "one_time_unapproved": "One-time pay not approved",
    "one_time_missing": "Approved pay missing",
    "one_time_mismatch": "One-time pay differs from approval",
    "pf_mismatch": "PF wrong",
    "pf_ceiling_changed": "PF ceiling changed mid-month",
    "esi_mismatch": "ESI wrong",
    "pt_mismatch": "Professional tax wrong",
    "tds_mismatch": "TDS wrong",
    "tds_manual": "TDS needs manual review",
    "net_mismatch": "Net pay doesn't add up",
    "wage_rule_structure": "Below the 50% wage rule",
}

CSS = """
:root { --ink:#16181d; --muted:#5d6472; --line:#e4e6eb; --bg:#f6f7f9; --card:#fff;
  --hold:#b42318; --hold-bg:#fef3f2; --verify:#b54708; --verify-bg:#fffaeb; --ok:#067647; --ok-bg:#ecfdf3; }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--ink);
  font:15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif; }
main { max-width:1080px; margin:0 auto; padding:32px 24px 56px; }
header h1 { font-size:26px; margin:0 0 4px; letter-spacing:-0.01em; }
header p { margin:0; color:var(--muted); }
.tiles { display:grid; grid-template-columns:repeat(4,1fr); gap:12px; margin:24px 0 8px; }
.tile { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }
.tile .k { font-size:13px; color:var(--muted); }
.tile .v { font-size:24px; font-weight:650; margin-top:2px; font-variant-numeric:tabular-nums; }
.tile .s { font-size:13px; color:var(--muted); }
.tile.hold { border-color:#fecdca; background:var(--hold-bg); } .tile.hold .v { color:var(--hold); }
.tile.ok { border-color:#abefc6; background:var(--ok-bg); } .tile.ok .v { color:var(--ok); }
.tile.verify { border-color:#fedf89; background:var(--verify-bg); } .tile.verify .v { color:var(--verify); }
h2 { font-size:18px; margin:32px 0 4px; } h2 + p { margin:0 0 12px; color:var(--muted); }
table { width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line);
  border-radius:12px; overflow:hidden; }
th, td { text-align:left; padding:10px 12px; border-bottom:1px solid var(--line); vertical-align:top; }
th { font-size:12px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); background:#fafbfc; }
tr:last-child td { border-bottom:0; }
td.num, th.num { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }
td:first-child { min-width:190px; } .who { font-weight:600; } .id { color:var(--muted); font-size:13px; }
.tag { display:inline-block; font-size:12px; font-weight:600; padding:2px 8px; border-radius:999px;
  background:var(--hold-bg); color:var(--hold); margin:0 4px 4px 0; white-space:nowrap; }
.tag.verify { background:var(--verify-bg); color:var(--verify); }
.why { color:#2b2f36; font-size:14px; margin:2px 0 0; }
.cols { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
ul.notes { background:var(--card); border:1px solid var(--line); border-radius:12px; margin:0;
  padding:12px 16px 12px 32px; font-size:14px; }
footer { margin-top:40px; color:var(--muted); font-size:13px; border-top:1px solid var(--line); padding-top:16px; }
@media (max-width:760px) { .tiles { grid-template-columns:1fr 1fr; } .cols { grid-template-columns:1fr; } }
"""


def _row(r: LineResult) -> str:
    money = [f for f in r.flags if f.severity in ("HOLD", "VERIFY")]
    tags = "".join(f'<span class="tag{" verify" if f.severity == "VERIFY" else ""}">'
                   f'{html.escape(LABELS.get(f.code, f.code))}</span>' for f in money)
    whys = "".join(f'<p class="why">{html.escape(f.reason)}</p>' for f in money)
    return (f'<tr><td><div class="who">{html.escape(r.line.name)}</div>'
            f'<div class="id">{html.escape(r.line.emp_id)} · row {r.line.row}</div></td>'
            f"<td>{tags}{whys}</td>"
            f'<td class="num">{inr(r.line.net)}</td><td class="num">{inr(r.at_risk)}</td></tr>')


def render(result: AuditResult) -> str:
    held = sorted(result.by_decision("HOLD"), key=lambda r: -r.at_risk)
    verify = sorted(result.by_decision("VERIFY"), key=lambda r: -r.at_risk)
    clear = result.by_decision("CLEAR")
    total = result.total_net
    clear_total = sum(r.line.net for r in clear)
    at_risk = sum(r.at_risk for r in held)
    month = f"{result.month:%B %Y}"
    by_issue: Counter[str] = Counter()
    rupees: Counter[str] = Counter()
    for r in held + verify:
        for f in r.flags:
            if f.severity in ("HOLD", "VERIFY"):
                by_issue[f.code] += 1
                rupees[f.code] += f.amount
    issue_rows = "".join(
        f"<tr><td>{html.escape(LABELS.get(code, code))}</td><td class='num'>{n}</td>"
        f"<td class='num'>{inr(rupees[code])}</td></tr>" for code, n in by_issue.most_common())
    warns = result.warnings()
    notes = result.run_notes
    reader = {"none": "not read (rules only)", "regex": "read by keyword rules",
              "claude": "read by Claude", "openai": "read by an OpenAI model"}.get(
                  result.extractor, result.extractor)
    hold_table = "".join(_row(r) for r in held) or (
        "<tr><td colspan='4'>Nothing held.</td></tr>")
    verify_table = "".join(_row(r) for r in verify) or (
        "<tr><td colspan='4'>No confirmations needed.</td></tr>")
    notes_html = ("<ul class='notes'>" + "".join(f"<li>{html.escape(n)}</li>" for n in notes)
                  + "</ul>") if notes else "<p>None.</p>"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Payroll Preflight · {html.escape(month)}</title><style>{CSS}</style></head>
<body><main>
<header><h1>Payroll Preflight · {html.escape(month)} run</h1>
<p>{html.escape(result.company_name)} · {len(result.results)} payslip lines · payroll inputs {reader}</p></header>

<section class="tiles">
  <div class="tile"><div class="k">Net payroll proposed</div><div class="v">{inr(total)}</div><div class="s">{len(result.results)} lines</div></div>
  <div class="tile ok"><div class="k">Ready to pay</div><div class="v">{len(clear)}</div><div class="s">{inr(clear_total)}</div></div>
  <div class="tile hold"><div class="k">Held before payday</div><div class="v">{len(held)}</div><div class="s">{inr(at_risk)} at risk</div></div>
  <div class="tile verify"><div class="k">Confirm first</div><div class="v">{len(verify)}</div><div class="s">bank details changed</div></div>
</section>

<h2>Fix before payday</h2>
<p>These payments are held. Each one needs a fix, or a named approver to release it.</p>
<table><thead><tr><th>Employee</th><th>What we found</th><th class="num">Net pay</th><th class="num">At risk</th></tr></thead>
<tbody>{hold_table}</tbody></table>

<h2>Confirm with the employee</h2>
<p>Bank details changed shortly before payday. Call the employee on a number already on file before releasing.</p>
<table><thead><tr><th>Employee</th><th>What we found</th><th class="num">Net pay</th><th class="num">At risk</th></tr></thead>
<tbody>{verify_table}</tbody></table>

<div class="cols">
<div><h2>Issues by type</h2><p>Across held and to-confirm lines.</p>
<table><thead><tr><th>Issue</th><th class="num">Lines</th><th class="num">Amount</th></tr></thead>
<tbody>{issue_rows or "<tr><td colspan='3'>None.</td></tr>"}</tbody></table></div>
<div><h2>Payroll inputs</h2><p>What the approval rules refused or set aside.</p>{notes_html}
<h2>Heads-up</h2><p>{len(warns)} employees are paid, but their pay structure has basic + DA below 50% of fixed pay. Under the labour codes this raises their PF and gratuity base.</p></div>
</div>

<footer>Rules in force: PF 12% on wages up to ₹25,000 (from 17 Sep 2026); ESI 0.75% where pay was within ₹21,000 at the start of the contribution period;
professional tax for MH, KA, TS and DL; TDS under the FY 2026-27 new regime; wages under the labour codes (21 Nov 2025) at least 50% of fixed pay.
The AI, where used, only reads the payroll-input emails. Every figure on this page is computed by fixed rules.</footer>
</main></body></html>
"""
