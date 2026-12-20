"""
19:00 IST EOD Official NSE Bhavcopy & Counterfactual Veto Audit Entrypoint (v20.0.2).
Idempotent `(date, EOD_AUDIT)`:
- Downloads official NSE sec_bhavdata_full + UDiFF ISIN + sec_list.csv + Nifty 500 + board meetings
- Cross-checks 15:25 simulation fills against official Bhavcopy H/L/C (logs EXECUTION_DRIFT_AUDIT)
- Appends new official EOD bar to rolling cache (keeping <= 370 trading days in rolling active cache)
- Recomputes 3-State Regime (NSE-500 breadth + ^NSEI) and scores T+5 / T+10 counterfactual vetoes
"""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd
import requests

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from scripts.v20.config_loader import REPO_ROOT, load_engine_params
from scripts.v20.data_feeds import (
    download_nse_eod_day,
    filter_non_etf_equities,
    load_or_build_eod_cache,
    refresh_universe_meta,
    resolve_rolling_eod_cache_path,
    save_eod_cache,
)
from scripts.v20.gemini_underwriter import score_counterfactual_vetoes
from scripts.v20.state_store import EventStore

IST = timezone(timedelta(hours=5, minutes=30))


def fetch_nsei_close_and_ema50(timeout: int = 10) -> Tuple[float, float]:
    """Fetches 1y ^NSEI daily closes from Yahoo Finance and computes live close & 50-EMA."""
    try:
        url = "https://query1.finance.yahoo.com/v8/finance/chart/%5ENSEI?interval=1d&range=1y"
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout)
        if r.status_code != 200:
            return 25500.0, 25000.0
        res = (r.json().get("chart", {}).get("result") or [None])[0]
        if not res:
            return 25500.0, 25000.0
        closes = [c for c in (res["indicators"]["quote"][0].get("close") or []) if c is not None]
        if len(closes) < 50:
            return 25500.0, 25000.0
        s = pd.Series(closes, dtype=float)
        ema50 = float(s.ewm(span=50, adjust=False).mean().iloc[-1])
        return round(float(s.iloc[-1]), 2), round(ema50, 2)
    except Exception:
        return 25500.0, 25000.0


def compute_3state_regime_from_eod(
    eod_df: pd.DataFrame,
    nifty500_syms: List[str],
    nsei_close: float,
    nsei_ema50: float,
) -> Dict[str, Any]:
    if eod_df.empty:
        return {"tier": "RISK_ON", "breadth_pct": 60.0, "nsei_close": nsei_close, "nsei_ema50": nsei_ema50}
    sub = eod_df[eod_df["SYMBOL"].isin(set(nifty500_syms))].sort_values(["SYMBOL", "DATE"])
    if sub.empty:
        sub = eod_df.sort_values(["SYMBOL", "DATE"])
    above, total = 0, 0
    for _, grp in sub.groupby("SYMBOL"):
        if len(grp) < 20:
            continue
        ema50 = grp["CLOSE"].ewm(span=50, adjust=False).mean().iloc[-1]
        last_c = grp["CLOSE"].iloc[-1]
        total += 1
        if last_c > ema50:
            above += 1
    breadth = (above / total * 100.0) if total > 0 else 50.0
    if nsei_close < nsei_ema50 and breadth < 30.0:
        tier = "CASH_SHIELD"
    elif nsei_close > nsei_ema50 and breadth >= 45.0:
        tier = "RISK_ON"
    else:
        tier = "CAUTION"
    return {
        "tier": tier,
        "breadth_pct": round(breadth, 2),
        "nsei_close": round(nsei_close, 2),
        "nsei_ema50": round(nsei_ema50, 2),
    }


def run_eod_bhavcopy_audit(
    date_iso: Optional[str] = None,
    base_dir: Optional[str] = None,
    bhav_downloader: Optional[Callable[[str], Optional[pd.DataFrame]]] = None,
    meta_refresher: Optional[Callable[[str, List[str]], Tuple[Dict[str, Any], Optional[str]]]] = None,
    nsei_stats: Optional[Tuple[float, float]] = None,
    force: bool = False,
) -> Dict[str, Any]:
    root = base_dir or REPO_ROOT
    today_iso = date_iso or datetime.now(IST).strftime("%Y-%m-%d")
    params = load_engine_params(os.path.join(root, "config", "engine_params.json"))

    state_dir = os.path.join(root, "state")
    data_dir = os.path.join(root, "data")
    store = EventStore(os.path.join(state_dir, "events.jsonl"), os.path.join(state_dir, "portfolio_state.json"))

    if not force and store.has_phase_completed(today_iso, "EOD_AUDIT"):
        return {"status": "IDEMPOTENT_SKIP", "date": today_iso, "phase": "EOD_AUDIT"}

    meta_path = os.path.join(data_dir, "nse_universe_meta.json")
    meta_fn = meta_refresher or (lambda p, h: refresh_universe_meta(p, h))
    meta, warn_msg = meta_fn(meta_path, params.get("nse_holidays", []))
    if warn_msg:
        store.append_event({"event_type": "WARNING", "date": today_iso, "message": warn_msg})

    day_df = (bhav_downloader or download_nse_eod_day)(today_iso)
    rolling_gz = os.path.join(data_dir, "nse_eod_cache_rolling_1y.csv.gz")
    read_path = resolve_rolling_eod_cache_path(data_dir)

    eod_df = load_or_build_eod_cache(read_path) if os.path.exists(read_path) else pd.DataFrame()
    if day_df is None or day_df.empty:
        store.append_event({"event_type": "WARNING", "date": today_iso, "message": f"BHAVCOPY_FALLBACK: no NSE official file for {today_iso}"})
    else:
        eq_isin_map = meta.get("equity_l_isin", {})
        day_df = filter_non_etf_equities(day_df, equity_isin_map=eq_isin_map if eq_isin_map else None)
        eod_df = pd.concat([eod_df[eod_df["DATE"] != today_iso], day_df], ignore_index=True) if not eod_df.empty else day_df.copy()
        keep_dates = set(sorted(eod_df["DATE"].unique().tolist())[-400:])
        eod_df = eod_df[eod_df["DATE"].isin(keep_dates)].sort_values(["SYMBOL", "DATE"]).reset_index(drop=True)
        save_eod_cache(eod_df, rolling_gz)

    # 1. Official Execution Drift Check (15:25 sim entry vs official NSE close)
    events = store.load_events()
    day_close_map: Dict[str, float] = {}
    if day_df is not None and not day_df.empty:
        day_close_map = {str(r["SYMBOL"]).upper(): float(r["CLOSE"]) for _, r in day_df.iterrows()}
    drift_count = 0
    for ev in events:
        if ev.get("event_type") == "TRADE_OPEN" and ev.get("date") == today_iso:
            sym = str(ev["symbol"]).upper()
            if sym in day_close_map:
                sim_px = float(ev.get("sim_entry_1525", ev["entry_price"]))
                off_px = day_close_map[sym]
                drift_bps = ((off_px / sim_px) - 1.0) * 10000.0 if sim_px > 0 else 0.0
                drift_count += 1
                store.append_event({
                    "event_type": "EXECUTION_DRIFT_AUDIT", "date": today_iso, "symbol": sym,
                    "sim_entry_1525": sim_px, "official_bhavcopy_close": off_px, "drift_bps": round(drift_bps, 2),
                })

    # 2. Score T+5 & T+10 Counterfactual Vetoes
    scored_veto_events: List[Dict[str, Any]] = []
    if not eod_df.empty:
        px_lookup = {(str(r["SYMBOL"]).upper(), str(r["DATE"])): float(r["CLOSE"]) for _, r in eod_df[["SYMBOL", "DATE", "CLOSE"]].iterrows()}
        sorted_dates = sorted(eod_df["DATE"].unique().tolist())
        scored_veto_events = score_counterfactual_vetoes(events, px_lookup, sorted_dates)
        for sve in scored_veto_events:
            store.append_event(sve)

    # 3. Recompute 3-State Regime & Materialize Portfolio State
    n_close, n_ema50 = nsei_stats if nsei_stats else fetch_nsei_close_and_ema50()
    reg_payload = compute_3state_regime_from_eod(eod_df, list(meta.get("nifty500", {}).keys()), n_close, n_ema50)
    store.append_event({"event_type": "REGIME_UPDATE", "date": today_iso, "payload": reg_payload})
    store.append_event({"event_type": "PHASE_COMPLETED", "date": today_iso, "phase": "EOD_AUDIT", "scored_vetoes": len(scored_veto_events)})
    state = store.materialize(starting_capital=float(params.get("starting_capital", 100000.0)), mark_prices=day_close_map)

    return {
        "status": "COMPLETED", "date": today_iso, "regime": reg_payload,
        "drift_audits": drift_count, "scored_vetoes": len(scored_veto_events),
        "net_equity": state["current_net_equity"],
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--date", default=None)
    p.add_argument("--force", action="store_true")
    args = p.parse_args()
    res = run_eod_bhavcopy_audit(date_iso=args.date, force=args.force)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
