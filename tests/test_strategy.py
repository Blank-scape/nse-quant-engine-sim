"""
Unit tests for Predator Strategy, Screening & Closing Strength Verification.
"""

import pytest
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from scripts.core.strategy import PredatorStrategy


class TestPredatorStrategy:
    def test_circuit_and_surveillance_whitelist(self):
        """Only EQ series with 20% or No Band and zero ASM/GSM/ESM pass."""
        # Clean EQ with 20% band
        assert PredatorStrategy.is_circuit_whitelisted("TRENT", "EQ", "20", "") is True
        # Clean F&O stock (No Band)
        assert PredatorStrategy.is_circuit_whitelisted("BAJFINANCE", "EQ", "No Band", "") is True

        # Non-EQ series rejected
        assert PredatorStrategy.is_circuit_whitelisted("SGBNOV28", "GB", "20", "") is False
        assert PredatorStrategy.is_circuit_whitelisted("RELIANCE", "BE", "5", "") is False

        # Narrow bands rejected
        assert PredatorStrategy.is_circuit_whitelisted("PENNY", "EQ", "5", "") is False
        assert PredatorStrategy.is_circuit_whitelisted("RISKY", "EQ", "10", "") is False

        # Surveillance traps rejected
        assert PredatorStrategy.is_circuit_whitelisted("TRAP1", "EQ", "20", "Under Stage-1 ASM") is False
        assert PredatorStrategy.is_circuit_whitelisted("TRAP2", "EQ", "No Band", "GSM Stage-2") is False
        assert PredatorStrategy.is_circuit_whitelisted("TRAP3", "EQ", "20", "ESM Stage-1") is False

    def test_episodic_pivot_breakout_scoring(self):
        """Episodic Pivot (+5% to +14% day gain) receives +14 point bonus and catalyst tag."""
        record = {
            "symbol": "ASTERDM",
            "close": 780.0,
            "open": 740.0,
            "high": 785.0,
            "low": 738.0,
            "change_pct": 5.41,
            "turnover_cr": 205.0,
            "deliv_pct": 51.02
        }

        cand = PredatorStrategy.score_and_build_candidate(record, cluster_peer_count=1)
        assert cand is not None
        assert "EPISODIC_PIVOT_+5.41%" in cand.catalyst
        assert cand.quant_score >= 90
        assert cand.target1 > cand.cmp
        assert cand.stop_loss < cand.cmp

    def test_sector_cluster_bonus(self):
        """>= 3 peer stocks in the same sector advance gives +15 point cluster bonus."""
        record = {
            "symbol": "LUPIN",
            "close": 2014.0,
            "open": 1960.0,
            "high": 2025.0,
            "low": 1955.0,
            "change_pct": 2.75,
            "turnover_cr": 125.0,
            "deliv_pct": 59.7
        }

        cand = PredatorStrategy.score_and_build_candidate(record, cluster_peer_count=3)
        assert cand is not None
        assert "SECTOR_CLUSTER_PHARMA_HEALTH_(3_PEERS)" in cand.catalyst
        assert cand.quant_score >= 90

    def test_closing_strength_check_gfinance_dom_defense(self):
        """
        Validates MOC closing-strength check (green on day, above VWAP, rangePos >= 0.75).
        Tests that when high === low (Google Finance DOM fallback bug), using TradingView high/low fixes rangePos.
        """
        cmp = 1000.0
        open_px = 960.0
        vwap_px = 980.0

        # Case 1: Bugged GFinance DOM where high === low === cmp (rangePos = 0)
        gf_high = 1000.0
        gf_low = 1000.0
        passed_buggy, pos_buggy = PredatorStrategy.is_closing_strong(cmp, open_px, gf_high, gf_low, vwap_px)
        assert passed_buggy is False, "Buggy GFINANCE DOM high===low===cmp gives rangePos=0 < 0.75 and must fail"
        assert pos_buggy == 0.0

        # Case 2: Fixed using TradingView intraday High (1010) and Low (955)
        tv_high = 1010.0
        tv_low = 955.0
        passed_fixed, pos_fixed = PredatorStrategy.is_closing_strong(cmp, open_px, tv_high, tv_low, vwap_px)
        # rangePos = (1000 - 955) / (1010 - 955) = 45 / 55 = 0.8182 >= 0.75
        assert passed_fixed is True, "With TradingView intraday high/low, closing strength passes cleanly"
        assert pos_fixed >= 0.75

    def test_max_price_5000_eligibility(self):
        """₹3,600 leader passes MAX_PRICE=5000 while ₹5,100 is excluded."""
        rec_ok = {"symbol": "DMART", "close": 3600.0, "change_pct": 4.5, "turnover_cr": 150.0, "deliv_pct": 52.0}
        rec_hi = {"symbol": "MARUTI", "close": 5100.0, "change_pct": 4.5, "turnover_cr": 150.0, "deliv_pct": 52.0}
        assert PredatorStrategy.score_and_build_candidate(rec_ok) is not None
        assert PredatorStrategy.score_and_build_candidate(rec_hi) is None
