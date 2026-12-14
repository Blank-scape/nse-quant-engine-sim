"""
Phase 2.5 Quant Diagnosis & Controlled Ablation Sprint (v20.0.1 -> v20.1 Research).
Runs Part 1 Forensic Autopsy of B0 (v20_dual_stop) and Part 2 Controlled 1-Variable Ablations
across 2020-2022 IS, 2023-2026 OOS, Overall 2020-2026, 2x Slippage, and +/-15% Sensitivity.
Does NOT modify v19.0.12 or tests/.
"""

import copy
import json
import math
import os
import sys
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from scripts.v20.config_loader import REPO_ROOT, load_engine_params
from scripts.v20.data_feeds import apply_split_bonus_adjustments, load_or_build_eod_cache
from scripts.v20.execution_sim import check_corporate_action_or_circuit_guard, validate_moc_closing_strength
from scripts.v20.regime_engine import classify_regime
from scripts.v20.risk_governor import (
    compute_drawdown_throttle,
    compute_initial_stop_and_t1,
    compute_true_net_breakeven_stop,
    evaluate_stagnation_exit,
    size_position,
    snap_anti_hft_stop,
)
from scripts.v20.swing_alpha import (
    filter_and_diversify_ranked,
    map_industry_to_macro_sector,
    passes_hard_pre_filters,
    score_candidates_cross_sectional,
)
from scripts.v20.zerodha_friction import ZerodhaFrictionV20


def _ema_mat(arr: np.ndarray, span: int) -> np.ndarray:
    t_len, n_syms = arr.shape
    out = np.full((t_len, n_syms), np.nan, dtype=np.float64)
    alpha = 2.0 / (span + 1.0)
    last = arr[0].copy()
    out[0] = last
    for t in range(1, t_len):
        cur = arr[t]
        valid_cur = ~np.isnan(cur)
        valid_last = ~np.isnan(last)
        both = valid_cur & valid_last
        init_only = valid_cur & (~valid_last)
        nxt = last.copy()
        nxt[both] = (cur[both] * alpha) + (last[both] * (1.0 - alpha))
        nxt[init_only] = cur[init_only]
        out[t] = nxt
        last = nxt
    return out


def prepare_research_data() -> Dict[str, Any]:
    eod_path = os.path.join(REPO_ROOT, "data", "nse_eod_cache_2020_2026.csv.gz")
    idx_path = os.path.join(REPO_ROOT, "data", "nse_indices_2019_2026.csv.gz")
    meta_path = os.path.join(REPO_ROOT, "data", "nse_universe_meta.json")

    t0 = time.time()
    print("Loading & split-adjusting 2019-2026 NSE Bhavcopy cache...")
    raw_df = load_or_build_eod_cache(eod_path).drop_duplicates(subset=["DATE", "SYMBOL"], keep="last")
    idx_df = load_or_build_eod_cache(idx_path)
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    counts = raw_df.groupby("SYMBOL")["DATE"].count()
    raw_df = raw_df[raw_df["SYMBOL"].isin(counts[counts >= 60].index)].copy()
    adj_df = apply_split_bonus_adjustments(raw_df)

    dates = sorted(adj_df["DATE"].unique().tolist())
    syms = sorted(adj_df["SYMBOL"].unique().tolist())
    print(f"Pivoting matrices ({len(dates)} days x {len(syms)} symbols)...")

    piv_o = adj_df.pivot(index="DATE", columns="SYMBOL", values="OPEN").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_h = adj_df.pivot(index="DATE", columns="SYMBOL", values="HIGH").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_l = adj_df.pivot(index="DATE", columns="SYMBOL", values="LOW").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_c = adj_df.pivot(index="DATE", columns="SYMBOL", values="CLOSE").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_pc = adj_df.pivot(index="DATE", columns="SYMBOL", values="PREV_CLOSE").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_v = adj_df.pivot(index="DATE", columns="SYMBOL", values="VOLUME").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_tv = adj_df.pivot(index="DATE", columns="SYMBOL", values="TURNOVER_RS").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_dv = adj_df.pivot(index="DATE", columns="SYMBOL", values="DELIV_VALUE_RS").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)

    c_df = pd.DataFrame(piv_c, index=dates, columns=syms)
    h_df = pd.DataFrame(piv_h, index=dates, columns=syms)
    l_df = pd.DataFrame(piv_l, index=dates, columns=syms)
    tv_df = pd.DataFrame(piv_tv, index=dates, columns=syms)
    dv_df = pd.DataFrame(piv_dv, index=dates, columns=syms)
    v_df = pd.DataFrame(piv_v, index=dates, columns=syms)

    ema10 = _ema_mat(piv_c, 10)
    ema20 = _ema_mat(piv_c, 20)
    ema30 = _ema_mat(piv_c, 30)
    ema50 = _ema_mat(piv_c, 50)
    sma200 = c_df.rolling(200, min_periods=100).mean().to_numpy(dtype=np.float64)
    sma200_20 = c_df.rolling(200, min_periods=100).mean().shift(20).to_numpy(dtype=np.float64)

    prev_c_shift = c_df.shift(1).to_numpy(dtype=np.float64)
    tr = np.fmax(piv_h - piv_l, np.fmax(np.abs(piv_h - prev_c_shift), np.abs(piv_l - prev_c_shift)))
    tr_df = pd.DataFrame(tr, index=dates, columns=syms)
    atr14 = tr_df.ewm(alpha=1.0 / 14.0, adjust=False, min_periods=10).mean().to_numpy(dtype=np.float64)
    atr5 = tr_df.ewm(alpha=1.0 / 5.0, adjust=False, min_periods=5).mean().to_numpy(dtype=np.float64)
    atr20 = tr_df.ewm(alpha=1.0 / 20.0, adjust=False, min_periods=10).mean().to_numpy(dtype=np.float64)

    adv30_cr = (tv_df.rolling(30, min_periods=15).mean() / 1e7).to_numpy(dtype=np.float64)
    high_52w = h_df.rolling(252, min_periods=40).max().to_numpy(dtype=np.float64)
    low_5d = l_df.rolling(5, min_periods=3).min().to_numpy(dtype=np.float64)
    high_5d = h_df.rolling(5, min_periods=3).max().to_numpy(dtype=np.float64)
    hi_15d = h_df.rolling(15, min_periods=5).max().to_numpy(dtype=np.float64)
    lo_15d = l_df.rolling(15, min_periods=5).min().to_numpy(dtype=np.float64)
    range_15d_pct = np.where(lo_15d > 0, (hi_15d - lo_15d) / lo_15d, 1.0)

    rets_mat = c_df.pct_change(fill_method=None).to_numpy(dtype=np.float64)
    rets_df = pd.DataFrame(rets_mat, index=dates, columns=syms)
    vol_20d = (rets_df.rolling(20, min_periods=10).std() * math.sqrt(252.0)).to_numpy(dtype=np.float64)

    perf_1m = c_df.pct_change(21, fill_method=None).to_numpy(dtype=np.float64)
    perf_3m = c_df.pct_change(63, fill_method=None).to_numpy(dtype=np.float64)
    perf_6m = c_df.pct_change(126, fill_method=None).to_numpy(dtype=np.float64)

    dv_mean3 = dv_df.rolling(3, min_periods=1).mean().to_numpy(dtype=np.float64)
    dv_med20 = dv_df.rolling(20, min_periods=10).median().to_numpy(dtype=np.float64)
    dv_std20 = dv_df.rolling(20, min_periods=10).std().to_numpy(dtype=np.float64)
    deliv_z = (dv_mean3 - dv_med20) / np.maximum(dv_std20, np.maximum(dv_med20 * 0.15, 1.0))

    up_mask = np.where(c_df >= c_df.shift(1), v_df, 0.0)
    dn_mask = np.where(c_df < c_df.shift(1), v_df, 0.0)
    up_v10 = pd.DataFrame(up_mask, index=dates, columns=syms).rolling(10, min_periods=3).sum().to_numpy(dtype=np.float64)
    dn_v10 = pd.DataFrame(dn_mask, index=dates, columns=syms).rolling(10, min_periods=3).sum().to_numpy(dtype=np.float64)
    max_dn_v10 = pd.DataFrame(dn_mask, index=dates, columns=syms).rolling(10, min_periods=3).max().to_numpy(dtype=np.float64)
    ud_vol_10d = up_v10 / np.maximum(dn_v10, 1.0)
    avg_v10_prev = v_df.shift(1).rolling(10, min_periods=3).mean().to_numpy(dtype=np.float64)
    rvol10 = np.where(avg_v10_prev > 0, piv_v / np.maximum(avg_v10_prev, 1.0), 1.0)

    n500_meta = meta.get("nifty500", {})
    n500_indices = [i for i, s in enumerate(syms) if s in n500_meta]
    sub_c = piv_c[:, n500_indices]
    sub_e = ema50[:, n500_indices]
    valid_b = (~np.isnan(sub_c)) & (~np.isnan(sub_e))
    breadth_daily = (np.sum((sub_c > sub_e) & valid_b, axis=1) / np.maximum(np.sum(valid_b, axis=1), 1)) * 100.0

    def _align_idx(sym_name: str, default_val: float) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        sub = idx_df[idx_df["SYMBOL"] == sym_name].set_index("DATE")["CLOSE"].reindex(dates).ffill().fillna(default_val)
        vals = sub.to_numpy(dtype=np.float64)
        e20 = pd.Series(vals).ewm(span=20, adjust=False).mean().to_numpy(dtype=np.float64)
        e50 = pd.Series(vals).ewm(span=50, adjust=False).mean().to_numpy(dtype=np.float64)
        return vals, e20, e50

    n_c, n_e20, n_e50 = _align_idx("^NSEI", 20000.0)
    m_c, m_e20, m_e50 = _align_idx("^NSEMDCP50", 12000.0)
    vix_c, _, _ = _align_idx("^INDIAVIX", 16.0)

    ind_map = {s: (n500_meta.get(s, {}).get("industry") or s) for s in syms}
    sec_map = {s: map_industry_to_macro_sector(ind_map[s], "") for s in syms}

    # Prebuild both standard pool and quiet-tight-base pool (D2) per day
    print("Prebuilding candidate pools (standard + quiet tight-base pullback)...")
    pool_std: Dict[int, List[Dict[str, Any]]] = {}
    pool_d2: Dict[int, List[Dict[str, Any]]] = {}
    for t in range(140, len(dates)):
        c_row = piv_c[t]
        pc_row = piv_pc[t]
        with np.errstate(invalid="ignore", divide="ignore"):
            chg_row = np.where(pc_row > 0, ((c_row / pc_row) - 1.0) * 100.0, 0.0)
            atr_rat = np.where(atr20[t] > 0, atr5[t] / atr20[t], 1.0)
            ext_atr = np.where(atr14[t] > 0, (c_row - ema20[t]) / atr14[t], 99.0)
            s2_m = (c_row >= 150.0) & (c_row <= 5000.0) & (adv30_cr[t] >= 15.0) & (c_row > ema20[t]) & (ema20[t] > ema50[t]) & (ema50[t] > sma200[t]) & (chg_row >= -0.5) & (chg_row <= 6.5)
            ep_m = (c_row >= 150.0) & (c_row <= 5000.0) & (adv30_cr[t] >= 20.0) & (c_row > ema50[t]) & (c_row > sma200[t]) & (chg_row >= 3.0) & (chg_row <= 14.0) & (rvol10[t] >= 2.2)
            qb_m = (c_row >= 150.0) & (c_row <= 5000.0) & (adv30_cr[t] >= 15.0) & (ema20[t] > ema50[t]) & (ema50[t] > sma200[t]) & (ext_atr >= 0.0) & (ext_atr <= 2.0) & (chg_row >= -1.5) & (chg_row <= 4.5) & (atr_rat < 0.85)
        all_j = np.where(s2_m | ep_m | qb_m)[0]
        l_std, l_d2 = [], []
        for j in all_j:
            sym = syms[j]
            atr14_j = atr14[t, j] if not np.isnan(atr14[t, j]) else c_row[j] * 0.03
            d = {
                "symbol": sym,
                "idx": int(j),
                "close": float(c_row[j]),
                "open": float(piv_o[t, j]),
                "high": float(piv_h[t, j]),
                "low": float(piv_l[t, j]),
                "prev_close": float(pc_row[j]),
                "change": float(chg_row[j]),
                "rvol": float(rvol10[t, j]),
                "volume": float(piv_v[t, j]),
                "adv30_cr": float(adv30_cr[t, j]),
                "mcap_cr": max(2500.0, float(adv30_cr[t, j]) * 120.0),
                "ema10": float(ema10[t, j]),
                "ema20": float(ema20[t, j]),
                "ema50": float(ema50[t, j]),
                "sma200": float(sma200[t, j]),
                "sma200_20d_ago": float(sma200_20[t, j]) if not np.isnan(sma200_20[t, j]) else float(sma200[t, j]),
                "atr14": float(atr14_j),
                "atr5_atr20_ratio": float(atr_rat[j]) if not np.isnan(atr_rat[j]) else 1.0,
                "high_52w": float(high_52w[t, j]),
                "lowest_low_5d": float(low_5d[t, j]),
                "range_15d_pct": float(range_15d_pct[t, j]),
                "vol_20d": float(vol_20d[t, j]) if not np.isnan(vol_20d[t, j]) else 0.35,
                "perf_1m": float(perf_1m[t, j]) if not np.isnan(perf_1m[t, j]) else 0.0,
                "perf_3m": float(perf_3m[t, j]) if not np.isnan(perf_3m[t, j]) else 0.0,
                "perf_6m": float(perf_6m[t, j]) if not np.isnan(perf_6m[t, j]) else 0.0,
                "deliv_val_zscore": float(deliv_z[t, j]) if not np.isnan(deliv_z[t, j]) else 0.0,
                "ud_vol_10d": float(ud_vol_10d[t, j]) if not np.isnan(ud_vol_10d[t, j]) else 1.0,
                "max_dn_vol_10d": float(max_dn_v10[t, j]) if not np.isnan(max_dn_v10[t, j]) else 0.0,
                "returns_20d": rets_mat[max(0, t - 20):t + 1, j],
                "industry": ind_map[sym],
            }
            if s2_m[j] or ep_m[j]:
                l_std.append(d)
            if qb_m[j] or ep_m[j]:
                l_d2.append(d)
        pool_std[t] = l_std
        pool_d2[t] = l_d2

    print(f"Prepared all matrices & candidate pools in {time.time() - t0:.1f}s.")
    return {
        "dates": dates, "syms": syms, "sym_to_idx": {s: i for i, s in enumerate(syms)},
        "ind_map": ind_map, "sec_map": sec_map,
        "POOL_STD": pool_std, "POOL_D2": pool_d2,
        "O": piv_o, "H": piv_h, "L": piv_l, "C": piv_c, "PC": piv_pc,
        "H5D": high_5d, "L5D": low_5d, "ATR14": atr14, "EMA10": ema10, "EMA20": ema20, "EMA30": ema30, "EMA50": ema50,
        "RETS": rets_mat, "BREADTH": breadth_daily,
        "NSEI": (n_c, n_e20, n_e50), "MIDCAP": (m_c, m_e20, m_e50), "VIX": vix_c,
    }


def _classify_regime_variant(
    regime_mode: str, n_c: float, n_e20: float, n_e50: float, m_c: float, m_e20: float, m_e50: float, vix: float, breadth: float, base_params: Dict[str, Any], prev_tier: str, min_score_override: Optional[int]
) -> Dict[str, Any]:
    if regime_mode == "3STATE_B2":
        # Spec Ablation B2: RISK_ON (Nifty>50EMA & breadth>=45%), CAUTION (mixed, breadth 30-45%), CASH_SHIELD (Nifty<50EMA & breadth<30%)
        if n_c < n_e50 and breadth < 30.0:
            return {"tier": "CASH_SHIELD", "max_slots": 0, "cap_scale": 0.0, "risk_pct": 0.0, "min_score": min_score_override or 100, "ep_only": False, "tight_10": False, "tight_be10": True}
        if n_c > n_e50 and breadth >= 45.0:
            return {"tier": "RISK_ON", "max_slots": 3, "cap_scale": 1.0, "risk_pct": 0.0175, "min_score": min_score_override or 72, "ep_only": False, "tight_10": False, "tight_be10": False}
        return {"tier": "CAUTION", "max_slots": 2, "cap_scale": 0.50, "risk_pct": 0.0125, "min_score": min_score_override or 76, "ep_only": False, "tight_10": False, "tight_be10": False}

    reg = classify_regime(n_c, n_e20, n_e50, m_c, m_e20, m_e50, vix, breadth, base_params, prev_tier=prev_tier)
    return {
        "tier": reg.tier,
        "max_slots": reg.max_cnc_slots,
        "cap_scale": 1.0 if reg.tier == "T1_FULL_RISK_ON" else (0.66 if reg.tier == "T2_SELECTIVE_TREND" else (0.33 if reg.tier == "T3_DEFENSIVE_CHOP" else 0.0)),
        "risk_pct": reg.risk_per_trade_pct,
        "min_score": min_score_override if (min_score_override is not None and reg.risk_per_trade_pct > 0) else reg.min_score,
        "ep_only": reg.ep_only,
        "tight_10": reg.tighten_to_ema10,
        "tight_be10": reg.tighten_to_ema10_or_be,
    }


def _step_ablation_day(
    pos: Dict[str, Any],
    o: float, h: float, l: float, c: float, pc: float,
    e10: float, e20: float, e30: float, e50: float, atr14: float,
    made_5d_hi: bool, cal_days: int, td_held: int,
    tight_10: bool, tight_be10: bool, best_rep_score: float,
    fric: ZerodhaFrictionV20, params: Dict[str, Any], cfg_exp: Dict[str, Any],
) -> Dict[str, Any]:
    """Parameterized daily execution supporting B0 + Ablations A1/A2/A3 + wider C-stops."""
    entry = float(pos["entry_price"])
    init_stop = float(pos["initial_stop"])
    cur_stop = float(pos["stop_loss"])
    qty = int(pos["qty"])
    init_risk = max(0.50, entry - init_stop)

    guard = check_corporate_action_or_circuit_guard(pc, o, h, l, c, params, prior_held_close=float(pos.get("last_close", entry)))
    if guard == "CORP_ACTION_HOLD":
        return {"action": "HOLD_CORP_ACTION", "new_stop": cur_stop, "high_wm": pos["high_wm"], "low_wm": pos["low_wm"]}
    if guard == "LOWER_CIRCUIT_LOCK":
        return {"action": "DEFER_LOWER_CIRCUIT", "new_stop": cur_stop, "high_wm": max(pos["high_wm"], h), "low_wm": min(pos["low_wm"], l)}

    exit_style = cfg_exp["exit_style"]  # B0, A1, A2_20EMA, A3_30EMA, A3_50EMA, A3_15PCT_TRAIL
    catastrophe_pct = float(cfg_exp.get("catastrophe_pct", 0.065))
    catastrophe_sl = snap_anti_hft_stop(entry * (1.0 - catastrophe_pct))
    intraday_sl = max(catastrophe_sl, cur_stop) if cur_stop > entry else catastrophe_sl

    if o <= intraday_sl:
        fill = o
        f = fric.calculate("CNC_CASH (1x)", qty * entry, qty * fill, 0.0, cal_days).total
        tag = "CLOSED_BE_OR_TRAIL" if fill >= entry else "CLOSED_SL_CATASTROPHE"
        return {"action": "FULL_EXIT", "reason": tag, "exit_price": fill, "qty": qty, "friction": f, "net_pnl": round((fill - entry) * qty - f, 2)}

    if l <= intraday_sl:
        fill = intraday_sl
        f = fric.calculate("CNC_CASH (1x)", qty * entry, qty * fill, 0.0, cal_days).total
        if cur_stop > entry and abs(fill - cur_stop) < 1e-6:
            tag = "CLOSED_BE" if (fill - entry) / init_risk < 0.35 else "CLOSED_CHANDELIER"
        else:
            tag = "CLOSED_SL_CATASTROPHE"
        return {"action": "FULL_EXIT", "reason": tag, "exit_price": fill, "qty": qty, "friction": f, "net_pnl": round((fill - entry) * qty - f, 2)}

    high_wm = max(float(pos["high_wm"]), h)
    low_wm = min(float(pos["low_wm"]), l)
    mfe_r = max(0.0, (high_wm - entry) / init_risk)

    # T1 partial ONLY for B0 and A1 (disabled in A2 / A3)
    if exit_style in ("B0", "A1", "A1_WIDE") and pos["status"] == "ACTIVE_LIVE" and h >= float(pos["target1"]):
        t1_px = max(float(pos["target1"]), o) if o >= float(pos["target1"]) else float(pos["target1"])
        book_qty = max(1, int(round(qty * 0.35)))
        rem_qty = qty - book_qty
        f = fric.calculate("CNC_CASH (1x)", book_qty * entry, book_qty * t1_px, 0.0, cal_days).total
        net_pnl = round((t1_px - entry) * book_qty - f, 2)
        be_stop = compute_true_net_breakeven_stop(entry, max(rem_qty, 1), "CNC_CASH (1x)", 0.0, cal_days, fric, params)
        new_sl = max(cur_stop, be_stop)
        if rem_qty <= 0:
            return {"action": "FULL_EXIT", "reason": "BOOKED_T1_35PCT", "exit_price": t1_px, "qty": qty, "friction": f, "net_pnl": net_pnl}
        return {"action": "PARTIAL_EXIT", "reason": "BOOKED_T1_35PCT", "exit_price": t1_px, "qty": book_qty, "rem_qty": rem_qty, "friction": f, "net_pnl": net_pnl, "new_stop": new_sl, "high_wm": high_wm, "low_wm": low_wm}

    # Closing structural stop check (Dual-Stop)
    if c <= cur_stop:
        f = fric.calculate("CNC_CASH (1x)", qty * entry, qty * c, 0.0, cal_days).total
        if cur_stop > entry:
            tag = "CLOSED_BE" if (c - entry) / init_risk < 0.35 else "CLOSED_CHANDELIER"
        else:
            tag = "CLOSED_SL_CLOSE"
        return {"action": "FULL_EXIT", "reason": tag, "exit_price": c, "qty": qty, "friction": f, "net_pnl": round((c - entry) * qty - f, 2)}

    # Parabolic check (note +30% / >3.5*ATR14 in A2/A3, +25% / >3.5*ATR14 in B0/A1)
    parabolic = bool(pos.get("parabolic_mode", False))
    gain_pct = (high_wm - entry) / entry
    parab_gain = 0.25 if exit_style in ("B0", "A1") else 0.30
    if not parabolic and e20 > 0:
        if (high_wm - e20) > (3.5 * atr14) or (td_held <= 10 and gain_pct >= parab_gain):
            parabolic = True

    # EOD Trend Trailing Exit
    if exit_style in ("B0", "A1", "A1_WIDE"):
        if pos["status"] == "PARTIAL_T1_BOOKED" or tight_10 or (tight_be10 and c > entry):
            trail_ema = e10 if (parabolic or tight_10 or tight_be10) else e20
            if trail_ema > 0 and c < trail_ema and (pos["status"] == "PARTIAL_T1_BOOKED" or mfe_r >= 0.5):
                f = fric.calculate("CNC_CASH (1x)", qty * entry, qty * c, 0.0, cal_days).total
                tag = "CLOSED_10EMA" if (parabolic or tight_10 or tight_be10) else "CLOSED_20EMA"
                return {"action": "FULL_EXIT", "reason": tag, "exit_price": c, "qty": qty, "friction": f, "net_pnl": round((c - entry) * qty - f, 2)}
    else:
        # Pure trend trail (A2 / A3) after initial hold
        if exit_style == "A2_20EMA":
            trail_line = e10 if parabolic else e20
            tag = "CLOSED_10EMA" if parabolic else "CLOSED_20EMA"
            if td_held >= 2 and trail_line > 0 and c < trail_line:
                f = fric.calculate("CNC_CASH (1x)", qty * entry, qty * c, 0.0, cal_days).total
                return {"action": "FULL_EXIT", "reason": tag, "exit_price": c, "qty": qty, "friction": f, "net_pnl": round((c - entry) * qty - f, 2)}
        elif exit_style == "A3_30EMA":
            trail_line = e10 if parabolic else e30
            tag = "CLOSED_10EMA" if parabolic else "CLOSED_30EMA"
            if td_held >= 2 and trail_line > 0 and c < trail_line:
                f = fric.calculate("CNC_CASH (1x)", qty * entry, qty * c, 0.0, cal_days).total
                return {"action": "FULL_EXIT", "reason": tag, "exit_price": c, "qty": qty, "friction": f, "net_pnl": round((c - entry) * qty - f, 2)}
        elif exit_style == "A3_50EMA":
            trail_line = e10 if parabolic else e50
            tag = "CLOSED_10EMA" if parabolic else "CLOSED_50EMA"
            if td_held >= 2 and trail_line > 0 and c < trail_line:
                f = fric.calculate("CNC_CASH (1x)", qty * entry, qty * c, 0.0, cal_days).total
                return {"action": "FULL_EXIT", "reason": tag, "exit_price": c, "qty": qty, "friction": f, "net_pnl": round((c - entry) * qty - f, 2)}
        elif exit_style == "A3_15PCT_TRAIL":
            if gain_pct >= 0.20 and c <= high_wm * 0.85:
                f = fric.calculate("CNC_CASH (1x)", qty * entry, qty * c, 0.0, cal_days).total
                return {"action": "FULL_EXIT", "reason": "CLOSED_15PCT_TRAIL", "exit_price": c, "qty": qty, "friction": f, "net_pnl": round((c - entry) * qty - f, 2)}

    # Stagnation exits
    cur_r = (c - entry) / init_risk
    if pos["status"] == "ACTIVE_LIVE":
        if exit_style == "B0":
            stag = evaluate_stagnation_exit(td_held, cur_r, made_5d_hi, best_rep_score, params)
            if stag:
                lbl = "CLOSED_STAGNATION_6D" if "OPPORTUNITY" in stag else "CLOSED_STAGNATION_10D"
                f = fric.calculate("CNC_CASH (1x)", qty * entry, qty * c, 0.0, cal_days).total
                return {"action": "FULL_EXIT", "reason": lbl, "exit_price": c, "qty": qty, "friction": f, "net_pnl": round((c - entry) * qty - f, 2)}
        else:
            # A1/A2/A3: cut only after 15 trading days if current_r < 0.0 and not making fresh 5d high
            if not made_5d_hi and td_held >= 15 and cur_r < 0.0:
                f = fric.calculate("CNC_CASH (1x)", qty * entry, qty * c, 0.0, cal_days).total
                return {"action": "FULL_EXIT", "reason": "CLOSED_STAGNATION_15D", "exit_price": c, "qty": qty, "friction": f, "net_pnl": round((c - entry) * qty - f, 2)}

    # Stop Ratchets
    new_stop = cur_stop
    if exit_style == "B0":
        if mfe_r >= 1.35:
            be = compute_true_net_breakeven_stop(entry, qty, "CNC_CASH (1x)", 0.0, cal_days, fric, params)
            if be <= c * 0.995:
                new_stop = max(new_stop, be)
        elif mfe_r >= 1.00:
            s1 = snap_anti_hft_stop(entry - 0.35 * init_risk)
            if s1 <= c * 0.995:
                new_stop = max(new_stop, s1)
        if pos["status"] == "PARTIAL_T1_BOOKED" and atr14 > 0:
            chand = snap_anti_hft_stop(high_wm - 2.2 * atr14)
            if chand <= c * 0.985:
                new_stop = max(new_stop, chand)
        if tight_be10 and c > entry * 1.01:
            be = compute_true_net_breakeven_stop(entry, qty, "CNC_CASH (1x)", 0.0, cal_days, fric, params)
            if be <= c * 0.995:
                new_stop = max(new_stop, be)
    elif exit_style in ("A1", "A1_WIDE"):
        chand_mult = float(cfg_exp.get("chandelier_mult", 2.2))
        if pos["status"] == "PARTIAL_T1_BOOKED" and atr14 > 0:
            chand = snap_anti_hft_stop(high_wm - chand_mult * atr14)
            if chand <= c * 0.985:
                new_stop = max(new_stop, chand)

    return {"action": "HOLD_UPDATE", "new_stop": new_stop, "high_wm": high_wm, "low_wm": low_wm, "parabolic_mode": parabolic, "last_close": c}


def run_ablation(mkt: Dict[str, Any], base_params: Dict[str, Any], cfg_exp: Dict[str, Any], collect_autopsy: bool = False) -> Dict[str, Any]:
    params = copy.deepcopy(base_params)
    slip_bps = float(cfg_exp.get("slippage_bps", 5.0))
    params["friction"]["slippage_bps_per_leg"] = slip_bps
    if cfg_exp.get("override_stop_min") is not None:
        params["stops_and_exits"]["stop_min_pct"] = float(cfg_exp["override_stop_min"])
    if cfg_exp.get("override_stop_max") is not None:
        params["stops_and_exits"]["stop_max_pct"] = float(cfg_exp["override_stop_max"])
    if cfg_exp.get("override_atr_mult") is not None:
        params["stops_and_exits"]["atr_stop_mult"] = float(cfg_exp["override_atr_mult"])
    if cfg_exp.get("override_t1_r") is not None:
        params["stops_and_exits"]["step3_t1_r"] = float(cfg_exp["override_t1_r"])
    if cfg_exp.get("override_be_r") is not None:
        params["stops_and_exits"]["step2_net_be_mfe_r"] = float(cfg_exp["override_be_r"])

    fric = ZerodhaFrictionV20(params)
    dates, syms, sym_to_idx = mkt["dates"], mkt["syms"], mkt["sym_to_idx"]
    sec_map = mkt["sec_map"]
    O, H, L, C, PC = mkt["O"], mkt["H"], mkt["L"], mkt["C"], mkt["PC"]
    H5D, L5D, ATR14 = mkt["H5D"], mkt["L5D"], mkt["ATR14"]
    EMA10, EMA20, EMA30, EMA50, RETS, BREADTH = mkt["EMA10"], mkt["EMA20"], mkt["EMA30"], mkt["EMA50"], mkt["RETS"], mkt["BREADTH"]
    n_c, n_e20, n_e50 = mkt["NSEI"]
    m_c, m_e20, m_e50 = mkt["MIDCAP"]
    vix_arr = mkt["VIX"]

    pool_key = "POOL_D2" if cfg_exp.get("use_d2_pool", False) else "POOL_STD"
    pools = mkt[pool_key]
    start_t = max(140, next(i for i, d in enumerate(dates) if d >= "2020-01-01"))
    end_t = len(dates)
    starting_cap = float(params.get("starting_capital", 100000.0))
    rf_daily = float(params.get("liquidbees_annual_yield", 0.065)) / 252.0

    cash = starting_cap
    equity_hwm = starting_cap
    was_throttled = False
    prev_tier = "T1_FULL_RISK_ON"
    open_positions: List[Dict[str, Any]] = []
    legs_log: List[Dict[str, Any]] = []
    trades_agg: Dict[str, Dict[str, Any]] = {}
    eq_curve: List[Tuple[str, float]] = []
    yr_curves: Dict[str, List[float]] = {}
    tier_days: Dict[str, int] = {}
    deployed_pcts: List[float] = []
    throttled_days = 0
    drift_checks: List[Tuple[str, bool]] = []  # (reason_bucket, rose_15pct_in_20td)

    slots_override = cfg_exp.get("slots_override")
    equal_weight = bool(cfg_exp.get("equal_weight", False))
    disable_dd = bool(cfg_exp.get("disable_dd_throttle", False))
    regime_mode = cfg_exp.get("regime_mode", "4TIER")
    min_adv = float(cfg_exp.get("min_adv_cr", 15.0))
    min_score_ov = cfg_exp.get("min_score_override")
    max_corr_ov = float(cfg_exp.get("max_corr", 0.72))
    params["universe"]["min_adv30_cr"] = min_adv
    params["universe"]["max_portfolio_corr"] = max_corr_ov
    if slots_override and slots_override > 3:
        params["sizing"]["max_per_macro_sector"] = max(2, int(math.ceil(slots_override / 2)))
        params["sizing"]["max_open_portfolio_heat_pct"] = 0.12  # Allow N=5..8 CNC slots when equal-weight sizing

    for t in range(start_t, end_t):
        d_str = dates[t]
        d_obj = datetime.strptime(d_str, "%Y-%m-%d").date()
        cash += max(0.0, cash) * rf_daily

        reg_d = _classify_regime_variant(regime_mode, n_c[t], n_e20[t], n_e50[t], m_c[t], m_e20[t], m_e50[t], vix_arr[t], BREADTH[t], params, prev_tier, min_score_ov)
        prev_tier = reg_d["tier"]
        tier_days[prev_tier] = tier_days.get(prev_tier, 0) + 1

        if slots_override is not None:
            if reg_d["tier"] in ("T4_CASH_SHIELD", "CASH_SHIELD"):
                max_slots = 0
            elif regime_mode == "3STATE_B2":
                max_slots = max(0, int(round(slots_override * reg_d["cap_scale"])))
            else:
                max_slots = max(1, int(round(slots_override * reg_d["cap_scale"])))
        else:
            max_slots = int(reg_d["max_slots"] or 0)

        # Screen & score candidates
        pool_day = pools.get(t, [])
        scored_cands: List[Dict[str, Any]] = []
        if pool_day:
            open_syms = {p["symbol"] for p in open_positions}
            open_rets = {p["symbol"]: RETS[max(0, t - 20):t + 1, sym_to_idx[p["symbol"]]] for p in open_positions}
            raw_cands = []
            for base_c in pool_day:
                if base_c["symbol"] in open_syms:
                    continue
                if base_c["adv30_cr"] < min_adv:
                    continue
                cand = dict(base_c)
                if cfg_exp.get("use_d2_pool", False):
                    # Bypass strict +2.5 ATR extension veto inside D2 since D2 filters 0..2.0 ATR already
                    ok, _ = passes_hard_pre_filters(cand, d_str, {"whitelist": {}, "earnings_blackout": {}, "holidays": []}, open_rets, open_syms, params, ep_only_regime=reg_d["ep_only"])
                else:
                    ok, _ = passes_hard_pre_filters(cand, d_str, {"whitelist": {}, "earnings_blackout": {}, "holidays": []}, open_rets, open_syms, params, ep_only_regime=reg_d["ep_only"])
                if ok:
                    raw_cands.append(cand)
            scored_cands = score_candidates_cross_sectional(raw_cands)

        best_rep = scored_cands[0]["swing_alpha_score"] if scored_cands else 0.0

        # Step existing positions
        surviving = []
        for pos in open_positions:
            j = pos["sym_idx"]
            px_c = C[t, j]
            if np.isnan(px_c):
                pos["trading_days_held"] += 1
                surviving.append(pos)
                continue
            pos["trading_days_held"] += 1
            cal_days = max(1, (d_obj - pos["entry_date_obj"]).days)
            made_5d = bool(H[t, j] >= np.nanmax(H[max(0, t - 5):t + 1, j]))
            atr_t = ATR14[t, j] if not np.isnan(ATR14[t, j]) else float(px_c * 0.03)
            res = _step_ablation_day(
                pos, float(O[t, j]), float(H[t, j]), float(L[t, j]), float(px_c), float(PC[t, j]),
                float(EMA10[t, j]), float(EMA20[t, j]), float(EMA30[t, j]), float(EMA50[t, j]), float(atr_t),
                made_5d, cal_days, pos["trading_days_held"], reg_d["tight_10"], reg_d["tight_be10"], best_rep, fric, params, cfg_exp,
            )
            act = res["action"]
            if act == "HOLD_CORP_ACTION":
                ref_px = float(pos.get("last_close", pos["entry_price"]))
                if abs((float(O[t, j]) / max(ref_px, 1e-6)) - 1.0) > 0.40:
                    f = fric.calculate("CNC_CASH (1x)", pos["qty"] * pos["entry_price"], pos["qty"] * ref_px, 0.0, cal_days).total
                    gp = (ref_px - pos["entry_price"]) * pos["qty"]
                    npnl = round(gp - f, 2)
                    cash += (ref_px * pos["qty"]) - f
                    legs_log.append({"trade_id": pos["trade_id"], "reason": "CORP_ACTION_FLAT", "gross_pnl": gp, "friction": f, "net_pnl": npnl, "hold_td": pos["trading_days_held"], "cost": pos["qty"] * pos["entry_price"], "r_mult": 0.0})
                    ta = trades_agg[pos["trade_id"]]
                    ta["net_pnl"] += npnl; ta["friction"] += f; ta["hold_td"] = pos["trading_days_held"]; ta["closed"] = True
                    continue
                pos["last_close"] = float(px_c)
                surviving.append(pos)
                continue
            elif act == "FULL_EXIT":
                epx = float(res["exit_price"])
                gp = (epx - pos["entry_price"]) * pos["qty"]
                cash += (epx * pos["qty"]) - float(res["friction"])
                r_init = max(0.5, pos["entry_price"] - pos["initial_stop"])
                r_mult = ((epx - pos["entry_price"]) / r_init) - (res["friction"] / (r_init * pos["qty"]))
                legs_log.append({
                    "trade_id": pos["trade_id"], "reason": res["reason"], "gross_pnl": gp,
                    "friction": res["friction"], "net_pnl": res["net_pnl"], "hold_td": pos["trading_days_held"],
                    "cost": pos["qty"] * pos["entry_price"], "r_mult": r_mult,
                })
                ta = trades_agg[pos["trade_id"]]
                ta["net_pnl"] += res["net_pnl"]; ta["friction"] += res["friction"]; ta["hold_td"] = pos["trading_days_held"]; ta["closed"] = True
                if collect_autopsy and ("BE" in res["reason"] or "STAGNATION" in res["reason"]) and t + 1 < end_t:
                    fut_hi = np.nanmax(H[t + 1:min(end_t, t + 21), j])
                    rose_15 = bool(not np.isnan(fut_hi) and (fut_hi / epx - 1.0) >= 0.15)
                    drift_checks.append((res["reason"], rose_15))
            elif act == "PARTIAL_EXIT":
                epx = float(res["exit_price"])
                bq = int(res["qty"])
                gp = (epx - pos["entry_price"]) * bq
                cash += (epx * bq) - float(res["friction"])
                r_init = max(0.5, pos["entry_price"] - pos["initial_stop"])
                r_mult = ((epx - pos["entry_price"]) / r_init) - (res["friction"] / (r_init * bq))
                legs_log.append({
                    "trade_id": pos["trade_id"], "reason": res["reason"], "gross_pnl": gp,
                    "friction": res["friction"], "net_pnl": res["net_pnl"], "hold_td": pos["trading_days_held"],
                    "cost": bq * pos["entry_price"], "r_mult": r_mult,
                })
                ta = trades_agg[pos["trade_id"]]
                ta["net_pnl"] += res["net_pnl"]; ta["friction"] += res["friction"]
                pos["qty"] = int(res["rem_qty"]); pos["status"] = "PARTIAL_T1_BOOKED"
                pos["stop_loss"] = float(res["new_stop"]); pos["high_wm"] = float(res["high_wm"]); pos["low_wm"] = float(res["low_wm"]); pos["last_close"] = float(px_c)
                surviving.append(pos)
            else:
                pos["stop_loss"] = float(res.get("new_stop", pos["stop_loss"]))
                pos["high_wm"] = float(res.get("high_wm", pos["high_wm"]))
                pos["low_wm"] = float(res.get("low_wm", pos["low_wm"]))
                pos["parabolic_mode"] = bool(res.get("parabolic_mode", pos.get("parabolic_mode", False)))
                pos["last_close"] = float(res.get("last_close", px_c))
                surviving.append(pos)
        open_positions = surviving

        # Equity & throttles
        realized_eq = cash + sum(p["entry_price"] * p["qty"] for p in open_positions)
        pos_val = sum((C[t, p["sym_idx"]] if not np.isnan(C[t, p["sym_idx"]]) else p["entry_price"]) * p["qty"] for p in open_positions)
        open_heat = sum(max(0.0, (p["entry_price"] - p["stop_loss"]) * p["qty"]) for p in open_positions)
        net_eq = cash + pos_val
        equity_hwm = max(equity_hwm, net_eq)
        sizing_eq = min(realized_eq, net_eq)
        if disable_dd:
            dd_scale, was_throttled = 1.0, False
        else:
            dd_scale, was_throttled = compute_drawdown_throttle(net_eq, equity_hwm, was_throttled, params)
            if dd_scale < 0.99:
                throttled_days += 1

        # Open new positions
        if len(open_positions) < max_slots and scored_cands and reg_d["risk_pct"] > 0:
            ranked_ok = filter_and_diversify_ranked(scored_cands, open_positions, reg_d["min_score"], params)
            for cand in ranked_ok:
                if len(open_positions) >= max_slots:
                    break
                if cfg_exp.get("use_d2_pool", False):
                    # Quiet base pullback MOC rule: close in top 40% of today's range above VWAP proxy or EMA10
                    rng_d = cand["high"] - cand["low"]
                    clv_d = ((cand["close"] - cand["low"]) / rng_d) if rng_d > 1e-6 else 0.5
                    if clv_d < 0.45:
                        continue
                else:
                    if not validate_moc_closing_strength(cand.get("is_ep", False), cand["close"], cand["prev_close"], cand["open"], cand["high"], cand["low"], (cand["high"] + cand["low"] + cand["close"]) / 3.0, cand["ema10"]):
                        continue

                sl, t1, _ = compute_initial_stop_and_t1(cand["close"], cand["atr14"], cand["lowest_low_5d"], params)
                if equal_weight:
                    slot_pct = (1.0 / float(slots_override or max_slots)) * (reg_d["cap_scale"] if regime_mode == "3STATE_B2" else 1.0)
                    exp_rs = min(sizing_eq * slot_pct * dd_scale, max(0.0, cash - 1000.0))
                    qty = int(math.floor(exp_rs / cand["close"]))
                    cash_m = round(qty * cand["close"], 2)
                else:
                    sz = size_position(sizing_eq, cash, open_heat, cand["close"], sl, reg_d["risk_pct"], dd_scale, "CNC_CASH (1x)", params)
                    qty, cash_m = sz["qty"], sz["cash_margin"]

                if qty < 1 or not fric.passes_fee_hurdle("CNC_CASH (1x)", qty, cand["close"], t1):
                    continue

                cash -= cash_m
                open_heat += max(0.0, (cand["close"] - sl) * qty)
                tid = f"{d_str}-{cand['symbol']}"
                trades_agg[tid] = {"entry_cost": cash_m, "net_pnl": 0.0, "friction": 0.0, "hold_td": 0, "closed": False}
                open_positions.append({
                    "trade_id": tid, "symbol": cand["symbol"], "sym_idx": cand["idx"],
                    "industry": cand["industry"], "macro_sector": sec_map[cand["symbol"]],
                    "segment": "CNC_CASH (1x)", "entry_date_obj": d_obj,
                    "entry_price": cand["close"], "initial_stop": sl, "stop_loss": sl, "target1": t1,
                    "qty": qty, "funded_loan": 0.0, "status": "ACTIVE_LIVE",
                    "high_wm": cand["close"], "low_wm": cand["close"], "last_close": cand["close"],
                    "trading_days_held": 0, "parabolic_mode": False,
                })

        end_pos_val = sum((C[t, p["sym_idx"]] if not np.isnan(C[t, p["sym_idx"]]) else p["entry_price"]) * p["qty"] for p in open_positions)
        tot_eq = cash + end_pos_val
        eq_curve.append((d_str, tot_eq))
        yr_curves.setdefault(d_str[:4], []).append(tot_eq)
        deployed_pcts.append((end_pos_val / tot_eq * 100.0) if tot_eq > 0 else 0.0)

    def _calc_slice(curve: List[Tuple[str, float]], base_eq: float) -> Dict[str, Any]:
        eqs = np.array([e for _, e in curve], dtype=np.float64)
        yrs = max(0.5, len(eqs) / 252.0)
        cagr = ((eqs[-1] / base_eq) ** (1.0 / yrs) - 1.0) * 100.0
        rets = np.diff(eqs) / np.maximum(eqs[:-1], 1.0)
        exc = rets - rf_daily
        sharpe = (np.mean(exc) / max(np.std(exc), 1e-8)) * math.sqrt(252.0) if len(exc) > 5 else 0.0
        pks = np.maximum.accumulate(eqs)
        mdd = float(np.max((pks - eqs) / np.maximum(pks, 1.0))) * 100.0
        calmar = cagr / max(mdd, 0.1)
        return {"cagr": round(cagr, 2), "sharpe": round(sharpe, 2), "calmar": round(calmar, 2), "max_dd": round(mdd, 2)}

    ov = _calc_slice(eq_curve, starting_cap)
    is_c = [(d, e) for d, e in eq_curve if d <= "2022-12-31"]
    oos_c = [(d, e) for d, e in eq_curve if d >= "2023-01-01"]
    is_m = _calc_slice(is_c, starting_cap)
    oos_m = _calc_slice(oos_c, oos_c[0][1])

    # Round-trip trade-level payoff & friction stats
    closed_tr = [v for v in trades_agg.values() if v["closed"]]
    tr_wins = [v["net_pnl"] for v in closed_tr if v["net_pnl"] > 0]
    tr_losses = [abs(v["net_pnl"]) for v in closed_tr if v["net_pnl"] <= 0]
    avg_win_rs = np.mean(tr_wins) if tr_wins else 0.0
    avg_loss_rs = np.mean(tr_losses) if tr_losses else 1.0
    payoff = avg_win_rs / max(avg_loss_rs, 1.0)
    pf = sum(tr_wins) / max(sum(tr_losses), 1.0) if tr_wins else 0.0
    wr = (len(tr_wins) / max(len(closed_tr), 1)) * 100.0
    tot_fric = sum(v["friction"] for v in closed_tr)
    tot_gross = sum((v["net_pnl"] + v["friction"]) for v in closed_tr)
    fric_pct = (tot_fric / max(abs(tot_gross), 1.0)) * 100.0
    med_hold = float(np.median([v["hold_td"] for v in closed_tr])) if closed_tr else 0.0
    mean_dep = float(np.mean(deployed_pcts))

    summary = {
        "name": cfg_exp["name"],
        "cagr": ov["cagr"], "sharpe": ov["sharpe"], "calmar": ov["calmar"], "max_dd": ov["max_dd"],
        "is_cagr": is_m["cagr"], "is_sharpe": is_m["sharpe"], "is_calmar": is_m["calmar"], "is_dd": is_m["max_dd"],
        "oos_cagr": oos_m["cagr"], "oos_sharpe": oos_m["sharpe"], "oos_calmar": oos_m["calmar"], "oos_dd": oos_m["max_dd"],
        "trades": len(closed_tr), "trades_yr": round(len(closed_tr) / (len(eq_curve) / 252.0), 1),
        "wr_pct": round(wr, 2), "payoff": round(payoff, 2), "pf": round(pf, 2),
        "fric_pct_gross": round(fric_pct, 2), "med_hold_td": round(med_hold, 1),
        "mean_deployed_pct": round(mean_dep, 1),
    }

    if collect_autopsy:
        summary["autopsy"] = {
            "legs_df": pd.DataFrame(legs_log),
            "closed_trades": closed_tr,
            "tier_days": tier_days,
            "total_days": len(eq_curve),
            "throttled_days": throttled_days,
            "yr_curves": yr_curves,
            "drift_checks": drift_checks,
            "dates": [d for d, _ in eq_curve],
        }
    return summary


def print_part1_autopsy(mkt: Dict[str, Any], b0: Dict[str, Any]) -> None:
    au = b0["autopsy"]
    ldf: pd.DataFrame = au["legs_df"]
    print("\n" + "=" * 95)
    print("PART 1: FORENSIC AUTOPSY OF BASELINE B0 (v20_dual_stop, 2020-2026)")
    print("=" * 95)

    # 1. Exit Reason Attribution
    ldf["win"] = (ldf["net_pnl"] > 0).astype(int)
    ldf["ret_pct"] = (ldf["net_pnl"] / np.maximum(ldf["cost"], 1.0)) * 100.0
    attr = ldf.groupby("reason").agg(
        Count=("net_pnl", "count"),
        Win_Pct=("win", lambda s: round(s.mean() * 100.0, 1)),
        Avg_Hold_TD=("hold_td", "mean"),
        Avg_Ret_Pct=("ret_pct", "mean"),
        Avg_R=("r_mult", "mean"),
        Total_Net_Rs=("net_pnl", "sum"),
        Total_Fric_Rs=("friction", "sum"),
    ).round(2).sort_values("Total_Net_Rs", ascending=False)
    print("\n1) EXIT REASON ATTRIBUTION (Leg Level):")
    print(attr.to_string())

    # 2. Trade-level Payoff, Turnover & Post-Exit Drift
    tr = au["closed_trades"]
    wins_pct = [(x["net_pnl"] / x["entry_cost"]) * 100.0 for x in tr if x["net_pnl"] > 0]
    loss_pct = [abs(x["net_pnl"] / x["entry_cost"]) * 100.0 for x in tr if x["net_pnl"] <= 0]
    print("\n2) TRADE-LEVEL PAYOFF & POST-EXIT DRIFT:")
    print(f"  Closed Round-Trip Trades: {b0['trades']} ({b0['trades_yr']}/yr) | Median Hold: {b0['med_hold_td']} trading days")
    print(f"  Trade Win Rate: {b0['wr_pct']}% | Avg Win %: +{np.mean(wins_pct):.2f}% | Avg Loss %: -{np.mean(loss_pct):.2f}% | Trade Payoff Ratio: {b0['payoff']}x | PF: {b0['pf']}")
    print(f"  Total Friction % of Gross Profit: {b0['fric_pct_gross']}%")

    if au["drift_checks"]:
        ddf = pd.DataFrame(au["drift_checks"], columns=["reason", "rose_15_in_20td"])
        print("  Post-Exit Drift (>= +15% within 20 trading days after BE / Stagnation stop):")
        for rsn, grp in ddf.groupby("reason"):
            print(f"    {rsn:26s}: {grp['rose_15_in_20td'].mean() * 100.0:.1f}% ({int(grp['rose_15_in_20td'].sum())}/{len(grp)})")

    # 3. Capital Utilization & Regime Exposure
    tot_d = max(1, au["total_days"])
    t_str = ", ".join(f"{k}: {v/tot_d*100:.1f}% ({v}d)" for k, v in sorted(au["tier_days"].items()))
    print("\n3) CAPITAL UTILIZATION & REGIME THROTTLE:")
    print(f"  Regime Distribution: {t_str}")
    print(f"  Mean Capital Deployed in Equities: {b0['mean_deployed_pct']:.1f}% (Cash Idle: {100.0 - b0['mean_deployed_pct']:.1f}%)")
    print(f"  HWM DD Throttled Days (-4%/-7%): {au['throttled_days']}/{tot_d} ({au['throttled_days']/tot_d*100:.1f}%)")

    # 4. Calendar-Year Table vs ^NSEI & ^NSEMDCP50
    dates = mkt["dates"]
    n_c = mkt["NSEI"][0]
    m_c = mkt["MIDCAP"][0]
    yr_rows = []
    for yr, eq_list in sorted(au["yr_curves"].items()):
        eqs = np.array(eq_list, dtype=np.float64)
        ret = (eqs[-1] / eqs[0] - 1.0) * 100.0
        pks = np.maximum.accumulate(eqs)
        mdd = float(np.max((pks - eqs) / pks)) * 100.0
        idxs = [i for i, d in enumerate(dates) if d[:4] == yr]
        n_yr = (n_c[idxs[-1]] / n_c[idxs[0]] - 1.0) * 100.0
        m_yr = (m_c[idxs[-1]] / m_c[idxs[0]] - 1.0) * 100.0
        yr_rows.append({"Year": yr, "B0_Ret%": round(ret, 2), "B0_MaxDD%": round(mdd, 2), "NIFTY50%": round(n_yr, 2), "MIDCAP100%": round(m_yr, 2)})
    print("\n4) CALENDAR YEAR TABLE vs BENCHMARKS:")
    print(pd.DataFrame(yr_rows).to_string(index=False))


def main():
    mkt = prepare_research_data()
    base_params = load_engine_params()

    # PART 1: Autopsy of B0
    b0_cfg = {"name": "B0: v20_dual_stop Baseline", "exit_style": "B0", "regime_mode": "4TIER"}
    b0 = run_ablation(mkt, base_params, b0_cfg, collect_autopsy=True)
    print_part1_autopsy(mkt, b0)

    # PART 2: Single-Variable Controlled Ablations
    ablations = [
        b0_cfg,
        # Ablation A: Exit Architecture
        {"name": "A1: No BE/Stag15D + Keep T1 & Chandelier", "exit_style": "A1", "regime_mode": "4TIER"},
        {"name": "A2: Pure Dual-Stop -> EOD 20-EMA (No T1/BE/Chand)", "exit_style": "A2_20EMA", "regime_mode": "4TIER"},
        {"name": "A3_30: Pure Dual-Stop -> EOD 30-EMA", "exit_style": "A3_30EMA", "regime_mode": "4TIER"},
        {"name": "A3_50: Pure Dual-Stop -> EOD 50-EMA", "exit_style": "A3_50EMA", "regime_mode": "4TIER"},
        {"name": "A3_15P: 15% Closing Trail after +20%", "exit_style": "A3_15PCT_TRAIL", "regime_mode": "4TIER"},
        # Ablation B: Cash Drag & DD Throttle
        {"name": "B1: Disable HWM DD Throttle Only", "exit_style": "B0", "regime_mode": "4TIER", "disable_dd_throttle": True},
        {"name": "B2: 3-State Regime Only (100/50/0%)", "exit_style": "B0", "regime_mode": "3STATE_B2"},
        {"name": "B1+B2: No DD Throttle + 3-State Regime", "exit_style": "B0", "regime_mode": "3STATE_B2", "disable_dd_throttle": True},
        # Ablation C: Slots & Equal-Weight + Wider Stop (4-8% structural, -10% cat)
        {"name": "C3: 3 CNC Equal-Weight + Wide Stop (4-8%/-10%)", "exit_style": "B0", "slots_override": 3, "equal_weight": True, "override_stop_min": 0.04, "override_stop_max": 0.08, "override_atr_mult": 2.0, "catastrophe_pct": 0.10},
        {"name": "C5: 5 CNC Equal-Weight + Wide Stop (4-8%/-10%)", "exit_style": "B0", "slots_override": 5, "equal_weight": True, "override_stop_min": 0.04, "override_stop_max": 0.08, "override_atr_mult": 2.0, "catastrophe_pct": 0.10},
        {"name": "C6: 6 CNC Equal-Weight + Wide Stop (4-8%/-10%)", "exit_style": "B0", "slots_override": 6, "equal_weight": True, "override_stop_min": 0.04, "override_stop_max": 0.08, "override_atr_mult": 2.0, "catastrophe_pct": 0.10},
        {"name": "C8: 8 CNC Equal-Weight + Wide Stop (4-8%/-10%)", "exit_style": "B0", "slots_override": 8, "equal_weight": True, "override_stop_min": 0.04, "override_stop_max": 0.08, "override_atr_mult": 2.0, "catastrophe_pct": 0.10},
        # Ablation D: Entry Signal Quality
        {"name": "D1: High Selectivity (min_score=82)", "exit_style": "B0", "min_score_override": 82},
        {"name": "D2: Quiet Tight-Base Pullbacks (ATR5/20<0.85)", "exit_style": "B0", "use_d2_pool": True},
        {"name": "D3: Higher Liquidity Floor (ADV30 >= 25Cr)", "exit_style": "B0", "min_adv_cr": 25.0},
    ]

    rows = []
    for cfg in ablations:
        r = b0 if cfg["name"].startswith("B0:") else run_ablation(mkt, base_params, cfg)
        print(f"  [{r['name']}] CAGR={r['cagr']}% IS={r['is_cagr']}% OOS={r['oos_cagr']}% Calmar={r['calmar']} DD={r['max_dd']}% WR={r['wr_pct']}% PF={r['pf']} Payoff={r['payoff']}x Dep={r['mean_deployed_pct']}%")
        rows.append(r)

    print("\n" + "=" * 95)
    print("PART 2: CONTROLLED 1-VARIABLE ABLATIONS (2020-2022 IS vs 2023-2026 OOS)")
    print("=" * 95)
    cols = ["name", "cagr", "sharpe", "calmar", "max_dd", "is_cagr", "is_calmar", "oos_cagr", "oos_calmar", "wr_pct", "payoff", "pf", "fric_pct_gross", "mean_deployed_pct", "trades"]
    print(pd.DataFrame(rows)[cols].to_string(index=False))

    # PART 3: Controlled Combinations (Evidence-backed Part 2 winners + unified structural checks)
    combos = [
        {"name": "K1: A2(20EMA) + B1+B2 + C5 EqualWt + WideStop", "exit_style": "A2_20EMA", "regime_mode": "3STATE_B2", "disable_dd_throttle": True, "slots_override": 5, "equal_weight": True, "override_stop_min": 0.04, "override_stop_max": 0.08, "override_atr_mult": 2.0, "catastrophe_pct": 0.10},
        {"name": "K2: A3(30EMA) + B1+B2 + C5 EqualWt + WideStop", "exit_style": "A3_30EMA", "regime_mode": "3STATE_B2", "disable_dd_throttle": True, "slots_override": 5, "equal_weight": True, "override_stop_min": 0.04, "override_stop_max": 0.08, "override_atr_mult": 2.0, "catastrophe_pct": 0.10},
        {"name": "K3: B0 + C5 EqualWt + WideStop + D1(80)", "exit_style": "B0", "regime_mode": "4TIER", "disable_dd_throttle": False, "slots_override": 5, "equal_weight": True, "override_stop_min": 0.04, "override_stop_max": 0.08, "override_atr_mult": 2.0, "catastrophe_pct": 0.10, "min_score_override": 80},
        {"name": "K4: B0 + B2(3-State) + C5 EqualWt + WideStop + D1(80)", "exit_style": "B0", "regime_mode": "3STATE_B2", "disable_dd_throttle": False, "slots_override": 5, "equal_weight": True, "override_stop_min": 0.04, "override_stop_max": 0.08, "override_atr_mult": 2.0, "catastrophe_pct": 0.10, "min_score_override": 80},
        {"name": "K5: A1_WIDE(T1=2.25,Ch=2.8) + B2 + C5 + D1(80)", "exit_style": "A1_WIDE", "regime_mode": "3STATE_B2", "disable_dd_throttle": False, "slots_override": 5, "equal_weight": True, "override_stop_min": 0.04, "override_stop_max": 0.08, "override_atr_mult": 2.0, "catastrophe_pct": 0.10, "override_t1_r": 2.25, "chandelier_mult": 2.8, "min_score_override": 80},
        {"name": "K6: A1_WIDE(T1=2.25,Ch=2.8) + B1+B2 + C5 + D1(82)", "exit_style": "A1_WIDE", "regime_mode": "3STATE_B2", "disable_dd_throttle": True, "slots_override": 5, "equal_weight": True, "override_stop_min": 0.04, "override_stop_max": 0.08, "override_atr_mult": 2.0, "catastrophe_pct": 0.10, "override_t1_r": 2.25, "chandelier_mult": 2.8, "min_score_override": 82},
        {"name": "K7: A1_WIDE(T1=2.25,Ch=2.8) + B1+B2 + C4(25%EqWt) + D1(80)", "exit_style": "A1_WIDE", "regime_mode": "3STATE_B2", "disable_dd_throttle": True, "slots_override": 4, "equal_weight": True, "override_stop_min": 0.04, "override_stop_max": 0.08, "override_atr_mult": 2.0, "catastrophe_pct": 0.10, "override_t1_r": 2.25, "chandelier_mult": 2.8, "min_score_override": 80},
        {"name": "K8: A3_15P(15%Trail>+20%) + B1+B2 + C5 + D1(80)", "exit_style": "A3_15PCT_TRAIL", "regime_mode": "3STATE_B2", "disable_dd_throttle": True, "slots_override": 5, "equal_weight": True, "override_stop_min": 0.04, "override_stop_max": 0.08, "override_atr_mult": 2.0, "catastrophe_pct": 0.10, "min_score_override": 80},
    ]
    c_rows = []
    for c in combos:
        rc = run_ablation(mkt, base_params, c)
        print(f"  [{rc['name']}] CAGR={rc['cagr']}% IS={rc['is_cagr']}% OOS={rc['oos_cagr']}% Calmar={rc['calmar']} DD={rc['max_dd']}% WR={rc['wr_pct']}% PF={rc['pf']} Payoff={rc['payoff']}x Dep={rc['mean_deployed_pct']}%")
        c_rows.append(rc)
    print("\n" + "=" * 95)
    print("PART 3: CONTROLLED COMBINATIONS (UNIFIED EXIT + 3-STATE + EQUAL-WEIGHT)")
    print("=" * 95)
    print(pd.DataFrame(c_rows)[cols].to_string(index=False))

    # Pick top combo by min(is_calmar, oos_calmar) + overall calmar and run 2x slippage + +/-15% sensitivity
    best_idx = max(range(len(combos)), key=lambda i: (min(c_rows[i]["is_calmar"], c_rows[i]["oos_calmar"]), c_rows[i]["calmar"], c_rows[i]["cagr"]))
    best_cfg = copy.deepcopy(combos[best_idx])
    best_res = c_rows[best_idx]
    print(f"\n=== STRESS & +/-15% SENSITIVITY ON WINNER: {best_cfg['name']} ===")
    stress_cfg = copy.deepcopy(best_cfg); stress_cfg["name"] = "Winner @ 2x Slippage (10 bps)"; stress_cfg["slippage_bps"] = 10.0
    st_res = run_ablation(mkt, base_params, stress_cfg)
    sens_list = [best_res, st_res]
    for label, key, base_v in [
        ("catastrophe_pct", "catastrophe_pct", float(best_cfg.get("catastrophe_pct", 0.10))),
        ("override_atr_mult", "override_atr_mult", float(best_cfg.get("override_atr_mult", 2.0))),
        ("min_score", "min_score_override", int(best_cfg.get("min_score_override", 72))),
    ]:
        for tag, m in (("-15%", 0.85), ("+15%", 1.15)):
            sc = copy.deepcopy(best_cfg)
            nv = round(base_v * m, 3) if isinstance(base_v, float) else int(round(base_v * m))
            sc[key] = nv
            sc["name"] = f"{label} {tag} ({nv})"
            sens_list.append(run_ablation(mkt, base_params, sc))
    print(pd.DataFrame(sens_list)[cols].to_string(index=False))

    out_path = os.path.join(REPO_ROOT, "simulations", "research_v20_ablations_results.json")
    clean_rows = [{k: v for k, v in r.items() if k != "autopsy"} for r in rows]
    clean_b0 = clean_rows[0]
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"b0": clean_b0, "ablations": clean_rows, "combos": c_rows, "winner_stress_sens": sens_list}, f, indent=2)
    print(f"\nSaved full research JSON -> {out_path}")


if __name__ == "__main__":
    main()
