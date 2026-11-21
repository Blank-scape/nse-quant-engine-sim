"""
Unit tests for Zerodha Statutory Friction Model (2026 Rates).
"""

import pytest
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from scripts.core.zerodha_friction import ZerodhaFriction


class TestZerodhaFriction:
    def test_cnc_zero_brokerage_and_cdsl_dp_fee(self):
        """CNC delivery trades incur ₹0 brokerage, 0.1% STT on buy+sell, and ₹15.93 CDSL DP charge."""
        buy_turn = 50000.0
        sell_turn = 55000.0

        res = ZerodhaFriction.calculate(
            segment="CNC_DELIVERY (1x)",
            buy_turnover=buy_turn,
            sell_turnover=sell_turn,
            funded_loan=0.0,
            calendar_hold_days=5
        )

        assert res.brk == 0.0, "CNC brokerage must be ₹0.0"
        assert res.dp_charges == 15.93, "CDSL DP charge must be exactly ₹15.93 flat"
        assert res.stt == pytest.approx(105.0, 0.01), "STT must be 0.1% on buy (50) + 0.1% on sell (55) = 105.0"
        assert res.stamp == pytest.approx(7.50, 0.01), "Stamp duty on buy must be 0.015% of 50000 = 7.50"
        assert res.total > 0

    def test_mtf_friction_with_interest_and_dp(self):
        """MTF trades incur capped ₹20 brokerage, daily carry interest on funded loan, and DP fee."""
        buy_turn = 100000.0
        sell_turn = 110000.0
        funded_loan = 75000.0 # 75% funded on 4x MTF
        hold_days = 4

        res = ZerodhaFriction.calculate(
            segment="MTF_SWING (4x)",
            buy_turnover=buy_turn,
            sell_turnover=sell_turn,
            funded_loan=funded_loan,
            calendar_hold_days=hold_days
        )

        assert res.brk == 40.0, "Brokerage must be ₹20 buy + ₹20 sell = ₹40"
        expected_interest = round(funded_loan * 0.00049 * hold_days, 2)
        assert res.mtf_interest == pytest.approx(expected_interest, 0.05)
        assert res.dp_charges == 15.93, "MTF delivery sell must incur CDSL DP charge"
        assert res.stt == pytest.approx(210.0, 0.01)

    def test_mis_intraday_no_dp_charges_and_lower_stt(self):
        """MIS intraday trades incur NO DP charge, 0.025% STT on sell only, and lower stamp duty."""
        buy_turn = 50000.0
        sell_turn = 51000.0

        res = ZerodhaFriction.calculate(
            segment="INTRADAY_MIS (5x)",
            buy_turnover=buy_turn,
            sell_turnover=sell_turn,
            funded_loan=0.0,
            calendar_hold_days=0
        )

        assert res.dp_charges == 0.0, "MIS intraday trades must have ₹0 DP charges"
        assert res.stt == pytest.approx(51000.0 * 0.00025, 0.01), "STT must be 0.025% on sell only"
        assert res.stamp == pytest.approx(50000.0 * 0.00003, 0.01), "Stamp duty must be 0.003% on buy"
        assert res.mtf_interest == 0.0

    def test_distinct_sell_day_cdsl_dp_split(self):
        """For partial T1 exit split, DP fee is charged once on initial booking, and on runner only if subsequent day."""
        buy_turn = 100000.0
        t1_sell = 35000.0

        # Leg 1: Partial T1 split on day 0
        t1_res = ZerodhaFriction.calculate(
            segment="MTF_SWING (4x)",
            buy_turnover=buy_turn,
            sell_turnover=t1_sell,
            is_true_partial_split=True
        )
        assert t1_res.dp_charges == 15.93

        # Leg 2a: Runner exit on same day (hold_days=0) -> 0 additional DP
        runner_same_day = ZerodhaFriction.calculate(
            segment="MTF_SWING (4x)",
            buy_turnover=0.0,
            sell_turnover=65000.0,
            calendar_hold_days=0,
            was_already_partially_booked=True
        )
        assert runner_same_day.dp_charges == 0.0

        # Leg 2b: Runner exit on subsequent day (hold_days=3) -> ₹15.93 DP charged for the new settlement day
        runner_diff_day = ZerodhaFriction.calculate(
            segment="MTF_SWING (4x)",
            buy_turnover=0.0,
            sell_turnover=65000.0,
            calendar_hold_days=3,
            was_already_partially_booked=True
        )
        assert runner_diff_day.dp_charges == 15.93
