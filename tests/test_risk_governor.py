"""
Unit tests for Risk Governor & Microstructure Protection Rules.
"""

import pytest
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from scripts.core.risk_governor import RiskGovernor


class TestRiskGovernor:
    def test_cas_and_wave4_timing_windows(self):
        """CAS window is 15:03 to 15:14 IST; Wave 4 is 14:40 to 14:58 IST."""
        assert RiskGovernor.is_cas_window(1503) is True
        assert RiskGovernor.is_cas_window(1510) is True
        assert RiskGovernor.is_cas_window(1514) is True
        assert RiskGovernor.is_cas_window(1502) is False
        assert RiskGovernor.is_cas_window(1515) is False

        assert RiskGovernor.is_wave4_window(1440) is True
        assert RiskGovernor.is_wave4_window(1450) is True
        assert RiskGovernor.is_wave4_window(1458) is True
        assert RiskGovernor.is_wave4_window(1439) is False
        assert RiskGovernor.is_wave4_window(1459) is False

    def test_swing_stop_clamp_and_target1_1_75r(self):
        """Stop distance must be clamped between 3.50% and 7.00%, with T1 = +1.75R."""
        entry = 1000.0

        # Case A: Low ATR (1.5%) -> Clamped to min 3.5%
        sl_a, t1_a, t2_a, stop_pct_a = RiskGovernor.compute_swing_stop_and_targets(entry, daily_atr=15.0)
        assert stop_pct_a == 0.035
        assert sl_a == 965.0
        assert t1_a == round(1000.0 + (35.0 * 1.75), 2)
        assert t2_a == 0.0, "T2 must be uncapped (0.0)"

        # Case B: High ATR (8.0%) -> Clamped to max 7.0%
        sl_b, t1_b, t2_b, stop_pct_b = RiskGovernor.compute_swing_stop_and_targets(entry, daily_atr=80.0)
        assert stop_pct_b == 0.070
        assert sl_b == 930.0
        assert t1_b == round(1000.0 + (70.0 * 1.75), 2)

    def test_true_net_be_stop_without_halftrail_choke(self):
        """Runner at +2.5R moves stop to True Net Breakeven without premature halfTrail choke."""
        entry = 1000.0
        current_cmp = 1125.0 # +2.5R
        initial_sl = 950.0

        new_stop = RiskGovernor.compute_safe_protected_stop(
            entry_trigger=entry,
            live_cmp=current_cmp,
            direction="LONG",
            current_stop=initial_sl,
            segment="MTF_SWING (4x)",
            qty=50,
            funded_loan=37500.0,
            calendar_hold_days=2
        )

        # Net BE should be entry (1000) + friction per share + buffer (~1008.35)
        # It must NOT be choked at 1062.50 (halfway trail)
        assert new_stop > entry, "Stop must protect trade in net profit"
        assert new_stop < 1030.0, f"Stop should be near True Net BE (got {new_stop}), not halfTrail choked"

    def test_systematic_stagnation_exit_rules(self):
        """Day 1 positions are strictly protected; Day 2 EMA20 break or Day 7 stale positions exit."""
        # Day 1: Protected
        assert RiskGovernor.check_stagnation_exit(calendar_hold_days=0, current_r=-0.8, live_cmp=950, ema20=970) is None
        assert RiskGovernor.check_stagnation_exit(calendar_hold_days=1, current_r=-0.4, live_cmp=950, ema20=970) is None

        # Day 2: Closes below 20-EMA with R <= -0.35 triggers stagnation
        res_d2 = RiskGovernor.check_stagnation_exit(calendar_hold_days=2, current_r=-0.40, live_cmp=950, ema20=970)
        assert res_d2 == "CLOSED_SWING_STAGNATION_EMA20"

        # Day 2: Below 20-EMA with R = -0.10 and low MFE (never hit +1.0R) -> Stays active
        assert RiskGovernor.check_stagnation_exit(calendar_hold_days=2, current_r=-0.10, live_cmp=950, ema20=970, mfe_r=0.40) is None

        # Day 2: Below 20-EMA while STILL profitable (+0.40R), AFTER hitting >= +1.0R MFE -> Profit-Protect Exit!
        res_prot = RiskGovernor.check_stagnation_exit(calendar_hold_days=2, current_r=0.40, live_cmp=950, ema20=970, mfe_r=1.15)
        assert res_prot == "CLOSED_SWING_20EMA_PROFIT_PROTECT"

        # Day 7: Capital recycling if R < 0.50
        res_d7 = RiskGovernor.check_stagnation_exit(calendar_hold_days=7, current_r=0.25, live_cmp=1010, ema20=1000)
        assert res_d7 == "CLOSED_SWING_STAGNATION_7D"

    def test_mfe_and_mae_r_computation(self):
        """MFE_R and MAE_R accurately reflect maximum excursion in initial risk units R."""
        entry = 100.0
        initial_sl = 95.0 # R = 5.0
        high_wm = 115.0   # +15.0 = +3.0R
        low_wm = 96.0     # -4.0 = 0.8R adverse

        mfe_r, mae_r = RiskGovernor.compute_mfe_mae(
            entry_price=entry,
            high_wm=high_wm,
            low_wm=low_wm,
            initial_stop=initial_sl,
            direction="LONG"
        )

        assert mfe_r == pytest.approx(3.0, 0.01)
        assert mae_r == pytest.approx(0.8, 0.01)

    def test_bounded_volatility_parity_sizing_cnc_base(self):
        """Verifies 3 base slots deploy 100% CNC without accidental MTF loans or interest drag."""
        equity = 100000.0
        entry = 1000.0
        stop = 955.0 # 4.5% stop

        # Slot 1
        s1 = RiskGovernor.compute_bounded_volatility_parity_size(equity, entry, stop, current_active_exposure=0.0)
        assert s1.segment == "CNC_CASH (1x)"
        assert s1.funded_loan == 0.0
        assert s1.exposure <= 33333.0

        # Slot 2
        s2 = RiskGovernor.compute_bounded_volatility_parity_size(equity, entry, stop, current_active_exposure=s1.exposure)
        assert s2.segment == "CNC_CASH (1x)"
        assert s2.funded_loan == 0.0

        # Slot 3
        s3 = RiskGovernor.compute_bounded_volatility_parity_size(equity, entry, stop, current_active_exposure=s1.exposure + s2.exposure)
        assert s3.segment == "CNC_CASH (1x)"
        assert s3.funded_loan == 0.0
        assert s1.exposure + s2.exposure + s3.exposure <= equity

    def test_rem_cash_less_than_entry_price_edge_case(self):
        """When remaining cash < entry price, sizing returns qty 0 without overspending."""
        equity = 100000.0
        entry = 2500.0
        stop = 2380.0

        # Scenario A: Remaining cash is ₹1,000 (< entry ₹2,500)
        res_a = RiskGovernor.compute_bounded_volatility_parity_size(equity, entry, stop, current_active_exposure=99000.0)
        assert res_a.qty == 0
        assert res_a.exposure == 0.0
        assert res_a.cash_margin == 0.0

        # Scenario B: Remaining cash is ₹25,000 (>= entry ₹2,500) -> clamps to 10 shares
        res_b = RiskGovernor.compute_bounded_volatility_parity_size(equity, entry, stop, current_active_exposure=75000.0)
        assert res_b.qty == 10
        assert res_b.exposure == 25000.0
        assert res_b.segment == "CNC_CASH (1x)"
        assert res_b.funded_loan == 0.0

    def test_price_cap_5000_unlocks_3600_and_blocks_5200(self):
        """Prices in ₹3,500-₹5,000 band size within 33.3% slot cap; > ₹5,000 rejected."""
        res_3600 = RiskGovernor.compute_bounded_volatility_parity_size(100000.0, 3600.0, 3420.0, current_active_exposure=0.0)
        assert res_3600.qty >= 8
        assert res_3600.exposure <= 33300.0
        assert res_3600.segment == "CNC_CASH (1x)"

        res_5200 = RiskGovernor.compute_bounded_volatility_parity_size(100000.0, 5200.0, 4940.0, current_active_exposure=0.0)
        assert res_5200.qty == 0
