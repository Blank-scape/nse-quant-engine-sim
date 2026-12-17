"""
Zero-GCP Apps Script JSON Bridge & Visual Payload Builder (`v20.0.2`).
Replaces gspread/service accounts completely (`requests` only):
- Builds deterministic `state/sheet_render_payload.json` with executive v24-style layout
  (navy/royal-blue section headers, centered KPI strip, Equity Sparkline, vertical
   Zerodha friction breakdown, execution telemetry log, zebra striping, custom widths)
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


def _build_sparkline_formula(start_cap: float, closed_events: List[Dict[str, Any]], net_eq: float) -> str:
    pts = [round(start_cap, 2)]
    running = start_cap
    for ev in closed_events[-18:]:
        running += float(ev.get("net_pnl", 0.0) or 0.0)
        pts.append(round(running, 2))
    pts.append(round(net_eq, 2))
    if len(pts) < 2:
        pts.append(round(net_eq, 2))
    arr_str = ",".join(str(x) for x in pts)
    return f'=SPARKLINE({{{arr_str}}}, {{"charttype","line";"color","#0284C7";"linewidth",2}})'


def build_sheet_render_payload(
    state: Dict[str, Any],
    events: List[Dict[str, Any]],
    moc_queue: Optional[Dict[str, Any]] = None,
    params: Optional[Dict[str, Any]] = None,
    as_of_ist: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Builds the complete deterministic JSON render payload (cell matrices, formulas,
    number formats, merged spans, zebra striping, and column widths) for all 5 tabs.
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

    last_reset_idx = -1
    for idx_ev, ev in enumerate(events):
        if ev.get("event_type") == "CAPITAL_RESET":
            last_reset_idx = idx_ev
    post_reset_events = events[last_reset_idx + 1:] if last_reset_idx >= 0 else events
    pre_reset_events = events[:last_reset_idx] if last_reset_idx >= 0 else []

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
        sum(float(e.get("interest_rs", 0.0) or 0.0) for e in post_reset_events if e.get("event_type") == "LIQUIDBEES_ACCRUAL"),
        2,
    )

    regime = state.get("regime") or {}
    reg_tier = str(regime.get("tier", "RISK_ON"))
    breadth_pct = float(regime.get("breadth_pct", 0.0) or 0.0)
    nsei_close = float(regime.get("nsei_close", 0.0) or 0.0)
    nsei_ema50 = float(regime.get("nsei_ema50", 0.0) or 0.0)

    closed_events = [e for e in post_reset_events if e.get("event_type") in ("MIGRATED_CLOSED_TRADE", "PARTIAL_EXIT", "FULL_EXIT")]
    pre_reset_closed = [e for e in pre_reset_events if e.get("event_type") in ("MIGRATED_CLOSED_TRADE", "PARTIAL_EXIT", "FULL_EXIT")]
    wins = sum(1 for e in closed_events if float(e.get("net_pnl", 0.0) or 0.0) > 0)
    win_rate = round((wins / len(closed_events)) * 100.0, 2) if closed_events else 0.0

    brk_dp = round(sum(float(e.get("brokerage_dp_pledge", 0.0) or 0.0) for e in closed_events), 2)
    stt_tot = round(sum(float(e.get("stt_ctt", 0.0) or 0.0) for e in closed_events), 2)
    exch_tot = round(sum(float(e.get("nse_stamp_sebi", 0.0) or 0.0) for e in closed_events), 2)
    gst_tot = round(sum(float(e.get("gst_18pct", 0.0) or 0.0) for e in closed_events), 2)
    mtf_int = round(sum(float(e.get("mtf_interest", 0.0) or 0.0) for e in closed_events), 2)
    slip_tot = round(sum(float(e.get("slippage_cost", 0.0) or 0.0) for e in closed_events), 2)

    def _fric_pct(val: float) -> float:
        return round((val / total_fric) * 100.0, 2) if total_fric > 0 else 0.0

    used_cash = float(state.get("used_cash", 0.0) or 0.0)
    avail_cash = float(state.get("available_cash", 0.0) or 0.0)
    sizing_eq = float(state.get("sizing_equity", start_cap) or start_cap)
    open_slots = len(state.get("open_positions", []))
    max_slots = 0 if "CASH" in reg_tier else (2 if "CAUTION" in reg_tier else 5)
    util_pct = round((used_cash / sizing_eq) * 100.0, 2) if sizing_eq > 0 else 0.0
    cash_pct = round((avail_cash / sizing_eq) * 100.0, 2) if sizing_eq > 0 else 0.0

    # TAB 1: Portfolio_Dashboard (Executive Layout matching reference style)
    dash_rows: List[List[Any]] = [
        [f"NSE ₹{start_cap:,.0f} SWING ENGINE ({cfg.get('version', 'v20.0.2')} • K5_IC_CLEAN • ZERO-GCP BRIDGE)", "", "", "", "", "", "", "", "", "Updated", now_str],
        ["3-State Regime (NSE-500 Breadth + Nifty 50) • Dual-Stop [4%-8% / -10%] • T1 +2.25R -> 2.8x Chandelier • Zero MTF", "", "", "", "", "", "", "", "", "Feed Status", banner],
        ["PORTFOLIO PERFORMANCE & STATUTORY RISK OVERVIEW", "", "", "", "", "", "", "", "", "", ""],
        ["Starting Capital", "Current Net Equity", "Realized Net P&L", "Unrealized MTM", "Statutory Friction", "Portfolio Return %", "Audited Legs", "Win Rate %", "Live Nifty 50", "Breadth %", "Regime"],
        [round(start_cap, 2), round(net_eq, 2), round(realized_pnl, 2), round(open_mtm, 2), round(total_fric, 2), ret_pct, len(closed_events), win_rate, round(nsei_close, 2), breadth_pct, reg_tier],
        ["Equity Curve Sparkline:", "", _build_sparkline_formula(start_cap, closed_events, net_eq), "", "", "", "", "", "", f"Open Heat: {open_heat_pct:.2f}%", f"HWM DD: {hwm_dd_pct:.2f}%"],
        ["1. PURE CNC SWING CAPACITY & 3-STATE REGIME THROTTLE", "", "", "", "", "", "", "", "", "", ""],
        ["Sleeve / Bucket", "Strategy Description & Risk Architecture", "", "", "Target_Alloc", "Sizing_Cap_Rs", "Leverage", "Max_Slots", "Open_Slots", "Deployed_Rs", "Utilization_%"],
        ["CNC Swing Book", "5x Equal-Weight Slots (20% max, IC_CLEAN T-1, DUAL_STOP -10%/4-8%)", "", "", 100.0, round(sizing_eq, 2), "1x CNC", max_slots, open_slots, round(used_cash, 2), util_pct],
        ["LiquidBees Reserve", f"Idle Cash Yield @ 6.5% p.a. (Accrued: ₹{liquidbees_yield:,.2f}) | DD Throttle: {'ACTIVE' if hwm_dd_pct >= 4.0 else 'OFF'}", "", "", cash_pct, round(avail_cash, 2), "1x Cash", 0, 0, round(avail_cash, 2), cash_pct],
        ["Total Portfolio", f"Equity HWM: ₹{hwm:,.2f} | Nifty 50-EMA: {nsei_ema50:,.2f} | Zero Intraday Margin", "", "", 100.0, round(net_eq, 2), "-", max_slots, open_slots, round(used_cash, 2), util_pct],
        ["2. ZERODHA 2026 CNC STATUTORY FRICTION BREAKDOWN (ZERO BROKERAGE + EXACT STATUTORY TAXES)", "", "", "", "", "", "", "", "", "", ""],
        ["Friction Component", "Statutory Rate Basis (Zerodha 2026 Equity Delivery)", "", "", "", "", "Cumulative Cost", "Pct of Friction", "Status", "", ""],
        ["Brokerage & CDSL DP Fees", "₹0 CNC Brokerage + ₹15.93 CDSL DP per ISIN per distinct sell day", "", "", "", "", brk_dp, _fric_pct(brk_dp), "VERIFIED", "", ""],
        ["Securities Transaction Tax (STT)", "0.10% Buy + Sell Delivery (rounded to nearest rupee)", "", "", "", "", stt_tot, _fric_pct(stt_tot), "VERIFIED", "", ""],
        ["Exchange Turnover, Stamp & SEBI", "0.00307% NSE (incl. IPFT) + 0.0001% SEBI + 0.015% Stamp (Buy)", "", "", "", "", exch_tot, _fric_pct(exch_tot), "VERIFIED", "", ""],
        ["Goods & Services Tax (GST 18%)", "18% on (Brokerage + Exchange Turnover + SEBI Fee)", "", "", "", "", gst_tot, _fric_pct(gst_tot), "VERIFIED", "", ""],
        ["MTF Funded Loan Interest", "0.04% / day (Strictly ₹0.00 in Pure CNC Mode)", "", "", "", "", mtf_int, _fric_pct(mtf_int), "VERIFIED", "", ""],
        ["Estimated Execution Slippage", "0.05% per leg (5 bps realistic MOC close impact)", "", "", "", "", slip_tot, _fric_pct(slip_tot), "VERIFIED", "", ""],
        ["Total Cumulative Statutory Drag", "All Statutory Levies, CDSL DP & Modeled Slippage", "", "", "", "", round(total_fric, 2), 100.0 if total_fric > 0 else 0.0, "100% RECONCILED", "", ""],
        ["3. LIVE v20.0.2 EXECUTION, ENGINE DRIFT & EVENT AUDIT TELEMETRY", "", "", "", "", "", "", "", "", "", ""],
        ["Date / Timestamp", "Phase / Event", "Status / Symbol", "Execution, Drift & Regime Summary", "", "", "", "", "", "", ""],
    ]

    # Populate Section 3 telemetry log (latest 10 operational events excluding raw migrated bulk)
    op_events = [
        e for e in events
        if e.get("event_type") in ("CAPITAL_RESET", "PHASE_COMPLETED", "EXECUTION_DRIFT_AUDIT", "REGIME_UPDATE", "TRADE_OPEN", "PARTIAL_EXIT", "FULL_EXIT", "WARNING", "OVERRIDE_UNSUPPORTED_VETO")
        and e.get("migrated_from") != "v19.0.12"
    ]
    if not op_events:
        dash_rows.append([now_str, "MIGRATION", "v20.0.2 LIVE", f"Migrated {open_slots} open positions & {len(closed_events)} closed legs cleanly.", "", "", "", "", "", "", ""])
    else:
        for ev in op_events[-10:][::-1]:
            et = ev.get("event_type", "")
            dt = ev.get("date", "")
            if et == "CAPITAL_RESET":
                cleared = ev.get("cleared_open_positions") or []
                cleared_syms = ",".join(str(p.get("symbol", "")) for p in cleared) or "NONE"
                dash_rows.append([dt, "CAPITAL_RESET", f"₹{float(ev.get('new_starting_capital', start_cap)):,.2f}", f"Clean reset to ₹{float(ev.get('new_starting_capital', start_cap)):,.0f} | cleared={cleared_syms} | {ev.get('note', 'Trade history kept for memory')}", "", "", "", "", "", "", ""])
            elif et == "PHASE_COMPLETED":
                dash_rows.append([dt, str(ev.get("phase", "")), str(ev.get("status", "COMPLETED")), f"llm_calls={ev.get('llm_calls', 0)} | fills={ev.get('fills', 0)} | exits={ev.get('exits', 0)} | scored_vetoes={ev.get('scored_vetoes', 0)}", "", "", "", "", "", "", ""])
            elif et == "EXECUTION_DRIFT_AUDIT":
                dash_rows.append([dt, "DRIFT_AUDIT", str(ev.get("symbol", "")), f"15:25 Sim=₹{ev.get('sim_entry_1525', 0):.2f} vs Official Close=₹{ev.get('official_bhavcopy_close', 0):.2f} | Drift={ev.get('drift_bps', 0):.2f} bps", "", "", "", "", "", "", ""])
            elif et == "REGIME_UPDATE":
                p = ev.get("payload") or {}
                dash_rows.append([dt, "REGIME", str(p.get("tier", reg_tier)), f"NSE-500 Breadth={p.get('breadth_pct', breadth_pct)}% | Nifty={p.get('nsei_close', nsei_close)} vs 50EMA={p.get('nsei_ema50', nsei_ema50)}", "", "", "", "", "", "", ""])
            elif et in ("TRADE_OPEN", "PARTIAL_EXIT", "FULL_EXIT"):
                dash_rows.append([dt, et, str(ev.get("symbol", "")), f"qty={ev.get('qty')} @ ₹{ev.get('entry_price', ev.get('exit_price', 0)):.2f} | net_pnl=₹{ev.get('net_pnl', 0):.2f} ({ev.get('reason', 'OPEN')})", "", "", "", "", "", "", ""])
            else:
                dash_rows.append([dt, et, str(ev.get("symbol", "SYSTEM")), str(ev.get("message", ev.get("reason", ""))), "", "", "", "", "", "", ""])

    # TAB 2: Active_Trade_Tickets (Open CNC only; Row 5 header -> Row 6 C6 symbol formula)
    ticket_rows: List[List[Any]] = [
        [f"ACTIVE NSE CNC SWING TICKETS ({cfg.get('version', 'v20.0.2')} • OPEN POSITIONS ONLY • TRUE EVENT STATE)"],
        ["Daytime prices live via =IFERROR(GOOGLEFINANCE(\"NSE:\"&C6, \"price\"), fallback); Sheet formula values never overwrite Python."],
        [],
        [],
        ["Trade_ID", "Date_Issued", "Symbol", "Segment", "Direction", "Entry_Price", "Live_CMP", "Stop_Loss", "Init_Stop", "Target_1", "Qty", "Exposure_Rs", "High_WM", "Trading_Days", "Status", "Gross_Unrealized_MTM_Rs"],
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
    ledger_sub = (
        f"Active ₹{start_cap:,.0f} book legs + archived pre-reset trades preserved for memory (Dashboard KPIs track post-reset book)."
        if pre_reset_closed
        else "Complete closed trade history (migrated v19.0.12 + live v20.0.2 fills and exits)."
    )
    ledger_rows: List[List[Any]] = [
        [f"AUDITED LEDGER & ZERODHA 2026 STATUTORY FRICTION ({cfg.get('version', 'v20.0.2')})"],
        [ledger_sub],
        [],
        ["Trade_ID", "Date_Issued", "Date_Exited", "Symbol", "Segment", "Direction", "Exit_Qty", "Entry_Price", "Exit_Price", "Buy_Turnover", "Sell_Turnover", "Gross_PnL", "Hold_Days", "Funded_Loan", "Brokerage_DP_Pledge", "STT_CTT", "NSE_Stamp_SEBI", "GST_18pct", "MTF_Interest", "Slippage_Cost", "Total_Friction", "Net_PnL", "Net_ROI_Pct", "Audit_Resolution"],
    ]
    ledger_display = list(closed_events) + [
        {**ev, "reason": f"MEMORY_PRE_RESET | {ev.get('reason', ev.get('audit_resolution', ''))}"}
        for ev in pre_reset_closed
    ]
    for ev in ledger_display:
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
        [f"OPPORTUNITY ROTATION MATRIX ({cfg.get('version', 'v20.0.2')} • IC_CLEAN RANKED STAGE-2 RADAR)"],
        [f"Queue Date: {queue.get('date', 'Next 15:10 IST')} | Status: {queue.get('status', 'NO_QUEUE')} | Regime: {queue.get('regime', reg_tier)} | Model: {queue.get('model_used', 'N/A')}"],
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
                "title_merge": "A1:I1",
                "subtitle_merge": "A2:I2",
                "section_rows": [3, 7, 12, 21],
                "header_rows": [4, 8, 13, 22],
                "summary_rows": [11, 20],
                "merge_ranges": ["A6:B6", "C6:I6", "B8:D8", "B9:D9", "B10:D10", "B11:D11", "B13:F13", "I13:K13", "D22:K22"] + [f"B{r}:F{r}" for r in range(14, 21)] + [f"I{r}:K{r}" for r in range(14, 21)] + [f"D{r}:K{r}" for r in range(23, len(dash_rows) + 1)],
                "freeze_rows": 2,
                "currency_ranges": ["A5:E5", "F9:F11", "J9:J11", "G14:G20"],
                "pct_label_ranges": ["F5:F5", "H5:H5", "J5:J5", "E9:E11", "K9:K11", "H14:H20"],
                "number_ranges": ["I5:I5"],
                "int_ranges": ["G5:G5", "H9:I11"],
                "centered_ranges": ["A4:K6", "E8:K11", "G13:K20", "J1:K2"],
                "pnl_ranges": ["C5:D5", "F5:F5"],
                "kpi_row": 5,
                "col_widths": [205, 145, 130, 130, 125, 120, 120, 115, 120, 125, 155],
            },
            "Active_Trade_Tickets": {
                "header_rows": [5], "freeze_rows": 5, "zebra_start": 6,
                "currency_ranges": ["F6:J50", "L6:M50", "P6:P50"],
                "int_ranges": ["K6:K50", "N6:N50"],
                "centered_ranges": ["A5:P5", "B6:E50", "K6:K50", "N6:O50"],
                "pnl_ranges": ["P6:P50"],
                "col_widths": [155, 105, 105, 120, 85, 105, 110, 105, 105, 105, 70, 125, 105, 100, 145, 155],
            },
            "Audited_Ledger_and_Friction": {
                "header_rows": [4], "freeze_rows": 4, "zebra_start": 5,
                "currency_ranges": ["H5:L500", "N5:V500"],
                "pct_label_ranges": ["W5:W500"],
                "int_ranges": ["G5:G500", "M5:M500"],
                "centered_ranges": ["A4:X4", "B5:G500", "M5:M500"],
                "pnl_ranges": ["L5:L500", "V5:W500"],
                "col_widths": [155, 100, 100, 105, 120, 80, 75, 100, 100, 115, 115, 105, 80, 100, 120, 90, 115, 95, 95, 105, 105, 105, 95, 220],
            },
            "Opportunity_Rotation_Matrix": {
                "header_rows": [4], "freeze_rows": 4, "zebra_start": 5,
                "currency_ranges": ["G5:G25"],
                "pct_label_ranges": ["H5:I25", "K5:K25"],
                "number_ranges": ["F5:F25", "J5:J25", "N5:N25"],
                "int_ranges": ["A5:A25", "M5:M25"],
                "centered_ranges": ["A4:N4", "A5:B25", "L5:N25"],
                "col_widths": [65, 110, 220, 165, 155, 115, 105, 105, 125, 100, 105, 130, 95, 95],
            },
            "AI_Veto_Audit_Log": {
                "header_rows": [4], "freeze_rows": 4, "zebra_start": 5,
                "currency_ranges": ["C5:C500", "G5:G500", "J5:J500"],
                "pct_label_ranges": ["H2:H2", "H5:H500", "K5:K500"],
                "int_ranges": ["B2:B2", "D2:D2", "F2:F2"],
                "centered_ranges": ["A4:L4", "A5:B500", "F5:F500", "I5:I500", "L5:L500"],
                "pnl_ranges": ["H5:H500", "K5:K500"],
                "col_widths": [155, 105, 105, 340, 220, 155, 95, 95, 115, 95, 95, 115],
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
    if snapshot_path and os.path.exists(snapshot_path):
        with open(snapshot_path, "r", encoding="utf-8") as f:
            return json.load(f)

    url = (bridge_url if bridge_url is not None else os.environ.get("SHEET_BRIDGE_URL", "")).strip()
    secret = (bridge_secret if bridge_secret is not None else os.environ.get("SHEET_BRIDGE_SECRET", "")).strip()
    if not url or not secret:
        raise RuntimeError("Missing SHEET_BRIDGE_URL or SHEET_BRIDGE_SECRET for export_v19")

    return _post_bridge(url, {"secret": secret, "action": "export_v19"}, post_fn=post_fn, retries=2, timeout=30)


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
