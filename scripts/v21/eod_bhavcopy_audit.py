"""
`19:00 IST` Entrypoint for `v21.0 APEX-CORE` (`scripts/v21/eod_bhavcopy_audit.py`).
- Downloads official NSE `sec_bhavdata_full` + UDiFF ISIN + `EQUITY_L.csv` + `sec_list.csv` (fail-closed, INE* only).
- Updates rolling EOD cache (400 days) with `apply_split_bonus_adjustments` (`open_cliff_fallback`).
- Computes tomorrow's `cont_scale` / `breadth50` / `breadth200` / `regime_tier` from official T Bhavcopy.
- Credits daily 6.5% LiquidBees yield on idle cash.
- Logs `sim_fill_1524 vs official_bhavcopy_close` execution drift & updates `last_close` on open positions.
- Scores T+5 / T+10 counterfactual vetoes.
- Advances rebalance cadence counter & renders 5 Sheet tabs via `sheet_renderer_v21.py`.
"""

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

import pandas as pd

from scripts.v20.gemini_underwriter import score_counterfactual_vetoes
from scripts.v20.state_store import EventStore
from scripts.v21.apex_engine import compute_apex_panel_signals
from scripts.v21.data_feeds import (
    REPO_ROOT,
    apply_split_bonus_adjustments,
    build_panel_from_eod_df,
    check_ist_window,
    download_nse_eod_day,
    fetch_index_series_with_cache,
    filter_non_etf_equities,
    load_or_build_eod_cache,
    load_v21_params,
    refresh_universe_meta,
    resolve_rolling_eod_cache_path,
    save_eod_cache,
)
from scripts.v21.sheet_renderer_v21 import render_and_push_v21
from scripts.v21.state_v21 import materialize_v21_state

IST = timezone(timedelta(hours=5, minutes=30))


def run_eod_audit_v21(
    base_dir: Optional[str] = None,
    date_iso: Optional[str] = None,
    bhav_downloader: Optional[Callable[[str], Optional[pd.DataFrame]]] = None,
    meta_refresher: Optional[Callable[[str, list], tuple]] = None,
    index_fetcher: Optional[Callable[[str], pd.Series]] = None,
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
    elif not force and not check_ist_window(hhmm, 1830, 2355):
        return {"status": "OUT_OF_WINDOW_SKIP", "date": today_iso, "phase": "V21_EOD_AUDIT", "ist_hhmm": hhmm}
    params = load_v21_params(os.path.join(root, "config", "v21_params.json"))

    state_dir = os.path.join(root, "state")
    data_dir = os.path.join(root, "data")
    store = EventStore(os.path.join(state_dir, "events.jsonl"), os.path.join(state_dir, "portfolio_state.json"))

    if not force and store.has_phase_completed(today_iso, "V21_EOD_AUDIT"):
        return {"status": "IDEMPOTENT_SKIP", "date": today_iso, "phase": "V21_EOD_AUDIT"}

    meta_path = os.path.join(data_dir, "nse_universe_meta.json")
    meta_fn = meta_refresher or (lambda p, h: refresh_universe_meta(p, h))
    meta, warn_msg = meta_fn(meta_path, params.get("nse_holidays", []))
    if warn_msg:
        store.append_event({"event_type": "WARNING", "date": today_iso, "message": warn_msg})

    eq_isin_map = meta.get("equity_l_isin") or {}
    day_df = (bhav_downloader or download_nse_eod_day)(today_iso)
    rolling_gz = os.path.join(data_dir, "nse_eod_cache_rolling_1y.csv.gz")
    read_path = resolve_rolling_eod_cache_path(data_dir)
    eod_df = load_or_build_eod_cache(read_path) if os.path.exists(read_path) else pd.DataFrame()

    if day_df is None or day_df.empty:
        store.append_event({"event_type": "WARNING", "date": today_iso, "message": f"BHAVCOPY_FALLBACK: no NSE official file for {today_iso}"})
    else:
        day_clean = filter_non_etf_equities(day_df, equity_isin_map=eq_isin_map if eq_isin_map else None)
        eod_df = pd.concat([eod_df[eod_df["DATE"] != today_iso], day_clean], ignore_index=True) if not eod_df.empty else day_clean.copy()
        keep_dates = set(sorted(eod_df["DATE"].unique().tolist())[-400:])
        eod_df = eod_df[eod_df["DATE"].isin(keep_dates)].copy()
        eod_df = apply_split_bonus_adjustments(eod_df)
        save_eod_cache(eod_df, rolling_gz)

    events = store.load_events()
    day_close_map: Dict[str, float] = {}
    if day_df is not None and not day_df.empty:
        day_close_map = {str(r["SYMBOL"]).upper(): float(r["CLOSE"]) for _, r in day_df.iterrows()}

    # 1. Execution drift audit (sim_fill_1524 vs official Bhavcopy close)
    drift_count = 0
    for ev in events:
        if ev.get("event_type") == "TRADE_OPEN" and ev.get("date") == today_iso:
            sym = str(ev["symbol"]).upper()
            if sym in day_close_map:
                sim_px = float(ev.get("sim_fill_1524", ev["entry_price"]))
                off_px = day_close_map[sym]
                drift_bps = ((off_px / sim_px) - 1.0) * 10000.0 if sim_px > 0 else 0.0
                store.append_event({
                    "event_type": "EXECUTION_DRIFT_AUDIT",
                    "date": today_iso,
                    "symbol": sym,
                    "sim_fill_1524": sim_px,
                    "official_bhavcopy_close": off_px,
                    "drift_bps": round(drift_bps, 2),
                })
                drift_count += 1

    # 2. Update last_close & auto-clear CORP_ACTION_HOLD (rescaling qty/entry_price on verified split/bonus!)
    day_row_map: Dict[str, Dict[str, float]] = {}
    if day_df is not None and not day_df.empty:
        for _, r in day_df.iterrows():
            day_row_map[str(r["SYMBOL"]).upper()] = {
                "close": float(r["CLOSE"]),
                "prev_close": float(r.get("PREV_CLOSE", r["CLOSE"])),
                "open": float(r.get("OPEN", r["CLOSE"])),
            }

    state_pre = materialize_v21_state(
        events,
        starting_capital=float(params["starting_capital_rs"]),
        mark_prices=day_close_map,
        rebalance_td=int(params["portfolio"]["rebalance_td"]),
    )
    for pos in state_pre["open_positions"]:
        sym = pos["symbol"]
        if sym not in day_close_map:
            continue
        upd: Dict[str, Any] = {
            "event_type": "POSITION_UPDATE",
            "date": today_iso,
            "trade_id": pos["trade_id"],
            "symbol": sym,
            "last_close": round(day_close_map[sym], 2),
        }
        if pos.get("status") == "CORP_ACTION_HOLD":
            info = day_row_map.get(sym, {})
            old_lc = float(pos.get("last_close", pos["entry_price"]))
            off_prev = float(info.get("prev_close", 0.0))
            off_open = float(info.get("open", 0.0))
            ratio = 1.0
            if old_lc > 0 and off_prev > 0 and abs(off_prev / old_lc - 1.0) > 0.05:
                ratio = off_prev / old_lc
            elif old_lc > 0 and off_open > 0 and ((0.02 <= off_open / old_lc <= 0.68) or (2.20 <= off_open / old_lc <= 25.0)):
                ratio = off_open / old_lc
            if ratio != 1.0 and 0.02 <= ratio <= 25.0:
                new_qty = max(1, int(round(pos["qty"] / ratio)))
                new_ent = round((pos["qty"] * pos["entry_price"]) / new_qty, 2)
                upd["qty"] = new_qty
                upd["entry_price"] = new_ent
            upd["status"] = "ACTIVE_CNC"
        store.append_event(upd)

    # 3. Credit daily LiquidBees yield (6.5% / 252 on actual idle cash)
    annual_yield = float(params["portfolio"].get("liquidbees_annual_yield", 0.065))
    idle_cash = max(0.0, float(state_pre["cash"]))
    daily_yield = round(idle_cash * (annual_yield / 252.0), 2)
    if daily_yield > 0:
        store.append_event({
            "event_type": "LIQUIDBEES_YIELD",
            "date": today_iso,
            "idle_cash": round(idle_cash, 2),
            "amount_rs": daily_yield,
        })

    # 4. Recompute tomorrow's strict T-1 regime & cont_scale from official EOD cache
    if not eod_df.empty:
        idx_cache_path = os.path.join(data_dir, "indices_cache.json")
        idx_fn = index_fetcher or (lambda sym: fetch_index_series_with_cache(sym, idx_cache_path, range_str="2y"))
        nsei_s = idx_fn("^NSEI")
        mid50_s = idx_fn("^NSEMDCP50")
        u_cfg = params["universe"]
        panel = build_panel_from_eod_df(eod_df, nsei_s, mid50_s, equity_isin_map=eq_isin_map if eq_isin_map else None)
        sigs = compute_apex_panel_signals(
            panel,
            min_adv_cr=float(u_cfg["min_adv30_cr"]),
            min_price=float(u_cfg["min_price"]),
            max_price=float(u_cfg["max_price"]),
            min_hist_days=int(u_cfg["min_history_days"]),
            max_lock_freq_20d=float(u_cfg["max_zero_range_lock_freq_20d"]),
        )
        last_i = len(sigs["dates"]) - 1
        store.append_event({
            "event_type": "REGIME_UPDATE",
            "date": today_iso,
            "regime_tier": str(sigs["tier"][last_i]),
            "cont_scale": round(float(sigs["cont_scale"][last_i]), 3),
            "breadth50_pct": round(float(sigs["breadth50"][last_i]), 2),
            "breadth200_pct": round(float(sigs["breadth200"][last_i]), 2),
        })

        # 5. Score T+5 / T+10 counterfactual vetoes
        trading_dates = sorted(eod_df["DATE"].unique().tolist())
        close_lookup = {(str(r["SYMBOL"]).upper(), str(r["DATE"])): float(r["CLOSE"]) for _, r in eod_df.iterrows()}
        new_scores = score_counterfactual_vetoes(events, close_lookup, trading_dates)
        for sev in new_scores:
            store.append_event(sev)

    # 6. Tick rebalance cadence counter
    was_rebal = any(ev.get("event_type") == "REBALANCE_EXECUTED" and ev.get("date") == today_iso for ev in events)
    store.append_event({"event_type": "EOD_DAY_TICK", "date": today_iso, "was_rebalance_day": was_rebal})
    store.append_event({"event_type": "PHASE_COMPLETED", "date": today_iso, "phase": "V21_EOD_AUDIT"})

    events = store.load_events()
    final_state = materialize_v21_state(
        events,
        starting_capital=float(params["starting_capital_rs"]),
        mark_prices=day_close_map,
        rebalance_td=int(params["portfolio"]["rebalance_td"]),
    )
    os.makedirs(state_dir, exist_ok=True)
    with open(os.path.join(state_dir, "portfolio_state.json"), "w", encoding="utf-8") as f:
        json.dump(final_state, f, indent=2)

    sheet_res = render_and_push_v21(final_state, events, state_dir, params=params, push_remote=push_sheet)
    return {
        "status": "OK",
        "date": today_iso,
        "drift_audits": drift_count,
        "liquidbees_yield_rs": daily_yield,
        "net_equity": final_state["net_equity"],
        "regime_state": final_state["regime_state"],
        "days_until_next_rebalance": final_state["days_until_next_rebalance"],
        "warning": warn_msg or "",
        "sheet_status": sheet_res.get("status"),
    }


def main():
    parser = argparse.ArgumentParser(description="v21.0 APEX-CORE EOD Bhavcopy Audit (19:00 IST)")
    parser.add_argument("--date", type=str, default=None)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--no-push", action="store_true")
    args = parser.parse_args()
    res = run_eod_audit_v21(date_iso=args.date, force=args.force, push_sheet=not args.no_push)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
