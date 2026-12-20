"""
Exact 1-to-1 Mathematical Core for `v21.0 APEX-CORE` (`CLEAN_APEX_CNC_1.0x`, `scripts/v21/apex_engine.py`).
Matches `verify_champ_c_clean.py` / `alpha_arena_5engines.py` / `factor_factory.py` bit-for-bit:
- Pure INE* equities, 30D ADV >= Rs 15 Cr (lagged T-1), Close in [150, 5000], lock_freq_20d < 0.25
- 5 orthogonal positive-IC pillars with EQUAL_RANK percentile average:
  1. Vol_Adj_Mom_12M      (ret_12_skip_1 / max(vol_120d, 0.08))
  2. Pct_From_52W_High    (-max(0, (hi_252 - C) / max(hi_252, 1e-6)))
  3. Inst_Delivery_Conviction (cs_rank(dv_z_lag) * cs_rank(dp_5d_lag))
  4. Deliv_Pct_20D        (dp_20d_lag)
  5. Idio_Mom_6M          (ret_6m - beta60 * nsei_6m)
- Continuous Breadth/Trend Exposure Scaler computed strictly from <= T-1 Bhavcopy:
  0.30*(Nifty>EMA50) + 0.25*(Mid50>EMA50) + 0.30*clamp((br50-20)/45) + 0.15*clamp((br200-25)/40)
"""

import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

PILLARS = [
    "Vol_Adj_Mom_12M",
    "Pct_From_52W_High",
    "Inst_Delivery_Conviction",
    "Deliv_Pct_20D",
    "Idio_Mom_6M",
]


def _ema_mat(arr: np.ndarray, span: int) -> np.ndarray:
    t_len, n_syms = arr.shape
    out = np.full((t_len, n_syms), np.nan, dtype=np.float64)
    if t_len == 0:
        return out
    alpha = 2.0 / (span + 1.0)
    last = arr[0].copy()
    out[0] = last
    for t in range(1, t_len):
        cur = arr[t]
        vc = ~np.isnan(cur)
        vl = ~np.isnan(last)
        nxt = last.copy()
        both = vc & vl
        nxt[both] = (cur[both] * alpha) + (last[both] * (1.0 - alpha))
        init_only = vc & (~vl)
        nxt[init_only] = cur[init_only]
        out[t] = nxt
        last = nxt
    return out


def _cs_rank_mat(mat: np.ndarray, mask: np.ndarray) -> np.ndarray:
    t_len, n_syms = mat.shape
    out = np.full((t_len, n_syms), np.nan, dtype=np.float32)
    for t in range(t_len):
        m = mask[t] & np.isfinite(mat[t])
        cnt = int(m.sum())
        if cnt < 20:
            continue
        vals = mat[t, m]
        order = np.argsort(vals, kind="mergesort")
        ranks = np.empty(cnt, dtype=np.float64)
        ranks[order] = np.linspace(0.0, 1.0, cnt)
        if cnt != len(np.unique(vals)):
            ranks = pd.Series(vals).rank(method="average").to_numpy()
            ranks = (ranks - 1.0) / max(cnt - 1, 1)
        out[t, m] = ranks.astype(np.float32)
    return out


def compute_apex_panel_signals(
    panel: Dict[str, Any],
    min_adv_cr: float = 15.0,
    min_price: float = 150.0,
    max_price: float = 5000.0,
    min_hist_days: int = 60,
    max_lock_freq_20d: float = 0.25,
) -> Dict[str, Any]:
    """
    Computes exact `CLEAN_APEX_CNC_1.0x` matrices matching `alpha_arena_5engines.prepare_apex_features`
    and `factor_factory.compute_factors_and_targets` bit-for-bit.
    """
    H, L, C, TV, DP, DV = panel["H"], panel["L"], panel["C"], panel["TV"], panel["DP"], panel["DV"]
    nsei, mid50 = panel["nsei"], panel["mid50"]
    dates = panel["dates"]
    t_len = len(dates)

    c_df = pd.DataFrame(C)
    h_df = pd.DataFrame(H)
    dp_lag = pd.DataFrame(DP).shift(1)
    dv_lag = pd.DataFrame(DV).shift(1)
    tv_lag = pd.DataFrame(TV).shift(1)

    adv30_lag = tv_lag.rolling(30, min_periods=15).mean().to_numpy()
    adv30_cr = np.nan_to_num(adv30_lag / 1e7, nan=min_adv_cr)
    hist_cnt = c_df.notna().cumsum().to_numpy()

    # Base eligibility mask (used inside factor_factory for Inst_Delivery_Conviction)
    elig_factor = (
        (hist_cnt >= min_hist_days)
        & np.isfinite(C) & (C >= min_price) & (C <= max_price)
        & np.isfinite(adv30_lag) & (adv30_lag >= min_adv_cr * 1e7)
    )

    # Arena eligibility mask (adds 20D zero-range lock trap filter)
    zero_rng = ((H - L) <= 1e-4).astype(np.float64)
    lock_freq = pd.DataFrame(zero_rng).shift(1).rolling(20, min_periods=10).mean().to_numpy()
    elig = elig_factor & (np.nan_to_num(lock_freq, nan=0.0) < max_lock_freq_20d)

    ret_1d_df = c_df.pct_change(fill_method=None)
    nsei_ret = pd.Series(nsei).pct_change(fill_method=None).to_numpy()

    vol_120d = (ret_1d_df.rolling(120, min_periods=60).std() * math.sqrt(252.0)).to_numpy()
    ema50 = _ema_mat(C, 50)
    sma200 = c_df.rolling(200, min_periods=120).mean().to_numpy()

    # Pillar 1: Vol_Adj_Mom_12M
    ret_12_skip_1 = (c_df.shift(21) / c_df.shift(252) - 1.0).to_numpy()
    vol_adj_12m = ret_12_skip_1 / np.maximum(vol_120d, 0.08)

    # Pillar 2: Pct_From_52W_High
    hi_252 = h_df.rolling(252, min_periods=60).max().to_numpy()
    pct_52h = -np.maximum(0.0, (hi_252 - C) / np.maximum(hi_252, 1e-6))

    # Pillar 3 & 4: Institutional Delivery Conviction & 20D Delivery % (strictly <= T-1!)
    dp_5d = dp_lag.rolling(5, min_periods=3).mean().to_numpy()
    dp_20d = dp_lag.rolling(20, min_periods=10).mean().to_numpy()
    dv_3d = dv_lag.rolling(3, min_periods=2).mean()
    dv_med20 = dv_lag.rolling(20, min_periods=10).median()
    dv_std20 = dv_lag.rolling(20, min_periods=10).std().replace(0.0, np.nan)
    dv_z = ((dv_3d - dv_med20) / dv_std20).clip(-4.0, 6.0).to_numpy()

    r_dvz = _cs_rank_mat(dv_z, elig_factor)
    r_dp5 = _cs_rank_mat(dp_5d, elig_factor)
    inst_deliv_conv = (r_dvz * r_dp5).astype(np.float64)

    # Pillar 5: Idiosyncratic 6M Momentum (residual vs 60D Beta * Nifty50 6M)
    ret_6m = c_df.pct_change(126, fill_method=None).to_numpy()
    nsei_s = pd.Series(nsei_ret)
    nsei_var60 = nsei_s.rolling(60, min_periods=30).var().to_numpy()[:, None]
    cov60 = ret_1d_df.rolling(60, min_periods=30).cov(nsei_s).to_numpy()
    beta60 = np.clip(cov60 / np.maximum(nsei_var60, 1e-8), -0.5, 3.0)
    nsei_6m = pd.Series(nsei).pct_change(126, fill_method=None).to_numpy()[:, None]
    idio_mom_6m = ret_6m - (beta60 * nsei_6m)

    pillar_mats = {
        "Vol_Adj_Mom_12M": vol_adj_12m,
        "Pct_From_52W_High": pct_52h,
        "Inst_Delivery_Conviction": inst_deliv_conv,
        "Deliv_Pct_20D": dp_20d,
        "Idio_Mom_6M": idio_mom_6m,
    }
    ranks = [_cs_rank_mat(pillar_mats[p], elig) for p in PILLARS]
    r_stack = np.stack(ranks, axis=-1)
    valid_all = np.sum(np.isfinite(r_stack), axis=-1) == len(PILLARS)
    base_eq_score = np.full_like(C, np.nan, dtype=np.float64)
    with np.errstate(all="ignore"):
        base_eq_score[valid_all] = np.nanmean(r_stack[valid_all], axis=-1)

    # Continuous Breadth/Trend Exposure Scaler
    nsei_ema50 = pd.Series(nsei).ewm(span=50, adjust=False).mean().to_numpy()
    mid_ema50 = pd.Series(mid50).ewm(span=50, adjust=False).mean().to_numpy()
    tier = np.full(t_len, "RISK_ON", dtype=object)
    breadth50 = np.full(t_len, 50.0, dtype=np.float64)
    breadth200 = np.full(t_len, 50.0, dtype=np.float64)
    cont_scale = np.full(t_len, 1.0, dtype=np.float64)

    for t in range(t_len):
        m = elig[t] & np.isfinite(ema50[t])
        cnt = int(m.sum())
        br50 = (float((C[t, m] > ema50[t, m]).sum()) / cnt * 100.0) if cnt >= 20 else 50.0
        m2 = elig[t] & np.isfinite(sma200[t])
        cnt2 = int(m2.sum())
        br200 = (float((C[t, m2] > sma200[t, m2]).sum()) / cnt2 * 100.0) if cnt2 >= 20 else 50.0
        breadth50[t] = br50
        breadth200[t] = br200

        if np.isfinite(nsei[t]) and np.isfinite(nsei_ema50[t]):
            if nsei[t] < nsei_ema50[t] and br50 < 30.0:
                tier[t] = "CASH_SHIELD"
            elif nsei[t] > nsei_ema50[t] and br50 >= 45.0:
                tier[t] = "RISK_ON"
            else:
                tier[t] = "CAUTION"
            n_ok = 1.0 if nsei[t] > nsei_ema50[t] else 0.0
        else:
            tier[t] = "CAUTION"
            n_ok = 0.0

        m_ok = 1.0 if (np.isfinite(mid50[t]) and np.isfinite(mid_ema50[t]) and mid50[t] > mid_ema50[t]) else 0.0
        b50_s = max(0.0, min(1.0, (br50 - 20.0) / 45.0))
        b200_s = max(0.0, min(1.0, (br200 - 25.0) / 40.0))
        cont_scale[t] = round(max(0.0, min(1.0, 0.30 * n_ok + 0.25 * m_ok + 0.30 * b50_s + 0.15 * b200_s)), 3)

    return {
        "dates": dates,
        "syms": panel["syms"],
        "C": C,
        "ema50": ema50,
        "sma200": sma200,
        "elig": elig,
        "adv30_cr": adv30_cr,
        "base_eq_score": base_eq_score,
        "pillar_mats": pillar_mats,
        "pillar_ranks": dict(zip(PILLARS, ranks)),
        "tier": tier,
        "breadth50": breadth50,
        "breadth200": breadth200,
        "cont_scale": cont_scale,
        "nsei": nsei,
        "nsei_ema50": nsei_ema50,
        "mid50": mid50,
        "mid_ema50": mid_ema50,
    }


def rank_snapshot_at_idx(
    signals: Dict[str, Any],
    idx: int,
    reg_idx: Optional[int] = None,
    slots: int = 10,
    whitelist: Optional[Dict[str, Any]] = None,
    earnings_blackout: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Returns full ranked snapshot at bar `idx` with regime/cont_scale read strictly from `reg_idx`
    (defaults to `max(0, idx - 1)` to enforce zero same-day breadth lookahead!).
    """
    r_idx = max(0, idx - 1) if reg_idx is None else reg_idx
    syms = signals["syms"]
    C = signals["C"]
    ema50 = signals["ema50"]
    score = signals["base_eq_score"][idx]
    elig = signals["elig"][idx]
    adv = signals["adv30_cr"][idx]

    mask = elig & np.isfinite(score) & np.isfinite(C[idx]) & (C[idx] > 0)
    cand_idxs = np.where(mask)[0]
    ordered = [int(x) for x in cand_idxs[np.argsort(score[cand_idxs])[::-1]]] if len(cand_idxs) else []

    ranked: List[Dict[str, Any]] = []
    rank_map: Dict[str, int] = {}
    for rank_i, si in enumerate(ordered, start=1):
        sym = str(syms[si]).upper()
        rank_map[sym] = rank_i
        px = float(C[idx, si])
        e50 = float(ema50[idx, si]) if np.isfinite(ema50[idx, si]) else float("nan")
        above_e50 = bool(np.isfinite(e50) and px > e50)
        wl_ok = True if not whitelist else (sym in whitelist)
        earn_ok = True if not earnings_blackout else (sym not in earnings_blackout)
        ranked.append({
            "rank": rank_i,
            "symbol": sym,
            "score": round(float(score[si]), 6),
            "close": round(px, 2),
            "ema50": round(e50, 2) if np.isfinite(e50) else None,
            "above_ema50": above_e50,
            "adv30_cr": round(float(adv[si]), 2),
            "whitelist_ok": wl_ok,
            "earnings_ok": earn_ok,
            "pillars": {
                p: round(float(signals["pillar_ranks"][p][idx, si]), 4)
                for p in PILLARS
                if np.isfinite(signals["pillar_ranks"][p][idx, si])
            },
        })

    cont_scale = float(signals["cont_scale"][r_idx])
    target_slots = max(0, int(round(slots * cont_scale)))
    return {
        "signal_date": signals["dates"][idx],
        "regime_date": signals["dates"][r_idx],
        "regime_tier": str(signals["tier"][r_idx]),
        "cont_scale": round(cont_scale, 3),
        "breadth50_pct": round(float(signals["breadth50"][r_idx]), 2),
        "breadth200_pct": round(float(signals["breadth200"][r_idx]), 2),
        "target_slots": target_slots,
        "eligible_count": int(elig.sum()),
        "scored_count": len(ranked),
        "ranked": ranked,
        "rank_map": rank_map,
    }


def plan_rebalance_actions(
    snapshot: Dict[str, Any],
    open_positions: List[Dict[str, Any]],
    params: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Pure deterministic `CLEAN_APEX_CNC_1.0x` rebalance planner:
    - Exits held positions if `target_slots == 0`, `rank > exit_below_rank` (35), or `close < ema50`.
    - If still above `target_slots`, trims worst-ranked held positions first.
    - Selects replacement buy candidates (strictly `above_ema50`, `whitelist_ok`, `earnings_ok`,
      not currently held) up to `needed + backup_candidates`.
    """
    p_cfg = params["portfolio"]
    exit_below = int(p_cfg["exit_below_rank"])
    backups = int(p_cfg.get("backup_candidates", 4))
    target_slots = int(snapshot["target_slots"])
    rmap = snapshot["rank_map"]
    by_sym = {r["symbol"]: r for r in snapshot["ranked"]}

    planned_exits: List[Dict[str, Any]] = []
    surviving: List[Dict[str, Any]] = []
    for pos in open_positions:
        sym = str(pos["symbol"]).upper()
        info = by_sym.get(sym)
        rk = rmap.get(sym, 9999)
        below_e50 = (info is not None and info["ema50"] is not None and info["close"] < info["ema50"])
        if pos.get("status") == "CORP_ACTION_HOLD":
            surviving.append(pos)
            continue
        reason = None
        if target_slots == 0:
            reason = "REGIME_SCALE_ZERO"
        elif rk > exit_below:
            reason = f"RANK_DROP_{rk}_GT_{exit_below}"
        elif below_e50:
            reason = "CLOSE_BELOW_EMA50"
        if reason:
            planned_exits.append({"symbol": sym, "trade_id": pos.get("trade_id"), "rank": rk, "reason": reason})
        else:
            surviving.append(pos)

    # Trim worst-ranked survivors if over target_slots
    while len(surviving) > target_slots:
        worst = max(surviving, key=lambda x: rmap.get(str(x["symbol"]).upper(), 9999))
        surviving.remove(worst)
        sym = str(worst["symbol"]).upper()
        planned_exits.append({
            "symbol": sym,
            "trade_id": worst.get("trade_id"),
            "rank": rmap.get(sym, 9999),
            "reason": f"TRIM_TO_TARGET_{target_slots}",
        })

    surv_syms = {str(p["symbol"]).upper() for p in surviving}
    exited_syms = {e["symbol"] for e in planned_exits}
    needed_slots = max(0, target_slots - len(surviving))

    # Build new replacement buy candidates (+ backup ranks for veto fallback)
    enter_cap = max(int(p_cfg.get("enter_top_rank", 12)), needed_slots + backups + 10)
    buy_candidates: List[Dict[str, Any]] = []
    if needed_slots > 0:
        for row in snapshot["ranked"]:
            if len(buy_candidates) >= needed_slots + backups:
                break
            sym = row["symbol"]
            if sym in surv_syms or sym in exited_syms:
                continue
            if not row["above_ema50"] or not row["whitelist_ok"] or not row["earnings_ok"]:
                continue
            # Prefer clean top-ranked stocks; allow walking down if earlier slots are held/vetoed
            if len(buy_candidates) < needed_slots + backups and row["rank"] <= max(enter_cap, 40):
                buy_candidates.append(row)

    return {
        "planned_exits": planned_exits,
        "surviving_symbols": sorted(surv_syms),
        "needed_slots": needed_slots,
        "buy_candidates": buy_candidates,
        "target_slots": target_slots,
    }
