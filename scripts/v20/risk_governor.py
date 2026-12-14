"""
Risk Governor, Sizing, Portfolio Heat, HWM DD Throttle & 4-Step Profit Ladder (v20.0.1).
Uses TRADING days for stagnation/step gates, and CALENDAR days strictly for MTF interest.
"""

import math
from typing import Any, Dict, Optional, Tuple

from .zerodha_friction import ZerodhaFrictionV20


def snap_anti_hft_stop(price: float) -> float:
    """Places protective stop at odd .35 / .65 sub-decimals to avoid round-number stop hunts."""
    base = math.floor(float(price))
    dec = float(price) - base
    return round(base + (0.35 if dec < 0.50 else 0.65), 2)


def compute_drawdown_throttle(
    current_equity: float,
    equity_hwm: float,
    was_throttled: bool,
    params: Dict[str, Any],
) -> Tuple[float, bool]:
    if equity_hwm <= 0:
        return 1.0, False
    dd = max(0.0, (equity_hwm - current_equity) / equity_hwm)
    dt_cfg = params["sizing"]["drawdown_throttle"]
    if dd >= float(dt_cfg["dd2_pct"]):
        return float(dt_cfg["dd2_scale"]), True
    if dd >= float(dt_cfg["dd1_pct"]):
        return float(dt_cfg["dd1_scale"]), True
    if was_throttled and dd > float(dt_cfg["recovery_pct"]):
        return float(dt_cfg["dd1_scale"]), True
    return 1.0, False


def compute_initial_stop_and_t1(
    entry_price: float,
    atr14: float,
    lowest_low_5d: float,
    params: Dict[str, Any],
) -> Tuple[float, float, float]:
    s_cfg = params["stops_and_exits"]
    atr = atr14 if atr14 > 0 else entry_price * 0.03
    low5 = lowest_low_5d if lowest_low_5d > 0 else entry_price * 0.96
    struct_stop = low5 - (float(s_cfg["swing_low_atr_buffer"]) * atr)
    atr_stop = entry_price - (float(s_cfg["atr_stop_mult"]) * atr)
    raw_stop = min(struct_stop, atr_stop)
    raw_dist_pct = (entry_price - raw_stop) / entry_price
    clamped_dist_pct = max(float(s_cfg["stop_min_pct"]), min(float(s_cfg["stop_max_pct"]), raw_dist_pct))
    stop_loss = snap_anti_hft_stop(entry_price * (1.0 - clamped_dist_pct))
    risk_per_share = max(0.50, entry_price - stop_loss)
    target1 = round(entry_price + (risk_per_share * float(s_cfg["step3_t1_r"])), 2)
    return stop_loss, target1, round(clamped_dist_pct, 4)


def compute_true_net_breakeven_stop(
    entry_price: float,
    qty: int,
    segment: str,
    funded_loan: float,
    calendar_hold_days: int,
    friction_engine: ZerodhaFrictionV20,
    params: Dict[str, Any],
) -> float:
    if qty <= 0:
        return round(entry_price * 1.003, 2)
    turn = qty * entry_price
    est_rt = friction_engine.calculate(
        segment=segment,
        buy_turnover=turn,
        sell_turnover=turn,
        funded_loan=funded_loan,
        calendar_hold_days=calendar_hold_days,
    ).total
    fee_per_share = est_rt / qty
    buf = float(params["stops_and_exits"].get("be_buffer_pct", 0.0015))
    return snap_anti_hft_stop(entry_price + fee_per_share + (entry_price * buf))


def size_position(
    sizing_equity: float,
    available_cash: float,
    current_open_heat_rs: float,
    entry_price: float,
    stop_loss: float,
    regime_risk_pct: float,
    dd_scale: float,
    segment: str,
    params: Dict[str, Any],
    sizing_multiplier: float = 1.0,
) -> Dict[str, Any]:
    s_cfg = params["sizing"]
    if sizing_equity <= 0 or entry_price <= 0 or stop_loss >= entry_price or available_cash < entry_price:
        return {"qty": 0, "exposure": 0.0, "cash_margin": 0.0, "funded_loan": 0.0, "risk_rs": 0.0}

    is_mtf = ("MTF" in segment.upper()) and ("CNC" not in segment.upper())
    max_heat_rs = sizing_equity * float(s_cfg["max_open_portfolio_heat_pct"])
    rem_heat_rs = max(0.0, max_heat_rs - current_open_heat_rs)
    risk_budget_rs = min(
        sizing_equity * regime_risk_pct * dd_scale * sizing_multiplier,
        rem_heat_rs,
    )
    risk_per_share = max(0.50, entry_price - stop_loss)
    qty_by_risk = int(math.floor(risk_budget_rs / risk_per_share))

    max_slot_exp = sizing_equity * float(s_cfg["max_slot_exposure_pct"])
    reserve = float(s_cfg.get("min_cash_reserve_rs", 1500.0))
    usable_cash = max(0.0, available_cash - reserve) if available_cash > reserve else available_cash
    max_cash_exp = usable_cash * (4.0 if is_mtf else 1.0)
    cap_exp = min(max_slot_exp, max_cash_exp)
    qty_by_cap = int(math.floor(cap_exp / entry_price))

    qty = min(qty_by_risk, qty_by_cap)
    if qty < 1:
        return {"qty": 0, "exposure": 0.0, "cash_margin": 0.0, "funded_loan": 0.0, "risk_rs": 0.0}

    exposure = round(qty * entry_price, 2)
    cash_margin = round(exposure * 0.25, 2) if is_mtf else exposure
    funded_loan = round(exposure - cash_margin, 2) if is_mtf else 0.0
    if cash_margin > available_cash:
        qty = int(math.floor((available_cash * (4.0 if is_mtf else 1.0)) / entry_price))
        if qty < 1:
            return {"qty": 0, "exposure": 0.0, "cash_margin": 0.0, "funded_loan": 0.0, "risk_rs": 0.0}
        exposure = round(qty * entry_price, 2)
        cash_margin = round(exposure * 0.25, 2) if is_mtf else exposure
        funded_loan = round(exposure - cash_margin, 2) if is_mtf else 0.0

    return {
        "qty": qty,
        "exposure": exposure,
        "cash_margin": cash_margin,
        "funded_loan": funded_loan,
        "risk_rs": round(qty * risk_per_share, 2),
    }


def evaluate_stagnation_exit(
    trading_days_held: int,
    current_r: float,
    made_fresh_5d_high: bool,
    best_replacement_score: float,
    params: Dict[str, Any],
) -> Optional[str]:
    """
    Opportunity-Cost Stagnation Cut (Fixes premature exits on strong uptrends):
    NEVER exits a trade making a fresh 5-day high.
    """
    if made_fresh_5d_high:
        return None
    s_cfg = params["stops_and_exits"]
    hard_td = int(s_cfg["stag_hard_tdays"])
    if trading_days_held >= hard_td and current_r < float(s_cfg["stag_hard_max_r"]):
        return f"CLOSED_SWING_STAGNATION_{hard_td}D"
    if trading_days_held >= int(s_cfg["stag_rot_tdays"]) and current_r < float(s_cfg["stag_rot_max_r"]) and best_replacement_score >= float(s_cfg["stag_rot_min_rep_score"]):
        return "CLOSED_SWING_OPPORTUNITY_ROTATE"
    return None


def compute_cnc_slot_allocation_rs(
    sizing_equity: float,
    available_cash: float,
    cap_scale: float,
    dd_scale: float,
    sizing_multiplier: float = 1.0,
    min_cash_reserve_rs: float = 1000.0,
) -> float:
    """
    Computes CNC slot rupee allocation with a hard single-slot cash-solvency cap:
    `min(available_cash, equity * 0.22)` when `sizing_multiplier == 1.15`, ensuring 5 CNC slots
    can never exceed 100% cash equity.
    """
    if sizing_equity <= 0 or available_cash <= 0:
        return 0.0
    sm = float(sizing_multiplier or 1.0)
    raw_alloc = sizing_equity * 0.20 * float(cap_scale) * float(dd_scale) * sm
    usable_cash = max(0.0, available_cash - float(min_cash_reserve_rs)) if available_cash > min_cash_reserve_rs else available_cash
    if sm > 1.0:
        solvency_cap = min(available_cash, sizing_equity * 0.22)
        return round(min(raw_alloc, usable_cash, solvency_cap), 2)
    return round(min(raw_alloc, usable_cash), 2)
