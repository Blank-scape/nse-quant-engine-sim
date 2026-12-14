"""
Chronological Intraday / Daily Bar Execution Simulator (v20.0.1).
Handles Split/Bonus CORP_ACTION_HOLD, Lower-Circuit lock defers, MOC validation,
4-Step Profit Ladder, Parabolic 10-EMA / 20-EMA EOD exits, and Intraday Hard vs Dual-Stop modes.
"""

from typing import Any, Dict, List, Optional

from .risk_governor import (
    compute_true_net_breakeven_stop,
    evaluate_stagnation_exit,
    snap_anti_hft_stop,
)
from .zerodha_friction import ZerodhaFrictionV20


def validate_moc_closing_strength(
    is_ep: bool,
    cmp_px: float,
    prev_close: float,
    day_open: float,
    day_high: float,
    day_low: float,
    vwap: float,
    ema10: float,
) -> bool:
    rng = day_high - day_low
    range_pos = ((cmp_px - day_low) / rng) if rng > 1e-6 else 0.5
    if is_ep:
        # Allows gap-and-hold EPs where cmp might sit slightly below huge opening spike
        return (cmp_px >= prev_close * 1.015) and (cmp_px >= vwap) and (range_pos >= 0.65)
    # Pullback / Stage-2 resumption
    return (day_low <= ema10 * 1.01) and (cmp_px > day_open) and (range_pos >= 0.60)


def check_corporate_action_or_circuit_guard(
    prev_close: float,
    day_open: float,
    day_high: float,
    day_low: float,
    day_close: float,
    params: Dict[str, Any],
    prior_held_close: Optional[float] = None,
) -> Optional[str]:
    s_cfg = params["stops_and_exits"]
    halt_pct = float(s_cfg.get("corp_action_gap_halt_pct", 0.18))
    if day_open > 0:
        if prev_close > 0 and abs((day_open / prev_close) - 1.0) > halt_pct:
            return "CORP_ACTION_HOLD"
        if prior_held_close and prior_held_close > 0 and abs((day_open / prior_held_close) - 1.0) > halt_pct:
            return "CORP_ACTION_HOLD"
    if prev_close > 0 and abs(day_high - day_low) < 1e-6:
        chg = (day_close / prev_close) - 1.0
        if chg <= float(s_cfg.get("lower_circuit_pct", -0.049)):
            return "LOWER_CIRCUIT_LOCK"
    return None


def step_position_day(
    pos: Dict[str, Any],
    bar_open: float,
    bar_high: float,
    bar_low: float,
    bar_close: float,
    prev_close: float,
    ema10: float,
    ema20: float,
    atr14: float,
    made_fresh_5d_high: bool,
    calendar_hold_days: int,
    trading_days_held: int,
    regime_tighten_ema10: bool,
    regime_tighten_be_or_ema10: bool,
    best_replacement_score: float,
    friction_engine: ZerodhaFrictionV20,
    params: Dict[str, Any],
    stop_mode_override: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Steps one already-open position (`trading_days_held >= 1`) through one completed/closing day
    with chronological ordering and zero same-tick T1->EOD leak.
    """
    s_cfg = params["stops_and_exits"]
    stop_mode = stop_mode_override or str(s_cfg.get("stop_mode", "INTRADAY_HARD"))
    entry = float(pos["entry_price"])
    init_stop = float(pos["initial_stop"])
    cur_stop = float(pos["stop_loss"])
    qty = int(pos["qty"])
    segment = str(pos["segment"])
    funded_loan = float(pos.get("funded_loan", 0.0))
    init_risk = max(0.50, entry - init_stop)

    guard = check_corporate_action_or_circuit_guard(
        prev_close, bar_open, bar_high, bar_low, bar_close, params,
        prior_held_close=float(pos.get("last_close", entry)),
    )
    if guard == "CORP_ACTION_HOLD":
        return {"action": "HOLD_CORP_ACTION", "new_stop": cur_stop, "high_wm": pos["high_wm"], "low_wm": pos["low_wm"]}
    if guard == "LOWER_CIRCUIT_LOCK":
        return {"action": "DEFER_LOWER_CIRCUIT", "new_stop": cur_stop, "high_wm": max(pos["high_wm"], bar_high), "low_wm": min(pos["low_wm"], bar_low)}

    # Check gap/intra-bar stop first (conservative)
    if stop_mode == "DUAL_STOP":
        catastrophe_sl = snap_anti_hft_stop(entry * (1.0 - float(s_cfg.get("catastrophe_stop_pct", 0.065))))
        intraday_trigger_sl = max(catastrophe_sl, cur_stop) if cur_stop > entry else catastrophe_sl
    else:
        intraday_trigger_sl = cur_stop

    if bar_open <= intraday_trigger_sl:
        fill_px = bar_open
        fric = friction_engine.calculate(segment, qty * entry, qty * fill_px, funded_loan, calendar_hold_days)
        net_pnl = round(((fill_px - entry) * qty) - fric.total, 2)
        tag = "CLOSED_TRAIL_GAP" if fill_px > entry else "CLOSED_SL_GAP"
        return {"action": "FULL_EXIT", "reason": tag, "exit_price": fill_px, "qty": qty, "friction": fric.total, "net_pnl": net_pnl}

    if bar_low <= intraday_trigger_sl:
        fill_px = intraday_trigger_sl
        fric = friction_engine.calculate(segment, qty * entry, qty * fill_px, funded_loan, calendar_hold_days)
        net_pnl = round(((fill_px - entry) * qty) - fric.total, 2)
        tag = "CLOSED_TRAIL_PROFIT" if fill_px > entry else "CLOSED_SL"
        return {"action": "FULL_EXIT", "reason": tag, "exit_price": fill_px, "qty": qty, "friction": fric.total, "net_pnl": net_pnl}

    # Update watermarks using bar excursion
    high_wm = max(float(pos.get("high_wm", entry)), bar_high)
    low_wm = min(float(pos.get("low_wm", entry)), bar_low)
    mfe_r = max(0.0, (high_wm - entry) / init_risk)

    # Check T1 partial booking on ACTIVE_LIVE (strictly BEFORE EOD EMA checks so post-T1 stays guarded!)
    partial_event: Optional[Dict[str, Any]] = None
    if pos["status"] == "ACTIVE_LIVE" and bar_high >= float(pos["target1"]):
        t1_px = max(float(pos["target1"]), bar_open) if bar_open >= float(pos["target1"]) else float(pos["target1"])
        book_qty = max(1, int(round(qty * float(s_cfg["t1_book_pct"]))))
        rem_qty = qty - book_qty
        fric = friction_engine.calculate(segment, book_qty * entry, book_qty * t1_px, funded_loan * (book_qty / qty), calendar_hold_days)
        net_pnl = round(((t1_px - entry) * book_qty) - fric.total, 2)
        be_stop = compute_true_net_breakeven_stop(entry, max(rem_qty, 1), segment, funded_loan * (rem_qty / qty if qty > 0 else 0), calendar_hold_days, friction_engine, params)
        new_sl = max(cur_stop, be_stop)
        if rem_qty <= 0:
            return {"action": "FULL_EXIT", "reason": "CLOSED_T1_FULL", "exit_price": t1_px, "qty": qty, "friction": fric.total, "net_pnl": net_pnl}
        partial_event = {
            "action": "PARTIAL_EXIT",
            "reason": "BOOKED_T1_35PCT",
            "exit_price": t1_px,
            "qty": book_qty,
            "rem_qty": rem_qty,
            "friction": fric.total,
            "net_pnl": net_pnl,
            "new_stop": new_sl,
            "new_funded_loan": round(funded_loan * (rem_qty / qty), 2),
            "high_wm": high_wm,
            "low_wm": low_wm,
        }
        return partial_event

    # Dual-stop closing structural SL check
    if stop_mode == "DUAL_STOP" and bar_close <= cur_stop:
        fill_px = bar_close
        fric = friction_engine.calculate(segment, qty * entry, qty * fill_px, funded_loan, calendar_hold_days)
        net_pnl = round(((fill_px - entry) * qty) - fric.total, 2)
        tag = "CLOSED_TRAIL_CLOSE" if fill_px > entry else "CLOSED_SL_CLOSE"
        return {"action": "FULL_EXIT", "reason": tag, "exit_price": fill_px, "qty": qty, "friction": fric.total, "net_pnl": net_pnl}

    # Parabolic & EMA EOD exits (for PARTIAL_T1_BOOKED runners or T3/T4 tightened positions)
    parabolic = bool(pos.get("parabolic_mode", False))
    if not parabolic and ema20 > 0:
        gain_pct = (high_wm - entry) / entry
        if (high_wm - ema20) > (float(s_cfg["parabolic_ema20_atr_ext"]) * atr14) or (
            trading_days_held <= int(s_cfg["parabolic_window_tdays"]) and gain_pct >= float(s_cfg["parabolic_gain_pct"])
        ):
            parabolic = True

    if pos["status"] == "PARTIAL_T1_BOOKED" or regime_tighten_ema10 or (regime_tighten_be_or_ema10 and bar_close > entry):
        trail_ema = ema10 if (parabolic or regime_tighten_ema10 or regime_tighten_be_or_ema10) else ema20
        if trail_ema > 0 and bar_close < trail_ema and (pos["status"] == "PARTIAL_T1_BOOKED" or mfe_r >= 0.5):
            fric = friction_engine.calculate(segment, qty * entry, qty * bar_close, funded_loan, calendar_hold_days)
            net_pnl = round(((bar_close - entry) * qty) - fric.total, 2)
            tag = "CLOSED_SWING_PARABOLIC_10EMA_BREAK" if parabolic else ("CLOSED_REGIME_10EMA_PROTECT" if (regime_tighten_ema10 or regime_tighten_be_or_ema10) else "CLOSED_SWING_20EMA_EOD_BREAK")
            return {"action": "FULL_EXIT", "reason": tag, "exit_price": bar_close, "qty": qty, "friction": fric.total, "net_pnl": net_pnl}

    # Opportunity-cost stagnation cut ONLY for ACTIVE_LIVE
    current_r = (bar_close - entry) / init_risk
    if pos["status"] == "ACTIVE_LIVE":
        stag = evaluate_stagnation_exit(trading_days_held, current_r, made_fresh_5d_high, best_replacement_score, params)
        if stag:
            fric = friction_engine.calculate(segment, qty * entry, qty * bar_close, funded_loan, calendar_hold_days)
            net_pnl = round(((bar_close - entry) * qty) - fric.total, 2)
            return {"action": "FULL_EXIT", "reason": stag, "exit_price": bar_close, "qty": qty, "friction": fric.total, "net_pnl": net_pnl}

    # Ratchet stops EOD (Steps 1, 2, Step 4 Chandelier, and T4 BE ratchet)
    new_stop = cur_stop
    if mfe_r >= float(s_cfg["step2_net_be_mfe_r"]):
        be = compute_true_net_breakeven_stop(entry, qty, segment, funded_loan, calendar_hold_days, friction_engine, params)
        if be <= bar_close * 0.995:
            new_stop = max(new_stop, be)
    elif mfe_r >= float(s_cfg["step1_reduce_risk_mfe_r"]):
        step1_sl = snap_anti_hft_stop(entry + (float(s_cfg["step1_target_stop_r"]) * init_risk))
        if step1_sl <= bar_close * 0.995:
            new_stop = max(new_stop, step1_sl)

    if pos["status"] == "PARTIAL_T1_BOOKED" and atr14 > 0:
        chand = snap_anti_hft_stop(high_wm - (float(s_cfg["step4_chandelier_atr_mult"]) * atr14))
        if chand <= bar_close * 0.985:
            new_stop = max(new_stop, chand)

    if s_cfg.get("exit_style") != "A1_WIDE" and regime_tighten_be_or_ema10 and bar_close > entry * 1.01:
        be = compute_true_net_breakeven_stop(entry, qty, segment, funded_loan, calendar_hold_days, friction_engine, params)
        if be <= bar_close * 0.995:
            new_stop = max(new_stop, be)

    return {
        "action": "HOLD_UPDATE",
        "new_stop": new_stop,
        "high_wm": high_wm,
        "low_wm": low_wm,
        "parabolic_mode": parabolic,
        "last_close": bar_close,
    }
