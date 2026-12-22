"""
`15:24 IST` Entrypoint for `v21.0 APEX-CORE` (`scripts/v21/moc_execute.py`).
- On non-rebalance days: refreshes live MTM + checks CORP_ACTION_HOLD (>18% overnight cliff); zero churn.
- On rebalance days: executes planned exits first (exact Zerodha 2026 CNC friction + Rs 15.93 DP),
  recalculates target equity exposure = cont_scale(T-1) * net_equity, and fills open CNC slots
  in EQUAL_RANK order (skipping vetoed symbols to the next approved backup).
- Logs `sim_fill_1524`, updates `state/portfolio_state.json`, pushes Sheet via `sheet_renderer_v21.py`.
"""

import argparse
import json
import math
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from scripts.v20.state_store import EventStore
from scripts.v21.data_feeds import (
    REPO_ROOT,
    calc_apex_cnc_friction,
    check_ist_window,
    fetch_live_eligible_prices_tv,
    fetch_yahoo_quote_fallback,
    load_v21_params,
)
from scripts.v21.sheet_renderer_v21 import render_and_push_v21
from scripts.v21.state_v21 import materialize_v21_state

IST = timezone(timedelta(hours=5, minutes=30))


def run_moc_execute_v21(
    base_dir: Optional[str] = None,
    date_iso: Optional[str] = None,
    live_tv_fetcher: Optional[Callable[[], Dict[str, Dict[str, Any]]]] = None,
    yahoo_fallback_fetcher: Optional[Callable[[List[str]], Dict[str, Dict[str, float]]]] = None,
    push_sheet: bool = True,
    force: bool = False,
    now_ist_hhmm: Optional[int] = None,
) -> Dict[str, Any]:
    root = base_dir or REPO_ROOT
    now_ist = datetime.now(IST)
    today_iso = date_iso or now_ist.strftime("%Y-%m-%d")
    hhmm = int(now_ist_hhmm) if now_ist_hhmm is not None else int(now_ist.strftime("%H%M"))
    if not force and now_ist_hhmm is None and date_iso is not None:
        pass
    elif not force and not check_ist_window(hhmm, 1518, 1535):
        return {"status": "OUT_OF_WINDOW_SKIP", "date": today_iso, "phase": "V21_MOC_EXEC", "ist_hhmm": hhmm}
    yyyymmdd = today_iso.replace("-", "")
    params = load_v21_params(os.path.join(root, "config", "v21_params.json"))

    state_dir = os.path.join(root, "state")
    store = EventStore(os.path.join(state_dir, "events.jsonl"), os.path.join(state_dir, "portfolio_state.json"))

    if not force and store.has_phase_completed(today_iso, "V21_MOC_EXEC"):
        return {"status": "IDEMPOTENT_SKIP", "date": today_iso, "phase": "V21_MOC_EXEC"}

    events = store.load_events()
    state = materialize_v21_state(
        events,
        starting_capital=float(params["starting_capital_rs"]),
        rebalance_td=int(params["portfolio"]["rebalance_td"]),
    )

    # Fetch live 15:24 prices (paginated broad TV + Yahoo fallback for held)
    u_cfg = params["universe"]
    tv_fn = live_tv_fetcher or (lambda: fetch_live_eligible_prices_tv(
        min_adv_cr=float(u_cfg.get("tv_broad_scan_min_adv_cr", 12.0)),
        limit=int(u_cfg.get("tv_broad_scan_limit", 1800)),
        page_size=int(u_cfg.get("tv_page_size", 900)),
    ))
    live_prices = tv_fn()

    held_syms = [p["symbol"] for p in state["open_positions"]]
    missing_held = [s for s in held_syms if s not in live_prices]
    if missing_held:
        yh_fn = yahoo_fallback_fetcher or fetch_yahoo_quote_fallback
        for s, q in yh_fn(missing_held).items():
            live_prices[s] = {"symbol": s, "company_name": s, **q}

    # Check CORP_ACTION_HOLD (>18% overnight open cliff vs persisted last_close) on ALL open holdings
    ca_thresh = float(params["portfolio"].get("corp_action_overnight_drop_pct", 0.18))
    ca_holds: List[str] = []
    for pos in state["open_positions"]:
        sym = pos["symbol"]
        lp = live_prices.get(sym)
        if not lp:
            continue
        prev_c = float(pos.get("last_close", pos["entry_price"]))
        open_px = float(lp.get("open", lp.get("close", prev_c)))
        if prev_c > 0 and open_px > 0 and abs(open_px / prev_c - 1.0) > ca_thresh:
            ca_holds.append(sym)
            if pos.get("status") != "CORP_ACTION_HOLD":
                store.append_event({
                    "event_type": "POSITION_UPDATE",
                    "date": today_iso,
                    "trade_id": pos["trade_id"],
                    "symbol": sym,
                    "status": "CORP_ACTION_HOLD",
                    "last_close": prev_c,
                })

    # Load today's rebalance queue if one exists (non-rebalance day -> zero churn!)
    q_path = os.path.join(state_dir, f"v21_rebalance_queue_{yyyymmdd}.json")
    sells_done: List[Dict[str, Any]] = []
    buys_done: List[Dict[str, Any]] = []
    rebal_executed = False

    if os.path.exists(q_path):
        with open(q_path, "r", encoding="utf-8") as f:
            queue = json.load(f)
        if queue.get("status") in ("READY", "VETOED_ALL"):
            rebal_executed = True
            # 1. Execute planned exits FIRST (freeing cash + deducting exact CNC sell friction + Rs 15.93 DP)
            pos_by_sym = {p["symbol"]: p for p in state["open_positions"]}
            for ex in (queue.get("planned_exits") or []):
                sym = str(ex["symbol"]).upper()
                pos = pos_by_sym.get(sym)
                if not pos or pos.get("status") == "CORP_ACTION_HOLD" or sym in ca_holds:
                    continue
                lp = live_prices.get(sym)
                ex_px = float(lp["close"]) if (lp and float(lp.get("close", 0.0)) > 0) else float(pos.get("last_close", pos["entry_price"]))
                sell_turn = pos["qty"] * ex_px
                adv_cr = float(pos.get("adv30_cr", 15.0))
                sell_fric, _, bd = calc_apex_cnc_friction(0.0, sell_turn, adv_cr, adv_cr, params)
                store.append_event({
                    "event_type": "TRADE_CLOSE",
                    "date": today_iso,
                    "trade_id": pos["trade_id"],
                    "symbol": sym,
                    "qty": pos["qty"],
                    "exit_price": round(ex_px, 2),
                    "sell_friction": sell_fric,
                    "friction_breakdown": bd,
                    "reason": ex.get("reason", "REBAL_EXIT"),
                })
                sells_done.append({"symbol": sym, "qty": pos["qty"], "exit_price": round(ex_px, 2), "reason": ex.get("reason", "REBAL_EXIT")})

            # Re-materialize state strictly after sells so cash & net_equity reflect freed funds!
            mark_map = {s: float(v["close"]) for s, v in live_prices.items() if float(v.get("close", 0.0)) > 0}
            events = store.load_events()
            state = materialize_v21_state(
                events,
                starting_capital=float(params["starting_capital_rs"]),
                mark_prices=mark_map,
                rebalance_td=int(params["portfolio"]["rebalance_td"]),
            )

            # 2. Fill open CNC slots up to target_slots (strictly 1.0x cash, integer shares, skip vetoes!)
            cont_scale = float(queue.get("cont_scale", 1.0))
            slots_cap = int(params["portfolio"]["slots"])
            target_slots = int(queue.get("target_slots", max(0, int(round(slots_cap * cont_scale)))))
            vetoed = {str(s).upper() for s in (queue.get("vetoed_symbols") or [])}
            held_now = {p["symbol"] for p in state["open_positions"]}
            needed = max(0, target_slots - len(held_now))

            if needed > 0 and state["cash"] > 0:
                target_equity_exp = state["net_equity"] * cont_scale
                slot_rs = target_equity_exp / max(target_slots, 1)
                avail_cash = float(state["cash"])
                for cand in (queue.get("buy_candidates") or []):
                    if len(buys_done) >= needed:
                        break
                    sym = str(cand["symbol"]).upper()
                    if sym in vetoed or sym in held_now:
                        continue
                    lp = live_prices.get(sym)
                    px = float(lp["close"]) if (lp and float(lp.get("close", 0.0)) > 0) else float(cand.get("close", 0.0))
                    if px <= 0:
                        continue
                    adv_cr = float(cand.get("adv30_cr", 15.0))
                    alloc = min(slot_rs, avail_cash)
                    qty = int(math.floor(alloc / px))
                    # Ensure buy + buy friction fits strictly inside available cash (1.0x pure CNC!)
                    while qty >= 1:
                        bf, _, bd = calc_apex_cnc_friction(qty * px, 0.0, adv_cr, adv_cr, params)
                        if qty * px + bf <= avail_cash + 1e-6:
                            break
                        qty -= 1
                    if qty < 1:
                        continue
                    buy_fric, _, bd = calc_apex_cnc_friction(qty * px, 0.0, adv_cr, adv_cr, params)
                    avail_cash -= (qty * px + buy_fric)
                    tid = f"V21_{yyyymmdd}_{sym}"
                    store.append_event({
                        "event_type": "TRADE_OPEN",
                        "date": today_iso,
                        "trade_id": tid,
                        "symbol": sym,
                        "company_name": live_prices.get(sym, {}).get("company_name", sym),
                        "entry_price": round(px, 2),
                        "sim_fill_1524": round(px, 2),
                        "last_close": round(px, 2),
                        "qty": qty,
                        "buy_friction": buy_fric,
                        "friction_breakdown": bd,
                        "adv30_cr": adv_cr,
                        "entry_rank": int(cand.get("rank", 0)),
                        "entry_score": float(cand.get("score", 0.0)),
                    })
                    held_now.add(sym)
                    buys_done.append({"symbol": sym, "qty": qty, "entry_price": round(px, 2), "rank": int(cand.get("rank", 0))})

            if queue.get("status") == "VETOED_ALL" and len(buys_done) == 0 and len(held_now) < target_slots:
                prior_retries = int(state.get("vetoed_all_retries", 0))
                if prior_retries + 1 >= 3:
                    store.append_event({
                        "event_type": "VETOED_ALL_EXHAUSTED",
                        "date": today_iso,
                        "sells": len(sells_done),
                        "retries": prior_retries + 1,
                    })
                else:
                    store.append_event({
                        "event_type": "VETOED_ALL_RETRY",
                        "date": today_iso,
                        "sells": len(sells_done),
                        "retry_num": prior_retries + 1,
                    })
            else:
                store.append_event({
                    "event_type": "REBALANCE_EXECUTED",
                    "date": today_iso,
                    "sells": len(sells_done),
                    "buys": len(buys_done),
                })

    store.append_event({"event_type": "PHASE_COMPLETED", "date": today_iso, "phase": "V21_MOC_EXEC", "rebalanced": rebal_executed})

    # Re-materialize & write snapshot + push Sheet
    mark_map = {s: float(v["close"]) for s, v in live_prices.items() if float(v.get("close", 0.0)) > 0}
    events = store.load_events()
    final_state = materialize_v21_state(
        events,
        starting_capital=float(params["starting_capital_rs"]),
        mark_prices=mark_map,
        rebalance_td=int(params["portfolio"]["rebalance_td"]),
    )
    os.makedirs(state_dir, exist_ok=True)
    with open(os.path.join(state_dir, "portfolio_state.json"), "w", encoding="utf-8") as f:
        json.dump(final_state, f, indent=2)

    sheet_res = render_and_push_v21(final_state, events, state_dir, params=params, push_remote=push_sheet)
    return {
        "status": "REBALANCED" if rebal_executed else "MTM_UPDATED_NO_CHURN",
        "date": today_iso,
        "sells": sells_done,
        "buys": buys_done,
        "corp_action_holds": ca_holds,
        "net_equity": final_state["net_equity"],
        "cash": final_state["cash"],
        "open_count": final_state["open_count"],
        "sheet_status": sheet_res.get("status"),
    }


def main():
    parser = argparse.ArgumentParser(description="v21.0 APEX-CORE MOC Execute (15:24 IST)")
    parser.add_argument("--date", type=str, default=None)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--no-push", action="store_true")
    args = parser.parse_args()
    res = run_moc_execute_v21(date_iso=args.date, force=args.force, push_sheet=not args.no_push)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
