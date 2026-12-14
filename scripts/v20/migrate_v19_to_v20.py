"""
Zero-Data-Loss State Migrator (`v19.0.12` Google Sheet -> `v20.0.2` Event-Sourced State).
Zero GCP / zero gspread dependencies:
- Uses `export_v19_sheet()` via `SHEET_BRIDGE_URL` + `SHEET_BRIDGE_SECRET` (or local JSON snapshot `--snapshot`),
  with local `gsheets` CLI read as non-destructive fallback when neither is set.
- Asserts `abs(migrated_equity - live_sheet_equity) <= 1.00` before writing `state/events.jsonl`.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from scripts.v20.config_loader import REPO_ROOT, load_engine_params
from scripts.v20.sheet_bridge import export_v19_sheet
from scripts.v20.state_store import EventStore, materialize_state
from scripts.v20.zerodha_friction import ZerodhaFrictionV20

DEFAULT_SPREADSHEET_ID = "1H4VazbsU8iVuUNxaEiarZw5mDRilQw5WmwihWoKhjLk"


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace("₹", "").replace(",", "").replace("%", "").strip()
    if not s:
        return default
    try:
        return float(s)
    except Exception:
        return default


def _to_int(val: Any, default: int = 0) -> int:
    return int(round(_to_float(val, float(default))))


def _to_iso_date(val: Any, fallback: str = "") -> str:
    """Normalizes Google Sheets serial dates (days since 1899-12-30) and ISO/date strings to YYYY-MM-DD."""
    if val is None or val == "":
        return fallback
    if isinstance(val, (int, float)) and 30000 <= float(val) <= 80000:
        return (datetime(1899, 12, 30) + timedelta(days=int(val))).strftime("%Y-%m-%d")
    s = str(val).strip()
    if s.isdigit() and 30000 <= int(s) <= 80000:
        return (datetime(1899, 12, 30) + timedelta(days=int(s))).strftime("%Y-%m-%d")
    return s[:10] if len(s) >= 10 else (fallback or s)


def _fetch_export_via_gsheets_cli(spreadsheet_id: str) -> Dict[str, Any]:
    ranges = {
        "Portfolio_Dashboard": "Portfolio_Dashboard!A1:N12",
        "Active_Trade_Tickets": "Active_Trade_Tickets!A1:R200",
        "Audited_Ledger_and_Friction": "Audited_Ledger_and_Friction!A1:X500",
        "AI_Veto_Audit_Log": "AI_Veto_Audit_Log!A1:L500",
    }
    exe = shutil.which("gsheets") or shutil.which("gsheets.cmd") or "gsheets"
    tabs: Dict[str, List[List[Any]]] = {}
    for tab, rng in ranges.items():
        proc = subprocess.run(
            [exe, "readonly", "read", spreadsheet_id, rng, "--json", "--value-render-option", "UNFORMATTED_VALUE"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        data = json.loads(proc.stdout)
        tabs[tab] = data.get("values", []) if isinstance(data, dict) else data
    return {"tabs": tabs, "script_properties": {}}


def _find_header_idx(rows: List[List[Any]], first_col_names: tuple) -> int:
    for idx, r in enumerate(rows):
        if r and str(r[0]).strip() in first_col_names:
            return idx
    return -1


def parse_v19_export_to_events(
    export_payload: Dict[str, Any],
    params: Dict[str, Any],
    as_of_date: Optional[str] = None,
) -> Dict[str, Any]:
    tabs = export_payload.get("tabs") if "tabs" in export_payload else export_payload
    script_props = export_payload.get("script_properties") or {}
    today_str = as_of_date or datetime.now().strftime("%Y-%m-%d")

    dash = tabs.get("Portfolio_Dashboard", [])
    hdr_d = _find_header_idx(dash, ("Starting Capital", "Starting_Capital"))
    if hdr_d < 0 or hdr_d + 1 >= len(dash):
        raise ValueError("Could not locate KPI row in Portfolio_Dashboard")
    d_hdr = [str(c).strip() for c in dash[hdr_d]]
    d_val = dash[hdr_d + 1]
    d_map = {d_hdr[i]: (d_val[i] if i < len(d_val) else None) for i in range(len(d_hdr))}

    starting_capital = _to_float(d_map.get("Starting Capital", d_map.get("Starting_Capital", 100000.0)), 100000.0)
    live_sheet_equity = _to_float(d_map.get("Current Net Equity", d_map.get("Current_Net_Equity", starting_capital)), starting_capital)
    live_realized_pnl = _to_float(d_map.get("Realized Net P&L", d_map.get("Realized_Net_PnL", 0.0)), 0.0)
    live_nsei = _to_float(d_map.get("Live Nifty 50", d_map.get("Nifty_Close", 0.0)), 0.0)
    raw_reg = str(d_map.get("Market_Regime", "RISK_ON")).upper()
    reg_tier = "CASH_SHIELD" if "CASH_SHIELD" in raw_reg else ("CAUTION" if "CAUTION" in raw_reg else "RISK_ON")

    events: List[Dict[str, Any]] = []
    holidays = params.get("nse_holidays", [])

    # 1. Audited Ledger closed trades
    ledger = tabs.get("Audited_Ledger_and_Friction", [])
    hdr_l = _find_header_idx(ledger, ("Trade_ID",))
    if hdr_l >= 0:
        l_cols = [str(c).strip() for c in ledger[hdr_l]]
        for r in ledger[hdr_l + 1:]:
            if not r or not str(r[0]).strip():
                continue
            row = {l_cols[i]: (r[i] if i < len(r) else None) for i in range(len(l_cols))}
            sym = str(row.get("Symbol", "")).strip().upper()
            if not sym:
                continue
            raw_roi = row.get("Net_ROI_Margin", row.get("Net_ROI_Pct", 0.0))
            roi_val = _to_float(raw_roi)
            if isinstance(raw_roi, (int, float)) and abs(roi_val) < 1.0:
                roi_val *= 100.0
            events.append({
                "event_type": "MIGRATED_CLOSED_TRADE",
                "trade_id": str(row.get("Trade_ID", "")).strip(),
                "date_issued": _to_iso_date(row.get("Date_Issued")),
                "date": _to_iso_date(row.get("Date_Exited")),
                "symbol": sym,
                "segment": str(row.get("Segment", "CNC_CASH (1x)")).strip(),
                "direction": str(row.get("Direction", "LONG")).strip(),
                "qty": _to_int(row.get("Exit_Qty")),
                "entry_price": round(_to_float(row.get("Entry_Price")), 4),
                "exit_price": round(_to_float(row.get("Exit_Price")), 4),
                "buy_turnover": round(_to_float(row.get("Buy_Turnover")), 2),
                "sell_turnover": round(_to_float(row.get("Sell_Turnover")), 2),
                "gross_pnl": round(_to_float(row.get("Gross_PnL")), 2),
                "hold_days": _to_int(row.get("Hold_Days")),
                "funded_loan": round(_to_float(row.get("Funded_Loan")), 2),
                "brokerage_dp_pledge": round(_to_float(row.get("Brokerage_DP_Pledge")), 2),
                "stt_ctt": round(_to_float(row.get("STT_CTT")), 2),
                "nse_stamp_sebi": round(_to_float(row.get("NSE_Stamp_SEBI")), 2),
                "gst_18pct": round(_to_float(row.get("GST_18pct")), 2),
                "mtf_interest": round(_to_float(row.get("MTF_Interest")), 2),
                "slippage_cost": round(_to_float(row.get("Slippage_Cost", row.get("Slippage_Penalty"))), 2),
                "friction": round(_to_float(row.get("Total_Friction")), 2),
                "net_pnl": round(_to_float(row.get("Net_Audited_PnL", row.get("Net_PnL"))), 2),
                "net_roi_pct": round(roi_val, 2),
                "reason": str(row.get("Audit_Resolution", "")).strip(),
            })

    # 2. Active open CNC tickets (skip CLOSED_* and PENDING_OPEN)
    tickets = tabs.get("Active_Trade_Tickets", [])
    hdr_t = _find_header_idx(tickets, ("Trade_ID",))
    mark_prices: Dict[str, float] = {}
    if hdr_t >= 0:
        t_cols = [str(c).strip() for c in tickets[hdr_t]]
        for r in tickets[hdr_t + 1:]:
            if not r or not str(r[0]).strip():
                continue
            row = {t_cols[i]: (r[i] if i < len(r) else None) for i in range(len(t_cols))}
            status = str(row.get("Status", "")).strip().upper()
            if status not in ("ACTIVE_LIVE", "PARTIAL_T1_BOOKED"):
                continue
            tid = str(row.get("Trade_ID", "")).strip()
            sym = str(row.get("Symbol", "")).strip().upper()
            entry_px = _to_float(row.get("Entry_Trigger", row.get("Entry_Price")))
            cmp_px = _to_float(row.get("Live_CMP"), entry_px)
            stop_px = _to_float(row.get("Stop_Loss"))
            t1_px = _to_float(row.get("Target_1"))
            qty = _to_int(row.get("Qty"))

            prop_init_sl = _to_float(script_props.get(f"INIT_SL_{tid}"), 0.0)
            init_sl = prop_init_sl if prop_init_sl > 0 else _to_float(row.get("Init_Stop"), 0.0)
            if init_sl <= 0.0:
                init_sl = round(entry_px * 0.95, 2) if stop_px >= entry_px else stop_px
            prop_hi = _to_float(script_props.get(f"HIGH_WM_{tid}"), 0.0)
            prop_lo = _to_float(script_props.get(f"LOW_WM_{tid}"), 0.0)
            hi_wm = max(entry_px, cmp_px, prop_hi)
            lo_wm = min([x for x in (entry_px, cmp_px, prop_lo) if x > 0])

            issued = _to_iso_date(row.get("Date_Issued"), today_str)
            try:
                td_held = max(1, int(np.busday_count(np.datetime64(issued), np.datetime64(today_str), holidays=holidays)))
            except Exception:
                td_held = 1

            mark_prices[sym] = cmp_px
            events.append({
                "event_type": "TRADE_OPEN",
                "date": issued,
                "trade_id": tid,
                "symbol": sym,
                "segment": str(row.get("Segment_Leverage", row.get("Segment", "CNC_CASH (1x)"))).strip(),
                "entry_price": round(entry_px, 4),
                "sim_entry_1525": round(entry_px, 4),
                "qty": qty,
                "stop_loss": round(stop_px, 2),
                "initial_stop": round(init_sl, 2),
                "target1": round(t1_px, 2),
                "funded_loan": round(_to_float(row.get("Funded_Loan", 0.0)), 2),
                "status": status,
                "high_wm": round(hi_wm, 2),
                "low_wm": round(lo_wm, 2),
                "trading_days_held": td_held,
                "migrated_from": "v19.0.12",
            })

    # 3. AI Veto Audit Log
    vetoes = tabs.get("AI_Veto_Audit_Log", [])
    hdr_v = _find_header_idx(vetoes, ("Timestamp", "Timestamp_Or_Date"))
    if hdr_v >= 0:
        v_cols = [str(c).strip() for c in vetoes[hdr_v]]
        for r in vetoes[hdr_v + 1:]:
            if not r or not str(r[0]).strip():
                continue
            row = {v_cols[i]: (r[i] if i < len(r) else None) for i in range(len(v_cols))}
            sym = str(row.get("Symbol", "")).strip().upper()
            vdate = _to_iso_date(row.get("Date")) or _to_iso_date(row.get("Timestamp"))
            if not sym or not vdate:
                continue
            ts_val = row.get("Timestamp", vdate)
            if isinstance(ts_val, (int, float)) and 30000 <= float(ts_val) <= 80000:
                ts_str = (datetime(1899, 12, 30) + timedelta(days=float(ts_val))).strftime("%Y-%m-%d %H:%M:%S")
            else:
                ts_str = str(ts_val).strip()
            events.append({
                "event_type": "MIGRATED_VETO",
                "veto_id": f"v19-{vdate}-{sym}",
                "timestamp": ts_str,
                "date": vdate,
                "symbol": sym,
                "cmp_at_veto": round(_to_float(row.get("CMP_At_Veto")), 2),
                "rationale": str(row.get("Veto_Reason", "")).strip(),
                "outcome": str(row.get("Outcome", "VETOED")).strip(),
            })

    events.append({
        "event_type": "REGIME_UPDATE",
        "date": today_str,
        "payload": {"tier": reg_tier, "nsei_close": live_nsei, "migrated_from": "v19.0.12"},
    })

    state = materialize_state(events, starting_capital=starting_capital, mark_prices=mark_prices)
    fric = ZerodhaFrictionV20(params)
    open_est_fric = sum(
        fric.calculate(
            pos["segment"],
            pos["qty"] * pos["entry_price"],
            pos["qty"] * pos["last_cmp"],
            pos["funded_loan"],
            charge_dp=(pos.get("entry_date", "") < today_str),
        ).total
        for pos in state["open_positions"]
    )
    migrated_net_equity_reconciled = round(state["current_net_equity"] - open_est_fric, 2)
    diff_net = round(abs(migrated_net_equity_reconciled - live_sheet_equity), 2)
    diff_realized = round(abs(state["realized_equity"] - (starting_capital + live_realized_pnl)), 2)

    return {
        "events": events,
        "state": state,
        "mark_prices": mark_prices,
        "starting_capital": starting_capital,
        "live_sheet_equity": round(live_sheet_equity, 2),
        "live_realized_equity": round(starting_capital + live_realized_pnl, 2),
        "migrated_gross_equity": state["current_net_equity"],
        "migrated_net_equity_reconciled": migrated_net_equity_reconciled,
        "open_est_friction_rs": round(open_est_fric, 2),
        "reconcile_diff_net_rs": diff_net,
        "reconcile_diff_realized_rs": diff_realized,
    }


def run_migration(
    base_dir: Optional[str] = None,
    spreadsheet_id: Optional[str] = None,
    export_fetcher: Optional[Callable[[], Dict[str, Any]]] = None,
    snapshot_path: Optional[str] = None,
    dry_run: bool = True,
    as_of_date: Optional[str] = None,
) -> Dict[str, Any]:
    root = base_dir or REPO_ROOT
    params = load_engine_params(os.path.join(root, "config", "engine_params.json"))
    sid = spreadsheet_id or os.environ.get("GOOGLE_SHEET_ID") or os.environ.get("SPREADSHEET_ID") or DEFAULT_SPREADSHEET_ID

    if export_fetcher is not None:
        exported = export_fetcher()
    elif snapshot_path:
        exported = export_v19_sheet(snapshot_path=snapshot_path)
    elif os.environ.get("SHEET_BRIDGE_URL") and os.environ.get("SHEET_BRIDGE_SECRET"):
        exported = export_v19_sheet()
    else:
        exported = _fetch_export_via_gsheets_cli(sid)

    res = parse_v19_export_to_events(exported, params, as_of_date=as_of_date)
    if res["reconcile_diff_net_rs"] > 1.00 or res["reconcile_diff_realized_rs"] > 1.00:
        raise AssertionError(
            f"Equity reconciliation failed! Net diff=Rs {res['reconcile_diff_net_rs']} "
            f"(migrated={res['migrated_net_equity_reconciled']} vs sheet={res['live_sheet_equity']}), "
            f"Realized diff=Rs {res['reconcile_diff_realized_rs']}"
        )

    if not dry_run:
        state_dir = os.path.join(root, "state")
        events_path = os.path.join(state_dir, "events.jsonl")
        snap_path = os.path.join(state_dir, "portfolio_state.json")
        os.makedirs(state_dir, exist_ok=True)
        with open(events_path, "w", encoding="utf-8") as f:
            for ev in res["events"]:
                f.write(json.dumps(ev, sort_keys=True) + "\n")
        store = EventStore(events_path, snap_path)
        store.materialize(starting_capital=res["starting_capital"], mark_prices=res["mark_prices"])

    return {
        "status": "DRY_RUN_RECONCILED" if dry_run else "MIGRATED",
        "events_count": len(res["events"]),
        "open_positions_count": len(res["state"]["open_positions"]),
        "closed_trades_count": sum(1 for e in res["events"] if e["event_type"] == "MIGRATED_CLOSED_TRADE"),
        "veto_count": sum(1 for e in res["events"] if e["event_type"] == "MIGRATED_VETO"),
        "live_sheet_equity": res["live_sheet_equity"],
        "migrated_net_equity_reconciled": res["migrated_net_equity_reconciled"],
        "migrated_gross_equity": res["migrated_gross_equity"],
        "open_est_friction_rs": res["open_est_friction_rs"],
        "reconcile_diff_net_rs": res["reconcile_diff_net_rs"],
        "reconcile_diff_realized_rs": res["reconcile_diff_realized_rs"],
    }


def main():
    p = argparse.ArgumentParser(description="Migrate v19.0.12 live Google Sheet to v20.0.2 event store")
    p.add_argument("--dry-run", action="store_true", help="Reconcile and report without writing state/ files")
    p.add_argument("--snapshot", default=None, help="Optional offline JSON snapshot from action=export_v19")
    p.add_argument("--spreadsheet-id", default=None)
    p.add_argument("--date", default=None)
    args = p.parse_args()
    out = run_migration(
        spreadsheet_id=args.spreadsheet_id,
        snapshot_path=args.snapshot,
        dry_run=args.dry_run,
        as_of_date=args.date,
    )
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
