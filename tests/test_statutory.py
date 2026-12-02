"""The statutory rules, pinned to hand-worked figures."""

from datetime import date

import pytest

from preflight import statutory as st


class TestPF:
    def test_new_ceiling_caps_at_25000(self):
        # basic 30,000 of 60,000: wages 30,000, capped at 25,000 -> 3,000
        assert st.pf_employee(30_000, 0, 60_000, 25_000) == 3_000

    def test_old_ceiling_gave_1800(self):
        assert st.pf_employee(30_000, 0, 60_000, 15_000) == 1_800

    def test_fifty_percent_wage_rule_lifts_the_base(self):
        # basic 12,000 of 40,000 (30%): wages become half of 40,000 = 20,000 -> 2,400
        assert st.pf_employee(12_000, 0, 40_000, 25_000) == 2_400

    def test_basic_only_reading_ignores_the_rule(self):
        assert st.pf_employee(12_000, 0, 40_000, 25_000, use_code_wages=False) == 1_440

    def test_da_counts_as_wages(self):
        assert st.code_wages(10_000, 2_000, 20_000) == 12_000
        assert st.code_wages(8_000, 1_000, 30_000) == 15_000

    def test_ceiling_by_month(self):
        assert st.pf_ceiling_for_month(date(2026, 8, 1)) == 15_000
        assert st.pf_ceiling_for_month(date(2026, 9, 1)) is None  # changed on 17 Sep
        assert st.pf_ceiling_for_month(date(2026, 10, 1)) == 25_000

    def test_wage_rule_check(self):
        assert st.meets_wage_rule(30_000, 0, 60_000)
        assert not st.meets_wage_rule(12_000, 0, 40_000)


class TestESI:
    def test_rate_and_rounding_up(self):
        assert st.esi_employee(20_000) == 150
        assert st.esi_employee(18_700) == 141  # 140.25 rounds up
        assert st.esi_employee(13_400) == 101  # 100.50 rounds up

    def test_contribution_periods(self):
        assert st.contribution_period(date(2026, 5, 1)) == (date(2026, 4, 1), date(2026, 9, 30))
        assert st.contribution_period(date(2026, 11, 1)) == (date(2026, 10, 1),
                                                             date(2027, 3, 31))
        assert st.contribution_period(date(2027, 2, 1)) == (date(2026, 10, 1),
                                                            date(2027, 3, 31))

    def test_coverage_threshold(self):
        assert st.esi_covered(21_000)
        assert not st.esi_covered(21_001)


class TestProfessionalTax:
    @pytest.mark.parametrize("state,gender,gross,month,expected", [
        ("MH", "M", 7_500, 11, 0),
        ("MH", "M", 9_000, 11, 175),
        ("MH", "M", 50_000, 11, 200),
        ("MH", "M", 50_000, 2, 300),
        ("MH", "F", 20_000, 11, 0),
        ("MH", "F", 25_000, 11, 0),
        ("MH", "F", 30_000, 2, 300),
        ("KA", "M", 24_999, 11, 0),
        ("KA", "F", 25_000, 11, 200),
        ("TS", "M", 15_000, 11, 0),
        ("TS", "M", 18_000, 11, 150),
        ("TS", "F", 20_001, 11, 200),
        ("DL", "M", 300_000, 11, 0),
    ])
    def test_slabs(self, state, gender, gross, month, expected):
        year = 2027 if month < 4 else 2026
        assert st.professional_tax(state, gender, gross, date(year, month, 1)) == expected

    def test_unknown_state_is_refused(self):
        with pytest.raises(ValueError):
            st.professional_tax("GJ", "M", 50_000, date(2026, 11, 1))


class TestTDS:
    def test_nil_up_to_12_lakh_taxable(self):
        assert st.annual_tax(1_275_000) == 0  # 12,75,000 gross - 75,000 = 12 lakh

    def test_marginal_relief_just_above_12_lakh(self):
        # taxable 12,25,000: slab tax 63,750, limited to the 25,000 above 12 lakh; +4% cess
        assert st.annual_tax(1_300_000) == 26_000

    def test_18_lakh_salary(self):
        # taxable 17,25,000: 20,000 + 40,000 + 60,000 + 25,000 = 1,45,000; +4% = 1,50,800
        assert st.annual_tax(1_800_000) == 150_800
        # Published worked example: about ₹12,567 a month on ₹18 lakh gross.
        assert st.monthly_tds(1_800_000, 0, 12) == 12_567

    def test_25_75_lakh_salary(self):
        # taxable 25,00,000: 20k + 40k + 60k + 80k + 1,00,000 + 30,000 = 3,30,000; +4%
        assert st.annual_tax(2_575_000) == 343_200

    def test_surcharge_band_is_out_of_scope(self):
        assert st.annual_tax(5_100_000) is None

    def test_spreads_what_is_left(self):
        # 1,50,800 due, 60,000 deducted, 6 months left -> 15,133
        assert st.monthly_tds(1_800_000, 60_000, 6) == 15_133

    def test_old_slabs_differ(self):
        # FY 2024-25: taxable 9,25,000 -> 20,000 + 22,500 = 42,500; +4% = 44,200
        assert st.annual_tax(1_000_000, st.FY_2024_25) == 44_200
        assert st.annual_tax(1_000_000) == 0

    def test_months_left(self):
        assert st.months_left_in_fy(date(2026, 4, 1)) == 12
        assert st.months_left_in_fy(date(2026, 10, 1)) == 6
        assert st.months_left_in_fy(date(2027, 1, 1)) == 3
        assert st.months_left_in_fy(date(2027, 3, 1)) == 1
