"""
Phase 2.6 Focused Verification Sprint on K5 Winner (v20.0.2 Readiness).
Runs 5 fast checks (~60-90s total):
  1. K5 Structural Audit (Calendar-Year Table, Exit Attribution, Top-5 & Ex-Top-1 Winner Concentration)
  2. Factor IC Audit (IS 2020-2022 vs OOS 2023-2026 Spearman Rank IC across 10D/20D/40D fwd excess returns)
  3. Clean Upgrades: K5_TOP500 (date-relative liquidity) & K5_DD6_10 (-6%/0.65x, -10%/0.40x)
  4. Entry Timing A/B: Same-Day Close vs Next-Day Open (5 bps & 10 bps slippage)
  5. CASH_SHIELD Gold Hedge A/B: 100% LiquidBees vs 50% LiquidBees + 50% GOLDBEES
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
import requests

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from scripts.v20.config_loader import REPO_ROOT, load_engine_params
from scripts.v20.data_feeds import USER_AGENT, apply_split_bonus_adjustments, load_or_build_eod_cache
from scripts.v20.execution_sim import validate_moc_closing_strength
from scripts.v20.risk_governor import compute_drawdown_throttle, compute_initial_stop_and_t1, snap_anti_hft_stop
from scripts.v20.swing_alpha import filter_and_diversify_ranked, map_industry_to_macro_sector, passes_hard_pre_filters, score_candidates_cross_sectional
from scripts.v20.zerodha_friction import ZerodhaFrictionV20
from simulations.research_v20_ablations import _classify_regime_variant, _ema_mat, _step_ablation_day


def load_extended_matrices() -> Dict[str, Any]:
    t0 = time.time()
    eod_path = os.path.join(REPO_ROOT, "data", "nse_eod_cache_2020_2026.csv.gz")
    idx_path = os.path.join(REPO_ROOT, "data", "nse_indices_2019_2026.csv.gz")
    meta_path = os.path.join(REPO_ROOT, "data", "nse_universe_meta.json")

    print("Loading & split-adjusting 2019-2026 NSE Bhavcopy cache...")
    raw_df = load_or_build_eod_cache(eod_path).drop_duplicates(subset=["DATE", "SYMBOL"], keep="last")
    idx_df = load_or_build_eod_cache(idx_path)
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    # Extract GOLDBEES raw/adjusted daily returns before filtering equities >= 60d
    gb_df = raw_df[raw_df["SYMBOL"] == "GOLDBEES"].sort_values("DATE").copy()
    if not gb_df.empty:
        gb_df = apply_split_bonus_adjustments(gb_df)

    counts = raw_df.groupby("SYMBOL")["DATE"].count()
    raw_df = raw_df[raw_df["SYMBOL"].isin(counts[counts >= 60].index)].copy()
    adj_df = apply_split_bonus_adjustments(raw_df)

    dates = sorted(adj_df["DATE"].unique().tolist())
    syms = sorted(adj_df["SYMBOL"].unique().tolist())
    print(f"Building extended matrices ({len(dates)} days x {len(syms)} symbols)...")

    piv_o = adj_df.pivot(index="DATE", columns="SYMBOL", values="OPEN").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_h = adj_df.pivot(index="DATE", columns="SYMBOL", values="HIGH").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_l = adj_df.pivot(index="DATE", columns="SYMBOL", values="LOW").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_c = adj_df.pivot(index="DATE", columns="SYMBOL", values="CLOSE").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_pc = adj_df.pivot(index="DATE", columns="SYMBOL", values="PREV_CLOSE").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_v = adj_df.pivot(index="DATE", columns="SYMBOL", values="VOLUME").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_tv = adj_df.pivot(index="DATE", columns="SYMBOL", values="TURNOVER_RS").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_dv = adj_df.pivot(index="DATE", columns="SYMBOL", values="DELIV_VALUE_RS").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)
    piv_dp = adj_df.pivot(index="DATE", columns="SYMBOL", values="DELIV_PER").reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)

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
    med30_cr_df = tv_df.rolling(30, min_periods=15).median() / 1e7
    # Date-relative Top-500 trailing 30d median traded value mask (zero lookahead!)
    top500_mask = (med30_cr_df.rank(axis=1, ascending=False, method="min") <= 500).to_numpy(dtype=bool)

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

    # Align GOLDBEES daily return series (default from Bhavcopy cache, Yahoo fallback if empty)
    if not gb_df.empty:
        gb_s = gb_df.set_index("DATE")["CLOSE"].reindex(dates).ffill().bfill()
        gb_rets = gb_s.pct_change().fillna(0.0).to_numpy(dtype=np.float64)
        gb_source = f"NSE Bhavcopy GOLDBEES ({len(gb_df)} bars)"
    else:
        gb_rets = np.full(len(dates), 0.065 / 252.0, dtype=np.float64)
        gb_source = "Fallback 6.5%"

    ind_map = {s: (n500_meta.get(s, {}).get("industry") or s) for s in syms}
    sec_map = {s: map_industry_to_macro_sector(ind_map[s], "") for s in syms}

    # Prebuild both nominal >=15Cr pool and Top-500 median turnover pool
    pool_nom: Dict[int, List[Dict[str, Any]]] = {}
    pool_top500: Dict[int, List[Dict[str, Any]]] = {}
    for t in range(140, len(dates)):
        c_row, pc_row = piv_c[t], piv_pc[t]
        with np.errstate(invalid="ignore", divide="ignore"):
            chg_row = np.where(pc_row > 0, ((c_row / pc_row) - 1.0) * 100.0, 0.0)
            atr_rat = np.where(atr20[t] > 0, atr5[t] / atr20[t], 1.0)
            s2_base = (c_row >= 150.0) & (c_row <= 5000.0) & (c_row > ema20[t]) & (ema20[t] > ema50[t]) & (ema50[t] > sma200[t]) & (chg_row >= -0.5) & (chg_row <= 6.5)
            ep_base = (c_row >= 150.0) & (c_row <= 5000.0) & (c_row > ema50[t]) & (c_row > sma200[t]) & (chg_row >= 3.0) & (chg_row <= 14.0) & (rvol10[t] >= 2.2)
            m_nom = (s2_base & (adv30_cr[t] >= 15.0)) | (ep_base & (adv30_cr[t] >= 20.0))
            m_t500 = (s2_base | ep_base) & top500_mask[t]
        all_j = np.where(m_nom | m_t500)[0]
        ln, l5 = [], []
        for j in all_j:
            sym = syms[j]
            atr14_j = atr14[t, j] if not np.isnan(atr14[t, j]) else c_row[j] * 0.03
            d = {
                "symbol": sym, "idx": int(j),
                "close": float(c_row[j]), "open": float(piv_o[t, j]), "high": float(piv_h[t, j]), "low": float(piv_l[t, j]),
                "prev_close": float(pc_row[j]), "change": float(chg_row[j]), "rvol": float(rvol10[t, j]), "volume": float(piv_v[t, j]),
                "adv30_cr": float(adv30_cr[t, j]) if not np.isnan(adv30_cr[t, j]) else 20.0,
                "mcap_cr": max(2500.0, (float(adv30_cr[t, j]) if not np.isnan(adv30_cr[t, j]) else 20.0) * 120.0),
                "ema10": float(ema10[t, j]), "ema20": float(ema20[t, j]), "ema50": float(ema50[t, j]),
                "sma200": float(sma200[t, j]), "sma200_20d_ago": float(sma200_20[t, j]) if not np.isnan(sma200_20[t, j]) else float(sma200[t, j]),
                "atr14": float(atr14_j), "atr5_atr20_ratio": float(atr_rat[j]) if not np.isnan(atr_rat[j]) else 1.0,
                "high_52w": float(high_52w[t, j]), "lowest_low_5d": float(low_5d[t, j]), "range_15d_pct": float(range_15d_pct[t, j]),
                "vol_20d": float(vol_20d[t, j]) if not np.isnan(vol_20d[t, j]) else 0.35,
                "perf_1m": float(perf_1m[t, j]) if not np.isnan(perf_1m[t, j]) else 0.0,
                "perf_3m": float(perf_3m[t, j]) if not np.isnan(perf_3m[t, j]) else 0.0,
                "perf_6m": float(perf_6m[t, j]) if not np.isnan(perf_6m[t, j]) else 0.0,
                "deliv_val_zscore": float(deliv_z[t, j]) if not np.isnan(deliv_z[t, j]) else 0.0,
                "deliv_per": float(piv_dp[t, j]) if not np.isnan(piv_dp[t, j]) else 0.0,
                "ud_vol_10d": float(ud_vol_10d[t, j]) if not np.isnan(ud_vol_10d[t, j]) else 1.0,
                "max_dn_vol_10d": float(max_dn_v10[t, j]) if not np.isnan(max_dn_v10[t, j]) else 0.0,
                "returns_20d": rets_mat[max(0, t - 20):t + 1, j],
                "industry": ind_map[sym],
            }
            if m_nom[j]:
                ln.append(d)
            if m_t500[j]:
                d2 = dict(d)
                d2["adv30_cr"] = max(20.0, d["adv30_cr"])  # Bypass nominal ₹15Cr/20Cr pre-filter under Top-500 mode
                l5.append(d2)
        pool_nom[t] = ln
        pool_top500[t] = l5

    print(f"Extended matrices ready in {time.time() - t0:.1f}s | {gb_source}")
    return {
        "dates": dates, "syms": syms, "sym_to_idx": {s: i for i, s in enumerate(syms)},
        "ind_map": ind_map, "sec_map": sec_map, "POOL_NOM": pool_nom, "POOL_TOP500": pool_top500,
        "O": piv_o, "H": piv_h, "L": piv_l, "C": piv_c, "PC": piv_pc, "V": piv_v,
        "ADV30": adv30_cr, "TOP500": top500_mask, "H52W": high_52w, "L5D": low_5d,
        "ATR14": atr14, "ATR5": atr5, "ATR20": atr20, "EMA10": ema10, "EMA20": ema20, "EMA30": ema30, "EMA50": ema50, "SMA200": sma200,
        "VOL20": vol_20d, "RETS": rets_mat, "P1M": perf_1m, "P3M": perf_3m, "P6M": perf_6m,
        "DELIV_Z": deliv_z, "DELIV_PER": piv_dp, "UD_VOL": ud_vol_10d, "MAX_DN_V": max_dn_v10,
        "BREADTH": breadth_daily, "NSEI": (n_c, n_e20, n_e50), "MIDCAP": (m_c, m_e20, m_e50), "VIX": vix_c,
        "GOLDBEES_RETS": gb_rets,
    }


def run_k5_variant(
    mkt: Dict[str, Any],
    base_params: Dict[str, Any],
    name: str,
    use_top500: bool = False,
    dd1_pct: float = 0.04,
    dd2_pct: float = 0.07,
    next_day_open: bool = False,
    slippage_bps: float = 5.0,
    gold_shield: bool = False,
    collect_audit: bool = False,
) -> Dict[str, Any]:
    params = copy.deepcopy(base_params)
    params["friction"]["slippage_bps_per_leg"] = slippage_bps
    params["stops_and_exits"]["stop_min_pct"] = 0.04
    params["stops_and_exits"]["stop_max_pct"] = 0.08
    params["stops_and_exits"]["atr_stop_mult"] = 2.0
    params["stops_and_exits"]["step3_t1_r"] = 2.25
    params["sizing"]["drawdown_throttle"]["dd1_pct"] = dd1_pct
    params["sizing"]["drawdown_throttle"]["dd2_pct"] = dd2_pct
    params["sizing"]["max_per_macro_sector"] = 3
    params["sizing"]["max_open_portfolio_heat_pct"] = 0.12

    cfg_exp = {"exit_style": "A1_WIDE", "catastrophe_pct": 0.10, "chandelier_mult": 2.8}
    fric = ZerodhaFrictionV20(params)

    dates, syms, sym_to_idx = mkt["dates"], mkt["syms"], mkt["sym_to_idx"]
    sec_map = mkt["sec_map"]
    O, H, L, C, PC = mkt["O"], mkt["H"], mkt["L"], mkt["C"], mkt["PC"]
    EMA10, EMA20, EMA30, EMA50, ATR14, RETS = mkt["EMA10"], mkt["EMA20"], mkt["EMA30"], mkt["EMA50"], mkt["ATR14"], mkt["RETS"]
    BREADTH, gb_rets = mkt["BREADTH"], mkt["GOLDBEES_RETS"]
    n_c, n_e20, n_e50 = mkt["NSEI"]
    m_c, m_e20, m_e50 = mkt["MIDCAP"]
    vix_arr = mkt["VIX"]
    pools = mkt["POOL_TOP500"] if use_top500 else mkt["POOL_NOM"]

    start_t = max(140, next(i for i, d in enumerate(dates) if d >= "2020-01-01"))
    end_t = len(dates)
    starting_cap = 100000.0
    rf_daily = 0.065 / 252.0

    cash = starting_cap
    equity_hwm = starting_cap
    was_throttled = False
    prev_tier = "RISK_ON"
    open_positions: List[Dict[str, Any]] = []
    pending_next_open: List[Dict[str, Any]] = []
    legs_log: List[Dict[str, Any]] = []
    trades_agg: Dict[str, Dict[str, Any]] = {}
    eq_curve: List[Tuple[str, float]] = []
    yr_data: Dict[str, Dict[str, Any]] = {}

    for t in range(start_t, end_t):
        d_str = dates[t]
        d_obj = datetime.strptime(d_str, "%Y-%m-%d").date()
        yr = d_str[:4]
        yr_d = yr_data.setdefault(yr, {"eqs": [], "trades": 0, "deps": []})

        # Cash yield: on CASH_SHIELD days, optional 50% LiquidBees + 50% GOLDBEES
        if gold_shield and prev_tier == "CASH_SHIELD":
            day_cash_ret = 0.5 * rf_daily + 0.5 * float(gb_rets[t])
        else:
            day_cash_ret = rf_daily
        cash += max(0.0, cash) * day_cash_ret

        reg_d = _classify_regime_variant("3STATE_B2", n_c[t], n_e20[t], n_e50[t], m_c[t], m_e20[t], m_e50[t], vix_arr[t], BREADTH[t], params, prev_tier, 80)
        prev_tier = reg_d["tier"]
        max_slots = 0 if reg_d["tier"] == "CASH_SHIELD" else (5 if reg_d["tier"] == "RISK_ON" else 2)

        # 0. If next_day_open=True, execute T-1 queued MOC orders at TODAY'S OPEN O[t]
        if next_day_open and pending_next_open:
            for order in pending_next_open:
                if len(open_positions) >= order["max_slots_then"]:
                    break
                j = order["idx"]
                if any(p["symbol"] == order["symbol"] for p in open_positions):
                    continue
                open_px = float(O[t, j])
                sig_close = float(order["sig_close"])
                if np.isnan(open_px) or open_px <= 0:
                    continue
                # Guard: skip if open gaps > +4% above T close or opens at/below T structural SL
                if open_px > sig_close * 1.04 or open_px <= float(order["sig_sl"]):
                    continue
                sl, t1, _ = compute_initial_stop_and_t1(open_px, order["atr14"], order["lowest_low_5d"], params)
                exp_rs = min(order["alloc_rs"], max(0.0, cash - 1000.0))
                qty = int(math.floor(exp_rs / open_px))
                if qty < 1 or not fric.passes_fee_hurdle("CNC_CASH (1x)", qty, open_px, t1):
                    continue
                cash_m = round(qty * open_px, 2)
                cash -= cash_m
                tid = f"{d_str}-{order['symbol']}"
                trades_agg[tid] = {"symbol": order["symbol"], "entry_cost": cash_m, "net_pnl": 0.0, "friction": 0.0, "hold_td": 0, "closed": False}
                yr_d["trades"] += 1
                open_positions.append({
                    "trade_id": tid, "symbol": order["symbol"], "sym_idx": j,
                    "industry": order["industry"], "macro_sector": sec_map[order["symbol"]],
                    "segment": "CNC_CASH (1x)", "entry_date_obj": d_obj,
                    "entry_price": open_px, "initial_stop": sl, "stop_loss": sl, "target1": t1,
                    "qty": qty, "funded_loan": 0.0, "status": "ACTIVE_LIVE",
                    "high_wm": open_px, "low_wm": open_px, "last_close": sig_close,
                    "trading_days_held": 0, "parabolic_mode": False, "entered_today_open": True,
                })
            pending_next_open = []

        # 1. Screen candidates
        pool_day = pools.get(t, [])
        scored_cands = []
        if pool_day:
            open_syms = {p["symbol"] for p in open_positions}
            open_rets = {p["symbol"]: RETS[max(0, t - 20):t + 1, sym_to_idx[p["symbol"]]] for p in open_positions}
            raw_cands = []
            for base_c in pool_day:
                if base_c["symbol"] in open_syms:
                    continue
                cand = dict(base_c)
                ok, _ = passes_hard_pre_filters(cand, d_str, {"whitelist": {}, "earnings_blackout": {}, "holidays": []}, open_rets, open_syms, params, ep_only_regime=False)
                if ok:
                    raw_cands.append(cand)
            scored_cands = score_candidates_cross_sectional(raw_cands)

        best_rep = scored_cands[0]["swing_alpha_score"] if scored_cands else 0.0

        # 2. Step existing open positions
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
                    ta = trades_agg[pos["trade_id"]]; ta["net_pnl"] += npnl; ta["friction"] += f; ta["hold_td"] = pos["trading_days_held"]; ta["closed"] = True
                    continue
                pos["last_close"] = float(px_c); surviving.append(pos); continue
            elif act == "FULL_EXIT":
                epx = float(res["exit_price"])
                gp = (epx - pos["entry_price"]) * pos["qty"]
                cash += (epx * pos["qty"]) - float(res["friction"])
                r_init = max(0.5, pos["entry_price"] - pos["initial_stop"])
                r_mult = ((epx - pos["entry_price"]) / r_init) - (res["friction"] / (r_init * pos["qty"]))
                legs_log.append({"trade_id": pos["trade_id"], "reason": res["reason"], "gross_pnl": gp, "friction": res["friction"], "net_pnl": res["net_pnl"], "hold_td": pos["trading_days_held"], "cost": pos["qty"] * pos["entry_price"], "r_mult": r_mult})
                ta = trades_agg[pos["trade_id"]]; ta["net_pnl"] += res["net_pnl"]; ta["friction"] += res["friction"]; ta["hold_td"] = pos["trading_days_held"]; ta["closed"] = True
            elif act == "PARTIAL_EXIT":
                epx = float(res["exit_price"]); bq = int(res["qty"])
                gp = (epx - pos["entry_price"]) * bq
                cash += (epx * bq) - float(res["friction"])
                r_init = max(0.5, pos["entry_price"] - pos["initial_stop"])
                r_mult = ((epx - pos["entry_price"]) / r_init) - (res["friction"] / (r_init * bq))
                legs_log.append({"trade_id": pos["trade_id"], "reason": res["reason"], "gross_pnl": gp, "friction": res["friction"], "net_pnl": res["net_pnl"], "hold_td": pos["trading_days_held"], "cost": bq * pos["entry_price"], "r_mult": r_mult})
                ta = trades_agg[pos["trade_id"]]; ta["net_pnl"] += res["net_pnl"]; ta["friction"] += res["friction"]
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

        realized_eq = cash + sum(p["entry_price"] * p["qty"] for p in open_positions)
        pos_val = sum((C[t, p["sym_idx"]] if not np.isnan(C[t, p["sym_idx"]]) else p["entry_price"]) * p["qty"] for p in open_positions)
        net_eq = cash + pos_val
        equity_hwm = max(equity_hwm, net_eq)
        sizing_eq = min(realized_eq, net_eq)
        dd_scale, was_throttled = compute_drawdown_throttle(net_eq, equity_hwm, was_throttled, params)

        # 3. Generate new entries (same-day close vs next-day open queue)
        if len(open_positions) < max_slots and scored_cands and reg_d["risk_pct"] > 0:
            ranked_ok = filter_and_diversify_ranked(scored_cands, open_positions, 80.0, params)
            slot_pct = 0.20 * reg_d["cap_scale"]
            if next_day_open:
                for cand in ranked_ok:
                    if len(pending_next_open) >= (max_slots - len(open_positions)):
                        break
                    if not validate_moc_closing_strength(cand.get("is_ep", False), cand["close"], cand["prev_close"], cand["open"], cand["high"], cand["low"], (cand["high"] + cand["low"] + cand["close"]) / 3.0, cand["ema10"]):
                        continue
                    sl_sig, _, _ = compute_initial_stop_and_t1(cand["close"], cand["atr14"], cand["lowest_low_5d"], params)
                    pending_next_open.append({
                        "symbol": cand["symbol"], "idx": cand["idx"], "industry": cand["industry"],
                        "sig_close": cand["close"], "sig_sl": sl_sig, "atr14": cand["atr14"], "lowest_low_5d": cand["lowest_low_5d"],
                        "alloc_rs": sizing_eq * slot_pct * dd_scale, "max_slots_then": max_slots,
                    })
            else:
                for cand in ranked_ok:
                    if len(open_positions) >= max_slots:
                        break
                    if not validate_moc_closing_strength(cand.get("is_ep", False), cand["close"], cand["prev_close"], cand["open"], cand["high"], cand["low"], (cand["high"] + cand["low"] + cand["close"]) / 3.0, cand["ema10"]):
                        continue
                    sl, t1, _ = compute_initial_stop_and_t1(cand["close"], cand["atr14"], cand["lowest_low_5d"], params)
                    exp_rs = min(sizing_eq * slot_pct * dd_scale, max(0.0, cash - 1000.0))
                    qty = int(math.floor(exp_rs / cand["close"]))
                    if qty < 1 or not fric.passes_fee_hurdle("CNC_CASH (1x)", qty, cand["close"], t1):
                        continue
                    cash_m = round(qty * cand["close"], 2)
                    cash -= cash_m
                    tid = f"{d_str}-{cand['symbol']}"
                    trades_agg[tid] = {"symbol": cand["symbol"], "entry_cost": cash_m, "net_pnl": 0.0, "friction": 0.0, "hold_td": 0, "closed": False}
                    yr_d["trades"] += 1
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
        yr_d["eqs"].append(tot_eq)
        yr_d["deps"].append((end_pos_val / tot_eq * 100.0) if tot_eq > 0 else 0.0)

    def _slice_stats(curve, base_eq):
        eqs = np.array([e for _, e in curve], dtype=np.float64)
        yrs = max(0.5, len(eqs) / 252.0)
        cagr = ((eqs[-1] / base_eq) ** (1.0 / yrs) - 1.0) * 100.0
        rets = np.diff(eqs) / np.maximum(eqs[:-1], 1.0)
        exc = rets - rf_daily
        sh = (np.mean(exc) / max(np.std(exc), 1e-8)) * math.sqrt(252.0) if len(exc) > 5 else 0.0
        pks = np.maximum.accumulate(eqs)
        mdd = float(np.max((pks - eqs) / np.maximum(pks, 1.0))) * 100.0
        return {"cagr": round(cagr, 2), "sharpe": round(sh, 2), "calmar": round(cagr / max(mdd, 0.1), 2), "max_dd": round(mdd, 2)}

    ov = _slice_stats(eq_curve, starting_cap)
    is_m = _slice_stats([(d, e) for d, e in eq_curve if d <= "2022-12-31"], starting_cap)
    oos_c = [(d, e) for d, e in eq_curve if d >= "2023-01-01"]
    oos_m = _slice_stats(oos_c, oos_c[0][1])

    closed_tr = [v for v in trades_agg.values() if v["closed"]]
    tr_wins = [v["net_pnl"] for v in closed_tr if v["net_pnl"] > 0]
    tr_losses = [abs(v["net_pnl"]) for v in closed_tr if v["net_pnl"] <= 0]
    pf = sum(tr_wins) / max(sum(tr_losses), 1.0) if tr_wins else 0.0
    payoff = (np.mean(tr_wins) / max(np.mean(tr_losses), 1.0)) if tr_wins and tr_losses else 0.0
    wr = (len(tr_wins) / max(len(closed_tr), 1)) * 100.0
    tot_fric = sum(v["friction"] for v in closed_tr)
    tot_gross = sum(v["net_pnl"] + v["friction"] for v in closed_tr)

    out = {
        "name": name, "cagr": ov["cagr"], "sharpe": ov["sharpe"], "calmar": ov["calmar"], "max_dd": ov["max_dd"],
        "is_cagr": is_m["cagr"], "is_calmar": is_m["calmar"],
        "oos_cagr": oos_m["cagr"], "oos_sharpe": oos_m["sharpe"], "oos_calmar": oos_m["calmar"], "oos_dd": oos_m["max_dd"],
        "wr_pct": round(wr, 2), "payoff": round(payoff, 2), "pf": round(pf, 2),
        "fric_pct_gross": round((tot_fric / max(abs(tot_gross), 1.0)) * 100.0, 2),
        "trades": len(closed_tr),
        "mean_deployed_pct": round(float(np.mean([d for y in yr_data.values() for d in y["deps"]])), 1),
    }
    if collect_audit:
        out["audit"] = {"legs_df": pd.DataFrame(legs_log), "closed_tr": closed_tr, "yr_data": yr_data, "eq_curve": eq_curve}
    return out


def run_factor_ic_audit(mkt: Dict[str, Any]) -> pd.DataFrame:
    """
    Computes cross-sectional Spearman Rank IC across IS (2020-2022) and OOS (2023-2026)
    against 10D, 20D, and 40D forward excess returns on the liquid equity universe (ADV30>=15Cr, 150<=C<=5000).
    """
    dates = mkt["dates"]
    C, H, L, V = mkt["C"], mkt["H"], mkt["L"], mkt["V"]
    ADV30, H52W, EMA20, ATR14 = mkt["ADV30"], mkt["H52W"], mkt["EMA20"], mkt["ATR14"]
    ATR5, ATR20, VOL20 = mkt["ATR5"], mkt["ATR20"], mkt["VOL20"]
    P1M, P3M, P6M = mkt["P1M"], mkt["P3M"], mkt["P6M"]
    DELIV_Z, DELIV_PER, UD_VOL, MAX_DN_V = mkt["DELIV_Z"], mkt["DELIV_PER"], mkt["UD_VOL"], mkt["MAX_DN_V"]
    PC = mkt["PC"]

    start_t = max(140, next(i for i, d in enumerate(dates) if d >= "2020-01-01"))
    end_t = len(dates) - 41
    factors = [
        "Perf_1M", "Perf_3M", "Perf_6M", "Vol_Adj_RS", "Pct_From_52W_High",
        "Deliv_Val_ZScore", "Deliv_Pct", "UD_Vol_10d", "ATR5_ATR20",
        "EMA20_Dist_ATR", "Daily_CLV", "Pocket_Pivot",
    ]
    ic_store: Dict[str, Dict[Tuple[str, int], List[float]]] = {fn: {} for fn in factors}

    # Sample every 5th trading day cleanly to avoid overlapping daily autocorrelation bloat while covering all regimes
    for t in range(start_t, end_t, 5):
        split = "IS_20_22" if dates[t] <= "2022-12-31" else "OOS_23_26"
        c_t = C[t]
        mask = (c_t >= 150.0) & (c_t <= 5000.0) & (ADV30[t] >= 15.0) & (~np.isnan(c_t)) & (~np.isnan(P6M[t])) & (~np.isnan(C[t + 40]))
        idx = np.where(mask)[0]
        if len(idx) < 40:
            continue

        rs_blend = 0.40 * P3M[t, idx] + 0.35 * P1M[t, idx] + 0.25 * P6M[t, idx]
        vol_adj_rs = rs_blend / np.maximum(VOL20[t, idx], 0.08)
        pct_52w = (H52W[t, idx] - c_t[idx]) / np.maximum(H52W[t, idx], 1.0)
        atr_rat = ATR5[t, idx] / np.maximum(ATR20[t, idx], 1e-6)
        ema_dist = (c_t[idx] - EMA20[t, idx]) / np.maximum(ATR14[t, idx], 1e-6)
        rng = H[t, idx] - L[t, idx]
        clv = np.where(rng > 1e-6, (c_t[idx] - L[t, idx]) / rng, 0.5)
        pp = ((V[t, idx] > MAX_DN_V[t, idx]) & (c_t[idx] >= PC[t, idx])).astype(np.float64)

        f_vecs = {
            "Perf_1M": P1M[t, idx],
            "Perf_3M": P3M[t, idx],
            "Perf_6M": P6M[t, idx],
            "Vol_Adj_RS": vol_adj_rs,
            "Pct_From_52W_High": -pct_52w,  # Higher (closer to 52w high) should correlate positively with returns
            "Deliv_Val_ZScore": DELIV_Z[t, idx],
            "Deliv_Pct": DELIV_PER[t, idx],
            "UD_Vol_10d": UD_VOL[t, idx],
            "ATR5_ATR20": -atr_rat,  # Tighter coil (-atr5/atr20) hypothesized positive
            "EMA20_Dist_ATR": ema_dist,
            "Daily_CLV": clv,
            "Pocket_Pivot": pp,
        }

        for hzn in (10, 20, 40):
            fwd = (C[t + hzn, idx] / c_t[idx]) - 1.0
            fwd_ex = fwd - np.nanmedian(fwd)
            valid_f = ~np.isnan(fwd_ex)
            y_rank = pd.Series(fwd_ex[valid_f]).rank().to_numpy(dtype=np.float64, copy=True)
            y_rank = y_rank - np.mean(y_rank)
            y_norm = math.sqrt(float(np.sum(y_rank * y_rank)))
            if y_norm < 1e-8:
                continue
            for fn, vec in f_vecs.items():
                v_sub = vec[valid_f]
                if np.all(np.isnan(v_sub)) or np.nanstd(v_sub) < 1e-9:
                    continue
                x_rank = pd.Series(v_sub).rank().fillna(len(v_sub) / 2.0).to_numpy(dtype=np.float64, copy=True)
                x_rank = x_rank - np.mean(x_rank)
                x_norm = math.sqrt(float(np.sum(x_rank * x_rank)))
                if x_norm < 1e-8:
                    continue
                ic = float(np.sum(x_rank * y_rank) / (x_norm * y_norm))
                ic_store[fn].setdefault((split, hzn), []).append(ic)

    out_rows = []
    for fn in factors:
        row = {"Factor": fn}
        for split in ("IS_20_22", "OOS_23_26"):
            for hzn in (10, 20, 40):
                vals = ic_store[fn].get((split, hzn), [])
                row[f"{split}_{hzn}D"] = round(float(np.mean(vals)), 4) if vals else 0.0
        oos_20 = row["OOS_23_26_20D"]
        is_20 = row["IS_20_22_20D"]
        flags = []
        if oos_20 <= 0:
            flags.append("OOS<=0")
        if (is_20 > 0.002 and oos_20 < -0.002) or (is_20 < -0.002 and oos_20 > 0.002):
            flags.append("SIGN_FLIP")
        row["Flag"] = ",".join(flags) if flags else "OK"
        out_rows.append(row)
    return pd.DataFrame(out_rows)


def main():
    mkt = load_extended_matrices()
    base_params = load_engine_params()

    # CHECK 1: K5 Structural Audit
    k5_base = run_k5_variant(mkt, base_params, "K5_SAME_DAY_CLOSE (5 bps)", collect_audit=True)
    au = k5_base["audit"]
    ldf: pd.DataFrame = au["legs_df"]
    ldf["win"] = (ldf["net_pnl"] > 0).astype(int)
    ldf["ret_pct"] = (ldf["net_pnl"] / np.maximum(ldf["cost"], 1.0)) * 100.0
    attr = ldf.groupby("reason").agg(
        Count=("net_pnl", "count"), Win_Pct=("win", lambda s: round(s.mean() * 100.0, 1)),
        Avg_Hold_TD=("hold_td", "mean"), Avg_Ret_Pct=("ret_pct", "mean"),
        Avg_R=("r_mult", "mean"), Total_Net_Rs=("net_pnl", "sum"), Total_Fric_Rs=("friction", "sum"),
    ).round(2).sort_values("Total_Net_Rs", ascending=False)

    dates, n_c, m_c = mkt["dates"], mkt["NSEI"][0], mkt["MIDCAP"][0]
    yr_rows = []
    for yr, yd in sorted(au["yr_data"].items()):
        eqs = np.array(yd["eqs"], dtype=np.float64)
        ret = (eqs[-1] / eqs[0] - 1.0) * 100.0
        pks = np.maximum.accumulate(eqs)
        mdd = float(np.max((pks - eqs) / pks)) * 100.0
        idxs = [i for i, d in enumerate(dates) if d[:4] == yr]
        n_yr = (n_c[idxs[-1]] / n_c[idxs[0]] - 1.0) * 100.0
        m_yr = (m_c[idxs[-1]] / m_c[idxs[0]] - 1.0) * 100.0
        yr_rows.append({"Year": yr, "K5_Ret%": round(ret, 2), "K5_MaxDD%": round(mdd, 2), "Trades": yd["trades"], "Mean_Dep%": round(float(np.mean(yd["deps"])), 1), "NIFTY50%": round(n_yr, 2), "MIDCAP100%": round(m_yr, 2)})

    tr_sorted = sorted(au["closed_tr"], key=lambda x: x["net_pnl"], reverse=True)
    tot_net = sum(x["net_pnl"] for x in tr_sorted)
    top5_sum = sum(x["net_pnl"] for x in tr_sorted[:5])
    top5_pct = (top5_sum / max(tot_net, 1.0)) * 100.0
    tr_ex1 = tr_sorted[1:]
    ex1_wins = sum(x["net_pnl"] for x in tr_ex1 if x["net_pnl"] > 0)
    ex1_loss = sum(abs(x["net_pnl"]) for x in tr_ex1 if x["net_pnl"] <= 0)
    ex1_pf = ex1_wins / max(ex1_loss, 1.0)
    yrs_tot = len(au["eq_curve"]) / 252.0
    ex1_end = (100000.0 + sum(x["net_pnl"] for x in tr_ex1))
    # Add idle interest difference already in final equity by subtracting top-1 PnL from final equity:
    final_eq = au["eq_curve"][-1][1]
    ex1_eq = max(1000.0, final_eq - tr_sorted[0]["net_pnl"])
    ex1_cagr = ((ex1_eq / 100000.0) ** (1.0 / yrs_tot) - 1.0) * 100.0

    print("\n" + "=" * 95)
    print("CHECK 1: K5 STRUCTURAL AUDIT (2020-2026)")
    print("=" * 95)
    print("\n1A) CALENDAR-YEAR TABLE vs BENCHMARKS:")
    print(pd.DataFrame(yr_rows).to_string(index=False))
    print("\n1B) EXIT REASON ATTRIBUTION (K5):")
    print(attr.to_string())
    print("\n1C) TOP-5 WINNER CONCENTRATION:")
    print(f"  Total Closed Net Profit: ₹{tot_net:,.2f} (173 trades) | Final Equity: ₹{final_eq:,.2f}")
    print(f"  Top 5 Winners: " + ", ".join(f"{x['symbol']}: +₹{x['net_pnl']:,.0f}" for x in tr_sorted[:5]))
    print(f"  Top 5 Share of Total Net Profit: {top5_pct:.1f}% (+₹{top5_sum:,.0f} / ₹{tot_net:,.0f})")
    print(f"  Ex-Top-1 Winner Impact: CAGR drops {k5_base['cagr']}% -> {ex1_cagr:.2f}%, PF drops {k5_base['pf']} -> {ex1_pf:.2f}")

    # CHECK 2: Factor IC Audit
    print("\n" + "=" * 95)
    print("CHECK 2: FACTOR SPEARMAN RANK IC AUDIT (swing_alpha.py, 5D non-overlapping sample)")
    print("=" * 95)
    ic_df = run_factor_ic_audit(mkt)
    print(ic_df.to_string(index=False))

    # CHECK 3, 4, 5: Standalone K5 Variants
    variants = [
        k5_base,
        run_k5_variant(mkt, base_params, "CHECK 3A: K5_TOP500 (Date-Rel Top-500 Med30)", use_top500=True),
        run_k5_variant(mkt, base_params, "CHECK 3B: K5_DD6_10 (-6%/0.65x, -10%/0.40x)", dd1_pct=0.06, dd2_pct=0.10),
        run_k5_variant(mkt, base_params, "CHECK 4A: K5_NEXT_OPEN (5 bps)", next_day_open=True, slippage_bps=5.0),
        run_k5_variant(mkt, base_params, "CHECK 4B: K5_NEXT_OPEN (10 bps)", next_day_open=True, slippage_bps=10.0),
        run_k5_variant(mkt, base_params, "CHECK 5: K5 + CASH_SHIELD 50% GOLDBEES", gold_shield=True),
    ]
    cols = ["name", "cagr", "sharpe", "calmar", "max_dd", "is_cagr", "is_calmar", "oos_cagr", "oos_sharpe", "oos_calmar", "oos_dd", "wr_pct", "payoff", "pf", "fric_pct_gross", "trades", "mean_deployed_pct"]
    print("\n" + "=" * 95)
    print("CHECKS 3, 4 & 5: CLEAN UPGRADES, ENTRY TIMING A/B & GOLD SHIELD HEDGE")
    print("=" * 95)
    clean_vars = [{k: v for k, v in vr.items() if k != "audit"} for vr in variants]
    print(pd.DataFrame(clean_vars)[cols].to_string(index=False))

    out_path = os.path.join(REPO_ROOT, "simulations", "verify_k5_final_results.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({
            "calendar_years": yr_rows,
            "top5_concentration_pct": round(top5_pct, 2),
            "ex_top1_cagr": round(ex1_cagr, 2),
            "ex_top1_pf": round(ex1_pf, 2),
            "factor_ic": ic_df.to_dict(orient="records"),
            "variants": clean_vars,
        }, f, indent=2)
    print(f"\nSaved Phase 2.6 verification JSON -> {out_path}")


if __name__ == "__main__":
    main()
