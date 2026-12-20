"""
15:10 IST Pre-MOC Event Underwriting Entrypoint (v20.0.2).
Idempotent `(date, PRE_MOC)`; burns 0 LLM calls if open_slots == 0 or CASH_SHIELD.
Uses <= T-1 Bhavcopy delivery + delayed TradingView/Yahoo quotes + 2-Step Gemini Underwriter.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from scripts.v20.config_loader import REPO_ROOT, load_engine_params
from scripts.v20.data_feeds import (
    compute_completed_bar_snapshot,
    fetch_dual_bucket_tradingview,
    fetch_nse_board_and_deals_alerts,
    load_or_build_eod_cache,
    project_live_indicators,
    resolve_rolling_eod_cache_path,
)
from scripts.v20.gemini_underwriter import (
    load_gemini_keys_from_env,
    run_underwriter_pipeline,
    summarize_veto_precision_30d,
)
from scripts.v20.state_store import EventStore
from scripts.v20.swing_alpha import (
    build_eligible_universe_with_live_overlay,
    filter_and_diversify_ranked,
    score_candidates_cross_sectional,
)

IST = timezone(timedelta(hours=5, minutes=30))


def _slots_for_regime(regime_tier: str) -> Tuple[int, float, int]:
    t = str(regime_tier or "RISK_ON").upper()
    if t in ("CASH_SHIELD", "T4_CASH_SHIELD"):
        return 0, 0.0, 100
    if t in ("CAUTION", "T2_SELECTIVE_TREND", "T3_DEFENSIVE_CHOP"):
        return 2, 0.50, 76
    return 5, 1.0, 80


def run_pre_moc_underwrite(
    date_iso: Optional[str] = None,
    base_dir: Optional[str] = None,
    tv_fetcher: Optional[Callable[[], List[Dict[str, Any]]]] = None,
    alerts_fetcher: Optional[Callable[[List[str]], Dict[str, List[str]]]] = None,
    llm_transport: Optional[Any] = None,
    news_fetcher: Optional[Any] = None,
    force: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    root = base_dir or REPO_ROOT
    today_iso = date_iso or datetime.now(IST).strftime("%Y-%m-%d")
    params = load_engine_params(os.path.join(root, "config", "engine_params.json"))

    state_dir = os.path.join(root, "state")
    data_dir = os.path.join(root, "data")
    events_path = os.path.join(state_dir, "events.jsonl")
    snap_path = os.path.join(state_dir, "portfolio_state.json")
    store = EventStore(events_path, snap_path)

    if not force and not dry_run and store.has_phase_completed(today_iso, "PRE_MOC"):
        return {"status": "IDEMPOTENT_SKIP", "date": today_iso, "phase": "PRE_MOC", "llm_calls_made": 0}

    events = store.load_events()
    state = store.materialize(starting_capital=float(params.get("starting_capital", 100000.0)))
    regime_tier = str((state.get("regime") or {}).get("tier", "RISK_ON")).upper()
    open_positions = state.get("open_positions", [])
    max_slots, cap_scale, regime_min_score = _slots_for_regime(regime_tier)
    min_score = max(regime_min_score, int(params.get("universe", {}).get("min_score", 80)))
    open_slots = max(0, max_slots - len(open_positions))

    queue_path = os.path.join(state_dir, f"moc_queue_{today_iso.replace('-', '')}.json")
    if open_slots <= 0 or regime_tier in ("CASH_SHIELD", "T4_CASH_SHIELD"):
        if dry_run:
            return {"status": "DRY_RUN_SKIPPED_NO_DEMAND", "date": today_iso, "open_slots": open_slots, "regime": regime_tier, "llm_calls_made": 0}
        out_q = {"date": today_iso, "status": "SKIPPED_NO_DEMAND", "open_slots": open_slots, "regime": regime_tier, "finalists": [], "approved": []}
        os.makedirs(state_dir, exist_ok=True)
        with open(queue_path, "w", encoding="utf-8") as f:
            json.dump(out_q, f, indent=2)
        store.append_event({"event_type": "PHASE_COMPLETED", "date": today_iso, "phase": "PRE_MOC", "status": "SKIPPED_NO_DEMAND", "llm_calls": 0})
        return {"status": "SKIPPED_NO_DEMAND", "date": today_iso, "llm_calls_made": 0, "queue_path": queue_path}

    # Load <= T-1 Bhavcopy cache & fail-closed universe meta
    meta_path = os.path.join(data_dir, "nse_universe_meta.json")
    meta = {"whitelist": {}, "earnings_blackout": {}, "holidays": params.get("nse_holidays", [])}
    if os.path.exists(meta_path):
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)

    eod_path = resolve_rolling_eod_cache_path(data_dir)
    eod_df = load_or_build_eod_cache(eod_path) if os.path.exists(eod_path) else None
    hist_by_sym: Dict[str, Dict[str, Any]] = {}
    if eod_df is not None and not eod_df.empty:
        # Enforce strict <= T-1 completed Bhavcopy bars (zero same-day delivery lookahead!)
        lagged_df = eod_df[eod_df["DATE"] < today_iso]
        for sym, sdf in lagged_df.groupby("SYMBOL"):
            snap = compute_completed_bar_snapshot(sdf.sort_values("DATE"))
            if snap:
                hist_by_sym[sym] = snap

    tv_rows = (tv_fetcher or fetch_dual_bucket_tradingview)()
    open_syms = [p["symbol"] for p in open_positions]
    open_rets = {s: hist_by_sym[s]["returns_20d"] for s in open_syms if s in hist_by_sym}

    scanned_eligible, full_eligible = build_eligible_universe_with_live_overlay(
        hist_by_sym=hist_by_sym,
        tv_rows=tv_rows,
        as_of_date=today_iso,
        universe_meta=meta,
        open_rets=open_rets,
        open_syms=open_syms,
        params=params,
        project_fn=project_live_indicators,
        ep_only_regime=False,
    )

    score_mode = str(params.get("alpha_scoring", {}).get("score_mode", "STANDARD"))
    scored = score_candidates_cross_sectional(
        scanned_eligible,
        score_mode=score_mode,
        reference_universe=full_eligible,
    )
    finalists = filter_and_diversify_ranked(scored, open_positions, float(min_score), params)[:6]

    if dry_run:
        return {
            "status": "DRY_RUN_OK",
            "date": today_iso,
            "regime": regime_tier,
            "open_slots": open_slots,
            "tv_rows_count": len(tv_rows),
            "full_eligible_count": len(full_eligible),
            "scanned_eligible_count": len(scanned_eligible),
            "finalists_count": len(finalists),
            "finalists": [
                {
                    "symbol": c["symbol"],
                    "score": c.get("swing_alpha_score"),
                    "macro_sector": c.get("macro_sector"),
                    "close": c.get("close"),
                    "deliv_pct_5d": c.get("deliv_pct_5d"),
                }
                for c in finalists
            ],
            "llm_calls_made": 0,
        }

    if not finalists:
        out_q = {"date": today_iso, "status": "NO_QUALIFYING_CANDIDATES", "open_slots": open_slots, "regime": regime_tier, "finalists": [], "approved": []}
        with open(queue_path, "w", encoding="utf-8") as f:
            json.dump(out_q, f, indent=2)
        store.append_event({"event_type": "PHASE_COMPLETED", "date": today_iso, "phase": "PRE_MOC", "status": "NO_CANDIDATES", "llm_calls": 0})
        return {"status": "NO_CANDIDATES", "date": today_iso, "llm_calls_made": 0, "queue_path": queue_path}

    fin_syms = [c["symbol"] for c in finalists]
    alerts = (alerts_fetcher or fetch_nse_board_and_deals_alerts)(fin_syms)
    veto_prec = summarize_veto_precision_30d(events, today_iso)
    api_keys = load_gemini_keys_from_env(os.path.join(root, ".env"))

    uw_res = run_underwriter_pipeline(
        open_holdings=open_positions,
        open_slots_available=open_slots,
        regime_state=regime_tier,
        finalists=finalists,
        nse_bse_alerts=alerts,
        veto_precision_summary=veto_prec,
        api_keys=api_keys,
        transport=llm_transport,
        news_fetcher=news_fetcher,
    )

    # Record vetoes & overrides to immutable events.jsonl
    cand_map = {c["symbol"]: c for c in finalists}
    for ov in uw_res.get("overrides", []):
        store.append_event({"event_type": "OVERRIDE_UNSUPPORTED_VETO", "date": today_iso, **ov})
    for v_entry in uw_res.get("vetoedEntries", []):
        vsym = v_entry["symbol"]
        store.append_event({
            "event_type": "VETO_RECORDED",
            "veto_id": f"{today_iso}-{vsym}",
            "date": today_iso,
            "symbol": vsym,
            "cmp_at_veto": float(cand_map.get(vsym, {}).get("close", 0.0)),
            "verifiableRedFlags": v_entry.get("verifiableRedFlags", []),
            "rationale": v_entry.get("rationale", ""),
        })

    # Attach underwriter ranking & sizing multiplier to finalists for moc_execute.py
    dec_by_sym = {d["symbol"]: d for d in uw_res.get("rankedDecisions", [])}
    queued_approved = []
    for c in finalists:
        sym = c["symbol"]
        if sym in uw_res.get("approvedSymbols", []):
            dec = dec_by_sym.get(sym, {})
            safe_c = {k: v for k, v in c.items() if k != "returns_20d"}
            safe_c["priorityRank"] = int(dec.get("priorityRank", 99))
            safe_c["sizingMultiplier"] = float(dec.get("sizingMultiplier", 1.0))
            queued_approved.append(safe_c)
    queued_approved.sort(key=lambda x: x["priorityRank"])

    ranked_top10 = [{k: v for k, v in c.items() if k != "returns_20d"} for c in scored[:10]]
    out_q = {
        "date": today_iso,
        "status": uw_res["status"],  # "VETOED_ALL" or "APPROVED_SET"
        "open_slots": open_slots,
        "cap_scale": cap_scale,
        "regime": regime_tier,
        "model_used": uw_res.get("model_used", ""),
        "llm_calls_made": uw_res.get("llm_calls_made", 0),
        "ranked_top10": ranked_top10,
        "decisions": uw_res.get("rankedDecisions", []),
        "approved": queued_approved,
    }
    os.makedirs(state_dir, exist_ok=True)
    with open(queue_path, "w", encoding="utf-8") as f:
        json.dump(out_q, f, indent=2)

    store.append_event({"event_type": "PHASE_COMPLETED", "date": today_iso, "phase": "PRE_MOC", "status": uw_res["status"], "llm_calls": uw_res.get("llm_calls_made", 0)})
    return {"status": uw_res["status"], "date": today_iso, "llm_calls_made": uw_res.get("llm_calls_made", 0), "approved_count": len(queued_approved), "queue_path": queue_path}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--date", default=None)
    p.add_argument("--force", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    res = run_pre_moc_underwrite(date_iso=args.date, force=args.force, dry_run=args.dry_run)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
