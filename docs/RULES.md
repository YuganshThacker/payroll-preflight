# Rules in force (FY 2026-27)

Every figure the engine uses is in [`src/preflight/statutory.py`](../src/preflight/statutory.py),
with tests that pin it to hand-worked examples in
[`tests/test_statutory.py`](../tests/test_statutory.py). Checked on 2 Dec 2026. Payroll law
changes, so check each row against the official notification before you rely on it.

| Rule | What the engine does | Effective | Source |
|---|---|---|---|
| PF wage ceiling | 12% employee PF on wages up to **₹25,000** a month (was ₹15,000) | 17 Sep 2026, S.O. 5109(E) | [PIB](https://www.pib.gov.in/PressReleasePage.aspx?PRID=2314111), [Keka summary](https://www.keka.com/pf-wage-ceiling-raised-to-25000) |
| Wages under the labour codes | PF wages = basic + DA, and at least **50% of fixed pay** (excess allowances are added back) | 21 Nov 2025 | [Ministry of Labour FAQs](https://labour.gov.in/en/faqs-labour-codes), [TaxGuru](https://taxguru.in/corporate-law/employers-wage-rules-effective-21st-nov-2025.html) |
| ESI | 0.75% employee share, rounded up to the next rupee, where pay was within **₹21,000** at the start of the contribution period (1 Apr / 1 Oct); coverage continues to the end of the period after a raise | unchanged since 2019 | [InCorpX](https://www.incorpx.io/blog/esi-wage-limit-2026-21000), [LexComply](https://lexcomply.com/feeds/esic-applicability-contribution-rates) |
| Professional tax | MH, KA, TS slabs; DL has none (see the function's docstring for the bands) | FY 2026-27 | [Kredily state table](https://kredily.com/professional-tax-slab/) |
| TDS on salary | New regime: slabs 0/5/10/15/20/25/30% at ₹4/8/12/16/20/24 lakh; standard deduction ₹75,000; nil tax up to ₹12 lakh taxable (s.87A) with marginal relief above; 4% cess. Monthly TDS = tax still due ÷ months left | FY 2026-27 (Budget 2026 kept the 2025-26 slabs) | [RupayWise](https://rupaywise.com/guides/new-tax-regime-fy-2026-27) |
| Salary payouts | RazorpayX composite payout: `POST /v1/payouts`, amount in paise, `purpose: salary`, `X-Payout-Idempotency` header (mandatory since 15 Mar 2025) | | [RazorpayX API docs](https://razorpay.com/docs/api/x/payout-composite/) |

## Where the law leaves a choice, the tool makes it visible

- **PF on the code wage, or on basic + DA.** Advisories mostly read the labour codes as putting
  PF on the 50% wage. That is the default (`use_code_wages: true` in `company.json`); a company
  whose counsel reads it differently can switch it off.
- **PF restricted to the ceiling, or on full wages.** Restricted is the default
  (`restrict_pf_to_ceiling`).
- **Karnataka in February.** Most sources say ₹300 in February; some say ₹200. The engine uses
  ₹300. The simulated runs (October to December) don't reach February.

## Simplifications, stated

- One-time payments (bonus, incentive, referral and joining bonuses) are left out of PF and ESI
  wages and out of the 50% computation. How the proviso treats a bonus month is a question for
  counsel, not for this tool.
- Salary revisions take effect on the first of a month, or on the joining date.
- Old-regime employees, previous-employer income (Form 12B), perquisites and declarations are
  not modelled. Income above ₹50 lakh (surcharge) is sent for manual review, not computed.
- The ESI daily-wage exemption (employee share waived at very low daily wages) is not modelled.
- September 2026, when the PF ceiling changed mid-month, is flagged for a manual PF check.
