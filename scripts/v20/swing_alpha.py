"""
100-Point Cross-Sectional Percentile Swing Alpha Scorer & Hard Pre-Filters (v20.0.1).
Zero intraday microstructure noise; uses Industry-first macro mapping, correlation guard,
and multi-layer earnings blackout.
"""

from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np


def map_industry_to_macro_sector(industry: str, tv_sector: str = "") -> str:
    """
    Maps TradingView `industry` FIRST so Real Estate never gets dumped into NIFTY_BANK/Financials,
    and Infrastructure / Industrial Engineering are cleanly separated.
    """
    ind = str(industry or "").lower()
    sec = str(tv_sector or "").lower()

    if any(k in ind for k in ("real estate", "reit", "housing construction", "homebuilding", "realty")):
        return "NIFTY_REALTY"
    if any(k in ind for k in ("bank", "nbfc", "finance", "lending", "insurance", "brokerage", "investment", "asset management", "capital market")):
        return "NIFTY_FINANCIALS"
    if any(k in ind for k in ("software", "it services", "internet", "technology services", "fintech", "semiconductor", "computer")):
        return "NIFTY_IT"
    if any(k in ind for k in ("pharma", "biotech", "hospital", "healthcare", "medical", "diagnostic", "life sciences")):
        return "NIFTY_PHARMA"
    if any(k in ind for k in ("auto", "tyre", "tire", "ev ", "motor vehicle", "automotive")):
        return "NIFTY_AUTO"
    if any(k in ind for k in ("steel", "aluminium", "metal", "mining", "coal", "copper", "zinc")):
        return "NIFTY_METAL"
    if any(k in ind for k in ("chemical", "specialty chem", "agrochem", "fertilizer", "petrochem")):
        return "NIFTY_CHEMICALS"
    if any(k in ind for k in ("aerospace", "defense", "defence", "electronic equip", "electrical", "cable", "power", "railway", "engineering", "capital goods", "machinery")):
        return "NIFTY_CAPITAL_GOODS"
    if any(k in ind for k in ("oil", "gas", "refining", "energy", "solar", "renewable")):
        return "NIFTY_ENERGY"
    if any(k in ind for k in ("fmcg", "packaged food", "beverage", "household", "personal product", "tobacco", "retail", "consumer")):
        return "NIFTY_FMCG_CONSUMER"
    if any(k in ind for k in ("cement", "infra", "logistics", "port", "shipping", "construction")):
        return "NIFTY_INFRA"
    if any(k in ind for k in ("telecom", "media", "broadcasting")):
        return "NIFTY_TELECOM_MEDIA"

    if "finance" in sec:
        return "NIFTY_FINANCIALS"
    if "technology" in sec:
        return "NIFTY_IT"
    if "health" in sec:
        return "NIFTY_PHARMA"
    return "NIFTY_DIVERSIFIED"


def max_rolling_correlation(
    cand_returns: Optional[np.ndarray],
    portfolio_returns: Dict[str, np.ndarray],
    lookback: int = 20,
) -> float:
    if cand_returns is None or len(cand_returns) < 8 or not portfolio_returns:
        return 0.0
    c = cand_returns[-lookback:]
    if np.std(c) < 1e-8:
        return 0.0
    best = 0.0
    for h_ret in portfolio_returns.values():
        if h_ret is None or len(h_ret) < 8:
            continue
        m = min(len(c), len(h_ret), lookback)
        if m < 8:
            continue
        x, y = c[-m:], h_ret[-m:]
        if np.std(x) < 1e-8 or np.std(y) < 1e-8:
            continue
        corr = float(np.corrcoef(x, y)[0, 1])
        if not np.isnan(corr):
            best = max(best, abs(corr))
    return round(best, 4)


def _trading_days_between(start_date: str, end_date: str, holidays: Iterable[str] = ()) -> int:
    try:
        d1 = np.datetime64(start_date)
        d2 = np.datetime64(end_date)
        if d2 < d1:
            return -1
        return int(np.busday_count(d1, d2, holidays=list(holidays)))
    except Exception:
        return 99


def is_day1_ep(cand: Dict[str, Any]) -> bool:
    chg_pct = float(cand.get("change_pct", cand.get("change", 0.0)) or 0.0)
    rvol = float(cand.get("rvol", cand.get("relative_volume_10d_calc", 1.0)) or 1.0)
    return 3.0 <= chg_pct <= 14.0 and rvol >= 2.2


def passes_hard_pre_filters(
    cand: Dict[str, Any],
    as_of_date: str,
    universe_meta: Dict[str, Any],
    open_positions_returns: Dict[str, np.ndarray],
    open_symbols: Iterable[str],
    params: Dict[str, Any],
    ep_only_regime: bool = False,
) -> Tuple[bool, str]:
    u_cfg = params["universe"]
    sym = str(cand.get("symbol", "")).upper()
    if not sym or sym in set(s.upper() for s in open_symbols):
        return False, "ALREADY_HELD_OR_EMPTY"

    wl = universe_meta.get("whitelist", {})
    if wl and sym not in wl:
        return False, "NOT_IN_20PCT_NOBAND_WHITELIST"

    cmp_px = float(cand.get("close", 0.0) or 0.0)
    if cmp_px < float(u_cfg["min_price"]) or cmp_px > float(u_cfg["max_price"]):
        return False, "PRICE_OUT_OF_RANGE"

    mcap_cr = float(cand.get("mcap_cr", 0.0) or 0.0)
    adv30_cr = float(cand.get("adv30_cr", 0.0) or 0.0)
    is_ep = is_day1_ep(cand)
    min_adv = float(u_cfg["ep_min_adv30_cr"]) if is_ep else float(u_cfg["min_adv30_cr"])
    if mcap_cr < float(u_cfg["min_mcap_cr"]) or adv30_cr < min_adv:
        return False, "LIQUIDITY_OR_MCAP_BELOW_MIN"

    if ep_only_regime and not is_ep:
        return False, "REGIME_T3_EP_ONLY"

    # Multi-layer earnings blackout (NSE corporate-board-meetings + TradingView next_earnings)
    holidays = universe_meta.get("holidays", [])
    blackout_days = int(u_cfg.get("earnings_blackout_trading_days", 3))
    earn_map = universe_meta.get("earnings_blackout", {})
    earn_dt = earn_map.get(sym) or cand.get("next_earnings_date")
    if isinstance(earn_dt, (int, float)) and earn_dt > 1e8:
        earn_dt = datetime.utcfromtimestamp(float(earn_dt)).strftime("%Y-%m-%d")
    if earn_dt:
        td = _trading_days_between(as_of_date, str(earn_dt)[:10], holidays=holidays)
        if 0 <= td <= blackout_days:
            return False, f"EARNINGS_BLACKOUT_{td}D"

    ema20 = float(cand.get("ema20", 0.0) or 0.0)
    atr14 = float(cand.get("atr14", 0.0) or 0.0)
    range_15d = float(cand.get("range_15d_pct", 1.0) or 1.0)
    if ema20 > 0 and atr14 > 0:
        ext_atr = (cmp_px - ema20) / atr14
        if ext_atr > float(u_cfg.get("max_ema20_ext_atr", 2.5)):
            if not (is_ep and range_15d <= float(u_cfg.get("max_base_range_15d_pct", 0.12))):
                return False, f"OVEREXTENDED_{ext_atr:.2f}ATR"

    corr = max_rolling_correlation(
        cand.get("returns_20d"),
        open_positions_returns,
        lookback=int(u_cfg.get("corr_lookback_days", 20)),
    )
    cand["max_corr_vs_portfolio"] = corr
    if corr > float(u_cfg.get("max_portfolio_corr", 0.72)):
        return False, f"HIGH_CORR_{corr:.2f}"

    return True, "OK"


def _percentile_ranks(values: List[float]) -> List[float]:
    n = len(values)
    if n == 0:
        return []
    if n == 1:
        return [1.0]
    order = np.argsort(values, kind="mergesort")
    ranks = np.empty(n, dtype=np.float64)
    # average rank for ties
    i = 0
    while i < n:
        j = i + 1
        while j < n and values[order[j]] == values[order[i]]:
            j += 1
        avg_r = 0.5 * (i + j - 1)
        for k in range(i, j):
            ranks[order[k]] = avg_r / (n - 1)
        i = j
    return ranks.tolist()


def score_candidates_cross_sectional(
    candidates: List[Dict[str, Any]],
    score_mode: str = "STANDARD",
    reference_universe: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Scores surviving candidates on a 100-point cross-sectional model:
    - STANDARD: Vol-Adj RS (25) + Delivery/Accumulation (25) + VCP/Stage-2 (25) + Conviction/EP (25).
    - IC_CLEAN: Pure 4-pillar positive IS+OOS IC drivers (30% T-1 5D Deliv_Pct + 30% 52W High Proximity +
                20% ATR5/ATR20 Coil + 20% 6M Perf).
    When `reference_universe` is provided, percentiles are computed across the merged full universe
    (with `candidates` overriding matching symbols for live overlaid prices), and only the scored
    items from `candidates` are returned sorted by `swing_alpha_score` descending.
    """
    if not candidates:
        return []

    target_syms = {str(c["symbol"]).upper() for c in candidates}
    if reference_universe:
        merged_map: Dict[str, Dict[str, Any]] = {}
        for r in reference_universe:
            sym_u = str(r.get("symbol", "")).upper()
            if sym_u:
                merged_map[sym_u] = dict(r)
        for c in candidates:
            sym_u = str(c.get("symbol", "")).upper()
            if sym_u:
                merged_map[sym_u] = dict(c)
        pool = list(merged_map.values())
    else:
        pool = candidates

    mode_up = str(score_mode or "STANDARD").upper()
    if mode_up == "IC_CLEAN":
        dp_raw, hi_raw, coil_raw, p6_raw = [], [], [], []
        for c in pool:
            cmp_px = float(c["close"])
            hi_52 = float(c.get("high_52w", cmp_px) or cmp_px)
            pct_52 = max(0.0, (hi_52 - cmp_px) / hi_52) if hi_52 > 0 else 1.0
            dp_raw.append(float(c.get("deliv_pct_5d", c.get("deliv_per", 0.0)) or 0.0))
            hi_raw.append(-pct_52)
            coil_raw.append(-float(c.get("atr5_atr20_ratio", 1.0) or 1.0))
            p6_raw.append(float(c.get("perf_6m", 0.0) or 0.0))
        r_dp = _percentile_ranks(dp_raw)
        r_hi = _percentile_ranks(hi_raw)
        r_coil = _percentile_ranks(coil_raw)
        r_p6 = _percentile_ranks(p6_raw)

        scored: List[Dict[str, Any]] = []
        for idx, c in enumerate(pool):
            item = dict(c)
            cmp_px = float(item["close"])
            hi_52 = float(item.get("high_52w", cmp_px) or cmp_px)
            pct_52 = max(0.0, (hi_52 - cmp_px) / hi_52) if hi_52 > 0 else 1.0
            rng = float(item.get("high", cmp_px) or cmp_px) - float(item.get("low", cmp_px) or cmp_px)
            clv = ((cmp_px - float(item.get("low", cmp_px) or cmp_px)) / rng) if rng > 1e-6 else 0.5
            score = (30.0 * r_dp[idx]) + (30.0 * r_hi[idx]) + (20.0 * r_coil[idx]) + (20.0 * r_p6[idx])
            item["swing_alpha_score"] = round(min(100.0, score), 2)
            item["macro_sector"] = map_industry_to_macro_sector(item.get("industry", ""), item.get("sector", ""))
            item["pct_from_52w_high"] = round(pct_52 * 100.0, 2)
            item["clv"] = round(clv, 3)
            item["is_ep"] = is_day1_ep(item)
            if (not reference_universe) or (str(item.get("symbol", "")).upper() in target_syms):
                scored.append(item)
        scored.sort(key=lambda x: x["swing_alpha_score"], reverse=True)
        return scored

    vol_rs_raw = []
    deliv_raw = []
    for c in pool:
        rs_blend = (0.40 * float(c.get("perf_3m", 0.0))) + (0.35 * float(c.get("perf_1m", 0.0))) + (0.25 * float(c.get("perf_6m", 0.0)))
        vol_20d = max(0.08, float(c.get("vol_20d", 0.35)))
        vol_rs_raw.append(rs_blend / vol_20d)
        deliv_raw.append(float(c.get("deliv_val_zscore", 0.0)))

    rs_pcts = _percentile_ranks(vol_rs_raw)
    deliv_pcts = _percentile_ranks(deliv_raw)

    scored: List[Dict[str, Any]] = []
    for idx, c in enumerate(pool):
        item = dict(c)
        cmp_px = float(item["close"])
        high_px = float(item.get("high", cmp_px) or cmp_px)
        low_px = float(item.get("low", cmp_px) or cmp_px)
        ema10 = float(item.get("ema10", cmp_px) or cmp_px)
        ema20 = float(item.get("ema20", cmp_px) or cmp_px)
        ema50 = float(item.get("ema50", cmp_px) or cmp_px)
        sma200 = float(item.get("sma200", cmp_px) or cmp_px)
        sma200_20d_ago = float(item.get("sma200_20d_ago", sma200) or sma200)
        atr14 = max(1e-6, float(item.get("atr14", cmp_px * 0.03) or cmp_px * 0.03))
        high_52w = float(item.get("high_52w", cmp_px) or cmp_px)

        # 1. Vol-Adjusted RS (25 pts)
        pct_from_52h = max(0.0, (high_52w - cmp_px) / high_52w) if high_52w > 0 else 1.0
        prox_52w = 5.0 if pct_from_52h <= 0.10 else (2.5 if pct_from_52h <= 0.18 else 0.0)
        pts_rs = (20.0 * rs_pcts[idx]) + prox_52w

        # 2. Institutional Delivery & Accumulation (25 pts)
        ud_vol = float(item.get("ud_vol_10d", 1.0) or 1.0)
        ud_bonus = 7.0 if ud_vol >= 1.4 else (3.5 if ud_vol >= 1.1 else 0.0)
        pts_deliv = (18.0 * deliv_pcts[idx]) + ud_bonus

        # 3. VCP Tightness & Stage-2 Structure (25 pts)
        stage2_pts = 0.0
        if cmp_px > ema20 > ema50:
            stage2_pts += 6.0
        if cmp_px > ema10 > ema20 and ema50 > sma200:
            stage2_pts += 4.0
        if sma200 > sma200_20d_ago:
            stage2_pts += 3.0
        atr_ratio = float(item.get("atr5_atr20_ratio", 1.0) or 1.0)
        vcp_pts = 7.0 if atr_ratio < 0.78 else (3.5 if atr_ratio < 0.92 else 0.0)
        ema_dist_atr = (cmp_px - ema20) / atr14
        sweet_pts = 5.0 if (0.0 <= ema_dist_atr <= 1.8) else (2.0 if -0.5 <= ema_dist_atr < 0.0 else 0.0)
        pts_vcp = stage2_pts + vcp_pts + sweet_pts

        # 4. Closing Conviction & Breakout / Pocket Pivot (25 pts)
        rng = high_px - low_px
        clv = ((cmp_px - low_px) / rng) if rng > 1e-6 else 0.5
        clv_pts = 11.0 if clv >= 0.65 else (7.0 if clv >= 0.55 else 0.0)
        vol_now = float(item.get("volume", 0.0) or 0.0)
        max_dn_vol = float(item.get("max_dn_vol_10d", 0.0) or 0.0)
        pp_pts = 7.0 if (max_dn_vol > 0 and vol_now > max_dn_vol and cmp_px >= float(item.get("prev_close", cmp_px))) else 0.0
        ep_pts = 7.0 if is_day1_ep(item) else 0.0
        pts_conv = clv_pts + pp_pts + ep_pts

        total_score = round(min(100.0, pts_rs + pts_deliv + pts_vcp + pts_conv), 2)
        item["swing_alpha_score"] = total_score
        item["macro_sector"] = map_industry_to_macro_sector(item.get("industry", ""), item.get("sector", ""))
        item["pct_from_52w_high"] = round(pct_from_52h * 100.0, 2)
        item["clv"] = round(clv, 3)
        item["is_ep"] = is_day1_ep(item)
        if (not reference_universe) or (str(item.get("symbol", "")).upper() in target_syms):
            scored.append(item)

    scored.sort(key=lambda x: x["swing_alpha_score"], reverse=True)
    return scored


def _is_stage2_or_ep_structure(cand: Dict[str, Any]) -> bool:
    """Matches the backtest s2_base | ep_base structural qualification mask."""
    c_px = float(cand.get("close", 0.0) or 0.0)
    pc_px = float(cand.get("prev_close", c_px) or c_px)
    ema20 = float(cand.get("ema20", 0.0) or 0.0)
    ema50 = float(cand.get("ema50", 0.0) or 0.0)
    sma200 = float(cand.get("sma200", 0.0) or 0.0)
    adv30 = float(cand.get("adv30_cr", 0.0) or 0.0)
    chg = float(cand.get("change", ((c_px / pc_px) - 1.0) * 100.0 if pc_px > 0 else 0.0) or 0.0)
    rvol = float(cand.get("rvol", 1.0) or 1.0)

    s2 = (c_px >= 150.0) and (c_px <= 5000.0) and (adv30 >= 15.0) and (c_px > ema20 > ema50 > sma200) and (-0.5 <= chg <= 6.5)
    ep = (c_px >= 150.0) and (c_px <= 5000.0) and (adv30 >= 20.0) and (c_px > ema50) and (c_px > sma200) and (3.0 <= chg <= 14.0) and (rvol >= 2.2)
    return bool(s2 or ep)


def build_eligible_universe_with_live_overlay(
    hist_by_sym: Dict[str, Dict[str, Any]],
    tv_rows: List[Dict[str, Any]],
    as_of_date: str,
    universe_meta: Dict[str, Any],
    open_rets: Dict[str, np.ndarray],
    open_syms: Iterable[str],
    params: Dict[str, Any],
    project_fn: Any = None,
    ep_only_regime: bool = False,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Constructs (scanned_eligible, full_eligible_universe) by ranking against the ENTIRE eligible
    >= Rs 15 Cr NSE universe in `hist_by_sym`, overlaying live TradingView quotes for scanned tickers.
    """
    n500_meta = universe_meta.get("nifty500", {})
    tv_by_sym: Dict[str, Dict[str, Any]] = {}
    for r in tv_rows:
        s = str(r.get("symbol") or r.get("name") or "").upper()
        if s:
            tv_by_sym[s] = r

    full_eligible: List[Dict[str, Any]] = []
    scanned_eligible: List[Dict[str, Any]] = []
    seen_syms = set()

    for sym, hist in hist_by_sym.items():
        su = sym.upper()
        seen_syms.add(su)
        adv_h = float(hist.get("adv30_cr", 0.0) or 0.0)
        if adv_h < float(params["universe"]["min_adv30_cr"]) and su not in tv_by_sym:
            continue

        row = tv_by_sym.get(su)
        if row is not None:
            cmp_px = float(row.get("close", hist.get("close", 0.0)) or 0.0)
            proj = project_fn(hist, cmp_px) if project_fn else dict(hist)
            cand = {
                **proj,
                **row,
                "symbol": su,
                "close": cmp_px,
                "deliv_val_zscore": hist.get("deliv_val_zscore", 0.0),
                "deliv_pct_5d": hist.get("deliv_pct_5d", 0.0),
            }
        else:
            cand = {
                **hist,
                "symbol": su,
                "mcap_cr": hist.get("mcap_cr", max(2500.0, adv_h * 120.0)),
                "industry": hist.get("industry") or (n500_meta.get(su, {}) if isinstance(n500_meta, dict) else {}).get("industry") or su,
            }

        if row is None and not _is_stage2_or_ep_structure(cand):
            continue
        ok, _ = passes_hard_pre_filters(cand, as_of_date, universe_meta, open_rets, open_syms, params, ep_only_regime=ep_only_regime)
        if not ok:
            continue
        full_eligible.append(cand)
        if row is not None:
            scanned_eligible.append(cand)

    # Also evaluate scanned TradingView names not yet present in historical cache
    for su, row in tv_by_sym.items():
        if su in seen_syms:
            continue
        cand = {**row, "symbol": su, "deliv_pct_5d": row.get("deliv_pct_5d", 0.0), "deliv_val_zscore": row.get("deliv_val_zscore", 0.0)}
        ok, _ = passes_hard_pre_filters(cand, as_of_date, universe_meta, open_rets, open_syms, params, ep_only_regime=ep_only_regime)
        if ok:
            full_eligible.append(cand)
            scanned_eligible.append(cand)

    return scanned_eligible, full_eligible


def filter_and_diversify_ranked(
    scored_candidates: List[Dict[str, Any]],
    open_positions: List[Dict[str, Any]],
    min_score: float,
    params: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """
    Enforces max_per_industry (1) and max_per_macro_sector (2) AFTER sorting by score descending.
    """
    s_cfg = params["sizing"]
    max_ind = int(s_cfg.get("max_per_industry", 1))
    max_sec = int(s_cfg.get("max_per_macro_sector", 2))

    ind_counts: Dict[str, int] = {}
    sec_counts: Dict[str, int] = {}
    for pos in open_positions:
        ind = str(pos.get("industry", "")).strip()
        sec = str(pos.get("macro_sector", "")).strip()
        if ind:
            ind_counts[ind] = ind_counts.get(ind, 0) + 1
        if sec:
            sec_counts[sec] = sec_counts.get(sec, 0) + 1

    accepted: List[Dict[str, Any]] = []
    for c in scored_candidates:
        if float(c.get("swing_alpha_score", 0.0)) < min_score:
            continue
        ind = str(c.get("industry", "")).strip()
        sec = str(c.get("macro_sector", "")).strip()
        if ind and ind_counts.get(ind, 0) >= max_ind:
            continue
        if sec and sec_counts.get(sec, 0) >= max_sec:
            continue
        accepted.append(c)
        if ind:
            ind_counts[ind] = ind_counts.get(ind, 0) + 1
        if sec:
            sec_counts[sec] = sec_counts.get(sec, 0) + 1
    return accepted
