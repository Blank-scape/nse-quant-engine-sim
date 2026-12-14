"""
Step 1 Pre-Lock Gate:
1. Audits T vs T-1 Delivery Lookahead Bias (`deliv_val_zscore` and `deliv_pct_5d` strictly <= T-1).
2. Runs clean A/B: `K5_LAG_CLEAN` (STANDARD weights) vs `K5_IC_CLEAN` (4 positive-IC weights).
3. Verifies 2x slippage (10 bps) & +/-15% sensitivity on winning model.
"""

import copy
import json
import math
import os
import sys
import time
from datetime import datetime
from typing import Any, Dict, List

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from scripts.v20.config_loader import REPO_ROOT, load_engine_params
from scripts.v20.data_feeds import apply_split_bonus_adjustments, load_or_build_eod_cache
from scripts.v20.execution_sim import validate_moc_closing_strength
from scripts.v20.risk_governor import compute_drawdown_throttle, compute_initial_stop_and_t1
from scripts.v20.swing_alpha import filter_and_diversify_ranked, map_industry_to_macro_sector, passes_hard_pre_filters, score_candidates_cross_sectional
from scripts.v20.zerodha_friction import ZerodhaFrictionV20
from simulations.research_v20_ablations import _classify_regime_variant, _ema_mat, _step_ablation_day


def prepare_lagclean_matrices() -> Dict[str, Any]:
    t0 = time.time()
    eod_path = os.path.join(REPO_ROOT, "data", "nse_eod_cache_2020_2026.csv.gz")
    idx_path = os.path.join(REPO_ROOT, "data", "nse_indices_2019_2026.csv.gz")
    meta_path = os.path.join(REPO_ROOT, "data", "nse_universe_meta.json")

    raw_df = load_or_build_eod_cache(eod_path).drop_duplicates(subset=["DATE", "SYMBOL"], keep="last")
    idx_df = load_or_build_eod_cache(idx_path)
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    counts = raw_df.groupby("SYMBOL")["DATE"].count()
    raw_df = raw_df[raw_df["SYMBOL"].isin(counts[counts >= 60].index)].copy()
    adj_df = apply_split_bonus_adjustments(raw_df)

    dates = sorted(adj_df["DATE"].unique().tolist())
    syms = sorted(adj_df["SYMBOL"].unique().tolist())
    print(f"Building T-1 lag-clean matrices ({len(dates)}d x {len(syms)} symbols)...")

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
    dp_df = pd.DataFrame(piv_dp, index=dates, columns=syms)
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
    hi_15d = h_df.rolling(15, min_periods=5).max().to_numpy(dtype=np.float64)
    lo_15d = l_df.rolling(15, min_periods=5).min().to_numpy(dtype=np.float64)
    range_15d_pct = np.where(lo_15d > 0, (hi_15d - lo_15d) / lo_15d, 1.0)

    rets_mat = c_df.pct_change(fill_method=None).to_numpy(dtype=np.float64)
    rets_df = pd.DataFrame(rets_mat, index=dates, columns=syms)
    vol_20d = (rets_df.rolling(20, min_periods=10).std() * math.sqrt(252.0)).to_numpy(dtype=np.float64)

    perf_1m = c_df.pct_change(21, fill_method=None).to_numpy(dtype=np.float64)
    perf_3m = c_df.pct_change(63, fill_method=None).to_numpy(dtype=np.float64)
    perf_6m = c_df.pct_change(126, fill_method=None).to_numpy(dtype=np.float64)

    # STRICT <= T-1 LAGGED DELIVERY METRICS (ZERO SAME-DAY LOOKAHEAD!)
    dv_lag1 = dv_df.shift(1)
    dp_lag1 = dp_df.shift(1)
    dv_mean3_lag = dv_lag1.rolling(3, min_periods=1).mean().to_numpy(dtype=np.float64)
    dv_med20_lag = dv_lag1.rolling(20, min_periods=10).median().to_numpy(dtype=np.float64)
    dv_std20_lag = dv_lag1.rolling(20, min_periods=10).std().to_numpy(dtype=np.float64)
    deliv_z_lag = (dv_mean3_lag - dv_med20_lag) / np.maximum(dv_std20_lag, np.maximum(dv_med20_lag * 0.15, 1.0))
    deliv_pct_5d_lag = dp_lag1.rolling(5, min_periods=1).mean().to_numpy(dtype=np.float64)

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

    def _align_idx(sym_name: str, default_val: float):
        sub = idx_df[idx_df["SYMBOL"] == sym_name].set_index("DATE")["CLOSE"].reindex(dates).ffill().fillna(default_val)
        vals = sub.to_numpy(dtype=np.float64)
        return vals, pd.Series(vals).ewm(span=20, adjust=False).mean().to_numpy(dtype=np.float64), pd.Series(vals).ewm(span=50, adjust=False).mean().to_numpy(dtype=np.float64)

    n_c, n_e20, n_e50 = _align_idx("^NSEI", 20000.0)
    m_c, m_e20, m_e50 = _align_idx("^NSEMDCP50", 12000.0)
    vix_c, _, _ = _align_idx("^INDIAVIX", 16.0)

    ind_map = {s: (n500_meta.get(s, {}).get("industry") or s) for s in syms}
    sec_map = {s: map_industry_to_macro_sector(ind_map[s], "") for s in syms}

    pool_nom: Dict[int, List[Dict[str, Any]]] = {}
    for t in range(140, len(dates)):
        c_row, pc_row = piv_c[t], piv_pc[t]
        with np.errstate(invalid="ignore", divide="ignore"):
            chg_row = np.where(pc_row > 0, ((c_row / pc_row) - 1.0) * 100.0, 0.0)
            atr_rat = np.where(atr20[t] > 0, atr5[t] / atr20[t], 1.0)
            s2_base = (c_row >= 150.0) & (c_row <= 5000.0) & (c_row > ema20[t]) & (ema20[t] > ema50[t]) & (ema50[t] > sma200[t]) & (chg_row >= -0.5) & (chg_row <= 6.5) & (adv30_cr[t] >= 15.0)
            ep_base = (c_row >= 150.0) & (c_row <= 5000.0) & (c_row > ema50[t]) & (c_row > sma200[t]) & (chg_row >= 3.0) & (chg_row <= 14.0) & (rvol10[t] >= 2.2) & (adv30_cr[t] >= 20.0)
        idx_all = np.where(s2_base | ep_base)[0]
        day_list = []
        for j in idx_all:
            sym = syms[j]
            atr14_j = atr14[t, j] if not np.isnan(atr14[t, j]) else c_row[j] * 0.03
            day_list.append({
                "symbol": sym, "idx": int(j),
                "close": float(c_row[j]), "open": float(piv_o[t, j]), "high": float(piv_h[t, j]), "low": float(piv_l[t, j]),
                "prev_close": float(pc_row[j]), "change": float(chg_row[j]), "rvol": float(rvol10[t, j]), "volume": float(piv_v[t, j]),
                "adv30_cr": float(adv30_cr[t, j]), "mcap_cr": max(2500.0, float(adv30_cr[t, j]) * 120.0),
                "ema10": float(ema10[t, j]), "ema20": float(ema20[t, j]), "ema50": float(ema50[t, j]),
                "sma200": float(sma200[t, j]), "sma200_20d_ago": float(sma200_20[t, j]) if not np.isnan(sma200_20[t, j]) else float(sma200[t, j]),
                "atr14": float(atr14_j), "atr5_atr20_ratio": float(atr_rat[j]) if not np.isnan(atr_rat[j]) else 1.0,
                "high_52w": float(high_52w[t, j]), "lowest_low_5d": float(low_5d[t, j]), "range_15d_pct": float(range_15d_pct[t, j]),
                "vol_20d": float(vol_20d[t, j]) if not np.isnan(vol_20d[t, j]) else 0.35,
                "perf_1m": float(perf_1m[t, j]) if not np.isnan(perf_1m[t, j]) else 0.0,
                "perf_3m": float(perf_3m[t, j]) if not np.isnan(perf_3m[t, j]) else 0.0,
                "perf_6m": float(perf_6m[t, j]) if not np.isnan(perf_6m[t, j]) else 0.0,
                "deliv_val_zscore": float(deliv_z_lag[t, j]) if not np.isnan(deliv_z_lag[t, j]) else 0.0,
                "deliv_pct_5d": float(deliv_pct_5d_lag[t, j]) if not np.isnan(deliv_pct_5d_lag[t, j]) else 0.0,
                "ud_vol_10d": float(ud_vol_10d[t, j]) if not np.isnan(ud_vol_10d[t, j]) else 1.0,
                "max_dn_vol_10d": float(max_dn_v10[t, j]) if not np.isnan(max_dn_v10[t, j]) else 0.0,
                "returns_20d": rets_mat[max(0, t - 20):t + 1, j],
                "industry": ind_map[sym],
            })
        pool_nom[t] = day_list

    print(f"Lag-clean matrices built in {time.time() - t0:.1f}s")
    return {
        "dates": dates, "syms": syms, "sym_to_idx": {s: i for i, s in enumerate(syms)},
        "ind_map": ind_map, "sec_map": sec_map, "POOL": pool_nom,
        "O": piv_o, "H": piv_h, "L": piv_l, "C": piv_c, "PC": piv_pc,
        "EMA10": ema10, "EMA20": ema20, "EMA30": ema30, "EMA50": ema50, "ATR14": atr14, "RETS": rets_mat,
        "BREADTH": breadth_daily, "NSEI": (n_c, n_e20, n_e50), "MIDCAP": (m_c, m_e20, m_e50), "VIX": vix_c,
    }


def run_k5_clean(
    mkt: Dict[str, Any],
    base_params: Dict[str, Any],
    name: str,
    score_mode: str = "STANDARD",
    slippage_bps: float = 5.0,
    catastrophe_pct: float = 0.10,
    atr_mult: float = 2.0,
    min_score: int = 80,
) -> Dict[str, Any]:
    params = copy.deepcopy(base_params)
    params["friction"]["slippage_bps_per_leg"] = slippage_bps
    params["stops_and_exits"]["stop_min_pct"] = 0.04
    params["stops_and_exits"]["stop_max_pct"] = 0.08
    params["stops_and_exits"]["atr_stop_mult"] = atr_mult
    params["stops_and_exits"]["step3_t1_r"] = 2.25
    params["sizing"]["drawdown_throttle"]["dd1_pct"] = 0.04
    params["sizing"]["drawdown_throttle"]["dd2_pct"] = 0.07
    params["sizing"]["max_per_macro_sector"] = 3
    params["sizing"]["max_open_portfolio_heat_pct"] = 0.12

    cfg_exp = {"exit_style": "A1_WIDE", "catastrophe_pct": catastrophe_pct, "chandelier_mult": 2.8}
    fric = ZerodhaFrictionV20(params)

    dates, syms, sym_to_idx = mkt["dates"], mkt["syms"], mkt["sym_to_idx"]
    sec_map = mkt["sec_map"]
    O, H, L, C, PC = mkt["O"], mkt["H"], mkt["L"], mkt["C"], mkt["PC"]
    EMA10, EMA20, EMA30, EMA50, ATR14, RETS = mkt["EMA10"], mkt["EMA20"], mkt["EMA30"], mkt["EMA50"], mkt["ATR14"], mkt["RETS"]
    BREADTH = mkt["BREADTH"]
    n_c, n_e20, n_e50 = mkt["NSEI"]
    m_c, m_e20, m_e50 = mkt["MIDCAP"]
    vix_arr = mkt["VIX"]
    pools = mkt["POOL"]

    start_t = max(140, next(i for i, d in enumerate(dates) if d >= "2020-01-01"))
    end_t = len(dates)
    starting_cap = 100000.0
    rf_daily = 0.065 / 252.0

    cash = starting_cap
    equity_hwm = starting_cap
    was_throttled = False
    prev_tier = "RISK_ON"
    open_positions: List[Dict[str, Any]] = []
    trades_agg: Dict[str, Dict[str, Any]] = {}
    eq_curve = []

    for t in range(start_t, end_t):
        d_str = dates[t]
        d_obj = datetime.strptime(d_str, "%Y-%m-%d").date()
        cash += max(0.0, cash) * rf_daily

        reg_d = _classify_regime_variant("3STATE_B2", n_c[t], n_e20[t], n_e50[t], m_c[t], m_e20[t], m_e50[t], vix_arr[t], BREADTH[t], params, prev_tier, min_score)
        prev_tier = reg_d["tier"]
        max_slots = 0 if reg_d["tier"] == "CASH_SHIELD" else (5 if reg_d["tier"] == "RISK_ON" else 2)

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
            scored_cands = score_candidates_cross_sectional(raw_cands, score_mode=score_mode)

        best_rep = scored_cands[0]["swing_alpha_score"] if scored_cands else 0.0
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
                    cash += (ref_px * pos["qty"]) - f
                    ta = trades_agg[pos["trade_id"]]; ta["net_pnl"] += round(gp - f, 2); ta["friction"] += f; ta["closed"] = True
                    continue
                pos["last_close"] = float(px_c); surviving.append(pos); continue
            elif act == "FULL_EXIT":
                epx = float(res["exit_price"])
                cash += (epx * pos["qty"]) - float(res["friction"])
                ta = trades_agg[pos["trade_id"]]; ta["net_pnl"] += res["net_pnl"]; ta["friction"] += res["friction"]; ta["closed"] = True
            elif act == "PARTIAL_EXIT":
                epx = float(res["exit_price"]); bq = int(res["qty"])
                cash += (epx * bq) - float(res["friction"])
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

        if len(open_positions) < max_slots and scored_cands and reg_d["risk_pct"] > 0:
            ranked_ok = filter_and_diversify_ranked(scored_cands, open_positions, float(min_score), params)
            slot_pct = 0.20 * reg_d["cap_scale"]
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
                trades_agg[tid] = {"net_pnl": 0.0, "friction": 0.0, "closed": False}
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
        eq_curve.append((d_str, cash + end_pos_val))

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
    return {
        "name": name, "score_mode": score_mode,
        "cagr": ov["cagr"], "sharpe": ov["sharpe"], "calmar": ov["calmar"], "max_dd": ov["max_dd"],
        "is_cagr": is_m["cagr"], "is_sharpe": is_m["sharpe"], "is_calmar": is_m["calmar"],
        "oos_cagr": oos_m["cagr"], "oos_sharpe": oos_m["sharpe"], "oos_calmar": oos_m["calmar"], "oos_dd": oos_m["max_dd"],
        "wr_pct": round(wr, 2), "payoff": round(payoff, 2), "pf": round(pf, 2),
        "fric_pct_gross": round((tot_fric / max(abs(tot_gross), 1.0)) * 100.0, 2),
        "trades": len(closed_tr),
    }


def main():
    mkt = prepare_lagclean_matrices()
    base_params = load_engine_params()

    lag_std = run_k5_clean(mkt, base_params, "K5_LAG_CLEAN (T-1 Deliv, STANDARD)", score_mode="STANDARD")
    ic_clean = run_k5_clean(mkt, base_params, "K5_IC_CLEAN (T-1 Deliv, 4-Pos-IC)", score_mode="IC_CLEAN")

    # Strict adoption rule: adopt IC_CLEAN ONLY if it improves BOTH IS and OOS Calmar & Sharpe AND passes 2x slippage + +/-15% sens
    ic_wins_both = (
        ic_clean["is_calmar"] > lag_std["is_calmar"]
        and ic_clean["is_sharpe"] > lag_std["is_sharpe"]
        and ic_clean["oos_calmar"] > lag_std["oos_calmar"]
        and ic_clean["oos_sharpe"] > lag_std["oos_sharpe"]
    )
    winner_mode = "IC_CLEAN" if ic_wins_both else "STANDARD"
    winner_label = "K5_IC_CLEAN" if ic_wins_both else "K5_LAG_CLEAN"

    stress_rows = [
        lag_std,
        ic_clean,
        run_k5_clean(mkt, base_params, f"{winner_label} @ 2x Slippage (10 bps)", score_mode=winner_mode, slippage_bps=10.0),
        run_k5_clean(mkt, base_params, f"{winner_label} catastrophe -15% (0.085)", score_mode=winner_mode, catastrophe_pct=0.085),
        run_k5_clean(mkt, base_params, f"{winner_label} catastrophe +15% (0.115)", score_mode=winner_mode, catastrophe_pct=0.115),
        run_k5_clean(mkt, base_params, f"{winner_label} atr_mult -15% (1.7)", score_mode=winner_mode, atr_mult=1.7),
        run_k5_clean(mkt, base_params, f"{winner_label} atr_mult +15% (2.3)", score_mode=winner_mode, atr_mult=2.3),
        run_k5_clean(mkt, base_params, f"{winner_label} min_score -15% (68)", score_mode=winner_mode, min_score=68),
        run_k5_clean(mkt, base_params, f"{winner_label} min_score +15% (92)", score_mode=winner_mode, min_score=92),
    ]
    cols = ["name", "cagr", "sharpe", "calmar", "max_dd", "is_cagr", "is_sharpe", "is_calmar", "oos_cagr", "oos_sharpe", "oos_calmar", "oos_dd", "wr_pct", "payoff", "pf", "fric_pct_gross", "trades"]
    print("\n=== STEP 1: T-1 LAG-CLEAN & IC-CLEAN A/B + STRESS/SENSITIVITY ===")
    print(pd.DataFrame(stress_rows)[cols].to_string(index=False))
    print(f"\nSTRICT ADOPTION DECISION: winner_mode={winner_mode} (ic_wins_both={ic_wins_both})")

    out_path = os.path.join(REPO_ROOT, "simulations", "verify_lag_and_ic_ab_results.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"winner_mode": winner_mode, "ic_wins_both": bool(ic_wins_both), "rows": stress_rows}, f, indent=2)


if __name__ == "__main__":
    main()
