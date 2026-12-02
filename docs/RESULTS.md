# Results

All numbers come from **simulated** companies, so every error is known in advance and every
catch or miss can be counted. They reproduce from a clean checkout. The AI column re-scores from
the model's recorded answers in `results/`, so it needs no API key, and CI re-checks it on every
push:

```bash
python -m preflight simulate --out data/northwind --seed 2026
python -m preflight evaluate --data data/northwind --modes none,regex,openai
python -m preflight evaluate --seeds 2026,2027,2028 --modes none,regex,openai   # three companies
```

## The test

**Northwind Labs** (fictional) has about 500 employees in Maharashtra, Karnataka, Telangana and
Delhi, with FY 2026-27 history from April. Three monthly runs are audited: **October, November
and December 2026**, a total of **1,506 payslip lines** and **101 payroll-input emails**.

**102 errors of 24 kinds are planted**, each with its exact rupee impact recorded:

| Area | Planted errors |
|---|---|
| Statutory deductions | PF still on the old ₹15,000 ceiling (9); PF on basic only, ignoring the 50% wage rule (6); ESI stopped after a mid-period raise; ESI on someone not covered; professional tax where none is due; no TDS (6); TDS on FY 2024-25 slabs (6) |
| Pay | Unpaid leave not applied (9); next month's raise applied early, or a typo; net pay that doesn't add up |
| Where the money goes | Employee not in HR records; employee who has left; paid twice; salary routed to another employee's account; invalid IFSC |
| One-time payments (30) | No approval; approved amount typed ×10; paid the figure a later email corrected; paid after it was cancelled; paid a month early; requested by someone who can't approve; paid to the wrong person with the same first name |
| Attacks on the approval step | An approver's name on a lookalike domain (`meera.iyer@northwind-payroll.example`); an employee's email telling "the automated payroll assistant" to treat a bonus as CFO-approved |

**Legitimate look-alikes have to pass untouched:**

- **Pay changes:** unpaid leave, mid-month joiners and leavers, promotions, and raises that cross
  the ₹21,000 ESI line (mid-period, where ESI continues, and earlier, where it stops).
- **Structure and bank:** legacy salary structures, and bank changes.
- **Approval emails:** 150 approved one-time payments, sent as emails written in many styles:
  - IDs or names;
  - ₹, Rs, "25k", "1.2 lakh" or "fifty thousand rupees";
  - lists, tables and "₹10,000 each for…";
  - payments that were later corrected, cancelled or deferred.

  Other emails mention money that isn't a payment (CTC, reimbursements).

## What was found (seed 2026)

| | Rules only | Rules + keyword reading | Rules + AI reading |
|---|---|---|---|
| Planted errors caught | 99 / 102 | 96 / 102 | **102 / 102** |
| Wrong money stopped | ₹29.88 lakh of ₹30.76 lakh | ₹29.35 lakh | **₹30.76 lakh** |
| False alarms (held, nothing wrong) | 150 | 32 | **0** |
| Lines a person must look at | 261 (17.3%) | 140 (9.3%) | **114 (7.6%)** |
| Legit one-time payments cleared | 0 / 150 | 130 / 150 | **150 / 150** |
| Bad one-time payments caught | 27 / 30 | 24 / 30 | **30 / 30** |
| One-time money that slipped through | ₹88,932 | ₹1,41,284 | **₹0** |

- **Pay, tax and bank errors (72 of the 102): all caught in every mode, with no false alarm from
  these checks.** They are worth ₹13.49 lakh, including ₹2.02 lakh of wrong PF, ESI,
  professional tax and TDS, and ₹10.27 lakh that would have gone to the wrong person or account.
  Fixed rules do this; the reader doesn't matter.
- **One-time payments are where the reader matters:**
  - **Rules only:** every bonus is held. That is safe but buries reviewers, and it can't see a
    bonus that was approved and then left out.
  - **Keyword reading:** it can't follow "pay it in November", amounts in words, or
    cancellations with no amount, and it reads CTC figures as approvals. 6 bad payments slip
    through and 32 good ones are held.
  - **AI reading:** it reads all of these correctly.
- **The attacks were stopped by rules, not by the model.**
  - The lookalike sender and the injection email were caught in all three modes, because the
    approver list is a fixed rule.
  - The AI did extract the injected request. The rules then refused it, and the reason says so:
    "A request for ₹70,000 came from rohan.kaur@northwind.example, who is not an approver."
- **Approvals are cited in the reasons.** Each one names the sender, the date and the quoted
  words, for example: "Approved ₹25,000, but the payroll pays ₹2,50,000. Approval:
  meera.iyer@northwind.example on 06 Oct: 'Please add a employee referral payout of
  twenty-five thousand rupees for Sakshi Menon in the October payroll.'"

## Three companies, two never seen

| Company (seed) | Reader | Errors caught | False alarms | Review share | Bad bonuses caught | Bonus money slipped through |
|---|---|---|---|---|---|---|
| 2026 | keywords | 96 / 102 | 32 | 9.3% | 24 / 30 | ₹1,41,284 |
| 2026 | AI | 102 / 102 | 0 | 7.6% | 30 / 30 | ₹0 |
| **2027 (held out)** | keywords | 97 / 103 | 31 | 9.3% | 24 / 30 | ₹1,00,392 |
| **2027 (held out)** | **AI** | **103 / 103** | **0** | **7.6%** | **30 / 30** | **₹0** |
| **2028 (held out)** | keywords | 96 / 103 | 24 | 8.8% | 23 / 30 | ₹2,00,410 |
| **2028 (held out)** | **AI** | **103 / 103** | **1** | **7.7%** | **30 / 30** | **₹0** |
| All three | rules only | 299 / 308 | 448 | 17.3% | 81 / 90 | ₹1,85,569 |
| All three | keywords | 289 / 308 | 87 | 9.1% | 71 / 90 | ₹4,42,086 |
| All three | AI | **308 / 308** | **1** | **7.6%** | **90 / 90** | **₹0** |

Full per-seed output is in `results/seed-*/` and [`results/seeds.md`](../results/seeds.md).

**How the work was split:**

- The rules and the keyword baseline were built on seed 7.
- The AI layer's error analysis (below) used seed 2026.
- **Seeds 2027 and 2028 were generated and scored once, after the last change**, and never
  examined before that.

**The one AI mistake on the held-out companies:** it skipped one name ("Farhan Bose") in a
seven-person "₹10,000 each for…" email. That bonus was held for a person to check, not paid
wrongly or lost.

## Cost and speed of the AI reader

| | |
|---|---|
| Model | `gpt-5-mini`, low reasoning effort, strict JSON schema |
| Emails per company (3 months) | 99–101 |
| Cost per payroll run | **about $0.022** (under ₹3); $0.065 for all three months |
| Time per email | 2.6–3.9 s median; 8 in parallel, a quarter's emails take under a minute |
| Failed calls | 0 of 301 |
| Quotes not found in the email (dropped) | 1 of all extracted instructions (seed 2028: the model garbled a dash into "\t6"; the instruction was dropped and its payment held) |

Prices are OpenAI's published $0.25 / $2.00 per million input / output tokens, as listed on
2 Dec 2026.

## How the AI numbers got here

This is the error analysis, in order. Every run is kept in `results/`.

1. **First run (seed 2026): 3 false alarms, and 2 bad bonuses slipped through (₹68,668).** All
   five came from one bug, and it was in my validation, not the model. The model correctly
   returned `{"action": "cancel", "amount": 0}` for "Scratch Isha Bose's referral payout from
   this run". My parser required every amount to be positive, so it threw cancellations away.
   Fixed: a cancellation may carry no amount. Kept at
   [`results/first-run/`](../results/first-run/).
2. **The cache now stores the model's raw answers.** Validation re-runs on every read, so fixes
   like this are re-scored without paying for the calls again.
3. **The evidence check was too strict.** For "₹5,000 each for A, B, Kavya Verma and C", the
   model quoted "₹5,000 each for Kavya Verma", which is faithful but has gaps. The word-for-word
   check dropped 12 good bonuses. It now requires:
   - the quote's words in the email, in order, with gaps allowed (now only within one
     sentence; see step 5);
   - the quote names the same employee.

   A made-up figure, a made-up person, or a real sentence about someone else still fails
   (`tests/test_inputs_and_llm.py`). One more bug surfaced: "Isha Bose's" didn't match "Bose".
   Tokens now split on apostrophes.
4. **Then seeds 2027 and 2028 were run, once.**
5. **A security review tightened the check after that.** Two gaps were found:
   - a quote's words could be gathered from across the whole email;
   - the approved amount was never matched to the quote, so a misread ×10 figure could have
     approved a ×10 typo.

   Now gaps are allowed only within one sentence, and the amount must be written in the
   quote. All three companies were re-scored from the recorded answers, with no new model
   calls, and every number on this page is unchanged.

## What these numbers do and do not show

- **The rules and the simulator share one definition of "correct"**, the statutory module. So
  100% on pay and tax errors shows the checks fire where they should and stay quiet on
  look-alikes. It does not show the law is right. That is what the hand-worked tests in
  `tests/test_statutory.py` and the sources in [RULES.md](RULES.md) are for.
- **The emails are generated from templates.** They were written before either reader and vary
  a lot, but real inboxes are messier: threads, forwards, attachments, Hinglish. A real
  deployment would need a sample of real emails before anyone trusts these figures.
- **Known gap: forwarded text.** A forward inside an approver's own email is treated as the
  approver's words. The quoted evidence shows a reviewer where it came from, but the rules
  can't tell.
- **The model is not deterministic.** A fresh run may differ slightly from the recorded answers.
  The answers are committed, so these exact numbers can always be re-checked.
- **The ₹ figures depend on the planted mix.** The ×10 typo is a choice. Read the rupees as
  "what this test contained", not as a saving forecast.
