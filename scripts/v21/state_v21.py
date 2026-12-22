"""
Clean CNC Event-Sourced State Materializer for `v21.0 APEX-CORE` (`scripts/v21/state_v21.py`).
Reuses `EventStore` from `scripts/v20/state_store.py` (append-only JSONL + atomic snapshot)
with zero MTF complexity, LiquidBees daily yield tracking, and rebalance cadence tracking.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from scripts.v20.state_store import EventStore


def materialize_v21_state(
    events: List[Dict[str, Any]],
    starting_capital: float = 100000.0,
    mark_prices: Optional[Dict[str, float]] = None,
    rebalance_td: int = 20,
) -> Dict[str, Any]:
    prices = {str(k).upper(): float(v) for k, v in (mark_prices or {}).items() if v is not None}
    cash = float(starting_capital)
    realized_pnl = 0.0
    total_friction = 0.0
    liquidbees_yield_total = 0.0
    open_positions: Dict[str, Dict[str, Any]] = {}
    closed_trades: List[Dict[str, Any]] = []
    friction_totals = {
        "brokerage": 0.0,
        "stt": 0.0,
        "exch_stamp_sebi": 0.0,
        "gst": 0.0,
        "dp_charges": 0.0,
        "slippage": 0.0,
        "mtf_interest": 0.0,
    }
    regime_state: Dict[str, Any] = {
        "regime_tier": "RISK_ON",
        "cont_scale": 1.0,
        "breadth50_pct": 50.0,
        "breadth200_pct": 50.0,
        "regime_date": "",
    }
    rebalance_counter = 0
    vetoed_all_retries = 0
    last_rebalance_date = ""
    last_warning = ""
    hwm_equity = float(starting_capital)
    drift_audits: List[Dict[str, Any]] = []
    archived_closed_trades: List[Dict[str, Any]] = []
    last_eod_date = ""

    for ev in events:
        et = str(ev.get("event_type", "")).upper()
        if et == "CAPITAL_RESET":
            cash = float(ev.get("starting_capital", ev.get("new_starting_capital", starting_capital)))
            realized_pnl = 0.0
            total_friction = 0.0
            liquidbees_yield_total = 0.0
            open_positions = {}
            hwm_equity = cash
            rebalance_counter = int(ev.get("rebalance_counter", 0))
            vetoed_all_retries = 0
            last_rebalance_date = ""
        elif et == "MIGRATED_CLOSED_TRADE":
            archived_closed_trades.append(ev)
        elif et == "TRADE_OPEN":
            tid = str(ev["trade_id"])
            sym = str(ev["symbol"]).upper()
            qty = int(ev["qty"])
            ent_px = float(ev["entry_price"])
            buy_fric = float(ev.get("buy_friction", 0.0))
            cost = qty * ent_px
            cash -= (cost + buy_fric)
            total_friction += buy_fric
            bd = ev.get("friction_breakdown") or {}
            for k in friction_totals:
                friction_totals[k] += float(bd.get(k, 0.0))
            open_positions[tid] = {
                "trade_id": tid,
                "symbol": sym,
                "company_name": str(ev.get("company_name", sym)),
                "entry_date": str(ev["date"]),
                "entry_price": ent_px,
                "qty": qty,
                "cost_basis": round(cost, 2),
                "buy_friction": round(buy_fric, 2),
                "adv30_cr": float(ev.get("adv30_cr", 15.0)),
                "entry_rank": int(ev.get("entry_rank", 0)),
                "entry_score": float(ev.get("entry_score", 0.0)),
                "sim_fill_1524": float(ev.get("sim_fill_1524", ent_px)),
                "last_close": float(ev.get("last_close", ent_px)),
                "status": "ACTIVE_CNC",
            }
        elif et == "TRADE_CLOSE":
            tid = str(ev["trade_id"])
            pos = open_positions.pop(tid, None)
            if pos is None:
                continue
            qty = int(ev.get("qty", pos["qty"]))
            ex_px = float(ev["exit_price"])
            sell_fric = float(ev.get("sell_friction", 0.0))
            proceeds = qty * ex_px
            cash += (proceeds - sell_fric)
            total_friction += sell_fric
            bd = ev.get("friction_breakdown") or {}
            for k in friction_totals:
                friction_totals[k] += float(bd.get(k, 0.0))
            gross = (ex_px - pos["entry_price"]) * qty
            net = gross - pos["buy_friction"] - sell_fric
            realized_pnl += net
            closed_trades.append({
                "trade_id": tid,
                "symbol": pos["symbol"],
                "entry_date": pos["entry_date"],
                "exit_date": str(ev["date"]),
                "qty": qty,
                "entry_price": pos["entry_price"],
                "exit_price": ex_px,
                "gross_pnl": round(gross, 2),
                "total_friction": round(pos["buy_friction"] + sell_fric, 2),
                "net_pnl": round(net, 2),
                "reason": str(ev.get("reason", "REBAL_EXIT")),
            })
        elif et == "POSITION_UPDATE":
            tid = str(ev.get("trade_id", ""))
            if tid in open_positions:
                if "qty" in ev and ev["qty"] is not None:
                    open_positions[tid]["qty"] = int(ev["qty"])
                if "entry_price" in ev and ev["entry_price"] is not None:
                    open_positions[tid]["entry_price"] = float(ev["entry_price"])
                    open_positions[tid]["cost_basis"] = round(open_positions[tid]["qty"] * open_positions[tid]["entry_price"], 2)
                if "last_close" in ev and ev["last_close"] is not None:
                    open_positions[tid]["last_close"] = float(ev["last_close"])
                if "status" in ev and ev["status"]:
                    open_positions[tid]["status"] = str(ev["status"])
                if "current_rank" in ev:
                    open_positions[tid]["current_rank"] = int(ev["current_rank"])
        elif et == "LIQUIDBEES_YIELD":
            yld = float(ev.get("amount_rs", 0.0))
            if yld > 0:
                cash += yld
                liquidbees_yield_total += yld
                realized_pnl += yld
        elif et == "REGIME_UPDATE":
            regime_state = {
                "regime_tier": str(ev.get("regime_tier", "RISK_ON")),
                "cont_scale": round(float(ev.get("cont_scale", 1.0)), 3),
                "breadth50_pct": round(float(ev.get("breadth50_pct", 50.0)), 2),
                "breadth200_pct": round(float(ev.get("breadth200_pct", 50.0)), 2),
                "regime_date": str(ev.get("date", "")),
            }
        elif et == "REBALANCE_EXECUTED":
            rebalance_counter = 0
            vetoed_all_retries = 0
            last_rebalance_date = str(ev.get("date", ""))
        elif et == "VETOED_ALL_RETRY":
            vetoed_all_retries += 1
        elif et == "VETOED_ALL_EXHAUSTED":
            rebalance_counter = 0
            vetoed_all_retries = 0
            last_rebalance_date = str(ev.get("date", ""))
        elif et == "EOD_DAY_TICK":
            d_str = str(ev.get("date", ""))
            if d_str and d_str != last_eod_date:
                last_eod_date = d_str
                if not ev.get("was_rebalance_day", False):
                    rebalance_counter += 1
        elif et == "EXECUTION_DRIFT_AUDIT":
            drift_audits.append(ev)
        elif et == "WARNING":
            last_warning = str(ev.get("message", ""))

    # Compute live MTM and equity
    open_list: List[Dict[str, Any]] = []
    invested_value = 0.0
    open_mtm = 0.0
    for pos in open_positions.values():
        sym = pos["symbol"]
        cmp_px = prices.get(sym, float(pos.get("last_close", pos["entry_price"])))
        mv = pos["qty"] * cmp_px
        mtm = (cmp_px - pos["entry_price"]) * pos["qty"]
        invested_value += mv
        open_mtm += mtm
        row = dict(pos)
        row["cmp"] = round(cmp_px, 2)
        row["market_value"] = round(mv, 2)
        row["unrealized_mtm"] = round(mtm, 2)
        row["unrealized_pct"] = round(((cmp_px / pos["entry_price"]) - 1.0) * 100.0, 2) if pos["entry_price"] > 0 else 0.0
        open_list.append(row)

    net_equity = round(cash + invested_value, 2)
    if net_equity > hwm_equity:
        hwm_equity = net_equity
    dd_pct = round((1.0 - net_equity / max(hwm_equity, 1.0)) * 100.0, 2)
    days_until_rebal = max(0, int(rebalance_td) - int(rebalance_counter))

    return {
        "version": "v21.0-APEX-CORE",
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "starting_capital": round(float(starting_capital), 2),
        "cash": round(cash, 2),
        "invested_value": round(invested_value, 2),
        "net_equity": net_equity,
        "hwm_equity": round(hwm_equity, 2),
        "drawdown_pct": dd_pct,
        "realized_pnl": round(realized_pnl, 2),
        "liquidbees_yield_total": round(liquidbees_yield_total, 2),
        "open_mtm": round(open_mtm, 2),
        "total_friction": round(total_friction, 2),
        "friction_breakdown": {k: round(v, 2) for k, v in friction_totals.items()},
        "deployed_pct": round((invested_value / net_equity) * 100.0, 2) if net_equity > 0 else 0.0,
        "open_positions": sorted(open_list, key=lambda x: x["symbol"]),
        "open_count": len(open_list),
        "closed_trades": closed_trades,
        "closed_count": len(closed_trades),
        "archived_closed_trades": archived_closed_trades,
        "regime_state": regime_state,
        "rebalance_counter": rebalance_counter,
        "vetoed_all_retries": vetoed_all_retries,
        "days_until_next_rebalance": days_until_rebal,
        "last_rebalance_date": last_rebalance_date,
        "drift_audits_count": len(drift_audits),
        "last_warning": last_warning,
    }


def is_rebalance_due(state: Dict[str, Any], params: Dict[str, Any], force_initial: bool = True) -> bool:
    rebal_td = int(params["portfolio"]["rebalance_td"])
    if int(state.get("rebalance_counter", 0)) >= rebal_td:
        return True
    if force_initial and int(state.get("open_count", 0)) == 0 and not state.get("last_rebalance_date"):
        cont_scale = float((state.get("regime_state") or {}).get("cont_scale", 1.0))
        slots = int(params["portfolio"]["slots"])
        if int(round(slots * cont_scale)) > 0:
            return True
    return False
