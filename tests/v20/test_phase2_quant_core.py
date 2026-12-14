import numpy as np
import pytest

from scripts.v20.config_loader import load_engine_params
from scripts.v20.zerodha_friction import ZerodhaFrictionV20
from scripts.v20.regime_engine import classify_regime
from scripts.v20.swing_alpha import (
    map_industry_to_macro_sector,
    passes_hard_pre_filters,
    score_candidates_cross_sectional,
    filter_and_diversify_ranked,
)
from scripts.v20.risk_governor import (
    compute_drawdown_throttle,
    compute_initial_stop_and_t1,
    size_position,
    evaluate_stagnation_exit,
)
from scripts.v20.execution_sim import (
    check_corporate_action_or_circuit_guard,
    step_position_day,
    validate_moc_closing_strength,
)


def test_regime_4_tiers_and_hysteresis():
    cfg = load_engine_params()
    t1 = classify_regime(26000, 25500, 24800, 18200, 17900, 17400, vix=14.5, breadth_pct_above_ema50=62.0, params=cfg)
    assert t1.tier == "T1_FULL_RISK_ON" and t1.max_cnc_slots == 3 and t1.min_score == 72

    t2 = classify_regime(25200, 25500, 24800, 18200, 17900, 17400, vix=19.0, breadth_pct_above_ema50=48.0, params=cfg)
    assert t2.tier == "T2_SELECTIVE_TREND" and t2.max_cnc_slots == 2 and t2.min_score == 80

    t3 = classify_regime(24600, 25000, 24800, 18200, 17900, 17400, vix=23.5, breadth_pct_above_ema50=35.0, params=cfg)
    assert t3.tier == "T3_DEFENSIVE_CHOP" and t3.ep_only is True and t3.tighten_to_ema10 is True

    # 0.5% hysteresis prevents premature flip out of T4_CASH_SHIELD at +0.2% above 50EMA
    t4 = classify_regime(24850, 24700, 24800, 17430, 17300, 17400, vix=24.0, breadth_pct_above_ema50=32.0, params=cfg, prev_tier="T4_CASH_SHIELD")
    assert t4.tier == "T4_CASH_SHIELD" and t4.max_cnc_slots == 0


def test_industry_taxonomy_pre_filters_and_scoring():
    cfg = load_engine_params()
    assert map_industry_to_macro_sector("Real Estate Development", "Finance") == "NIFTY_REALTY"
    assert map_industry_to_macro_sector("Private Sector Bank", "Finance") == "NIFTY_FINANCIALS"

    meta = {
        "whitelist": {"GOODA": {"series": "EQ"}, "CORRCO": {"series": "EQ"}, "EARNCO": {"series": "EQ"}, "GOODB": {"series": "EQ"}},
        "earnings_blackout": {"EARNCO": "2026-12-14"},
        "holidays": [],
    }
    base_rets = np.array([0.01, -0.005, 0.02, 0.015, -0.01, 0.012, 0.008, -0.004, 0.018, 0.005, -0.006, 0.011])

    c_earn = {"symbol": "EARNCO", "close": 500, "mcap_cr": 5000, "adv30_cr": 30, "ema20": 485, "atr14": 15}
    ok, rsn = passes_hard_pre_filters(c_earn, "2026-12-11", meta, {"HELD": base_rets}, ["HELD"], cfg)
    assert ok is False and "EARNINGS_BLACKOUT" in rsn

    c_corr = {"symbol": "CORRCO", "close": 500, "mcap_cr": 5000, "adv30_cr": 30, "ema20": 485, "atr14": 15, "returns_20d": base_rets * 1.05}
    ok, rsn = passes_hard_pre_filters(c_corr, "2026-12-11", meta, {"HELD": base_rets}, ["HELD"], cfg)
    assert ok is False and "HIGH_CORR" in rsn

    cands = [
        {
            "symbol": "GOODA", "close": 1000, "open": 960, "high": 1010, "low": 958, "prev_close": 950,
            "change": 5.26, "rvol": 2.8, "volume": 500000, "max_dn_vol_10d": 300000,
            "ema10": 970, "ema20": 950, "ema50": 900, "sma200": 820, "sma200_20d_ago": 800,
            "atr14": 30, "atr5_atr20_ratio": 0.72, "high_52w": 1020, "perf_1m": 0.14, "perf_3m": 0.32, "perf_6m": 0.55,
            "vol_20d": 0.28, "deliv_val_zscore": 2.5, "ud_vol_10d": 1.8, "industry": "Electronic Equip",
        },
        {
            "symbol": "GOODB", "close": 500, "open": 495, "high": 505, "low": 490, "prev_close": 492,
            "change": 1.6, "rvol": 1.2, "volume": 100000, "max_dn_vol_10d": 150000,
            "ema10": 496, "ema20": 492, "ema50": 480, "sma200": 450, "sma200_20d_ago": 445,
            "atr14": 15, "atr5_atr20_ratio": 0.95, "high_52w": 560, "perf_1m": 0.04, "perf_3m": 0.10, "perf_6m": 0.18,
            "vol_20d": 0.38, "deliv_val_zscore": 0.2, "ud_vol_10d": 1.0, "industry": "Electronic Equip",
        },
    ]
    scored = score_candidates_cross_sectional(cands)
    assert scored[0]["symbol"] == "GOODA" and scored[0]["swing_alpha_score"] > scored[1]["swing_alpha_score"]
    # max_per_industry=1 blocks GOODB after GOODA
    final = filter_and_diversify_ranked(scored, open_positions=[], min_score=50, params=cfg)
    assert [x["symbol"] for x in final] == ["GOODA"]


def test_dd_throttle_open_heat_sizing_and_stagnation_guard():
    cfg = load_engine_params()
    sc1, th1 = compute_drawdown_throttle(95500, 100000, False, cfg)  # -4.5% DD
    assert sc1 == 0.65 and th1 is True
    sc2, th2 = compute_drawdown_throttle(97000, 100000, True, cfg)  # -3.0% DD, still > 2% recovery threshold
    assert sc2 == 0.65 and th2 is True
    sc3, th3 = compute_drawdown_throttle(98500, 100000, True, cfg)  # -1.5% DD recovered
    assert sc3 == 1.0 and th3 is False

    sl, t1, pct = compute_initial_stop_and_t1(1000.0, atr14=30.0, lowest_low_5d=960.0, params=cfg)
    assert 0.040 <= pct <= 0.080
    assert str(sl).endswith(".35") or str(sl).endswith(".65")
    assert t1 > 1000.0

    # Open heat already at 11.5% (vs 12.0% cap) -> only 0.5% heat left (Rs 500 on 100k)
    sz = size_position(100000.0, 50000.0, 11500.0, 1000.0, 950.0, 0.0175, 1.0, "CNC_CASH (1x)", cfg)
    assert sz["qty"] == 10  # Rs 500 / Rs 50 risk per share

    # Never exit fresh 5d high on stagnation; v20.0.2 K5 uses 15D stagnation if R < 0.0 (no premature rotation)
    assert evaluate_stagnation_exit(16, -0.20, made_fresh_5d_high=True, best_replacement_score=95, params=cfg) is None
    assert evaluate_stagnation_exit(14, -0.20, made_fresh_5d_high=False, best_replacement_score=95, params=cfg) is None
    assert evaluate_stagnation_exit(15, 0.15, made_fresh_5d_high=False, best_replacement_score=70, params=cfg) is None
    assert evaluate_stagnation_exit(15, -0.10, made_fresh_5d_high=False, best_replacement_score=70, params=cfg) == "CLOSED_SWING_STAGNATION_15D"


def test_4_step_ladder_corp_circuit_and_dual_stop_vs_hard_stop():
    cfg = load_engine_params()
    fric = ZerodhaFrictionV20(cfg)

    # Corp action >18% overnight jump halts SL/T1 even when exchange adjusted PREV_CLOSE matches open
    assert check_corporate_action_or_circuit_guard(12.0, 12.1, 12.5, 11.8, 12.2, cfg, prior_held_close=985.0) == "CORP_ACTION_HOLD"
    assert check_corporate_action_or_circuit_guard(1000.0, 500.0, 510.0, 495.0, 505.0, cfg) == "CORP_ACTION_HOLD"
    # Lower circuit lock defers exit
    assert check_corporate_action_or_circuit_guard(1000.0, 950.0, 950.0, 950.0, 950.0, cfg) == "LOWER_CIRCUIT_LOCK"

    pos = {
        "trade_id": "T1", "symbol": "TEST", "segment": "CNC_CASH (1x)", "entry_price": 1000.0,
        "initial_stop": 950.0, "stop_loss": 950.0, "target1": 1112.5, "qty": 30, "funded_loan": 0.0,
        "status": "ACTIVE_LIVE", "high_wm": 1000.0, "low_wm": 1000.0, "parabolic_mode": False,
    }
    # Under v20.0.2 A1_WIDE, +1.40R (1070) does NOT prematurely choke stop to BE (only T1 @ +2.25R unlocks BE)
    r2_wide = step_position_day(pos, 1020, 1070, 1010, 1045, 1015, 1010, 990, 25, False, 2, 2, False, False, 70, fric, cfg)
    assert r2_wide["action"] == "HOLD_UPDATE" and r2_wide["new_stop"] == 950.0

    # Step 3 T1 hit (bar_high=1120 >= 1112.5): books 35% partial, locks Net BE, and stays guarded (no same-tick EOD exit!)
    r3 = step_position_day(pos, 1040, 1120, 1035, 1050, 1045, 1060, 1055, 25, True, 3, 3, False, False, 70, fric, cfg)
    assert r3["action"] == "PARTIAL_EXIT" and r3["reason"] == "BOOKED_T1_35PCT" and r3["qty"] == 10 and r3["new_stop"] > 1000.0

    # Dual-Stop vs Intraday Hard: bar dips to 945 (< 950 SL) above -6.5% (935) and closes 965
    res_hard = step_position_day(pos, 960, 970, 945, 965, 970, 980, 975, 20, False, 1, 1, False, False, 70, fric, cfg, stop_mode_override="INTRADAY_HARD")
    assert res_hard["action"] == "FULL_EXIT" and res_hard["reason"] == "CLOSED_SL"

    res_dual = step_position_day(pos, 960, 970, 945, 965, 970, 980, 975, 20, False, 1, 1, False, False, 70, fric, cfg, stop_mode_override="DUAL_STOP")
    assert res_dual["action"] == "HOLD_UPDATE"

    assert validate_moc_closing_strength(True, 1050, 1000, 1060, 1065, 1010, 1040, 1010) is True
    assert validate_moc_closing_strength(False, 1010, 1000, 998, 1015, 992, 1002, 995) is True


def test_ic_clean_live_vs_backtest_percentile_parity():
    from scripts.v20.swing_alpha import build_eligible_universe_with_live_overlay
    from scripts.v20.data_feeds import project_live_indicators

    cfg = load_engine_params()
    syms = [f"SYM{i}" for i in range(10)]
    meta = {
        "whitelist": {s: {"series": "EQ", "band": "20"} for s in syms},
        "earnings_blackout": {},
        "holidays": [],
        "nifty500": {s: {"industry": f"Ind{i}"} for i, s in enumerate(syms)},
    }

    hist_by_sym = {}
    for i, s in enumerate(syms):
        c_px = 500.0 + i * 50.0
        hist_by_sym[s] = {
            "symbol": s,
            "close": c_px,
            "prev_close": c_px * 0.99,
            "open": c_px * 0.995,
            "high": c_px * 1.01,
            "low": c_px * 0.985,
            "change": 1.0,
            "ema10": c_px * 0.98,
            "ema20": c_px * 0.96,
            "ema50": c_px * 0.91,
            "sma200": c_px * 0.80,
            "sma200_20d_ago": c_px * 0.78,
            "atr14": c_px * 0.025,
            "atr5_atr20_ratio": 0.65 + (i * 0.03),
            "high_52w": c_px * (1.02 + (9 - i) * 0.01),
            "lowest_low_5d": c_px * 0.95,
            "range_15d_pct": 0.08,
            "adv30_cr": 25.0 + i * 5.0,
            "perf_6m": 0.15 + i * 0.04,
            "deliv_pct_5d": 40.0 + i * 2.5,
            "deliv_val_zscore": 1.0,
            "industry": f"Ind{i}",
        }

    # Live TV scan returns ONLY 2 of the 10 eligible >=15Cr symbols, with today's live price updates
    tv_rows = [
        {**hist_by_sym["SYM2"], "close": 612.0, "change": 2.0, "mcap_cr": 6000.0},
        {**hist_by_sym["SYM7"], "close": 865.0, "change": 1.76, "mcap_cr": 8500.0},
    ]
    scanned, full_eligible = build_eligible_universe_with_live_overlay(
        hist_by_sym=hist_by_sym,
        tv_rows=tv_rows,
        as_of_date="2026-12-14",
        universe_meta=meta,
        open_rets={},
        open_syms=[],
        params=cfg,
        project_fn=project_live_indicators,
    )
    assert len(scanned) == 2 and len(full_eligible) == 10

    live_scored = score_candidates_cross_sectional(scanned, score_mode="IC_CLEAN", reference_universe=full_eligible)
    bt_scored = score_candidates_cross_sectional(full_eligible, score_mode="IC_CLEAN")

    live_map = {x["symbol"]: x["swing_alpha_score"] for x in live_scored}
    bt_map = {x["symbol"]: x["swing_alpha_score"] for x in bt_scored}
    assert live_map["SYM2"] == bt_map["SYM2"]
    assert live_map["SYM7"] == bt_map["SYM7"]

    # Without full-universe reference, ranking within only 2 TV rows distorts percentiles (0 vs 100)
    narrow_map = {x["symbol"]: x["swing_alpha_score"] for x in score_candidates_cross_sectional(scanned, score_mode="IC_CLEAN")}
    assert narrow_map != live_map


def test_cnc_slot_allocation_cash_solvency_cap_at_1_15x():
    from scripts.v20.risk_governor import compute_cnc_slot_allocation_rs

    equity = 100000.0
    # sizingMultiplier=1.15 (unclamped would be 23% = 23,000) MUST cap at equity * 0.22 = 22,000
    a1 = compute_cnc_slot_allocation_rs(equity, equity, cap_scale=1.0, dd_scale=1.0, sizing_multiplier=1.15, min_cash_reserve_rs=1000.0)
    assert a1 == 22000.0

    # Simulate 5 sequential 1.15x fills: remaining cash strictly clamps total deployed <= 100% equity
    avail = equity
    total_deployed = 0.0
    for _ in range(5):
        alloc = compute_cnc_slot_allocation_rs(equity, avail, cap_scale=1.0, dd_scale=1.0, sizing_multiplier=1.15, min_cash_reserve_rs=1000.0)
        total_deployed += alloc
        avail -= alloc
    assert total_deployed <= equity
    assert avail >= 0.0
