"""
Zero-GCP Apps Script JSON Bridge & Visual Payload Builder (`v20.0.2`).
Replaces gspread/service accounts completely (`requests` only):
- Builds deterministic `state/sheet_render_payload.json` for all 5 Google Sheet tabs
- Pushes payload via `POST` to Apps Script Web App (`doPost` reads JSON `body.secret`)
- Follows Apps Script `HTTP 302 -> script.googleusercontent.com` redirect cleanly (`allow_redirects=True`)
- Provides `export_v19_sheet()` for zero-GCP `v19.0.12` state migration.
"""

import argparse
import glob
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

import requests

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from scripts.v20.config_loader import REPO_ROOT, load_engine_params
from scripts.v20.gemini_underwriter import summarize_veto_precision_30d
from scripts.v20.state_store import EventStore

IST = timezone(timedelta(hours=5, minutes=30))

TAB_ORDER = (
    "Portfolio_Dashboard",
    "Active_Trade_Tickets",
    "Audited_Ledger_and_Friction",
    "Opportunity_Rotation_Matrix",
    "AI_Veto_Audit_Log",
)


def _find_latest_moc_queue(state_dir: str) -> Dict[str, Any]:
    files = sorted(glob.glob(os.path.join(state_dir, "moc_queue_*.json")))
    if not files:
        return {}
    try:
        with open(files[-1], "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _googlefinance_formula(symbol_cell: str, fallback_cmp: float) -> str:
    return f'=IFERROR(GOOGLEFINANCE("NSE:"&{symbol_cell}, "price"), {round(float(fallback_cmp), 2)})'


def build_sheet_render_payload(
    state: Dict[str, Any],
    events: List[Dict[str, Any]],
    moc_queue: Optional[Dict[str, Any]] = None,
    params: Optional[Dict[str, Any]] = None,
    as_of_ist: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Builds the complete deterministic JSON render payload (cell matrices, formulas,
    number formats, and header/warning metadata) for `state/sheet_render_payload.json`.
    """
    cfg = params or load_engine_params()
    queue = moc_queue or {}
    now_str = as_of_ist or datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

    recent_warnings = [w for w in (state.get("warnings") or []) if w]
    fallback_warnings = [w for w in recent_warnings if "BHAVCOPY_FALLBACK" in str(w).upper()]
    if fallback_warnings:
        banner = f"WARNING: {fallback_warnings[-1]}"
        banner_severity = "WARNING"
    elif recent_warnings:
        banner = f"NOTICE: {recent_warnings[-1]}"
        banner_severity = "NOTICE"
    else:
        banner = "OK | Official NSE Bhavcopy + Fail-Closed Meta Healthy"
        banner_severity = "OK"

    start_cap = float(state.get("starting_capital", cfg.get("starting_capital", 100000.0)))
    net_eq = float(state.get("current_net_equity", start_cap))
    realized_pnl = float(state.get("realized_pnl", 0.0))
    open_mtm = float(state.get("open_mtm", 0.0))
    total_fric = float(state.get("total_friction", 0.0))
    hwm = max(float(state.get("equity_hwm", start_cap)), start_cap)
    hwm_dd_pct = round(max(0.0, (hwm - net_eq) / hwm) * 100.0, 2) if hwm > 0 else 0.0
    open_heat_pct = round(float(state.get("open_heat_pct", 0.0)) * 100.0, 2)
    ret_pct = round(((net_eq / start_cap) - 1.0) * 100.0, 2) if start_cap > 0 else 0.0
    liquidbees_yield = round(
        sum(float(e.get("interest_rs", 0.0) or 0.0) for e in events if e.get("event_type") == "LIQUIDBEES_ACCRUAL"),
        2,
    )

    regime = state.get("regime") or {}
    reg_tier = str(regime.get("tier", "RISK_ON"))
    breadth_pct = float(regime.get("breadth_pct", 0.0) or 0.0)
    nsei_close = float(regime.get("nsei_close", 0.0) or 0.0)
    nsei_ema50 = float(regime.get("nsei_ema50", 0.0) or 0.0)

    drift_events = [e for e in events if e.get("event_type") == "EXECUTION_DRIFT_AUDIT"]
    avg_drift_bps = round(sum(abs(float(e.get("drift_bps", 0.0))) for e in drift_events) / len(drift_events), 2) if drift_events else 0.0

    closed_events = [e for e in events if e.get("event_type") in ("MIGRATED_CLOSED_TRADE", "PARTIAL_EXIT", "FULL_EXIT")]
    wins = sum(1 for e in closed_events if float(e.get("net_pnl", 0.0) or 0.0) > 0)
    win_rate = round((wins / len(closed_events)) * 100.0, 2) if closed_events else 0.0

    brk_dp = round(sum(float(e.get("brokerage_dp_pledge", 0.0) or 0.0) for e in closed_events), 2)
    stt_tot = round(sum(float(e.get("stt_ctt", 0.0) or 0.0) for e in closed_events), 2)
    exch_tot = round(sum(float(e.get("nse_stamp_sebi", 0.0) or 0.0) for e in closed_events), 2)
    gst_tot = round(sum(float(e.get("gst_18pct", 0.0) or 0.0) for e in closed_events), 2)
    mtf_int = round(sum(float(e.get("mtf_interest", 0.0) or 0.0) for e in closed_events), 2)
    slip_tot = round(sum(float(e.get("slippage_cost", 0.0) or 0.0) for e in closed_events), 2)

    # TAB 1: Portfolio_Dashboard
    dash_rows: List[List[Any]] = [
        [f"NSE ₹{start_cap:,.0f} QUANT MASTER LEDGER ({cfg.get('version', 'v20.0.2')} | K5_IC_CLEAN | ZERO-GCP BRIDGE)", "", "", "", "", "", "", "", "", "Updated", now_str],
        ["3-State Regime (NSE-500 Breadth + Nifty 50) | Dual-Stop [4%-8% / -10%] | T+2.25R -> 2.8x Chandelier | 0 MTF", "", "", "", "", "", "", "", "", "Data_Feed_Status", banner],
        [],
        ["Starting_Capital", "Current_Net_Equity", "Realized_Net_PnL", "Unrealized_MTM", "LiquidBees_Yield_6.5pct", "Portfolio_Return_Pct", "Open_Heat_Pct", "HWM_DD_Pct", "Total_Friction_Drag", "Audited_Legs", "Win_Rate_Pct"],
        [round(start_cap, 2), round(net_eq, 2), round(realized_pnl, 2), round(open_mtm, 2), liquidbees_yield, ret_pct, open_heat_pct, hwm_dd_pct, round(total_fric, 2), len(closed_events), win_rate],
        [],
        ["3-STATE REGIME & PORTFOLIO CAPACITY", "", "", "", "", "", "", "", "", "", ""],
        ["Regime_Tier", "NSE500_Breadth_Pct", "Nifty_Close", "Nifty_EMA50", "Open_Slots", "Max_Slots_Target", "Used_Cash_Rs", "Available_Cash_Rs", "Sizing_Equity_Rs", "Equity_HWM_Rs", "DD_Throttle_Active"],
        [reg_tier, breadth_pct, nsei_close, nsei_ema50, len(state.get("open_positions", [])), 0 if "CASH" in reg_tier else (2 if "CAUTION" in reg_tier else 5), state.get("used_cash", 0.0), state.get("available_cash", 0.0), state.get("sizing_equity", start_cap), round(hwm, 2), "YES" if hwm_dd_pct >= 4.0 else "NO"],
        [],
        ["ZERODHA 2026 STATUTORY FRICTION BREAKDOWN", "", "", "", "", "", "", "", "", "", ""],
        ["Brokerage_DP_Rs", "STT_CTT_Rs", "Exchange_Stamp_SEBI_Rs", "GST_18Pct_Rs", "MTF_Interest_Rs", "Slippage_Rs", "Total_Friction_Rs", "", "", "", ""],
        [brk_dp, stt_tot, exch_tot, gst_tot, mtf_int, slip_tot, round(total_fric, 2)],
        [],
        ["EXECUTION DRIFT AUDIT (15:25 SIM vs OFFICIAL NSE BHAVCOPY CLOSE)", f"Avg |Drift|: {avg_drift_bps} bps"],
        ["Date", "Symbol", "Sim_Entry_1525", "Official_Bhavcopy_Close", "Drift_Bps"],
    ]
    for de in drift_events[-10:][::-1]:
        dash_rows.append([de.get("date", ""), de.get("symbol", ""), de.get("sim_entry_1525", 0.0), de.get("official_bhavcopy_close", 0.0), de.get("drift_bps", 0.0)])

    # TAB 2: Active_Trade_Tickets (Open CNC only; Row 5 header -> Row 6 C6 symbol formula)
    ticket_rows: List[List[Any]] = [
        [f"ACTIVE NSE CNC SWING TICKETS ({cfg.get('version', 'v20.0.2')} | OPEN POSITIONS ONLY | TRUE EVENT STATE)"],
        ["Daytime prices wrapped in =IFERROR(GOOGLEFINANCE(\"NSE:\"&C6, \"price\"), fallback); Sheet values never overwrite Python."],
        [],
        [],
        ["Trade_ID", "Date_Issued", "Symbol", "Segment", "Direction", "Entry_Price", "Live_CMP", "Stop_Loss", "Init_Stop", "Target_1", "Qty", "Exposure_Rs", "High_WM", "Trading_Days", "Status", "Net_Unrealized_MTM_Rs"],
    ]
    for idx, pos in enumerate(state.get("open_positions", [])):
        sheet_row = 6 + idx
        last_cmp = float(pos.get("last_cmp", pos.get("entry_price", 0.0)) or 0.0)
        entry_px = float(pos.get("entry_price", 0.0) or 0.0)
        qty = int(pos.get("qty", 0) or 0)
        gross_mtm = round((last_cmp - entry_px) * qty, 2)
        ticket_rows.append([
            pos.get("trade_id", ""),
            pos.get("entry_date", ""),
            pos.get("symbol", ""),
            pos.get("segment", "CNC_CASH (1x)"),
            "LONG",
            round(entry_px, 2),
            _googlefinance_formula(f"C{sheet_row}", last_cmp),
            round(float(pos.get("stop_loss", 0.0) or 0.0), 2),
            round(float(pos.get("initial_stop", pos.get("stop_loss", 0.0)) or 0.0), 2),
            round(float(pos.get("target1", 0.0) or 0.0), 2),
            qty,
            round(entry_px * qty, 2),
            round(float(pos.get("high_wm", entry_px) or entry_px), 2),
            int(pos.get("trading_days_held", 0) or 0),
            pos.get("status", "ACTIVE_LIVE"),
            gross_mtm,
        ])

    # TAB 3: Audited_Ledger_and_Friction
    ledger_rows: List[List[Any]] = [
        [f"AUDITED LEDGER & ZERODHA 2026 STATUTORY FRICTION ({cfg.get('version', 'v20.0.2')})"],
        ["Complete closed trade history (migrated v19.0.12 + new v20.0.2 trades)."],
        [],
        ["Trade_ID", "Date_Issued", "Date_Exited", "Symbol", "Segment", "Direction", "Exit_Qty", "Entry_Price", "Exit_Price", "Buy_Turnover", "Sell_Turnover", "Gross_PnL", "Hold_Days", "Funded_Loan", "Brokerage_DP_Pledge", "STT_CTT", "NSE_Stamp_SEBI", "GST_18pct", "MTF_Interest", "Slippage_Cost", "Total_Friction", "Net_PnL", "Net_ROI_Pct", "Audit_Resolution"],
    ]
    for ev in closed_events:
        ledger_rows.append([
            ev.get("trade_id", ""),
            ev.get("date_issued", ev.get("entry_date", "")),
            ev.get("date", ev.get("date_exited", "")),
            ev.get("symbol", ""),
            ev.get("segment", "CNC_CASH (1x)"),
            ev.get("direction", "LONG"),
            int(ev.get("qty", ev.get("exit_qty", 0)) or 0),
            round(float(ev.get("entry_price", 0.0) or 0.0), 2),
            round(float(ev.get("exit_price", 0.0) or 0.0), 2),
            round(float(ev.get("buy_turnover", 0.0) or 0.0), 2),
            round(float(ev.get("sell_turnover", 0.0) or 0.0), 2),
            round(float(ev.get("gross_pnl", 0.0) or 0.0), 2),
            int(ev.get("hold_days", 0) or 0),
            round(float(ev.get("funded_loan", 0.0) or 0.0), 2),
            round(float(ev.get("brokerage_dp_pledge", 0.0) or 0.0), 2),
            round(float(ev.get("stt_ctt", 0.0) or 0.0), 2),
            round(float(ev.get("nse_stamp_sebi", 0.0) or 0.0), 2),
            round(float(ev.get("gst_18pct", 0.0) or 0.0), 2),
            round(float(ev.get("mtf_interest", 0.0) or 0.0), 2),
            round(float(ev.get("slippage_cost", 0.0) or 0.0), 2),
            round(float(ev.get("friction", ev.get("total_friction", 0.0)) or 0.0), 2),
            round(float(ev.get("net_pnl", 0.0) or 0.0), 2),
            round(float(ev.get("net_roi_pct", 0.0) or 0.0), 2),
            ev.get("reason", ev.get("audit_resolution", "")),
        ])

    # TAB 4: Opportunity_Rotation_Matrix
    radar_rows: List[List[Any]] = [
        [f"OPPORTUNITY ROTATION MATRIX ({cfg.get('version', 'v20.0.2')} | IC_CLEAN RANKED STAGE-2 RADAR)"],
        [f"Queue Date: {queue.get('date', '')} | Status: {queue.get('status', 'NO_QUEUE')} | Regime: {queue.get('regime', reg_tier)} | Model: {queue.get('model_used', 'N/A')}"],
        [],
        ["Rank", "Symbol", "Company_Name", "Industry", "Macro_Sector", "IC_CLEAN_Score", "Close_Rs", "Deliv_Pct_5d", "Pct_From_52W_High", "ATR5_ATR20", "Perf_6M_Pct", "Underwriter_Verdict", "Priority_Rank", "Sizing_Mult"],
    ]
    radar_items = queue.get("ranked_top10") or queue.get("approved") or []
    dec_map = {str(d.get("symbol", "")).upper(): d for d in (queue.get("decisions") or queue.get("rankedDecisions") or [])}
    if not radar_items:
        radar_rows.append(["", "PENDING_1510", "First live v20.0.2 pre-MOC scan runs at 15:10 IST next trading day", "", "", "", "", "", "", "", "", "WAIT", "", ""])
    for i, c in enumerate(radar_items[:10], start=1):
        su = str(c.get("symbol", "")).upper()
        dec = dec_map.get(su, {})
        verdict = dec.get("verdict") or ("APPROVE" if c in (queue.get("approved") or []) else "WATCH")
        radar_rows.append([
            i,
            su,
            c.get("company_name", su),
            c.get("industry", ""),
            c.get("macro_sector", ""),
            round(float(c.get("swing_alpha_score", 0.0) or 0.0), 2),
            round(float(c.get("close", 0.0) or 0.0), 2),
            round(float(c.get("deliv_pct_5d", 0.0) or 0.0), 2),
            round(float(c.get("pct_from_52w_high", 0.0) or 0.0), 2),
            round(float(c.get("atr5_atr20_ratio", 1.0) or 1.0), 3),
            round(float(c.get("perf_6m", 0.0) or 0.0) * 100.0, 2),
            verdict,
            int(c.get("priorityRank", dec.get("priorityRank", i))),
            float(c.get("sizingMultiplier", dec.get("sizingMultiplier", 1.0))),
        ])

    # TAB 5: AI_Veto_Audit_Log (rolling 30D counterfactual scorecard)
    today_date = datetime.now(IST).strftime("%Y-%m-%d")
    prec_30d = summarize_veto_precision_30d(events, today_date)
    cf_by_vid: Dict[str, Dict[str, Any]] = {}
    for e in events:
        if e.get("event_type") == "VETO_COUNTERFACTUAL_SCORED":
            cf_by_vid.setdefault(str(e.get("veto_id", "")), {})[str(e.get("horizon", ""))] = e

    veto_rows: List[List[Any]] = [
        [f"AI EVENT UNDERWRITER VETO AUDIT LOG & 30D COUNTERFACTUAL SCORECARD ({cfg.get('version', 'v20.0.2')})"],
        ["30D_Scored_Evaluations", prec_30d.get("scored_count_30d", 0), "Good_Saves (<= -2%)", prec_30d.get("good_saves_count", 0), "False_Vetoes (>= +4%)", prec_30d.get("false_vetoes_count", 0), "Veto_Precision_Pct", prec_30d.get("precision_pct") if prec_30d.get("precision_pct") is not None else "N/A"],
        [],
        ["Timestamp_Or_Date", "Symbol", "CMP_At_Veto", "Veto_Reason", "Verifiable_Red_Flags", "Outcome", "T5_Close", "T5_Ret_Pct", "T5_Class", "T10_Close", "T10_Ret_Pct", "T10_Class"],
    ]
    veto_events = [e for e in events if e.get("event_type") in ("MIGRATED_VETO", "VETO_RECORDED", "OVERRIDE_UNSUPPORTED_VETO")]
    for ve in veto_events[::-1]:
        vid = str(ve.get("veto_id") or f"{ve.get('date')}-{ve.get('symbol')}")
        cf = cf_by_vid.get(vid, {})
        t5, t10 = cf.get("T+5", {}), cf.get("T+10", {})
        outcome = ve.get("outcome") or ("OVERRIDE_APPROVED" if ve.get("event_type") == "OVERRIDE_UNSUPPORTED_VETO" else "VETOED")
        flags = ve.get("verifiableRedFlags") or ve.get("original_flags") or []
        veto_rows.append([
            ve.get("timestamp", ve.get("date", "")),
            ve.get("symbol", ""),
            round(float(ve.get("cmp_at_veto", 0.0) or 0.0), 2),
            ve.get("rationale", ve.get("original_rationale", "")),
            "; ".join(str(x) for x in flags) if isinstance(flags, list) else str(flags),
            outcome,
            t5.get("close_at_horizon", ""),
            t5.get("fwd_ret_pct", ""),
            t5.get("classification", ""),
            t10.get("close_at_horizon", ""),
            t10.get("fwd_ret_pct", ""),
            t10.get("classification", ""),
        ])

    return {
        "version": str(cfg.get("version", "v20.0.2")),
        "generated_at_ist": now_str,
        "banner_severity": banner_severity,
        "tabs": {
            "Portfolio_Dashboard": dash_rows,
            "Active_Trade_Tickets": ticket_rows,
            "Audited_Ledger_and_Friction": ledger_rows,
            "Opportunity_Rotation_Matrix": radar_rows,
            "AI_Veto_Audit_Log": veto_rows,
        },
        "formats": {
            "Portfolio_Dashboard": {
                "header_rows": [4, 8, 12, 16], "freeze_rows": 2,
                "currency_ranges": ["A5:E5", "I5:I5", "G9:J9", "A13:G13", "C17:D30"],
                "number_ranges": ["F5:H5", "K5:K5", "B9:D9", "E17:E30"],
                "int_ranges": ["J5:J5", "E9:F9"],
                "pnl_ranges": ["C5:D5", "F5:F5"],
            },
            "Active_Trade_Tickets": {
                "header_rows": [5], "freeze_rows": 5,
                "currency_ranges": ["F6:J50", "L6:M50", "P6:P50"],
                "int_ranges": ["K6:K50", "N6:N50"],
                "pnl_ranges": ["P6:P50"],
            },
            "Audited_Ledger_and_Friction": {
                "header_rows": [4], "freeze_rows": 4,
                "currency_ranges": ["H5:L500", "N5:V500"],
                "number_ranges": ["W5:W500"],
                "int_ranges": ["G5:G500", "M5:M500"],
                "pnl_ranges": ["L5:L500", "V5:W500"],
            },
            "Opportunity_Rotation_Matrix": {
                "header_rows": [4], "freeze_rows": 4,
                "currency_ranges": ["G5:G25"],
                "number_ranges": ["F5:F25", "H5:K25", "N5:N25"],
                "int_ranges": ["A5:A25", "M5:M25"],
            },
            "AI_Veto_Audit_Log": {
                "header_rows": [4], "freeze_rows": 4,
                "currency_ranges": ["C5:C500", "G5:G500", "J5:J500"],
                "number_ranges": ["H2:H2", "H5:H500", "K5:K500"],
                "int_ranges": ["B2:B2", "D2:D2", "F2:F2"],
                "pnl_ranges": ["H5:H500", "K5:K500"],
            },
        },
    }


def _post_bridge(
    bridge_url: str,
    body: Dict[str, Any],
    post_fn: Optional[Callable[..., Any]] = None,
    retries: int = 2,
    timeout: int = 30,
) -> Dict[str, Any]:
    caller = post_fn or requests.post
    last_err = ""
    for attempt in range(retries + 1):
        try:
            # Apps Script doPost CANNOT inspect HTTP headers and redirects HTTP 302 -> script.googleusercontent.com;
            # secret MUST remain inside the JSON body (`body["secret"]`) and allow_redirects=True MUST be set.
            resp = caller(bridge_url, json=body, allow_redirects=True, timeout=timeout)
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code}: {str(getattr(resp, 'text', ''))[:200]}"
            else:
                data = resp.json()
                if data.get("status") == "OK":
                    return data
                last_err = f"Bridge returned non-OK status: {data}"
                if data.get("status") == "UNAUTHORIZED":
                    raise PermissionError(last_err)
        except PermissionError:
            raise
        except Exception as exc:
            last_err = str(exc)
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Apps Script Bridge request failed after {retries + 1} attempts: {last_err}")


def save_and_push_sheet_payload(
    base_dir: Optional[str] = None,
    bridge_url: Optional[str] = None,
    bridge_secret: Optional[str] = None,
    dry_run: bool = False,
    post_fn: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """
    Saves `state/sheet_render_payload.json` deterministically, and pushes it to `SHEET_BRIDGE_URL`.
    Logs a warning and exits cleanly if `SHEET_BRIDGE_URL` is unset (pre-cutover safe).
    """
    root = base_dir or REPO_ROOT
    params = load_engine_params(os.path.join(root, "config", "engine_params.json"))
    state_dir = os.path.join(root, "state")
    store = EventStore(os.path.join(state_dir, "events.jsonl"), os.path.join(state_dir, "portfolio_state.json"))
    events = store.load_events()
    if os.path.exists(store.snapshot_path):
        with open(store.snapshot_path, "r", encoding="utf-8") as f:
            state = json.load(f)
    else:
        state = store.materialize(starting_capital=float(params.get("starting_capital", 100000.0)))

    payload = build_sheet_render_payload(state, events, moc_queue=_find_latest_moc_queue(state_dir), params=params)
    payload_path = os.path.join(state_dir, "sheet_render_payload.json")
    os.makedirs(state_dir, exist_ok=True)
    with open(payload_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)

    if dry_run:
        return {"status": "DRY_RUN_SAVED", "payload_path": payload_path, "tabs": {k: len(v) for k, v in payload["tabs"].items()}, "payload": payload}

    url = (bridge_url if bridge_url is not None else os.environ.get("SHEET_BRIDGE_URL", "")).strip()
    secret = (bridge_secret if bridge_secret is not None else os.environ.get("SHEET_BRIDGE_SECRET", "")).strip()
    if not url:
        print("WARNING: SHEET_BRIDGE_URL is unset; saved state/sheet_render_payload.json without webhook push.")
        return {"status": "SAVED_NO_BRIDGE_URL", "payload_path": payload_path, "tabs": {k: len(v) for k, v in payload["tabs"].items()}}
    if not secret:
        raise RuntimeError("Missing SHEET_BRIDGE_SECRET while SHEET_BRIDGE_URL is set")

    body = {"secret": secret, "action": "render_v20", "payload": payload}
    resp_data = _post_bridge(url, body, post_fn=post_fn, retries=2, timeout=30)
    return {"status": "RENDERED_VIA_BRIDGE", "payload_path": payload_path, "bridge_response": resp_data}


def export_v19_sheet(
    bridge_url: Optional[str] = None,
    bridge_secret: Optional[str] = None,
    snapshot_path: Optional[str] = None,
    post_fn: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """
    Exports live `v19.0.12` tabs & ScriptProperties (`INIT_SL_*`/`HIGH_WM_*`) via the Apps Script JSON Bridge
    (or from a local JSON snapshot fallback for offline dry-runs).
    """
    if snapshot_path and os.path.exists(snapshot_path):
        with open(snapshot_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data

    url = (bridge_url if bridge_url is not None else os.environ.get("SHEET_BRIDGE_URL", "")).strip()
    secret = (bridge_secret if bridge_secret is not None else os.environ.get("SHEET_BRIDGE_SECRET", "")).strip()
    if not url or not secret:
        raise RuntimeError("Missing SHEET_BRIDGE_URL or SHEET_BRIDGE_SECRET for export_v19")

    body = {"secret": secret, "action": "export_v19"}
    return _post_bridge(url, body, post_fn=post_fn, retries=2, timeout=30)


def main():
    p = argparse.ArgumentParser(description="Zero-GCP Apps Script JSON Bridge for NSE Engine v20.0.2")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--pull-export", action="store_true", help="Call action=export_v19 and print summary")
    args = p.parse_args()
    if args.pull_export:
        out = export_v19_sheet()
        print(json.dumps({"status": out.get("status"), "tabs": list((out.get("tabs") or {}).keys())}, indent=2))
        return
    res = save_and_push_sheet_payload(dry_run=args.dry_run)
    print(json.dumps({k: v for k, v in res.items() if k != "payload"}, indent=2))


if __name__ == "__main__":
    main()
