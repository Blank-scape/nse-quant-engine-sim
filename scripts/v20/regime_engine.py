"""
4-Tier Market Regime Throttle (v20.0.1):
Uses Nifty 50 (^NSEI), Midcap 150 ETF / Midcap index, India VIX (^INDIAVIX),
and NSE-500 % > 50-EMA breadth with 0.5% hysteresis on the Dual-Index Shield.
"""

from dataclasses import dataclass
from typing import Any, Dict, Optional


@dataclass
class RegimeDecision:
    tier: str
    max_cnc_slots: int
    allow_slot4_mtf: bool
    risk_per_trade_pct: float
    min_score: int
    ep_only: bool
    tighten_to_ema10: bool
    tighten_to_ema10_or_be: bool
    breadth_pct_above_ema50: float
    vix: float
    reason: str


def classify_regime(
    nifty_close: float,
    nifty_ema20: float,
    nifty_ema50: float,
    midcap_close: float,
    midcap_ema20: float,
    midcap_ema50: float,
    vix: float,
    breadth_pct_above_ema50: float,
    params: Dict[str, Any],
    prev_tier: str = "T1_FULL_RISK_ON",
) -> RegimeDecision:
    tiers = params["regime_tiers"]
    hyst = float(tiers["T4_CASH_SHIELD"].get("hysteresis_pct", 0.005))

    # Hysteresis band on 50-EMA for Cash Shield entry vs recovery
    was_shield = (prev_tier == "T4_CASH_SHIELD")
    n_thresh = nifty_ema50 * ((1.0 + hyst) if was_shield else (1.0 - hyst))
    m_thresh = midcap_ema50 * ((1.0 + hyst) if was_shield else (1.0 - hyst))
    both_below_50 = (nifty_close < n_thresh) and (midcap_close < m_thresh)
    one_below_50 = (nifty_close < nifty_ema50) or (midcap_close < midcap_ema50)
    both_above_50 = not one_below_50

    # Tier 4: Cash Shield
    if both_below_50 or breadth_pct_above_ema50 < float(tiers["T4_CASH_SHIELD"].get("breadth_floor", 28.0)):
        t4 = tiers["T4_CASH_SHIELD"]
        return RegimeDecision(
            tier="T4_CASH_SHIELD",
            max_cnc_slots=int(t4["max_cnc_slots"]),
            allow_slot4_mtf=bool(t4.get("enable_slot4_mtf", False)),
            risk_per_trade_pct=float(t4["risk_per_trade_pct"]),
            min_score=int(t4["min_score"]),
            ep_only=bool(t4.get("ep_only", False)),
            tighten_to_ema10=True,
            tighten_to_ema10_or_be=True,
            breadth_pct_above_ema50=round(breadth_pct_above_ema50, 2),
            vix=round(vix, 2),
            reason=f"Dual-50EMA breach={both_below_50} or breadth={breadth_pct_above_ema50:.1f}% < 28%",
        )

    # Tier 3: Defensive Chop
    if one_below_50 or vix > float(tiers["T2_SELECTIVE_TREND"].get("vix_max", 22.0)) or breadth_pct_above_ema50 < float(tiers["T2_SELECTIVE_TREND"].get("breadth_min", 40.0)):
        t3 = tiers["T3_DEFENSIVE_CHOP"]
        return RegimeDecision(
            tier="T3_DEFENSIVE_CHOP",
            max_cnc_slots=int(t3["max_cnc_slots"]),
            allow_slot4_mtf=bool(t3.get("enable_slot4_mtf", False)),
            risk_per_trade_pct=float(t3["risk_per_trade_pct"]),
            min_score=int(t3["min_score"]),
            ep_only=bool(t3.get("ep_only", True)),
            tighten_to_ema10=bool(t3.get("tighten_to_ema10", True)),
            tighten_to_ema10_or_be=False,
            breadth_pct_above_ema50=round(breadth_pct_above_ema50, 2),
            vix=round(vix, 2),
            reason=f"One<50EMA={one_below_50}, VIX={vix:.1f}, breadth={breadth_pct_above_ema50:.1f}%",
        )

    # Tier 1 vs Tier 2 (both > 50-EMA)
    t1 = tiers["T1_FULL_RISK_ON"]
    both_gt_20_gt_50 = (nifty_close > nifty_ema20 > nifty_ema50) and (midcap_close > midcap_ema20 > midcap_ema50)
    if (
        both_gt_20_gt_50
        and vix < float(t1.get("vix_max", 18.0))
        and breadth_pct_above_ema50 >= float(t1.get("breadth_min", 55.0))
    ):
        return RegimeDecision(
            tier="T1_FULL_RISK_ON",
            max_cnc_slots=int(t1["max_cnc_slots"]),
            allow_slot4_mtf=bool(t1.get("enable_slot4_mtf", False)),
            risk_per_trade_pct=float(t1["risk_per_trade_pct"]),
            min_score=int(t1["min_score"]),
            ep_only=bool(t1.get("ep_only", False)),
            tighten_to_ema10=False,
            tighten_to_ema10_or_be=False,
            breadth_pct_above_ema50=round(breadth_pct_above_ema50, 2),
            vix=round(vix, 2),
            reason=f"Full Stage-2 risk on: VIX={vix:.1f}, breadth={breadth_pct_above_ema50:.1f}%",
        )

    t2 = tiers["T2_SELECTIVE_TREND"]
    return RegimeDecision(
        tier="T2_SELECTIVE_TREND",
        max_cnc_slots=int(t2["max_cnc_slots"]),
        allow_slot4_mtf=bool(t2.get("enable_slot4_mtf", False)),
        risk_per_trade_pct=float(t2["risk_per_trade_pct"]),
        min_score=int(t2["min_score"]),
        ep_only=bool(t2.get("ep_only", False)),
        tighten_to_ema10=False,
        tighten_to_ema10_or_be=False,
        breadth_pct_above_ema50=round(breadth_pct_above_ema50, 2),
        vix=round(vix, 2),
        reason=f"Selective trend: VIX={vix:.1f}, breadth={breadth_pct_above_ema50:.1f}%",
    )
