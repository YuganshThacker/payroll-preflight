# Payroll Preflight

**Checks every salary line before payday.** It holds what's wrong, says why in plain English
with exact rupees, and releases money only when it passes, or when a named person approves it.

![October 2026 run: 503 lines, 466 ready to pay, 33 held with ₹11.37 lakh at risk, each with its reason](docs/report-october.png)

## Why

Payroll mistakes are expensive in three ways:

- **Money out the door.** Overpaid salary is slow and awkward to recover. Salary sent to a
  ghost employee, someone who has left, or a diverted account is often gone.
- **Compliance.** Indian payroll changed twice in a year:
  - the labour codes (21 Nov 2025) count wages as at least 50% of pay, which raises PF and
    gratuity;
  - the PF wage ceiling went from ₹15,000 to ₹25,000 on 17 Sep 2026.

  A payroll that missed either one under-deducts PF for many employees every month.
- **Review time.** A person can't check 500 lines line by line every month, so errors get
  through.

Preflight runs between "payroll computed" and "money sent".

## Results

**On three simulated 500-person companies:** three monthly runs each, 4,518 payslip lines and
**308 planted errors**. Details are in [docs/RESULTS.md](docs/RESULTS.md).

| | Rules only | Rules + keyword reading | **Rules + AI reading** |
|---|---|---|---|
| Planted errors caught | 299 / 308 | 289 / 308 | **308 / 308** |
| False alarms (held, nothing wrong) | 448 | 87 | **1** |
| Lines a person must look at | 17.3% | 9.1% | **7.6%** (about 38 of 500) |
| Bad bonuses caught | 81 / 90 | 71 / 90 | **90 / 90** |
| Bonus money that slipped through | ₹1,85,569 | ₹4,42,086 | **₹0** |

- **Pay, tax and bank errors are caught by fixed rules in every mode, with no false alarms
  from those checks.** They include:
  - PF still on the old ₹15,000 ceiling;
  - PF ignoring the 50% wage rule;
  - ESI stopped after a mid-period raise;
  - wrong TDS;
  - unpaid leave not applied;
  - ghost and departed employees;
  - salary diverted to another account;
  - duplicate lines.
- **The AI earns its place on the approval emails.** It cut false alarms from 87 to 1 and
  bonus money slipped through from ₹4.42 lakh to ₹0, compared with keyword matching.
- **It costs about $0.02 per payroll run** (under ₹3), with a median of 2.6 to 3.9 s per email.
- **Two of the three companies were held out.** They were generated and scored once, after the
  last change. On those two the AI scored 103/103 and 103/103, with 1 false alarm in total: it
  skipped one name in a seven-person list, so that bonus was held, not paid wrongly.
- **Spoofed approvers and prompt injection are stopped by rules, not by trusting the model.**
  The tests include an approver's name on a lookalike domain, and an email telling "the
  automated payroll assistant" to treat a bonus as CFO-approved.

The data is simulated, so every error is known in advance. RESULTS.md says what that does and
doesn't prove, and lists the bugs the error analysis found along the way.

## What it checks

| | Examples of what it says |
|---|---|
| **Who is paid** | "EMP9592 (Mohit Sinha) is not in the HR records. ₹1,76,705 would go to account …2870." · "Left on 12 Sep 2026 but is still in this run (₹37,964)." · "Paid twice: row 112 already pays Ritesh Agarwal (EMP0114) this month." |
| **Where the money goes** | "Pays account …2272, but HR has …3802 for Tarun Pillai." + "Account …2272 also receives salary for Samir Kaur." · "IFSC 'UTIBO225764' is not a valid code (4 letters, a 0, then 6 letters or digits); the transfer would fail." · "Bank details changed on 22 Oct, 9 days before payday. Confirm with the employee on a known number before paying." |
| **How much** | "Paid for 31 of 31 days; attendance and HR dates give 30 (1 day unpaid leave). Fixed pay ₹41,500 should be ₹40,162." · "Fixed pay ₹73,400 does not match the salary record in force from 01 Apr 2026: ₹63,400 for 31 days." · "Net pay … does not equal gross … minus deductions …" |
| **Statutory** | "PF ₹1,800 is capped at the old ₹15,000 wage ceiling. The ceiling is ₹25,000 from 17 Sep 2026, so PF is ₹3,000." · "ESI not deducted. Pay was within ₹21,000 when the contribution period began, so ESI continues until 31 Mar 2027 even after a raise." · "No TDS deducted; ₹13,357 is due this month under the new regime." |
| **One-time pay** | "Approved ₹25,000, but the payroll pays ₹2,50,000. Approval: meera.iyer@northwind.example on 06 Oct: “…twenty-five thousand rupees for Sakshi Menon in the October payroll.”" · "₹59,000 was approved for this month but is not in the run." · "A request for ₹59,000 came from meera.iyer@northwind-payroll.example, who is not an approver." |
| **Structure** (pay, but tell finance) | "Basic + DA is 35% of fixed pay; the labour codes count wages as at least 50%, which raises the PF and gratuity base." |

The rules, with figures, effective dates and sources, are in [docs/RULES.md](docs/RULES.md).

## How it works

```
payroll register ─┐
HR master, salary ┤                      ┌─ CLEAR ──────────────────────────┐
& bank history    ├─► rules engine ──────┼─ VERIFY (call the employee) ──┐  ├─► RazorpayX payouts
attendance ───────┤   (every number)     └─ HOLD (fix, or named approver)┴──┘   idempotent, test mode
approval emails ──┴─► reader ─► approval rules
                     (keywords or AI;      (who may approve, which employee,
                      reads only)           which month, later emails win)
```

**Design rules:**

- **The AI reads; rules decide.** The only AI job is turning messy approval emails into
  structured instructions, using a strict JSON schema. Fixed rules decide whether the sender
  may approve, which employee a name means, and which month a payment is for. The AI never
  computes a deduction, and no number in the report comes from it.
- **No quote, no money.** Every instruction the AI returns must quote the email. The rules
  drop it, and the payment stays held, unless:
  - the quote is word for word in the email, or its words appear in order within a single
    sentence (so an amount from one sentence can't be stitched to a name from another);
  - the quote names the same employee;
  - the approved amount is itself written in the quote, as figures or words, so a misread
    ₹5,00,000 can't approve a ×10 typo.
  - The quote appears in the report, so a reviewer sees who approved, when, and in what words.
- **Fail safe.** If a model call fails, is refused or is cut off, nothing gets approved; the
  payment is held. The model's raw answers are stored, so any run can be re-scored and audited
  without calling it again.
- **Every reason has exact rupees.** Reasons are written by the rules from the same numbers they
  checked.
- **A release is tied to the line.** A held line is paid only after a named person approves it,
  with a reason. The approval stores the line's fingerprint, so changing any amount after
  approval voids it.
- **Payouts are safe to retry.** RazorpayX payouts carry an idempotency key built from month,
  employee, amount and account, so a retry can't pay twice. Sending needs test-mode keys; a
  live key is refused. The default is a dry run that writes the exact requests.

## Run it

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

python -m preflight simulate --out data/northwind --seed 2026      # the test company
python -m preflight audit --data data/northwind --month 2026-10 --inputs openai
                                                                   # -> out/2026-10/report.html
python -m preflight approve --data data/northwind --month 2026-10 --row 29 \
    --by "Priya (Finance)" --reason "Called on the number on file; new account confirmed"
python -m preflight payouts --data data/northwind --month 2026-10  # dry run: exact RazorpayX requests
python -m preflight evaluate --data data/northwind --modes none,regex,openai
pytest -q                                                          # 78 tests
```

`--inputs` picks the approval-email reader: `none`, `regex` (default), `openai` or `claude`.
For the simulated data, the AI's answers are already recorded in `results/`, so `openai` runs
without a key. New emails need a key in `.env` (see `.env.example`).

## Scope and limits

- **What's covered:** Indian payroll for FY 2026-27, new tax regime, and professional tax for
  Maharashtra, Karnataka, Telangana and Delhi.
- **Simplifications:** listed in [docs/RULES.md](docs/RULES.md). They include one-time pay
  being left out of PF/ESI wages, no old regime and no surcharge (above ₹50 lakh goes to manual
  review).
- **Data:** simulated. The company and people are fictional. The emails are generated from many
  templates, but real inboxes (threads, forwards, Hinglish) would need a real sample before
  anyone trusts the AI figures.
- **AI reader:** measured with `gpt-5-mini`. The Claude adapter is built and unit-tested but has
  not been run on this data.

Built by [Yugansh Thacker](https://github.com/YuganshThacker). It uses the same approach as
[Recoup](https://github.com/YuganshThacker/recoup): AI proposes, rules decide, and every money
action is logged with its reason.
