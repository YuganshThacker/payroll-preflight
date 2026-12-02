# Payroll Preflight

**Checks every salary line before payday.** It holds what's wrong, says why in plain English
with exact rupees, and releases money only when it passes, or when a named person approves it.

![October 2026 run: 503 lines, 466 ready to pay, 33 held with ₹10.74 lakh at risk](docs/report-october.png)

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

## Results on a simulated 500-person company

Three monthly runs (Oct to Dec 2026) and 1,506 payslip lines contained **97 planted errors of
22 kinds**, worth ₹29.51 lakh of wrong payments. Details are in [docs/RESULTS.md](docs/RESULTS.md).

- **All 73 pay, tax and bank errors were held, with no false alarms from those checks.** They
  include:
  - PF still on the old ceiling;
  - ESI stopped after a mid-period raise;
  - unpaid leave not applied;
  - ghost and departed employees;
  - salary diverted to another account;
  - duplicate lines.
- **A reviewer looks at about 41 lines a run (8%) instead of 500**, each with its reason and the
  rupees at risk.
- **One-time payments are the hard part:**
  - Holding every bonus is safe but held 149 good payments.
  - Reading the approval emails with keyword rules cleared 138 of those 149, but let 7 bad
    ones (₹1.30 lakh) through. That gap is the case for the AI reader (below).

The test is simulated, so every error is known in advance. RESULTS.md says what that does and
doesn't prove.

## What it checks

| | Examples of what it says |
|---|---|
| **Who is paid** | "EMP9592 (Mohit Sinha) is not in the HR records. ₹1,76,705 would go to account …2870." · "Left on 12 Sep 2026 but is still in this run (₹37,964)." · "Paid twice: row 112 already pays Ritesh Agarwal (EMP0114) this month." |
| **Where the money goes** | "Pays account …2272, but HR has …3802 for Tarun Pillai." + "Account …2272 also receives salary for Samir Kaur." · "IFSC 'UTIBO225764' is not a valid code (4 letters, a 0, then 6 letters or digits); the transfer would fail." · "Bank details changed on 22 Oct, 9 days before payday. Confirm with the employee on a known number before paying." |
| **How much** | "Paid for 31 of 31 days; attendance and HR dates give 30 (1 day unpaid leave). Fixed pay ₹41,500 should be ₹40,162." · "Fixed pay ₹73,400 does not match the salary record in force from 01 Apr 2026: ₹63,400 for 31 days." · "Net pay … does not equal gross … minus deductions …" |
| **Statutory** | "PF ₹1,800 is capped at the old ₹15,000 wage ceiling. The ceiling is ₹25,000 from 17 Sep 2026, so PF is ₹3,000." · "ESI not deducted. Pay was within ₹21,000 when the contribution period began, so ESI continues until 31 Mar 2027 even after a raise." · "No TDS deducted; ₹13,357 is due this month under the new regime." |
| **One-time pay** | "Approved ₹50,000, but the payroll pays ₹5,00,000." · "₹59,000 was approved for this month but is not in the run." · "Ignored: madhuri.malhotra@northwind.example is not an approver (asked for ₹37,000 for EMP0167)." |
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
  structured instructions. Fixed rules decide whether the sender may approve, which employee a
  name means, and which month a payment is for. The AI never computes a deduction, and no
  number in the report comes from it.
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
python -m preflight audit --data data/northwind --month 2026-12    # -> out/2026-12/report.html
python -m preflight approve --data data/northwind --month 2026-12 --row 403 \
    --by "Priya (Finance)" --reason "That email was a CTC revision, not a bonus"
python -m preflight payouts --data data/northwind --month 2026-12  # dry run: exact RazorpayX requests
python -m preflight evaluate --data data/northwind --modes none,regex
pytest -q                                                          # 74 tests
```

`--inputs` picks the approval-email reader: `none`, `regex` (default), `claude` or `openai`. The
AI readers need a key in `.env` (see `.env.example`).

## Scope and limits

- **What's covered:** Indian payroll for FY 2026-27, new tax regime, and professional tax for
  Maharashtra, Karnataka, Telangana and Delhi.
- **Simplifications:** listed in [docs/RULES.md](docs/RULES.md). They include one-time pay
  being left out of PF/ESI wages, no old regime and no surcharge (above ₹50 lakh goes to manual
  review).
- **Data:** simulated. The company and people are fictional.
- **AI reader:** built and tested against mocked responses, but not yet measured on the
  dataset. RESULTS.md makes no claim about it until it is.

Built by [Yugansh Thacker](https://github.com/YuganshThacker). It uses the same approach as
[Recoup](https://github.com/YuganshThacker/recoup): AI proposes, rules decide, and every money
action is logged with its reason.
