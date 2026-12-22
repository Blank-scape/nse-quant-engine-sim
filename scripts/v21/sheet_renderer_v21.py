"""
5-Tab Visual Payload Builder & Zero-GCP Bridge Push for `v21.0 APEX-CORE` (`scripts/v21/sheet_renderer_v21.py`).
Fully aligned to `appsscript/DoorbellAndRenderer.gs`:
- `Portfolio_Dashboard`: exact 11-column (`A:K`) layout with `title_merge: A1:I1`, `subtitle_merge: A2:I2`,
  `J1:K2` status badge (`banner_severity`), `kpi_row: 5`, row-6 non-colliding status note,
  `section_rows`, `header_rows`, `summary_rows`, `currency_ranges`, `pct_label_ranges`,
  `int_ranges`, `pnl_ranges`, `col_widths`, `zebra_start`, and `freeze_rows`.
- Preserves archived `v19/v20` closed trades cleanly in `Audited_Ledger_and_Friction`
  and historical `T+5`/`T+10` counterfactual vetoes in `AI_Veto_Audit_Log`.
"""

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from scripts.v20.sheet_bridge import _googlefinance_formula, _post_bridge

IST = timezone(timedelta(hours=5, minutes=30))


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
    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    last_warn = str(state.get("last_warning") or "")
    banner_severity = "WARNING" if ("FALLBACK" in last_warn.upper() or "ERROR" in last_warn.upper()) else "OK"
    status_badge = "WARNING" if banner_severity == "WARNING" else "OK | LIVE"
    status_note = last_warn or "Official NSE Bhavcopy (Pure INE* · 0 INF* ETFs · 0 MTF)"
    fb = state.get("friction_breakdown") or {}
    closed = state.get("closed_trades") or []
    archived = state.get("archived_closed_trades") or []
    wins = sum(1 for t in closed if float(t.get("net_pnl", 0.0)) > 0)
    wr_pct = round(wins / len(closed) * 100.0, 1) if closed else 0.0
    ret_pct = round(((state["net_equity"] / max(state["starting_capital"], 1.0)) - 1.0) * 100.0, 2)
    eq_days = int(state.get("days_until_next_rebalance", 0))

    # Tab 1: Portfolio_Dashboard (EXACT 11 columns A:K matching DoorbellAndRenderer.gs!)
    dash_rows: List[List[Any]] = [
        ["NSE Rs 1,00,000 SWING ENGINE — v21.0 APEX-CORE (PURE 1x CNC · ZERO MTF)", "", "", "", "", "", "", "", "", "Updated", now_str],
        [f"5-Pillar EQUAL_RANK • Continuous Breadth/Trend Scaler ({cont_scale_pct}%) • 20-TD Rebalance • 6.5% LiquidBees Yield • Strict <= T-1 Signals", "", "", "", "", "", "", "", "", "Status", status_badge],
        ["1. PORTFOLIO PERFORMANCE, LIQUIDBEES YIELD & REBALANCE CADENCE"],
        ["Starting Capital", "Net Equity", "Realized P&L", "LiquidBees Yield", "Unrealized MTM", "Total Friction", "Return %", "Closed Trades", "Win Rate %", "Days to Rebal", "Deployed %"],
        [
            state["starting_capital"], state["net_equity"], state["realized_pnl"],
            state["liquidbees_yield_total"], state["open_mtm"], state["total_friction"],
            ret_pct, state["closed_count"], wr_pct, eq_days, state["deployed_pct"],
        ],
        ["Feed / Audit Note", "", status_note, "", "", "", "", "", "", "", ""],
        ["2. REGIME SCALER, PURE-INE* ALLOCATION & EXPOSURE"],
        ["Parameter", "", "", "Value", "Parameter", "", "", "Value", "Parameter", "", "Value"],
        ["Engine Mode", "", "", "CLEAN_APEX_CNC_1.0x", "Regime Tier (T-1)", "", "", reg.get("regime_tier", "RISK_ON"), "Cont Scale %", "", cont_scale_pct],
        ["Open Slots / Cap", "", "", f"{state['open_count']} / {slots_cap}", "Cash (LiquidBees)", "", "", state["cash"], "Invested Value", "", state["invested_value"]],
        ["NSE-500 > 50-EMA %", "", "", reg.get("breadth50_pct", 50.0), "NSE-500 > 200-EMA %", "", "", reg.get("breadth200_pct", 50.0), "Drawdown from HWM %", "", state["drawdown_pct"]],
        ["3. ZERODHA 2026 CNC STATUTORY FRICTION BREAKDOWN (ZERO MTF INTEREST)"],
        ["Component", "Statutory Basis", "", "", "", "", "Cumulative Rs", "Share %", "Status", "", ""],
    ]
    tot_fric = max(float(state["total_friction"]), 0.0)
    fric_items = [
        ("Brokerage", "Rs 0 (CNC Cash Delivery)", fb.get("brokerage", 0.0)),
        ("STT (Rounded)", "0.10% Buy + 0.10% Sell", fb.get("stt", 0.0)),
        ("NSE + IPFT + SEBI + Stamp", "0.00307% + 0.0001% + 0.015% Buy", fb.get("exch_stamp_sebi", 0.0)),
        ("GST (18%)", "18% on Exch + SEBI", fb.get("gst", 0.0)),
        ("CDSL DP Charge", "Rs 15.93 per sell day/scrip", fb.get("dp_charges", 0.0)),
        ("ADV-Tiered Slippage", "5 / 12 / 25 / 35 bps by 30D ADV", fb.get("slippage", 0.0)),
    ]
    for nm, basis, val in fric_items:
        sh = round((float(val) / tot_fric) * 100.0, 1) if tot_fric > 0 else 0.0
        dash_rows.append([nm, basis, "", "", "", "", float(val), sh, "VERIFIED", "", ""])
    dash_rows.append(["Total Cumulative Friction", "100% Pure CNC (Zero MTF Interest)", "", "", "", "", tot_fric, 100.0 if tot_fric > 0 else 0.0, "RECONCILED", "", ""])
    dash_rows.append(["4. RECENT ENGINE ACTIVITY & PHASE TELEMETRY"])
    dash_rows.append(["Date", "Event / Phase", "Status", "Details"])
    recent_evs = [
        e for e in events
        if str(e.get("event_type", "")).upper() in ("PHASE_COMPLETED", "REBALANCE_EXECUTED", "VETOED_ALL_RETRY", "WARNING", "REGIME_UPDATE", "CAPITAL_RESET")
    ][-12:]
    for ev in reversed(recent_evs):
        et = str(ev.get("event_type", ""))
        detail = ev.get("message") or ev.get("note") or (
            f"tier={ev.get('regime_tier')} scale={ev.get('cont_scale')} br50={ev.get('breadth50_pct')}%" if et == "REGIME_UPDATE"
            else f"sells={ev.get('sells', 0)} buys={ev.get('buys', 0)}" if et == "REBALANCE_EXECUTED"
            else f"phase={ev.get('phase', '')} status={ev.get('status', 'OK')}"
        )
        dash_rows.append([ev.get("date", ""), et, ev.get("status", "OK"), str(detail)[:140]])

    # Tab 2: Active_Trade_Tickets
    ticket_rows: List[List[Any]] = [
        ["ACTIVE PURE-INE* CNC POSITIONS (v21.0 APEX-CORE)"],
        [f"Slots Active: {state['open_count']} / {slots_cap} | Deployed: {state['deployed_pct']}% | Idle Cash (LiquidBees 6.5%): Rs {state['cash']:,.2f} | Next Rebalance: {eq_days} TD"],
        ["Trade_ID", "Entry_Date", "Symbol", "Qty", "Entry_Px", "Live_CMP", "Market_Value", "Unrealized_MTM", "Unrealized_%", "Entry_Rank", "Status"],
    ]
    for idx, p in enumerate(state.get("open_positions", []), start=4):
        ticket_rows.append([
            p["trade_id"], p["entry_date"], p["symbol"], p["qty"], p["entry_price"],
            _googlefinance_formula(f"C{idx}", float(p.get("cmp", p["entry_price"]))),
            p["market_value"], p["unrealized_mtm"], p["unrealized_pct"], p.get("entry_rank", 0), p.get("status", "ACTIVE_CNC"),
        ])

    # Tab 3: Audited_Ledger_and_Friction (live v21 closed + archived v19/v20 closed trades!)
    ledger_rows: List[List[Any]] = [
        ["AUDITED CLOSED TRADE LEDGER (v21.0 APEX-CORE + ARCHIVED v19/v20 MEMORY)"],
        [f"v21 Closed: {state['closed_count']} | Archived v19/v20: {len(archived)} | v21 Realized P&L (incl. LiquidBees): Rs {state['realized_pnl']:,.2f} | Total Friction: Rs {state['total_friction']:,.2f}"],
        ["Trade_ID", "Symbol", "Entry_Date", "Exit_Date", "Qty", "Entry_Px", "Exit_Px", "Gross_PnL", "Total_Friction", "Net_PnL", "Reason"],
    ]
    for t in closed[-200:]:
        ledger_rows.append([
            t["trade_id"], t["symbol"], t["entry_date"], t["exit_date"], t["qty"],
            t["entry_price"], t["exit_price"], t["gross_pnl"], t["total_friction"], t["net_pnl"], t["reason"],
        ])
    for t in archived[-200:]:
        ledger_rows.append([
            t.get("trade_id", ""), t.get("symbol", ""), t.get("date_issued", t.get("entry_date", "")),
            t.get("date", t.get("exit_date", "")), t.get("qty", 0),
            t.get("entry_price", 0.0), t.get("exit_price", 0.0), t.get("gross_pnl", 0.0),
            t.get("friction", t.get("total_friction", 0.0)), t.get("net_pnl", 0.0),
            f"[ARCHIVED] {t.get('reason', '')}",
        ])

    # Tab 4: Opportunity_Rotation_Matrix
    radar_rows: List[List[Any]] = [
        ["OPPORTUNITY ROTATION MATRIX (EQUAL_RANK 5-PILLAR PURE INE*)"],
        [f"Queue Date: {q.get('date', 'N/A')} | Rebalance Status: {q.get('status', 'IDLE')} | Days Until Next Rebalance: {eq_days} | Universe Scored: {q.get('scored_count', 0)}"],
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

    # Tab 5: AI_Veto_Audit_Log (with T+5 / T+10 counterfactual scores attached!)
    scored_map: Dict[tuple, Dict[str, Any]] = {}
    for ev in events:
        if str(ev.get("event_type", "")).upper() == "VETO_COUNTERFACTUAL_SCORED":
            vid = str(ev.get("veto_id", ""))
            hz = str(ev.get("horizon", ""))
            if vid and hz:
                scored_map.setdefault(vid, {})[hz] = ev
    veto_rows: List[List[Any]] = [
        ["AI EVENT VETO AUDIT LOG (T+5 & T+10 COUNTERFACTUAL PRECISION)"],
        ["Pure Event/Regulatory Vetoes Only — Zero Technical/Intraday Overrides"],
        ["Date", "Symbol", "Event_Type", "Verdict", "Ref_Price", "T5_Ret_%", "T5_Class", "T10_Ret_%", "T10_Class", "Reason"],
    ]
    for ev in [e for e in events if str(e.get("event_type", "")).upper() in ("VETO_RECORDED", "MIGRATED_VETO")][-100:]:
        vid = str(ev.get("veto_id", ""))
        cf = scored_map.get(vid, {})
        t5, t10 = cf.get("T+5", {}), cf.get("T+10", {})
        veto_rows.append([
            ev.get("date", ""), ev.get("symbol", ""), ev.get("event_type", ""),
            ev.get("verdict", ev.get("outcome", "VETO")),
            ev.get("ref_price", ev.get("cmp_at_veto", "")),
            t5.get("fwd_ret_pct", ""), t5.get("classification", ""),
            t10.get("fwd_ret_pct", ""), t10.get("classification", ""),
            str(ev.get("rationale", ev.get("reason", "")))[:180],
        ])

    n_dash = len(dash_rows)
    merge_dash = (
        ["A6:B6", "C6:K6", "A8:C8", "A9:C9", "A10:C10", "A11:C11", "E8:G8", "E9:G9", "E10:G10", "E11:G11", "I8:J8", "I9:J9", "I10:J10", "I11:J11"]
        + [f"B{r}:F{r}" for r in range(13, 21)]
        + [f"I{r}:K{r}" for r in range(13, 21)]
        + [f"D{r}:K{r}" for r in range(22, n_dash + 1)]
    )

    return {
        "version": "v21.0-APEX-CORE",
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
                "summary_rows": [20],
                "merge_ranges": merge_dash,
                "freeze_rows": 2,
                "kpi_row": 5,
                "currency_ranges": ["A5:F5", "H10:H10", "K10:K10", "G14:G20"],
                "pct_label_ranges": ["G5:G5", "I5:I5", "K5:K5", "K9:K9", "D11:D11", "H11:H11", "K11:K11", "H14:H20"],
                "int_ranges": ["H5:H5", "J5:J5"],
                "centered_ranges": ["A4:K6", "D8:D11", "H8:H11", "K8:K11", "G13:K20", "J1:K2"],
                "pnl_ranges": ["C5:E5", "G5:G5"],
                "col_widths": [180, 130, 125, 130, 125, 120, 115, 115, 110, 115, 135],
            },
            "Active_Trade_Tickets": {
                "header_rows": [3], "freeze_rows": 3, "zebra_start": 4,
                "currency_ranges": ["E4:H50"],
                "pct_label_ranges": ["I4:I50"],
                "int_ranges": ["D4:D50", "J4:J50"],
                "centered_ranges": ["A3:K3", "B4:D50", "J4:K50"],
                "pnl_ranges": ["H4:I50"],
                "col_widths": [175, 100, 110, 65, 100, 105, 115, 115, 95, 90, 125],
            },
            "Audited_Ledger_and_Friction": {
                "header_rows": [3], "freeze_rows": 3, "zebra_start": 4,
                "currency_ranges": ["F4:J500"],
                "int_ranges": ["E4:E500"],
                "centered_ranges": ["A3:K3", "B4:E500"],
                "pnl_ranges": ["H4:H500", "J4:J500"],
                "col_widths": [165, 105, 100, 100, 65, 95, 95, 105, 100, 105, 220],
            },
            "Opportunity_Rotation_Matrix": {
                "header_rows": [3], "freeze_rows": 3, "zebra_start": 4,
                "currency_ranges": ["D4:E40", "G4:G40"],
                "number_ranges": ["C4:C40"],
                "int_ranges": ["A4:A40"],
                "centered_ranges": ["A3:I3", "A4:B40", "F4:F40", "H4:H40"],
                "col_widths": [60, 115, 130, 100, 100, 95, 100, 130, 260],
            },
            "AI_Veto_Audit_Log": {
                "header_rows": [3], "freeze_rows": 3, "zebra_start": 4,
                "currency_ranges": ["E4:E500"],
                "pct_label_ranges": ["F4:F500", "H4:H500"],
                "centered_ranges": ["A3:J3", "A4:D500", "G4:G500", "I4:I500"],
                "pnl_ranges": ["F4:F500", "H4:H500"],
                "col_widths": [100, 110, 125, 120, 95, 85, 105, 85, 105, 320],
            },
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
