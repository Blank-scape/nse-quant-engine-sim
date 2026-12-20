"""
Immutable Event-Sourced Portfolio State Engine (`state/events.jsonl` -> `state/portfolio_state.json`).
Includes strict `(date, phase)` idempotency so Doorbell + backup crons never double-execute.
"""

import json
import os
from typing import Any, Dict, List, Optional


class EventStore:
    def __init__(self, events_path: str, snapshot_path: Optional[str] = None):
        self.events_path = events_path
        self.snapshot_path = snapshot_path

    def load_events(self) -> List[Dict[str, Any]]:
        if not os.path.exists(self.events_path):
            return []
        out: List[Dict[str, Any]] = []
        with open(self.events_path, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if s:
                    out.append(json.loads(s))
        return out

    def append_event(self, event: Dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(self.events_path), exist_ok=True)
        with open(self.events_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(event, sort_keys=True) + "\n")

    def has_phase_completed(self, date_str: str, phase: str) -> bool:
        for ev in self.load_events():
            if ev.get("event_type") == "PHASE_COMPLETED" and ev.get("date") == date_str and ev.get("phase") == phase:
                return True
        return False

    def materialize(self, starting_capital: float = 100000.0, mark_prices: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
        events = self.load_events()
        state = materialize_state(events, starting_capital=starting_capital, mark_prices=mark_prices)
        if self.snapshot_path:
            os.makedirs(os.path.dirname(self.snapshot_path), exist_ok=True)
            with open(self.snapshot_path, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2, sort_keys=True)
        return state


def materialize_state(
    events: List[Dict[str, Any]],
    starting_capital: float = 100000.0,
    mark_prices: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    realized_pnl = 0.0
    total_friction = 0.0
    positions: Dict[str, Dict[str, Any]] = {}
    closed_trades: List[Dict[str, Any]] = []
    archived_closed_trades: List[Dict[str, Any]] = []
    veto_log: List[Dict[str, Any]] = []
    completed_phases: List[Dict[str, str]] = []
    equity_hwm = float(starting_capital)
    regime_state: Dict[str, Any] = {"tier": "T1_FULL_RISK_ON"}
    warnings: List[str] = []
    last_reset_date: Optional[str] = None

    for ev in events:
        etype = ev.get("event_type", "")
        if etype == "PHASE_COMPLETED":
            completed_phases.append({"date": ev.get("date", ""), "phase": ev.get("phase", "")})
        elif etype == "REGIME_UPDATE":
            regime_state = dict(ev.get("payload", {}))
        elif etype == "WARNING":
            warnings.append(str(ev.get("message", "")))
        elif etype == "VETO_RECORDED":
            veto_log.append(dict(ev))
        elif etype == "MIGRATED_CLOSED_TRADE":
            fric = float(ev.get("friction", ev.get("total_friction", 0.0)) or 0.0)
            net_pnl = float(ev.get("net_pnl", 0.0) or 0.0)
            realized_pnl += net_pnl
            total_friction += fric
            closed_trades.append(dict(ev))
        elif etype == "LIQUIDBEES_ACCRUAL":
            realized_pnl += float(ev.get("interest_rs", 0.0) or 0.0)
        elif etype == "TRADE_OPEN":
            tid = str(ev["trade_id"])
            positions[tid] = {
                "trade_id": tid,
                "symbol": str(ev["symbol"]).upper(),
                "isin": str(ev.get("isin", "")),
                "industry": str(ev.get("industry", "")),
                "macro_sector": str(ev.get("macro_sector", "")),
                "segment": str(ev.get("segment", "CNC_CASH (1x)")),
                "entry_date": str(ev["date"]),
                "entry_price": float(ev["entry_price"]),
                "qty": int(ev["qty"]),
                "initial_qty": int(ev.get("initial_qty", ev["qty"])),
                "stop_loss": float(ev["stop_loss"]),
                "initial_stop": float(ev.get("initial_stop", ev["stop_loss"])),
                "target1": float(ev["target1"]),
                "funded_loan": float(ev.get("funded_loan", 0.0)),
                "status": str(ev.get("status", "ACTIVE_LIVE")),
                "high_wm": float(ev.get("high_wm", ev["entry_price"])),
                "low_wm": float(ev.get("low_wm", ev["entry_price"])),
                "last_close": float(ev.get("last_close", ev["entry_price"])),
                "trading_days_held": int(ev.get("trading_days_held", 0)),
                "corp_action_hold": bool(ev.get("corp_action_hold", False)),
                "parabolic_mode": bool(ev.get("parabolic_mode", False)),
                "est_exit_friction_rs": float(ev.get("est_exit_friction_rs", 0.0)),
            }
        elif etype == "POSITION_UPDATE":
            tid = str(ev["trade_id"])
            if tid in positions:
                pos = positions[tid]
                for k in (
                    "stop_loss", "high_wm", "low_wm", "last_close", "trading_days_held",
                    "corp_action_hold", "parabolic_mode", "status", "funded_loan",
                ):
                    if k in ev:
                        pos[k] = ev[k]
        elif etype == "PARTIAL_EXIT":
            tid = str(ev["trade_id"])
            if tid in positions:
                pos = positions[tid]
                exit_qty = int(ev["qty"])
                fric = float(ev.get("friction", 0.0))
                net_pnl = float(ev["net_pnl"])
                realized_pnl += net_pnl
                total_friction += fric
                pos["qty"] = max(0, pos["qty"] - exit_qty)
                pos["status"] = "PARTIAL_T1_BOOKED"
                if "new_stop" in ev:
                    pos["stop_loss"] = float(ev["new_stop"])
                if "funded_loan" in ev:
                    pos["funded_loan"] = float(ev["funded_loan"])
                closed_trades.append(dict(ev))
                if pos["qty"] == 0:
                    del positions[tid]
        elif etype == "CAPITAL_RESET":
            # Reset active capital & sleeves to a clean base while preserving prior legs for memory
            for ct in closed_trades:
                arch = dict(ct)
                arch["archived_pre_reset"] = True
                archived_closed_trades.append(arch)
            closed_trades = []
            positions = {}
            starting_capital = float(ev.get("new_starting_capital", starting_capital) or starting_capital)
            realized_pnl = 0.0
            total_friction = 0.0
            equity_hwm = float(starting_capital)
            warnings = []
            last_reset_date = str(ev.get("date", "")) or None
        elif etype == "FULL_EXIT":
            tid = str(ev["trade_id"])
            if tid in positions:
                fric = float(ev.get("friction", 0.0))
                net_pnl = float(ev["net_pnl"])
                realized_pnl += net_pnl
                total_friction += fric
                closed_trades.append(dict(ev))
                del positions[tid]

        # Recompute HWM after each state transition
        eq_check = starting_capital + realized_pnl
        if eq_check > equity_hwm:
            equity_hwm = eq_check

    # Current MTM & heat calculation
    open_mtm = 0.0
    used_cash = 0.0
    open_heat = 0.0
    prices = mark_prices or {}
    for pos in positions.values():
        cmp_px = float(prices.get(pos["symbol"], pos["entry_price"]))
        pos["last_cmp"] = cmp_px
        gross_u = (cmp_px - pos["entry_price"]) * pos["qty"]
        open_mtm += gross_u
        exposure = pos["entry_price"] * pos["qty"]
        cash_used = max(0.0, exposure - pos["funded_loan"])
        used_cash += cash_used
        risk_u = max(0.0, (pos["entry_price"] - pos["stop_loss"]) * pos["qty"])
        open_heat += risk_u

    realized_equity = round(starting_capital + realized_pnl, 2)
    current_net_equity = round(realized_equity + open_mtm, 2)
    equity_hwm = max(equity_hwm, realized_equity)
    sizing_equity = round(min(realized_equity, current_net_equity), 2)
    open_heat_pct = (open_heat / sizing_equity) if sizing_equity > 0 else 0.0

    return {
        "starting_capital": round(starting_capital, 2),
        "realized_pnl": round(realized_pnl, 2),
        "open_mtm": round(open_mtm, 2),
        "total_friction": round(total_friction, 2),
        "realized_equity": realized_equity,
        "current_net_equity": current_net_equity,
        "sizing_equity": sizing_equity,
        "equity_hwm": round(equity_hwm, 2),
        "used_cash": round(used_cash, 2),
        "available_cash": round(max(0.0, realized_equity - used_cash), 2),
        "open_heat_rs": round(open_heat, 2),
        "open_heat_pct": round(open_heat_pct, 6),
        "open_positions": list(positions.values()),
        "closed_trades_count": len(closed_trades),
        "closed_trades": closed_trades,
        "archived_closed_trades": archived_closed_trades,
        "last_reset_date": last_reset_date,
        "veto_log": veto_log,
        "completed_phases": completed_phases,
        "regime": regime_state,
        "warnings": warnings,
    }
