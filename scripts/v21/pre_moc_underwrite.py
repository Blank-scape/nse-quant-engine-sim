"""
`15:10 IST` Entrypoint for `v21.0 APEX-CORE` (`scripts/v21/pre_moc_underwrite.py`).
- On non-rebalance days: exits immediately with 0 LLM calls (`SKIPPED_NON_REBALANCE_DAY`).
- On rebalance days (or initial deployment when 0 positions held):
  1. Overlays broad live TradingView prices onto `data/nse_eod_rolling.parquet` (strictly INE*).
  2. Computes exact `EQUAL_RANK` 5-pillar score + `cont_scale` strictly from <= T-1 Bhavcopy.
  3. Identifies planned exits (`rank > 35`, `close < ema50`, or scale-down) and replacement buys (+4 backups).
  4. Runs 2-step Gemini Event Underwriter strictly on new replacement candidates (never held winners).
  5. Writes `state/v21_rebalance_queue_{YYYYMMDD}.json`.
"""

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

import pandas as pd

from scripts.v20.gemini_underwriter import (
    load_gemini_keys_from_env,
    run_underwriter_pipeline,
    summarize_veto_precision_30d,
)
from scripts.v20.state_store import EventStore
from scripts.v21.apex_engine import (
    compute_apex_panel_signals,
    plan_rebalance_actions,
    rank_snapshot_at_idx,
)
from scripts.v21.data_feeds import (
    REPO_ROOT,
    build_panel_from_eod_df,
    check_ist_window,
    fetch_index_series_with_cache,
    fetch_live_eligible_prices_tv,
    fetch_yahoo_quote_fallback,
    load_or_build_eod_cache,
    load_v21_params,
    resolve_rolling_eod_cache_path,
)
from scripts.v21.state_v21 import is_rebalance_due, materialize_v21_state

IST = timezone(timedelta(hours=5, minutes=30))


def run_pre_moc_v21(
    base_dir: Optional[str] = None,
    date_iso: Optional[str] = None,
    live_tv_fetcher: Optional[Callable[[], Dict[str, Dict[str, Any]]]] = None,
    yahoo_fallback_fetcher: Optional[Callable[[List[str]], Dict[str, Dict[str, float]]]] = None,
    index_fetcher: Optional[Callable[[str], pd.Series]] = None,
    underwriter_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    dry_run: bool = False,
    force: bool = False,
    api_keys: Optional[List[str]] = None,
    now_ist_hhmm: Optional[int] = None,
) -> Dict[str, Any]:
    root = base_dir or REPO_ROOT
    now_ist = datetime.now(IST)
    today_iso = date_iso or now_ist.strftime("%Y-%m-%d")
    hhmm = int(now_ist_hhmm) if now_ist_hhmm is not None else int(now_ist.strftime("%H%M"))
    if not dry_run and not force and now_ist_hhmm is None and date_iso is not None:
        # Backtest/chaos caller explicitly passed date_iso -> allow directly
        pass
    elif not dry_run and not force and not check_ist_window(hhmm, 1455, 1522):
        return {"status": "OUT_OF_WINDOW_SKIP", "date": today_iso, "phase": "V21_PRE_MOC", "ist_hhmm": hhmm, "llm_calls_made": 0}
    yyyymmdd = today_iso.replace("-", "")
    params = load_v21_params(os.path.join(root, "config", "v21_params.json"))

    state_dir = os.path.join(root, "state")
    data_dir = os.path.join(root, "data")
    store = EventStore(os.path.join(state_dir, "events.jsonl"), os.path.join(state_dir, "portfolio_state.json"))

    if not dry_run and not force and store.has_phase_completed(today_iso, "V21_PRE_MOC"):
        return {"status": "IDEMPOTENT_SKIP", "date": today_iso, "phase": "V21_PRE_MOC", "llm_calls_made": 0}

    events = store.load_events()
    state = materialize_v21_state(
        events,
        starting_capital=float(params["starting_capital_rs"]),
        rebalance_td=int(params["portfolio"]["rebalance_td"]),
    )

    if not force and not is_rebalance_due(state, params):
        if not dry_run:
            store.append_event({"event_type": "PHASE_COMPLETED", "date": today_iso, "phase": "V21_PRE_MOC", "status": "SKIPPED_NON_REBALANCE_DAY"})
        return {
            "status": "SKIPPED_NON_REBALANCE_DAY",
            "date": today_iso,
            "llm_calls_made": 0,
            "rebalance_counter": state["rebalance_counter"],
            "days_until_next_rebalance": state["days_until_next_rebalance"],
        }

    # Load universe meta (fail-closed pure INE* map + sec_list whitelist + earnings blackout)
    meta_path = os.path.join(data_dir, "nse_universe_meta.json")
    meta: Dict[str, Any] = {}
    if os.path.exists(meta_path):
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
    eq_isin_map = meta.get("equity_l_isin") or None
    whitelist = meta.get("whitelist") or None
    earnings_blackout = meta.get("earnings_blackout") or None

    # Load rolling official EOD cache strictly <= T-1
    eod_path = resolve_rolling_eod_cache_path(data_dir)
    eod_df = load_or_build_eod_cache(eod_path)
    lagged_df = eod_df[eod_df["DATE"] < today_iso].copy()

    # Fetch broad live prices across entire eligible universe (paginated [0,900] + [900,1800])
    u_cfg = params["universe"]
    tv_fn = live_tv_fetcher or (lambda: fetch_live_eligible_prices_tv(
        min_adv_cr=float(u_cfg.get("tv_broad_scan_min_adv_cr", 12.0)),
        limit=int(u_cfg.get("tv_broad_scan_limit", 1800)),
        page_size=int(u_cfg.get("tv_page_size", 900)),
    ))
    live_prices = tv_fn()

    # Yahoo fallback for any held symbol missing from TradingView
    held_syms = [p["symbol"] for p in state["open_positions"]]
    missing_held = [s for s in held_syms if s not in live_prices]
    if missing_held:
        yh_fn = yahoo_fallback_fetcher or fetch_yahoo_quote_fallback
        fb_quotes = yh_fn(missing_held)
        for s, q in fb_quotes.items():
            live_prices[s] = {"symbol": s, "company_name": s, "industry": "", **q}

    idx_cache_path = os.path.join(data_dir, "indices_cache.json")
    idx_fn = index_fetcher or (lambda sym: fetch_index_series_with_cache(sym, idx_cache_path, range_str="2y"))
    nsei_s = idx_fn("^NSEI")
    mid50_s = idx_fn("^NSEMDCP50")

    panel = build_panel_from_eod_df(
        lagged_df, nsei_s, mid50_s,
        equity_isin_map=eq_isin_map,
        live_prices=live_prices,
        live_date_iso=today_iso,
    )
    signals = compute_apex_panel_signals(
        panel,
        min_adv_cr=float(u_cfg["min_adv30_cr"]),
        min_price=float(u_cfg["min_price"]),
        max_price=float(u_cfg["max_price"]),
        min_hist_days=int(u_cfg["min_history_days"]),
        max_lock_freq_20d=float(u_cfg["max_zero_range_lock_freq_20d"]),
    )
    sig_idx = len(signals["dates"]) - 1
    reg_idx = max(0, sig_idx - 1)  # STRICT <= T-1 breadth & regime!
    snapshot = rank_snapshot_at_idx(
        signals, idx=sig_idx, reg_idx=reg_idx,
        slots=int(params["portfolio"]["slots"]),
        whitelist=whitelist,
        earnings_blackout=earnings_blackout,
    )
    plan = plan_rebalance_actions(snapshot, state["open_positions"], params)

    # Run 2-step Gemini Event Underwriter strictly on NEW replacement buy candidates
    buy_cands = plan["buy_candidates"]
    llm_res: Dict[str, Any] = {
        "llm_calls_made": 0,
        "status": "SKIPPED_NO_NEW_BUYS",
        "approvedSymbols": [],
        "vetoedEntries": [],
        "overrides": [],
    }
    if buy_cands and plan["needed_slots"] > 0 and not dry_run:
        keys = api_keys if api_keys is not None else load_gemini_keys_from_env()
        uw_finalists = [
            {
                "symbol": c["symbol"],
                "company_name": live_prices.get(c["symbol"], {}).get("company_name", c["symbol"]),
                "industry": live_prices.get(c["symbol"], {}).get("industry", ""),
                "quant_score": round(c["score"] * 100.0, 2),
                "close": c["close"],
                "ema50": c.get("ema50"),
                "adv30_cr": c["adv30_cr"],
            }
            for c in buy_cands
        ]
        uw_call = underwriter_fn or run_underwriter_pipeline
        prec = summarize_veto_precision_30d(events, today_iso)
        try:
            llm_res = uw_call(
                open_holdings=state["open_positions"],
                open_slots_available=plan["needed_slots"],
                regime_state=snapshot["regime_tier"],
                finalists=uw_finalists,
                nse_bse_alerts={},
                veto_precision_summary=prec,
                api_keys=keys,
                max_wall_clock_seconds=float(params["underwriter"]["max_wall_clock_seconds"]),
            )
        except Exception as exc:
            warn_txt = f"UNDERWRITER_FALLBACK_ERROR: {str(exc)[:180]}"
            store.append_event({"event_type": "WARNING", "date": today_iso, "message": warn_txt})
            llm_res = {
                "llm_calls_made": 0,
                "status": "UNDERWRITER_FALLBACK_APPROVE",
                "approvedSymbols": [c["symbol"] for c in buy_cands],
                "vetoedEntries": [],
                "overrides": [],
                "error": str(exc)[:300],
            }
    elif dry_run:
        llm_res["status"] = "DRY_RUN_NO_LLM"

    vetoed_syms = {str(v.get("symbol", "")).upper() for v in (llm_res.get("vetoedEntries") or [])}
    verdicts_map: Dict[str, Any] = {}
    for c in buy_cands:
        sym = c["symbol"]
        if sym in vetoed_syms:
            ve = next((v for v in llm_res.get("vetoedEntries", []) if str(v.get("symbol", "")).upper() == sym), {})
            verdicts_map[sym] = {"verdict": "VETO", "verifiableRedFlags": ve.get("verifiableRedFlags", [])}
        else:
            verdicts_map[sym] = {"verdict": "APPROVE", "verifiableRedFlags": []}

    queue = {
        "version": "v21.0-APEX-CORE",
        "date": today_iso,
        "status": "DRY_RUN_OK" if dry_run else ("VETOED_ALL" if (buy_cands and len(vetoed_syms) == len(buy_cands)) else "READY"),
        "regime_tier": snapshot["regime_tier"],
        "regime_date": snapshot["regime_date"],
        "cont_scale": snapshot["cont_scale"],
        "breadth50_pct": snapshot["breadth50_pct"],
        "breadth200_pct": snapshot["breadth200_pct"],
        "target_slots": plan["target_slots"],
        "needed_slots": plan["needed_slots"],
        "eligible_count": snapshot["eligible_count"],
        "scored_count": snapshot["scored_count"],
        "live_tv_count": len(live_prices),
        "planned_exits": plan["planned_exits"],
        "buy_candidates": buy_cands,
        "underwriter_verdicts": verdicts_map,
        "vetoed_symbols": sorted(vetoed_syms),
        "llm_calls_made": int(llm_res.get("llm_calls_made", 0)),
        "underwriter_status": llm_res.get("status", ""),
    }

    if not dry_run:
        os.makedirs(state_dir, exist_ok=True)
        q_path = os.path.join(state_dir, f"v21_rebalance_queue_{yyyymmdd}.json")
        with open(q_path, "w", encoding="utf-8") as f:
            json.dump(queue, f, indent=2)
        for ve in (llm_res.get("vetoedEntries") or []):
            sym = str(ve.get("symbol", "")).upper()
            cand_px = next((c["close"] for c in buy_cands if c["symbol"] == sym), 0.0)
            store.append_event({
                "event_type": "VETO_RECORDED",
                "date": today_iso,
                "symbol": sym,
                "ref_price": cand_px,
                "verdict": "VETO",
                "verifiableRedFlags": ve.get("verifiableRedFlags", []),
                "rationale": ve.get("rationale", ""),
            })
        store.append_event({"event_type": "PHASE_COMPLETED", "date": today_iso, "phase": "V21_PRE_MOC", "status": queue["status"]})

    return queue


def main():
    parser = argparse.ArgumentParser(description="v21.0 APEX-CORE Pre-MOC Underwriter (15:10 IST)")
    parser.add_argument("--dry-run", action="store_true", help="Read-only scan; zero state/LLM/sheet mutation")
    parser.add_argument("--date", type=str, default=None, help="Override ISO date YYYY-MM-DD")
    parser.add_argument("--force", action="store_true", help="Bypass idempotency / rebalance-day guard")
    args = parser.parse_args()
    res = run_pre_moc_v21(date_iso=args.date, dry_run=args.dry_run, force=args.force)
    print(json.dumps({k: v for k, v in res.items() if k != "buy_candidates"}, indent=2))
    if res.get("buy_candidates"):
        print("Top Buy Candidates:", [(c["rank"], c["symbol"], c["score"], c["close"]) for c in res["buy_candidates"][:12]])


if __name__ == "__main__":
    main()
