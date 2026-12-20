"""
15:24 IST MOC Execution Entrypoint (v20.0.2).
Idempotent `(date, MOC_EXEC)`. Evaluates open positions against chronological 5m Yahoo bars
and closing rules, then fills approved `moc_queue_YYYYMMDD.json` setups (never fails open on VETOED_ALL).
"""

import argparse
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from scripts.v20.config_loader import REPO_ROOT, load_engine_params
from scripts.v20.data_feeds import (
    compute_completed_bar_snapshot,
    fetch_yahoo_intraday_5m,
    load_or_build_eod_cache,
    project_live_indicators,
    resolve_rolling_eod_cache_path,
)
from scripts.v20.execution_sim import step_position_day, validate_moc_closing_strength
from scripts.v20.risk_governor import (
    compute_cnc_slot_allocation_rs,
    compute_drawdown_throttle,
    compute_initial_stop_and_t1,
)
from scripts.v20.state_store import EventStore
from scripts.v20.zerodha_friction import ZerodhaFrictionV20

IST = timezone(timedelta(hours=5, minutes=30))


def run_moc_execute(
    date_iso: Optional[str] = None,
    base_dir: Optional[str] = None,
    quote_fetcher: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
    force: bool = False,
) -> Dict[str, Any]:
    root = base_dir or REPO_ROOT
    today_iso = date_iso or datetime.now(IST).strftime("%Y-%m-%d")
    today_obj = datetime.strptime(today_iso, "%Y-%m-%d").date()
    params = load_engine_params(os.path.join(root, "config", "engine_params.json"))
    fric = ZerodhaFrictionV20(params)

    state_dir = os.path.join(root, "state")
    data_dir = os.path.join(root, "data")
    store = EventStore(os.path.join(state_dir, "events.jsonl"), os.path.join(state_dir, "portfolio_state.json"))

    if not force and store.has_phase_completed(today_iso, "MOC_EXEC"):
        return {"status": "IDEMPOTENT_SKIP", "date": today_iso, "phase": "MOC_EXEC"}

    get_q = quote_fetcher or fetch_yahoo_intraday_5m
    state = store.materialize(starting_capital=float(params.get("starting_capital", 100000.0)))
    regime_tier = str((state.get("regime") or {}).get("tier", "RISK_ON")).upper()
    open_positions = state.get("open_positions", [])

    eod_path = resolve_rolling_eod_cache_path(data_dir)
    eod_df = load_or_build_eod_cache(eod_path) if os.path.exists(eod_path) else None
    hist_by_sym: Dict[str, Dict[str, Any]] = {}
    if eod_df is not None and not eod_df.empty:
        lagged = eod_df[eod_df["DATE"] < today_iso]
        for sym in {p["symbol"] for p in open_positions}:
            sdf = lagged[lagged["SYMBOL"] == sym].sort_values("DATE")
            snap = compute_completed_bar_snapshot(sdf)
            if snap:
                hist_by_sym[sym] = snap

    live_marks: Dict[str, float] = {}
    exits_count = 0
    partials_count = 0

    for pos in open_positions:
        sym = pos["symbol"]
        q = get_q(sym)
        if not q or not q.get("cmp"):
            continue
        live_marks[sym] = float(q["cmp"])
        entry_dt = datetime.strptime(pos["entry_date"], "%Y-%m-%d").date()
        cal_days = max(1, (today_obj - entry_dt).days)
        td_held = int(pos.get("trading_days_held", 0)) + 1

        hist = hist_by_sym.get(sym, {})
        proj = project_live_indicators(hist, float(q["cmp"])) if hist else {"ema10": float(q["cmp"]), "ema20": float(q["cmp"]), "atr14": float(q["cmp"]) * 0.03, "high_52w": float(q["high"])}
        made_5d = float(q["high"]) >= float(hist.get("high_52w", 0.0)) * 0.999 if hist else False

        res = step_position_day(
            pos=pos,
            bar_open=float(q["open"]),
            bar_high=float(q["high"]),
            bar_low=float(q["low"]),
            bar_close=float(q["cmp"]),
            prev_close=float(q["prev_close"]),
            ema10=float(proj["ema10"]),
            ema20=float(proj["ema20"]),
            atr14=float(proj.get("atr14", float(q["cmp"]) * 0.03)),
            made_fresh_5d_high=made_5d,
            calendar_hold_days=cal_days,
            trading_days_held=td_held,
            regime_tighten_ema10=(regime_tier == "T3_DEFENSIVE_CHOP"),
            regime_tighten_be_or_ema10=(regime_tier in ("CASH_SHIELD", "T4_CASH_SHIELD")),
            best_replacement_score=0.0,
            friction_engine=fric,
            params=params,
        )
        act = res["action"]
        if act == "FULL_EXIT":
            exits_count += 1
            store.append_event({
                "event_type": "FULL_EXIT", "date": today_iso, "trade_id": pos["trade_id"], "symbol": sym,
                "reason": res["reason"], "exit_price": res["exit_price"], "qty": res["qty"],
                "friction": res["friction"], "net_pnl": res["net_pnl"],
            })
        elif act == "PARTIAL_EXIT":
            partials_count += 1
            store.append_event({
                "event_type": "PARTIAL_EXIT", "date": today_iso, "trade_id": pos["trade_id"], "symbol": sym,
                "reason": res["reason"], "exit_price": res["exit_price"], "qty": res["qty"],
                "friction": res["friction"], "net_pnl": res["net_pnl"], "new_stop": res["new_stop"],
                "funded_loan": res.get("new_funded_loan", 0.0),
            })
        elif act in ("HOLD_UPDATE", "HOLD_CORP_ACTION", "DEFER_LOWER_CIRCUIT"):
            upd_ev = {
                "event_type": "POSITION_UPDATE", "date": today_iso, "trade_id": pos["trade_id"],
                "stop_loss": res.get("new_stop", pos["stop_loss"]),
                "high_wm": res.get("high_wm", pos["high_wm"]),
                "low_wm": res.get("low_wm", pos["low_wm"]),
                "parabolic_mode": res.get("parabolic_mode", pos.get("parabolic_mode", False)),
                "corp_action_hold": (act == "HOLD_CORP_ACTION"),
                "trading_days_held": td_held,
            }
            if act == "HOLD_UPDATE":
                upd_ev["last_close"] = float(res.get("last_close", q["cmp"]))
            store.append_event(upd_ev)

    # Re-materialize post-exit state before filling new slots
    post_exit_state = store.materialize(starting_capital=float(params.get("starting_capital", 100000.0)), mark_prices=live_marks)
    queue_path = os.path.join(state_dir, f"moc_queue_{today_iso.replace('-', '')}.json")
    fills_count = 0

    if os.path.exists(queue_path):
        with open(queue_path, "r", encoding="utf-8") as f:
            q_data = json.load(f)
        if q_data.get("status") not in ("VETOED_ALL", "SKIPPED_NO_DEMAND", "NO_QUALIFYING_CANDIDATES"):
            max_slots = 0 if regime_tier in ("CASH_SHIELD", "T4_CASH_SHIELD") else (2 if regime_tier == "CAUTION" else 5)
            cap_scale = 0.50 if regime_tier == "CAUTION" else 1.0
            dd_scale, _ = compute_drawdown_throttle(
                post_exit_state["current_net_equity"], post_exit_state["equity_hwm"], False, params
            )
            avail_cash = post_exit_state["available_cash"]
            open_now = post_exit_state["open_positions"]
            open_syms_now = {p["symbol"] for p in open_now}
            sizing_eq = post_exit_state["sizing_equity"]

            for cand in q_data.get("approved", []):
                if len(open_now) + fills_count >= max_slots:
                    break
                sym = cand["symbol"].upper()
                if sym in open_syms_now:
                    continue
                q_live = get_q(sym)
                if not q_live or not q_live.get("cmp"):
                    continue
                cmp_px = float(q_live["cmp"])
                if not validate_moc_closing_strength(
                    bool(cand.get("is_ep", False)),
                    cmp_px,
                    float(q_live["prev_close"]),
                    float(q_live["open"]),
                    float(q_live["high"]),
                    float(q_live["low"]),
                    float(q_live["vwap"]),
                    float(cand.get("ema10", cmp_px)),
                ):
                    continue
                atr14 = float(cand.get("atr14", cmp_px * 0.03) or cmp_px * 0.03)
                low5 = float(cand.get("lowest_low_5d", cmp_px * 0.96) or cmp_px * 0.96)
                sl, t1, _ = compute_initial_stop_and_t1(cmp_px, atr14, low5, params)
                alloc_rs = compute_cnc_slot_allocation_rs(
                    sizing_equity=sizing_eq,
                    available_cash=avail_cash,
                    cap_scale=cap_scale,
                    dd_scale=dd_scale,
                    sizing_multiplier=float(cand.get("sizingMultiplier", 1.0)),
                    min_cash_reserve_rs=float(params["sizing"].get("min_cash_reserve_rs", 1000.0)),
                )
                qty = int(math.floor(alloc_rs / cmp_px))
                if qty < 1 or not fric.passes_fee_hurdle("CNC_CASH (1x)", qty, cmp_px, t1):
                    continue
                cash_used = round(qty * cmp_px, 2)
                avail_cash -= cash_used
                fills_count += 1
                open_syms_now.add(sym)
                live_marks[sym] = cmp_px
                store.append_event({
                    "event_type": "TRADE_OPEN",
                    "date": today_iso,
                    "trade_id": f"{today_iso.replace('-', '')}-MOC-{sym}",
                    "symbol": sym,
                    "isin": cand.get("isin", ""),
                    "industry": cand.get("industry", ""),
                    "macro_sector": cand.get("macro_sector", ""),
                    "segment": "CNC_CASH (1x)",
                    "entry_price": cmp_px,
                    "sim_entry_1525": cmp_px,
                    "qty": qty,
                    "stop_loss": sl,
                    "target1": t1,
                    "funded_loan": 0.0,
                })

    store.append_event({"event_type": "PHASE_COMPLETED", "date": today_iso, "phase": "MOC_EXEC", "fills": fills_count, "exits": exits_count})
    final_state = store.materialize(starting_capital=float(params.get("starting_capital", 100000.0)), mark_prices=live_marks)
    return {
        "status": "COMPLETED", "date": today_iso, "fills": fills_count,
        "exits": exits_count, "partials": partials_count,
        "net_equity": final_state["current_net_equity"],
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--date", default=None)
    p.add_argument("--force", action="store_true")
    args = p.parse_args()
    res = run_moc_execute(date_iso=args.date, force=args.force)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
