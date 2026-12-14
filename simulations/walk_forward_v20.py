"""
2020-2026 Zero-Survivorship Walk-Forward Backtest & A/B Verification Engine (v20.0.1).
Uses the exact shared `scripts/v20/` functions and `config/engine_params.json`.
"""

import argparse
import copy
import json
import math
import os
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from scripts.v20.config_loader import REPO_ROOT, load_engine_params
from scripts.v20.data_feeds import apply_split_bonus_adjustments, load_or_build_eod_cache
from scripts.v20.execution_sim import step_position_day, validate_moc_closing_strength
from scripts.v20.regime_engine import classify_regime
from scripts.v20.risk_governor import (
    compute_drawdown_throttle,
    compute_initial_stop_and_t1,
    compute_true_net_breakeven_stop,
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
    """Vectorized EMA along axis=0 with forward-fill across missing (NaN) days per stock."""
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


def prepare_market_matrices(eod_path: str, idx_path: str, meta_path: str) -> Dict[str, Any]:
    print("Loading & split-adjusting historical NSE Bhavcopy cache...")
    raw_df = load_or_build_eod_cache(eod_path)
    idx_df = load_or_build_eod_cache(idx_path)
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    raw_df = raw_df.drop_duplicates(subset=["DATE", "SYMBOL"], keep="last")
    # Filter symbols with at least 60 trading days to avoid tiny broken artifacts, while keeping delisted/merged names >= 60d (zero survivorship bias)
    counts = raw_df.groupby("SYMBOL")["DATE"].count()
    keep_syms = counts[counts >= 60].index
    raw_df = raw_df[raw_df["SYMBOL"].isin(keep_syms)].copy()
    adj_df = apply_split_bonus_adjustments(raw_df)

    dates = sorted(adj_df["DATE"].unique().tolist())
    syms = sorted(adj_df["SYMBOL"].unique().tolist())
    print(f"Building aligned matrices: {len(dates)} days x {len(syms)} symbols...")

    piv_o = adj_df.pivot(index="DATE", columns="SYMBOL", values="OPEN").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_h = adj_df.pivot(index="DATE", columns="SYMBOL", values="HIGH").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_l = adj_df.pivot(index="DATE", columns="SYMBOL", values="LOW").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_c = adj_df.pivot(index="DATE", columns="SYMBOL", values="CLOSE").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_pc = adj_df.pivot(index="DATE", columns="SYMBOL", values="PREV_CLOSE").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_v = adj_df.pivot(index="DATE", columns="SYMBOL", values="VOLUME").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_tv = adj_df.pivot(index="DATE", columns="SYMBOL", values="TURNOVER_RS").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_dv = adj_df.pivot(index="DATE", columns="SYMBOL", values="DELIV_VALUE_RS").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)

    # Compute rolling technicals vectorized across columns
    c_df = pd.DataFrame(piv_c, index=dates, columns=syms)
    h_df = pd.DataFrame(piv_h, index=dates, columns=syms)
    l_df = pd.DataFrame(piv_l, index=dates, columns=syms)
    tv_df = pd.DataFrame(piv_tv, index=dates, columns=syms)
    dv_df = pd.DataFrame(piv_dv, index=dates, columns=syms)
    v_df = pd.DataFrame(piv_v, index=dates, columns=syms)

    ema10 = _ema_mat(piv_c, 10)
    ema20 = _ema_mat(piv_c, 20)
    ema50 = _ema_mat(piv_c, 50)
    sma200 = c_df.rolling(200, min_periods=100).mean().to_numpy(dtype=np.float64)
    sma200_lag20 = c_df.rolling(200, min_periods=100).mean().shift(20).to_numpy(dtype=np.float64)

    prev_c_shift = c_df.shift(1).to_numpy(dtype=np.float64)
    tr = np.fmax(piv_h - piv_l, np.fmax(np.abs(piv_h - prev_c_shift), np.abs(piv_l - prev_c_shift)))
    tr_df = pd.DataFrame(tr, index=dates, columns=syms)
    atr14 = tr_df.ewm(alpha=1.0 / 14.0, adjust=False, min_periods=10).mean().to_numpy(dtype=np.float64)
    atr5 = tr_df.ewm(alpha=1.0 / 5.0, adjust=False, min_periods=5).mean().to_numpy(dtype=np.float64)
    atr20 = tr_df.ewm(alpha=1.0 / 20.0, adjust=False, min_periods=10).mean().to_numpy(dtype=np.float64)

    adv30_cr = (tv_df.rolling(30, min_periods=15).mean() / 1e7).to_numpy(dtype=np.float64)
    high_52w = h_df.rolling(252, min_periods=40).max().to_numpy(dtype=np.float64)
    low_5d = l_df.rolling(5, min_periods=3).min().to_numpy(dtype=np.float64)
    hi_15d = h_df.rolling(15, min_periods=5).max().to_numpy(dtype=np.float64)
    lo_15d = l_df.rolling(15, min_periods=5).min().to_numpy(dtype=np.float64)
    range_15d_pct = np.where(lo_15d > 0, (hi_15d - lo_15d) / lo_15d, 1.0)

    rets_mat = c_df.pct_change(fill_method=None).to_numpy(dtype=np.float64)
    rets_df = pd.DataFrame(rets_mat, index=dates, columns=syms)
    vol_20d = (rets_df.rolling(20, min_periods=10).std() * math.sqrt(252.0)).to_numpy(dtype=np.float64)

    perf_1m = c_df.pct_change(21, fill_method=None).to_numpy(dtype=np.float64)
    perf_3m = c_df.pct_change(63, fill_method=None).to_numpy(dtype=np.float64)
    perf_6m = c_df.pct_change(126, fill_method=None).to_numpy(dtype=np.float64)

    dv_mean3 = dv_df.rolling(3, min_periods=1).mean()
    dv_med20 = dv_df.rolling(20, min_periods=10).median()
    dv_std20 = dv_df.rolling(20, min_periods=10).std()
    dv_denom = np.maximum(dv_std20.to_numpy(dtype=np.float64), np.maximum(dv_med20.to_numpy(dtype=np.float64) * 0.15, 1.0))
    deliv_z = (dv_mean3.to_numpy(dtype=np.float64) - dv_med20.to_numpy(dtype=np.float64)) / dv_denom

    up_mask = np.where(c_df >= c_df.shift(1), v_df, 0.0)
    dn_mask = np.where(c_df < c_df.shift(1), v_df, 0.0)
    up_v10 = pd.DataFrame(up_mask, index=dates, columns=syms).rolling(10, min_periods=3).sum().to_numpy(dtype=np.float64)
    dn_v10 = pd.DataFrame(dn_mask, index=dates, columns=syms).rolling(10, min_periods=3).sum().to_numpy(dtype=np.float64)
    max_dn_v10 = pd.DataFrame(dn_mask, index=dates, columns=syms).rolling(10, min_periods=3).max().to_numpy(dtype=np.float64)
    ud_vol_10d = up_v10 / np.maximum(dn_v10, 1.0)
    avg_v10_prev = v_df.shift(1).rolling(10, min_periods=3).mean().to_numpy(dtype=np.float64)
    rvol10 = np.where(avg_v10_prev > 0, piv_v / np.maximum(avg_v10_prev, 1.0), 1.0)

    # Nifty 500 mask for breadth (% > EMA50)
    n500_meta = meta.get("nifty500", {})
    n500_indices = [i for i, s in enumerate(syms) if s in n500_meta]
    if len(n500_indices) < 50:
        # Fallback: top liquid stocks per day
        n500_mask_daily = (adv30_cr >= 10.0) & (~np.isnan(piv_c)) & (~np.isnan(ema50))
        above_ema50 = (piv_c > ema50) & n500_mask_daily
        breadth_daily = (np.sum(above_ema50, axis=1) / np.maximum(np.sum(n500_mask_daily, axis=1), 1)) * 100.0
    else:
        sub_c = piv_c[:, n500_indices]
        sub_e = ema50[:, n500_indices]
        valid_b = (~np.isnan(sub_c)) & (~np.isnan(sub_e))
        breadth_daily = (np.sum((sub_c > sub_e) & valid_b, axis=1) / np.maximum(np.sum(valid_b, axis=1), 1)) * 100.0

    # Index series aligned to `dates`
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

    print("Prebuilding daily candidate feature pools...")
    daily_pool: Dict[int, List[Dict[str, Any]]] = {}
    for t in range(140, len(dates)):
        c_row = piv_c[t]
        pc_row = piv_pc[t]
        with np.errstate(invalid="ignore", divide="ignore"):
            chg_row = np.where(pc_row > 0, ((c_row / pc_row) - 1.0) * 100.0, 0.0)
            s2_m = (c_row >= 150.0) & (c_row <= 5000.0) & (adv30_cr[t] >= 15.0) & (c_row > ema20[t]) & (ema20[t] > ema50[t]) & (ema50[t] > sma200[t]) & (chg_row >= -0.5) & (chg_row <= 6.5)
            ep_m = (c_row >= 150.0) & (c_row <= 5000.0) & (adv30_cr[t] >= 20.0) & (c_row > ema50[t]) & (c_row > sma200[t]) & (chg_row >= 3.0) & (chg_row <= 14.0) & (rvol10[t] >= 2.2)
        c_idxs = np.where(s2_m | ep_m)[0]
        day_list: List[Dict[str, Any]] = []
        for j in c_idxs:
            sym = syms[j]
            atr14_j = atr14[t, j] if not np.isnan(atr14[t, j]) else c_row[j] * 0.03
            day_list.append({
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
                "sma200_20d_ago": float(sma200_lag20[t, j]) if not np.isnan(sma200_lag20[t, j]) else float(sma200[t, j]),
                "atr14": float(atr14_j),
                "atr5_atr20_ratio": float(atr5[t, j] / max(atr20[t, j], 1e-6)) if not np.isnan(atr20[t, j]) else 1.0,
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
            })
        daily_pool[t] = day_list

    return {
        "dates": dates,
        "syms": syms,
        "sym_to_idx": {s: i for i, s in enumerate(syms)},
        "meta": meta,
        "ind_map": ind_map,
        "sec_map": sec_map,
        "DAILY_POOL": daily_pool,
        "O": piv_o, "H": piv_h, "L": piv_l, "C": piv_c, "PC": piv_pc,
        "V": piv_v, "ADV30": adv30_cr, "H52W": high_52w, "L5D": low_5d,
        "R15D": range_15d_pct, "EMA10": ema10, "EMA20": ema20, "EMA50": ema50,
        "SMA200": sma200, "SMA200_20": sma200_lag20,
        "ATR14": atr14, "ATR5": atr5, "ATR20": atr20,
        "VOL20": vol_20d, "RETS": rets_mat,
        "P1M": perf_1m, "P3M": perf_3m, "P6M": perf_6m,
        "DELIV_Z": deliv_z, "UD_VOL": ud_vol_10d, "MAX_DN_V": max_dn_v10, "RVOL10": rvol10,
        "BREADTH": breadth_daily,
        "NSEI": (n_c, n_e20, n_e50),
        "MIDCAP": (m_c, m_e20, m_e50),
        "VIX": vix_c,
    }


def _compute_metrics(equity_curve: List[Tuple[str, float]], trades: List[Dict[str, Any]], starting_cap: float, liquid_yield: float) -> Dict[str, Any]:
    if not equity_curve:
        return {}
    eqs = np.array([e for _, e in equity_curve], dtype=np.float64)
    dates = [d for d, _ in equity_curve]
    n_days = len(eqs)
    years = max(0.5, n_days / 252.0)
    end_eq = float(eqs[-1])
    cagr = ((end_eq / starting_cap) ** (1.0 / years) - 1.0) * 100.0
    daily_rets = np.diff(eqs) / np.maximum(eqs[:-1], 1.0)
    rf_daily = liquid_yield / 252.0
    excess = daily_rets - rf_daily
    sharpe = (np.mean(excess) / max(np.std(excess), 1e-8)) * math.sqrt(252.0) if len(excess) > 5 else 0.0

    peaks = np.maximum.accumulate(eqs)
    dds = (peaks - eqs) / np.maximum(peaks, 1.0)
    max_dd = float(np.max(dds)) * 100.0
    calmar = (cagr / max(max_dd, 0.1))

    full_exits = [t for t in trades if t.get("is_final_close", True)]
    wins = [t["net_pnl"] for t in trades if t["net_pnl"] > 0]
    losses = [abs(t["net_pnl"]) for t in trades if t["net_pnl"] <= 0]
    pf = (sum(wins) / max(sum(losses), 1.0)) if wins else 0.0
    wr = (len(wins) / max(len(trades), 1)) * 100.0
    tot_fric = sum(t["friction"] for t in trades)
    tot_gross = sum(t["gross_pnl"] for t in trades)
    fric_pct = (tot_fric / max(abs(tot_gross), 1.0)) * 100.0

    liquid_end = starting_cap * ((1.0 + liquid_yield) ** years)
    liquid_cagr = liquid_yield * 100.0
    alpha_cagr = cagr - liquid_cagr

    return {
        "days": n_days,
        "end_equity": round(end_eq, 2),
        "cagr_pct": round(cagr, 2),
        "alpha_over_liquidbees_pct": round(alpha_cagr, 2),
        "sharpe": round(sharpe, 2),
        "calmar": round(calmar, 2),
        "max_dd_pct": round(max_dd, 2),
        "win_rate_pct": round(wr, 2),
        "profit_factor": round(pf, 2),
        "closed_legs": len(trades),
        "total_friction": round(tot_fric, 2),
        "friction_pct_of_gross": round(fric_pct, 2),
        "liquidbees_end": round(liquid_end, 2),
    }


def run_single_backtest(
    mkt: Dict[str, Any],
    base_params: Dict[str, Any],
    mode: str = "v20_cnc",
    start_date: str = "2020-01-01",
    end_date: str = "2026-12-11",
    slippage_bps: float = 5.0,
) -> Dict[str, Any]:
    """
    Modes:
    - 'v19_0_12': V19.0.12 baseline (Dual-index 50EMA gate only, 3 CNC slots, +1.25R BE, +1.75R T1, calendar Day-2/7 stag)
    - 'v20_cnc': v20.0.1 3-slot CNC, Intraday Hard stop, 4-tier regime, percentile alpha, heat + DD throttle
    - 'v20_slot4_mtf': v20.0.1 + Optional 4th MTF House Money slot in T1_FULL_RISK_ON
    - 'v20_dual_stop': v20.0.1 3-slot CNC with Dual-Stop (-6.5% catastrophe intraday + close structural stop)
    """
    params = copy.deepcopy(base_params)
    params["friction"]["slippage_bps_per_leg"] = slippage_bps
    if mode == "v20_slot4_mtf":
        params["regime_tiers"]["T1_FULL_RISK_ON"]["enable_slot4_mtf"] = True
    if mode == "v20_dual_stop":
        params["stops_and_exits"]["stop_mode"] = "DUAL_STOP"

    fric = ZerodhaFrictionV20(params)
    dates = mkt["dates"]
    syms = mkt["syms"]
    sym_to_idx = mkt["sym_to_idx"]
    meta = mkt["meta"]
    ind_map = mkt["ind_map"]
    sec_map = mkt["sec_map"]
    starting_cap = float(params.get("starting_capital", 100000.0))
    liquid_yield = float(params.get("liquidbees_annual_yield", 0.065))
    rf_daily = liquid_yield / 252.0

    # Warm-up 140 bars before scanning unless start_date starts later
    start_t = max(140, next((i for i, d in enumerate(dates) if d >= start_date), len(dates) - 1))
    end_t = max(start_t + 1, next((i for i, d in enumerate(dates) if d > end_date), len(dates)))

    O, H, L, C, PC = mkt["O"], mkt["H"], mkt["L"], mkt["C"], mkt["PC"]
    V, ADV30, H52W, L5D, R15D = mkt["V"], mkt["ADV30"], mkt["H52W"], mkt["L5D"], mkt["R15D"]
    EMA10, EMA20, EMA50, SMA200, SMA200_20 = mkt["EMA10"], mkt["EMA20"], mkt["EMA50"], mkt["SMA200"], mkt["SMA200_20"]
    ATR14, ATR5, ATR20 = mkt["ATR14"], mkt["ATR5"], mkt["ATR20"]
    VOL20, RETS = mkt["VOL20"], mkt["RETS"]
    P1M, P3M, P6M = mkt["P1M"], mkt["P3M"], mkt["P6M"]
    DELIV_Z, UD_VOL, MAX_DN_V, RVOL10 = mkt["DELIV_Z"], mkt["UD_VOL"], mkt["MAX_DN_V"], mkt["RVOL10"]
    BREADTH = mkt["BREADTH"]
    n_c, n_e20, n_e50 = mkt["NSEI"]
    m_c, m_e20, m_e50 = mkt["MIDCAP"]
    vix_arr = mkt["VIX"]

    cash = starting_cap
    equity_hwm = starting_cap
    was_throttled = False
    prev_tier = "T1_FULL_RISK_ON"
    open_positions: List[Dict[str, Any]] = []
    trades_log: List[Dict[str, Any]] = []
    equity_curve: List[Tuple[str, float]] = []

    for t in range(start_t, end_t):
        d_str = dates[t]
        d_obj = datetime.strptime(d_str, "%Y-%m-%d").date()

        # Idle cash earns LiquidBees overnight yield (~6.5% p.a.)
        cash += max(0.0, cash) * rf_daily

        # 1. Classify Market Regime
        if mode == "v19_0_12":
            both_below = (n_c[t] < n_e50[t]) and (m_c[t] < m_e50[t])
            tier = "T4_CASH_SHIELD" if both_below else "T1_FULL_RISK_ON"
            max_cnc = 0 if both_below else 3
            allow_mtf4 = False
            risk_pct = 0.0 if both_below else 0.0175
            min_sc = 74
            ep_only = False
            tight_ema10 = False
            tight_be_ema10 = False
        else:
            reg = classify_regime(
                n_c[t], n_e20[t], n_e50[t],
                m_c[t], m_e20[t], m_e50[t],
                vix_arr[t], BREADTH[t], params, prev_tier=prev_tier,
            )
            prev_tier = reg.tier
            tier = reg.tier
            max_cnc = reg.max_cnc_slots
            allow_mtf4 = reg.allow_slot4_mtf
            risk_pct = reg.risk_per_trade_pct
            min_sc = reg.min_score
            ep_only = reg.ep_only
            tight_ema10 = reg.tighten_to_ema10
            tight_be_ema10 = reg.tighten_to_ema10_or_be

        # 2. Screen & Score Today's Cross-Sectional Candidates (at MOC close t)
        pool_day = mkt["DAILY_POOL"].get(t, [])
        scored_cands: List[Dict[str, Any]] = []
        if pool_day:
            open_syms = {p["symbol"] for p in open_positions}
            open_rets = {p["symbol"]: RETS[max(0, t - 20):t + 1, sym_to_idx[p["symbol"]]] for p in open_positions if p["symbol"] in sym_to_idx}

            raw_cands = []
            for base_c in pool_day:
                if base_c["symbol"] in open_syms:
                    continue
                if mode == "v19_0_12":
                    raw_cands.append(dict(base_c))
                else:
                    cand = dict(base_c)
                    ok, _ = passes_hard_pre_filters(cand, d_str, {"whitelist": {}, "earnings_blackout": {}, "holidays": []}, open_rets, open_syms, params, ep_only_regime=ep_only)
                    if ok:
                        raw_cands.append(cand)
            scored_cands = score_candidates_cross_sectional(raw_cands)

        best_rep_score = scored_cands[0]["swing_alpha_score"] if scored_cands else 0.0

        # 3. Manage Existing Open Positions Chronologically on Day `t`
        surviving: List[Dict[str, Any]] = []
        for pos in open_positions:
            j = pos["sym_idx"]
            px_c = C[t, j]
            if np.isnan(px_c):
                pos["trading_days_held"] += 1
                surviving.append(pos)
                continue
            pos["trading_days_held"] += 1
            cal_days = max(1, (d_obj - pos["entry_date_obj"]).days)
            made_5d_hi = bool(H[t, j] >= np.nanmax(H[max(0, t - 5):t + 1, j]))

            if mode == "v19_0_12":
                # Reproduce exact v19.0.12 exit mechanics (1x CNC, +1.25R BE, +1.75R T1, calendar-day Day2/7 stag)
                ref_px = float(pos.get("last_close", pos["entry_price"]))
                if ref_px > 0 and abs((float(O[t, j]) / ref_px) - 1.0) > 0.40:
                    f = fric.calculate(pos["segment"], pos["qty"] * pos["entry_price"], pos["qty"] * ref_px, 0.0, cal_days).total
                    gp = (ref_px - pos["entry_price"]) * pos["qty"]
                    cash += (pos["qty"] * ref_px) - f
                    trades_log.append({"gross_pnl": gp, "friction": f, "net_pnl": round(gp - f, 2), "is_final_close": True})
                    continue
                pos["last_close"] = float(px_c)
                r_init = max(0.5, pos["entry_price"] - pos["initial_stop"])
                if L[t, j] <= pos["stop_loss"]:
                    fill = min(float(O[t, j]), pos["stop_loss"]) if O[t, j] <= pos["stop_loss"] else pos["stop_loss"]
                    f = fric.calculate(pos["segment"], pos["qty"] * pos["entry_price"], pos["qty"] * fill, 0.0, cal_days).total
                    gp = (fill - pos["entry_price"]) * pos["qty"]
                    npnl = round(gp - f, 2)
                    cash += (pos["qty"] * fill) - f
                    trades_log.append({"gross_pnl": gp, "friction": f, "net_pnl": npnl, "is_final_close": True})
                    continue
                pos["high_wm"] = max(pos["high_wm"], float(H[t, j]))
                mfe_r = (pos["high_wm"] - pos["entry_price"]) / r_init
                if pos["status"] == "ACTIVE_LIVE" and H[t, j] >= pos["target1"]:
                    t1px = pos["target1"]
                    bq = max(1, int(round(pos["qty"] * 0.35)))
                    rq = pos["qty"] - bq
                    f = fric.calculate(pos["segment"], bq * pos["entry_price"], bq * t1px, 0.0, cal_days).total
                    gp = (t1px - pos["entry_price"]) * bq
                    cash += (bq * t1px) - f
                    trades_log.append({"gross_pnl": gp, "friction": f, "net_pnl": round(gp - f, 2), "is_final_close": rq <= 0})
                    if rq <= 0:
                        continue
                    pos["qty"] = rq
                    pos["status"] = "PARTIAL_T1_BOOKED"
                    pos["stop_loss"] = max(pos["stop_loss"], compute_true_net_breakeven_stop(pos["entry_price"], rq, pos["segment"], 0.0, cal_days, fric, params))
                    surviving.append(pos)
                    continue
                if pos["status"] == "ACTIVE_LIVE":
                    cur_r = (px_c - pos["entry_price"]) / r_init
                    if cal_days >= 2 and px_c < EMA20[t, j] and (cur_r <= -0.35 or mfe_r >= 1.0):
                        f = fric.calculate(pos["segment"], pos["qty"] * pos["entry_price"], pos["qty"] * px_c, 0.0, cal_days).total
                        gp = (px_c - pos["entry_price"]) * pos["qty"]
                        cash += (pos["qty"] * px_c) - f
                        trades_log.append({"gross_pnl": gp, "friction": f, "net_pnl": round(gp - f, 2), "is_final_close": True})
                        continue
                    if cal_days >= 7 and cur_r < 0.50:
                        f = fric.calculate(pos["segment"], pos["qty"] * pos["entry_price"], pos["qty"] * px_c, 0.0, cal_days).total
                        gp = (px_c - pos["entry_price"]) * pos["qty"]
                        cash += (pos["qty"] * px_c) - f
                        trades_log.append({"gross_pnl": gp, "friction": f, "net_pnl": round(gp - f, 2), "is_final_close": True})
                        continue
                    if mfe_r >= 1.25:
                        be = compute_true_net_breakeven_stop(pos["entry_price"], pos["qty"], pos["segment"], 0.0, cal_days, fric, params)
                        if be <= px_c * 0.995:
                            pos["stop_loss"] = max(pos["stop_loss"], be)
                else:
                    atr_t = ATR14[t, j] if not np.isnan(ATR14[t, j]) else px_c * 0.03
                    parabolic = pos.get("parabolic_mode", False) or ((pos["high_wm"] - EMA20[t, j]) > 3.5 * atr_t) or (cal_days <= 10 and (pos["high_wm"] / pos["entry_price"] - 1.0) >= 0.25)
                    pos["parabolic_mode"] = parabolic
                    em = EMA10[t, j] if parabolic else EMA20[t, j]
                    if px_c < em:
                        f = fric.calculate(pos["segment"], pos["qty"] * pos["entry_price"], pos["qty"] * px_c, 0.0, cal_days).total
                        gp = (px_c - pos["entry_price"]) * pos["qty"]
                        cash += (pos["qty"] * px_c) - f
                        trades_log.append({"gross_pnl": gp, "friction": f, "net_pnl": round(gp - f, 2), "is_final_close": True})
                        continue
                    chand = snap_anti_hft_stop(pos["high_wm"] - 2.0 * atr_t)
                    if chand <= px_c * 0.985:
                        pos["stop_loss"] = max(pos["stop_loss"], chand)
                surviving.append(pos)
                continue

            # v20.0.1 execution via shared `step_position_day`
            res = step_position_day(
                pos=pos,
                bar_open=float(O[t, j]),
                bar_high=float(H[t, j]),
                bar_low=float(L[t, j]),
                bar_close=float(px_c),
                prev_close=float(PC[t, j]),
                ema10=float(EMA10[t, j]),
                ema20=float(EMA20[t, j]),
                atr14=float(ATR14[t, j]) if not np.isnan(ATR14[t, j]) else float(px_c * 0.03),
                made_fresh_5d_high=made_5d_hi,
                calendar_hold_days=cal_days,
                trading_days_held=pos["trading_days_held"],
                regime_tighten_ema10=tight_ema10,
                regime_tighten_be_or_ema10=tight_be_ema10,
                best_replacement_score=best_rep_score,
                friction_engine=fric,
                params=params,
            )
            act = res["action"]
            if act == "HOLD_CORP_ACTION":
                # Backtest lacks cash dividend / demerger ratio tables on extreme (>40%) ex-date cliffs like Majesco 2020;
                # close flat at last_close instead of locking slot at -98% phantom loss for 6 years.
                ref_px = float(pos.get("last_close", pos["entry_price"]))
                if abs((float(O[t, j]) / max(ref_px, 1e-6)) - 1.0) > 0.40:
                    f = fric.calculate(pos["segment"], pos["qty"] * pos["entry_price"], pos["qty"] * ref_px, pos["funded_loan"], cal_days).total
                    gp = (ref_px - pos["entry_price"]) * pos["qty"]
                    cash += (ref_px * pos["qty"]) - pos["funded_loan"] - f
                    trades_log.append({"gross_pnl": gp, "friction": f, "net_pnl": round(gp - f, 2), "is_final_close": True})
                    continue
                pos["last_close"] = float(px_c)
                surviving.append(pos)
                continue
            elif act == "FULL_EXIT":
                epx = float(res["exit_price"])
                loan_repay = pos["funded_loan"]
                gross = (epx - pos["entry_price"]) * pos["qty"]
                proceeds = (epx * pos["qty"]) - loan_repay - float(res["friction"])
                cash += proceeds
                trades_log.append({"gross_pnl": gross, "friction": res["friction"], "net_pnl": res["net_pnl"], "is_final_close": True})
            elif act == "PARTIAL_EXIT":
                epx = float(res["exit_price"])
                bq = int(res["qty"])
                old_loan = pos["funded_loan"]
                repay = old_loan - float(res["new_funded_loan"])
                gross = (epx - pos["entry_price"]) * bq
                proceeds = (epx * bq) - repay - float(res["friction"])
                cash += proceeds
                pos["qty"] = int(res["rem_qty"])
                pos["funded_loan"] = float(res["new_funded_loan"])
                pos["status"] = "PARTIAL_T1_BOOKED"
                pos["stop_loss"] = float(res["new_stop"])
                pos["high_wm"] = float(res["high_wm"])
                pos["low_wm"] = float(res["low_wm"])
                trades_log.append({"gross_pnl": gross, "friction": res["friction"], "net_pnl": res["net_pnl"], "is_final_close": False})
                surviving.append(pos)
            else:
                pos["stop_loss"] = float(res.get("new_stop", pos["stop_loss"]))
                pos["high_wm"] = float(res.get("high_wm", pos["high_wm"]))
                pos["low_wm"] = float(res.get("low_wm", pos["low_wm"]))
                pos["parabolic_mode"] = bool(res.get("parabolic_mode", pos.get("parabolic_mode", False)))
                pos["last_close"] = float(res.get("last_close", px_c))
                surviving.append(pos)

        open_positions = surviving

        # Mark-to-market equity
        pos_net_val = 0.0
        open_heat_rs = 0.0
        realized_eq = cash + sum((p["entry_price"] * p["qty"] - p["funded_loan"]) for p in open_positions)
        for p in open_positions:
            cmp_p = C[t, p["sym_idx"]]
            px = float(cmp_p) if not np.isnan(cmp_p) else p["entry_price"]
            pos_net_val += (px * p["qty"]) - p["funded_loan"]
            open_heat_rs += max(0.0, (p["entry_price"] - p["stop_loss"]) * p["qty"])
        net_equity = cash + pos_net_val
        equity_hwm = max(equity_hwm, net_equity)
        sizing_eq = min(realized_eq, net_equity)

        # 4. Fill New MOC Entries from Ranked Candidates
        dd_scale, was_throttled = (1.0, False) if mode == "v19_0_12" else compute_drawdown_throttle(net_equity, equity_hwm, was_throttled, params)

        cnc_count = sum(1 for p in open_positions if "CNC" in p["segment"])
        has_be_cnc = any(("CNC" in p["segment"] and p["stop_loss"] >= p["entry_price"]) for p in open_positions)
        max_total_slots = max_cnc + (1 if (allow_mtf4 and cnc_count >= max_cnc and has_be_cnc) else 0)

        if len(open_positions) < max_total_slots and scored_cands and risk_pct > 0:
            ranked_ok = filter_and_diversify_ranked(scored_cands, open_positions, min_sc, params)
            for cand in ranked_ok:
                if len(open_positions) >= max_total_slots:
                    break
                # Validate MOC closing strength
                if not validate_moc_closing_strength(
                    cand.get("is_ep", False),
                    cand["close"],
                    cand["prev_close"],
                    cand["open"],
                    cand["high"],
                    cand["low"],
                    (cand["high"] + cand["low"] + cand["close"]) / 3.0,
                    cand["ema10"],
                ):
                    continue

                cnc_count = sum(1 for p in open_positions if "CNC" in p["segment"])
                seg = "MTF_SWING (4x)" if (allow_mtf4 and cnc_count >= max_cnc) else "CNC_CASH (1x)"

                if mode == "v19_0_12":
                    sl = snap_anti_hft_stop(cand["close"] * (1.0 - max(0.035, min(0.070, 1.25 * cand["atr14"] / cand["close"]))))
                    t1 = round(cand["close"] + (cand["close"] - sl) * 1.75, 2)
                    exp = min(sizing_eq * 0.333, (sizing_eq * 0.0175) / max(0.01, (cand["close"] - sl) / cand["close"]))
                    qty = int(math.floor(min(exp, cash) / cand["close"]))
                    cash_m = round(qty * cand["close"], 2)
                    loan = 0.0
                else:
                    sl, t1, _ = compute_initial_stop_and_t1(cand["close"], cand["atr14"], cand["lowest_low_5d"], params)
                    sz = size_position(
                        sizing_equity=sizing_eq,
                        available_cash=cash,
                        current_open_heat_rs=open_heat_rs,
                        entry_price=cand["close"],
                        stop_loss=sl,
                        regime_risk_pct=risk_pct,
                        dd_scale=dd_scale,
                        segment=seg,
                        params=params,
                    )
                    qty, cash_m, loan = sz["qty"], sz["cash_margin"], sz["funded_loan"]

                if qty < 1 or not fric.passes_fee_hurdle(seg, qty, cand["close"], t1, funded_loan=loan, est_hold_calendar_days=5):
                    continue

                cash -= cash_m
                open_heat_rs += max(0.0, (cand["close"] - sl) * qty)
                open_positions.append({
                    "trade_id": f"{d_str}-{cand['symbol']}",
                    "symbol": cand["symbol"],
                    "sym_idx": cand["idx"],
                    "industry": cand["industry"],
                    "macro_sector": sec_map[cand["symbol"]],
                    "segment": seg,
                    "entry_date_obj": d_obj,
                    "entry_price": cand["close"],
                    "initial_stop": sl,
                    "stop_loss": sl,
                    "target1": t1,
                    "qty": qty,
                    "funded_loan": loan,
                    "status": "ACTIVE_LIVE",
                    "high_wm": cand["close"],
                    "low_wm": cand["close"],
                    "last_close": cand["close"],
                    "trading_days_held": 0,
                    "parabolic_mode": False,
                })

        # Recompute EOD equity curve
        end_pos_val = sum(((C[t, p["sym_idx"]] if not np.isnan(C[t, p["sym_idx"]]) else p["entry_price"]) * p["qty"]) - p["funded_loan"] for p in open_positions)
        equity_curve.append((d_str, cash + end_pos_val))

    overall = _compute_metrics(equity_curve, trades_log, starting_cap, liquid_yield)
    is_curve = [(d, e) for d, e in equity_curve if d <= "2022-12-31"]
    oos_curve = [(d, e) for d, e in equity_curve if d >= "2023-01-01"]
    is_m = _compute_metrics(is_curve, [], starting_cap, liquid_yield) if len(is_curve) > 10 else {}
    oos_start = oos_curve[0][1] if oos_curve else starting_cap
    oos_m = _compute_metrics(oos_curve, [], oos_start, liquid_yield) if len(oos_curve) > 10 else {}
    return {
        "mode": mode,
        "slippage_bps": slippage_bps,
        "overall": overall,
        "in_sample_2020_2022": {"cagr_pct": is_m.get("cagr_pct"), "sharpe": is_m.get("sharpe"), "max_dd_pct": is_m.get("max_dd_pct"), "calmar": is_m.get("calmar")},
        "out_of_sample_2023_2026": {"cagr_pct": oos_m.get("cagr_pct"), "sharpe": oos_m.get("sharpe"), "max_dd_pct": oos_m.get("max_dd_pct"), "calmar": oos_m.get("calmar")},
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--eod", default=os.path.join(REPO_ROOT, "data", "nse_eod_cache_2020_2026.csv.gz"))
    parser.add_argument("--idx", default=os.path.join(REPO_ROOT, "data", "nse_indices_2019_2026.csv.gz"))
    parser.add_argument("--meta", default=os.path.join(REPO_ROOT, "data", "nse_universe_meta.json"))
    args = parser.parse_args()

    base_params = load_engine_params()
    mkt = prepare_market_matrices(args.eod, args.idx, args.meta)

    runs = [
        ("v19.0.12 Baseline (3 CNC)", "v19_0_12", 5.0),
        ("v20.0.1 Pure 3-Slot CNC (Hard Stop)", "v20_cnc", 5.0),
        ("v20.0.1 A/B #1: + Slot 4 MTF House Money", "v20_slot4_mtf", 5.0),
        ("v20.0.1 A/B #2: Dual-Stop (-6.5% + Close)", "v20_dual_stop", 5.0),
        ("Stress: Dual-Stop @ 2x Slippage (10 bps)", "v20_dual_stop", 10.0),
    ]
    results = []
    for label, mode, slip in runs:
        print(f"Running {label}...")
        res = run_single_backtest(mkt, base_params, mode=mode, slippage_bps=slip)
        res["label"] = label
        results.append(res)

    print("\n=== 2020-2026 WALK-FORWARD & A/B PROOF SUMMARY ===")
    summary_rows = []
    for r in results:
        ov = r["overall"]
        oos = r["out_of_sample_2023_2026"]
        summary_rows.append({
            "Strategy": r["label"],
            "CAGR%": ov["cagr_pct"],
            "Alpha%": ov["alpha_over_liquidbees_pct"],
            "Sharpe": ov["sharpe"],
            "Calmar": ov["calmar"],
            "MaxDD%": ov["max_dd_pct"],
            "WR%": ov["win_rate_pct"],
            "PF": ov["profit_factor"],
            "Fric%": ov["friction_pct_of_gross"],
            "Trades": ov["closed_legs"],
            "OOS_CAGR%": oos.get("cagr_pct"),
            "OOS_Calmar": oos.get("calmar"),
        })
    print(pd.DataFrame(summary_rows).to_string(index=False))

    # Sensitivity Sweep (+/-15% around T1_R, BE_MFE_R, ATR_STOP_MULT, MIN_SCORE on winning Dual-Stop)
    sens_rows = []
    for p_name, path_keys, base_val in [
        ("step3_t1_r", ("stops_and_exits", "step3_t1_r"), 1.85),
        ("step2_net_be_mfe_r", ("stops_and_exits", "step2_net_be_mfe_r"), 1.35),
        ("atr_stop_mult", ("stops_and_exits", "atr_stop_mult"), 1.35),
        ("t1_min_score", ("regime_tiers", "T1_FULL_RISK_ON", "min_score"), 72),
    ]:
        for mult_tag, mult in (("-15%", 0.85), ("+15%", 1.15)):
            mod = copy.deepcopy(base_params)
            d = mod
            for k in path_keys[:-1]:
                d = d[k]
            v_new = round(base_val * mult, 2) if isinstance(base_val, float) else int(round(base_val * mult))
            d[path_keys[-1]] = v_new
            print(f"  Sensitivity {p_name} {mult_tag} ({v_new})...")
            r = run_single_backtest(mkt, mod, mode="v20_dual_stop", slippage_bps=5.0)
            sens_rows.append({"Param": p_name, "Delta": mult_tag, "Value": v_new, "CAGR%": r["overall"]["cagr_pct"], "Sharpe": r["overall"]["sharpe"], "Calmar": r["overall"]["calmar"], "MaxDD%": r["overall"]["max_dd_pct"]})

    print("\n=== +/-15% PARAMETER SENSITIVITY HEATMAP (v20_dual_stop) ===")
    print(pd.DataFrame(sens_rows).to_string(index=False))

    out_json = os.path.join(REPO_ROOT, "simulations", "walk_forward_v20_results.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump({"ab_comparison": results, "sensitivity": sens_rows}, f, indent=2)
    print(f"\nSaved full results JSON -> {out_json}")


if __name__ == "__main__":
    main()
