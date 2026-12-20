"""
5-Tab Visual Payload Builder & Zero-GCP Bridge Push for `v21.0 APEX-CORE` (`scripts/v21/sheet_renderer_v21.py`).
Reuses `save_and_push_sheet_payload` and `_googlefinance_formula` directly from `scripts/v20/sheet_bridge.py`.
Displays: `v21.0 APEX-CORE`, `Days Until Next Rebalance`, `Cont Scale %`, and `LiquidBees Yield Rs`.
"""

import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from scripts.v20.sheet_bridge import _googlefinance_formula, _post_bridge


def _find_latest_v21_queue(state_dir: str) -> Dict[str, Any]:
    if not os.path.isdir(state_dir):
        return {}
    cands = sorted([f for f in os.listdir(state_dir) if f.startswith("v21_rebalance_queue_") and f.endswith(".json")])
    if not cands:
        return {}
    with open(os.path.join(state_dir, cands[-1]), "r", encoding="utf-8") as f:
        return json.load(f)


def build_v21_sheet_payload(
    state: Dict[str, Any],
    events: List[Dict[str, Any]],
    queue: Optional[Dict[str, Any]] = None,
    params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    q = queue or {}
    cfg = params or {}
    slots_cap = int((cfg.get("portfolio") or {}).get("slots", 10))
    reg = state.get("regime_state") or {}
    cont_scale_pct = round(float(reg.get("cont_scale", 1.0)) * 100.0, 1)
    status_banner = state.get("last_warning") or "OK | Official NSE Bhavcopy (Pure INE*)"
    fb = state.get("friction_breakdown") or {}
    closed = state.get("closed_trades") or []
    wins = sum(1 for t in closed if float(t.get("net_pnl", 0.0)) > 0)
    wr_pct = round(wins / len(closed) * 100.0, 1) if closed else 0.0
    ret_pct = round(((state["net_equity"] / max(state["starting_capital"], 1.0)) - 1.0) * 100.0, 2)

    dash_rows = [
        ["NSE Rs 1,00,000 SWING ENGINE — v21.0 APEX-CORE (PURE 1x CNC · ZERO MTF)"],
        [f"Status: {status_banner} | Regime: {reg.get('regime_tier', 'RISK_ON')} | Cont Scale: {cont_scale_pct}% | Next Rebalance In: {state.get('days_until_next_rebalance', 0)} TD | Updated: {datetime.now().strftime('%Y-%m-%d %H:%M IST')}"],
        ["1. PORTFOLIO PERFORMANCE, LIQUIDBEES YIELD & REBALANCE CADENCE"],
        ["Starting Capital", "Net Equity", "Realized P&L", "LiquidBees Yield", "Unrealized MTM", "Total Friction", "Return %", "Closed Trades", "Win Rate %", "Days to Rebal"],
        [
            state["starting_capital"], state["net_equity"], state["realized_pnl"],
            state["liquidbees_yield_total"], state["open_mtm"], state["total_friction"],
            ret_pct, state["closed_count"], wr_pct, state.get("days_until_next_rebalance", 0),
        ],
        ["2. REGIME SCALER, PURE-INE* ALLOCATION & EXPOSURE"],
        ["Metric", "Value", "Metric", "Value", "Metric", "Value"],
        ["Engine Mode", "CLEAN_APEX_CNC_1.0x", "Regime Tier (T-1)", reg.get("regime_tier", "RISK_ON"), "Cont Scale %", cont_scale_pct],
        ["Open Slots / Cap", f"{state['open_count']} / {slots_cap}", "Deployed %", state["deployed_pct"], "Cash (LiquidBees)", state["cash"]],
        ["NSE-500 > 50-EMA %", reg.get("breadth50_pct", 50.0), "NSE-500 > 200-EMA %", reg.get("breadth200_pct", 50.0), "Drawdown from HWM %", state["drawdown_pct"]],
        ["3. ZERODHA 2026 CNC STATUTORY FRICTION BREAKDOWN (ZERO MTF INTEREST)"],
        ["Component", "Statutory Basis", "Cumulative Rs", "Status"],
        ["Brokerage", "Rs 0 (CNC Delivery)", fb.get("brokerage", 0.0), "VERIFIED"],
        ["STT (Rounded)", "0.10% Buy + 0.10% Sell", fb.get("stt", 0.0), "VERIFIED"],
        ["NSE + IPFT + SEBI + Stamp", "0.00307% + 0.0001% + 0.015% Buy", fb.get("exch_stamp_sebi", 0.0), "VERIFIED"],
        ["GST (18%)", "18% on Exch + SEBI", fb.get("gst", 0.0), "VERIFIED"],
        ["CDSL DP Fee", "Rs 15.93 per sell day/scrip", fb.get("dp_charges", 0.0), "VERIFIED"],
        ["ADV-Tiered Slippage", "5/12/25/35 bps by 30D ADV", fb.get("slippage", 0.0), "VERIFIED"],
        ["Total Friction", "100% Pure CNC", state["total_friction"], "RECONCILED"],
    ]

    # Tab 2: Active_Trade_Tickets
    ticket_rows = [
        ["ACTIVE PURE-INE* CNC POSITIONS (v21.0 APEX-CORE)"],
        [f"Slots Active: {state['open_count']} / {slots_cap} | Deployed: {state['deployed_pct']}% | Idle Cash (LiquidBees 6.5%): Rs {state['cash']:,.2f}"],
        ["Trade_ID", "Entry_Date", "Symbol", "Qty", "Entry_Px", "Live_CMP", "Market_Value", "Unrealized_MTM", "Unrealized_%", "Entry_Rank", "Status"],
    ]
    for idx, p in enumerate(state.get("open_positions", []), start=4):
        ticket_rows.append([
            p["trade_id"], p["entry_date"], p["symbol"], p["qty"], p["entry_price"],
            _googlefinance_formula(f"C{idx}", float(p.get("cmp", p["entry_price"]))),
            p["market_value"], p["unrealized_mtm"], p["unrealized_pct"], p.get("entry_rank", 0), p.get("status", "ACTIVE_CNC"),
        ])

    # Tab 3: Audited_Ledger_and_Friction
    ledger_rows = [
        ["AUDITED CLOSED TRADE LEDGER (v21.0 APEX-CORE)"],
        [f"Closed: {state['closed_count']} | Realized P&L (incl. LiquidBees): Rs {state['realized_pnl']:,.2f} | Total Friction: Rs {state['total_friction']:,.2f}"],
        ["Trade_ID", "Symbol", "Entry_Date", "Exit_Date", "Qty", "Entry_Px", "Exit_Px", "Gross_PnL", "Total_Friction", "Net_PnL", "Reason"],
    ]
    for t in closed[-200:]:
        ledger_rows.append([
            t["trade_id"], t["symbol"], t["entry_date"], t["exit_date"], t["qty"],
            t["entry_price"], t["exit_price"], t["gross_pnl"], t["total_friction"], t["net_pnl"], t["reason"],
        ])

    # Tab 4: Opportunity_Rotation_Matrix (latest rebalance ranked replacements)
    radar_rows = [
        ["OPPORTUNITY ROTATION MATRIX (EQUAL_RANK 5-PILLAR PURE INE*)"],
        [f"Queue Date: {q.get('date', 'N/A')} | Rebalance Status: {q.get('status', 'IDLE')} | Days Until Next Rebalance: {state.get('days_until_next_rebalance', 0)}"],
        ["Rank", "Symbol", "EQUAL_RANK_Score", "Close", "EMA50", "Above_EMA50", "ADV30_Cr", "Underwriter_Verdict", "Red_Flags"],
    ]
    verdicts = q.get("underwriter_verdicts") or {}
    for row in (q.get("buy_candidates") or [])[:16]:
        sym = row["symbol"]
        v = verdicts.get(sym, {})
        radar_rows.append([
            row["rank"], sym, row["score"], row["close"], row.get("ema50", ""),
            "YES" if row.get("above_ema50") else "NO", row.get("adv30_cr", 0.0),
            v.get("verdict", "PENDING"), "; ".join(v.get("verifiableRedFlags", [])),
        ])

    # Tab 5: AI_Veto_Audit_Log
    veto_rows = [
        ["AI EVENT VETO AUDIT LOG (T+5 & T+10 COUNTERFACTUAL PRECISION)"],
        ["Pure Event/Regulatory Vetoes Only — Zero Technical/Intraday Overrides"],
        ["Date", "Symbol", "Event_Type", "Verdict", "Ref_Price", "T5_Ret_%", "T5_Class", "T10_Ret_%", "T10_Class", "Reason"],
    ]
    for ev in [e for e in events if str(e.get("event_type", "")).upper() in ("VETO_RECORDED", "MIGRATED_VETO", "VETO_SCORED")][-100:]:
        veto_rows.append([
            ev.get("date", ""), ev.get("symbol", ""), ev.get("event_type", ""),
            ev.get("verdict", "VETO"), ev.get("ref_price", ev.get("close", "")),
            ev.get("t5_ret_pct", ""), ev.get("t5_class", ""),
            ev.get("t10_ret_pct", ""), ev.get("t10_class", ""),
            str(ev.get("rationale", ev.get("reason", "")))[:180],
        ])

    return {
        "version": "v21.0-APEX-CORE",
        "tabs": {
            "Portfolio_Dashboard": dash_rows,
            "Active_Trade_Tickets": ticket_rows,
            "Audited_Ledger_and_Friction": ledger_rows,
            "Opportunity_Rotation_Matrix": radar_rows,
            "AI_Veto_Audit_Log": veto_rows,
        },
        "formats": {
            "Portfolio_Dashboard": {"section_rows": [3, 6, 11], "header_rows": [4, 7, 12]},
            "Active_Trade_Tickets": {"header_rows": [3]},
            "Audited_Ledger_and_Friction": {"header_rows": [3]},
            "Opportunity_Rotation_Matrix": {"header_rows": [3]},
            "AI_Veto_Audit_Log": {"header_rows": [3]},
        },
    }


def render_and_push_v21(
    state: Dict[str, Any],
    events: List[Dict[str, Any]],
    state_dir: str,
    params: Optional[Dict[str, Any]] = None,
    push_remote: bool = True,
    post_fn: Any = None,
) -> Dict[str, Any]:
    queue = _find_latest_v21_queue(state_dir)
    payload = build_v21_sheet_payload(state, events, queue=queue, params=params)
    os.makedirs(state_dir, exist_ok=True)
    out_path = os.path.join(state_dir, "sheet_render_payload.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    if not push_remote:
        return {"status": "SAVED_LOCAL_ONLY", "payload_path": out_path, "tabs": {k: len(v) for k, v in payload["tabs"].items()}}
    url = os.environ.get("SHEET_BRIDGE_URL", "").strip()
    secret = os.environ.get("SHEET_BRIDGE_SECRET", "").strip()
    if not url:
        return {"status": "SAVED_NO_BRIDGE_URL", "payload_path": out_path, "tabs": {k: len(v) for k, v in payload["tabs"].items()}}
    if not secret:
        raise RuntimeError("Missing SHEET_BRIDGE_SECRET while SHEET_BRIDGE_URL is set")
    body = {"secret": secret, "action": "render_v20", "payload": payload}
    resp_data = _post_bridge(url, body, post_fn=post_fn, retries=2, timeout=30)
    return {"status": "RENDERED_VIA_BRIDGE", "payload_path": out_path, "bridge_response": resp_data}
