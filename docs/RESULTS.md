# Results

All numbers come from a **simulated** company, so every error is known in advance and every
catch or miss can be counted. They reproduce from a clean checkout:

```bash
python -m preflight simulate --out data/northwind --seed 2026
python -m preflight evaluate --data data/northwind --modes none,regex
```

## The test

**Northwind Labs** (fictional): about 500 employees in Maharashtra, Karnataka, Telangana and
Delhi, with FY 2026-27 history from April. Three monthly runs are audited: **October, November
and December 2026**, a total of **1,506 payslip lines**.

**97 errors of 22 kinds are planted**, each with its exact rupee impact recorded:

| Area | Planted errors |
|---|---|
| Statutory deductions | PF still on the old ₹15,000 ceiling (9); PF on basic only, ignoring the 50% wage rule (6); ESI stopped after a mid-period raise (4); ESI on someone not covered (3); professional tax where none is due (6); no TDS (6); TDS on FY 2024-25 slabs (6) |
| Pay | Unpaid leave not applied (9); next month's raise applied early, or a typo (6); net pay that doesn't add up (3) |
| Where the money goes | Employee not in HR records (3); employee who has left (3); paid twice (3); salary routed to another employee's account (3); invalid IFSC (3) |
| One-time payments | No approval (3); approved amount typed ×10 (3); paid the figure a later email corrected (3); paid after it was cancelled (3); paid a month early (3); requested by someone who can't approve (3); paid to the wrong person with the same first name (3 pairs) |

**Legitimate look-alikes stay unflagged:**

- **Pay changes:** unpaid leave, mid-month joiners and leavers, promotions, and raises that cross
  the ₹21,000 ESI line (mid-period, where ESI continues, and earlier, where it stops).
- **Structure and bank:** legacy salary structures, and bank changes.
- **Approval emails:** 149 approved one-time payments, sent as emails written in many styles.
  Some were later corrected, cancelled or deferred. Other emails mention money that isn't a
  payment (CTC, reimbursements).

**Development and evaluation were kept apart.** The checks and the keyword baseline were built
against seed 7. The numbers below are from seed 2026, which was generated afterwards.

## What was found

| | Rules only | Rules + keyword reading of approvals |
|---|---|---|
| Payslip lines checked | 1,506 | 1,506 |
| Planted errors caught | **94 / 97** | 90 / 97 |
| Wrong money stopped | ₹28.66 lakh of ₹29.51 lakh | ₹28.21 lakh of ₹29.51 lakh |
| False alarms (held, nothing wrong) | 149 | **22** |
| Lines a person must look at | 255 (16.9%) | **124 (8.2%)**, about 41 per run |
| Legit one-time payments cleared | 0 / 149 | 138 / 149 |
| Bad one-time payments caught | 21 / 24 | 17 / 24 |
| One-time money that slipped through | ₹84,892 | ₹1,30,446 |

- **Pay, tax and bank errors (73 of the 97): all 73 caught in both modes, with no false alarm
  from these checks.** That includes ₹2.45 lakh of wrong PF, ESI, professional tax and TDS, and
  ₹9.45 lakh that would have gone to the wrong person or account.
- **One-time payments are where the trade-off sits.**
  - **Rules only:** every bonus is held. That is safe, but it buries reviewers: 149 good
    payments are held, and the 3 bonuses that were approved but left out are missed.
  - **Keyword reading of the approval emails:** reviews drop by half, but 7 bad payments
    (₹1.30 lakh) slip through. It misses cancellations with no amount in them, corrections that
    give the old figure first, and "pay it next month". It also reads CTC and reimbursement
    figures as approvals.
- **Where the ₹29.51 lakh comes from:**
  - ₹16.77 lakh overpaid, mostly the three ×10 typos.
  - ₹9.45 lakh misdirected (ghost, left, duplicate, diverted).
  - ₹2.45 lakh statutory.
  - ₹0.85 lakh underpaid.
  - Three failed transfers (invalid IFSC, ₹1.51 lakh of salaries) are counted separately.

## What these numbers do and do not show

- **The rules and the simulator share one definition of "correct"**, the statutory module.
  So a 100% catch rate on pay and tax errors shows the checks fire where they should and stay
  quiet on look-alikes. It does not show the law is right. That is what the hand-worked tests in
  `tests/test_statutory.py` and the sources in [RULES.md](RULES.md) are for.
- **Real payrolls have error types this simulation doesn't plant.** Real catch rates depend on
  them.
- **The ₹ figures depend on the planted mix.** The ×10 typo is a choice. Read the rupees as
  "what this test contained", not as a saving forecast.

## The AI column (not yet measured)

[`src/preflight/llm.py`](../src/preflight/llm.py) contains an AI reader for the approval emails.
It is the same job the keyword reader does, with a JSON-schema-checked output:
`ClaudeExtractor` (Claude via structured outputs) and `OpenAIExtractor`.

- **What the AI does:** it only extracts. The approval rules still decide who may approve, which
  employee a name means, and which month a payment belongs to.
- **What is tested:** request shape and output validation, against mocked responses
  (`tests/test_inputs_and_llm.py`).
- **What has not been run:** it hasn't been run against this dataset yet, so this page makes no
  claim about it. To add the column, put a key in `.env` and run:

```bash
python -m preflight evaluate --data data/northwind --modes none,regex,claude   # or openai
```

Answers are cached in `results/`, so the column can be re-scored without paying twice.
