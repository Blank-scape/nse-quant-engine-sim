"""
================================================================================
NSE RISK GOVERNOR & PORTFOLIO PROTECTION ENGINE
Matches v19.0 / v19.1 Sovereign Small-Cap Predator Core Guardrails:
- Closing Auction Session (CAS) Window: 15:03 to 15:14 IST
- Wave 4 AI Event Veto Window: 14:40 to 14:58 IST
- Swing Stop Distance Clamping: 3.50% Min to 7.00% Max
- Target 1: +2.5R Risk-to-Reward Multiple
- True Net Breakeven Stop (Uncapped runner without premature halfTrail choke)
- Systematic Stagnation Exits (Day 2 EMA20 break & Day 7 stale capital recycle)
- Parabolic Acceleration & 10-EMA Trailing Exit
- Maximum Favorable Excursion (MFE_R) and Maximum Adverse Excursion (MAE_R)
================================================================================
"""

from dataclasses import dataclass
from typing import Dict, Any, Optional, Tuple


@dataclass
class PositionSizingResult:
    qty: int
    exposure: float
    cash_margin: float
    funded_loan: float
    segment: str


class RiskGovernor:
    # Timing Windows (Asia/Kolkata HHmm)
    CAS_START_HHMM = 1503
    CAS_END_HHMM = 1514
    WAVE4_START_HHMM = 1440
    WAVE4_END_HHMM = 1458

    # Portfolio Allocation Limits
    MAX_ACTIVE_SWINGS = 3
    MAX_PER_SECTOR_GROUP = 2
    MAX_ACCOUNT_LEVERAGE = 1.0     # 1x account equity maximum total margin deployment
    MAX_SLOT_EXPOSURE_PCT = 0.333  # 33.3% maximum equity exposure per trade slot (3 base slots = 100% CNC)
    MAX_PORTFOLIO_RISK_PER_TRADE = 0.0175  # 1.75% equity risk per swing setup

    # Stop Loss & Target Multiples
    MTF_MIN_STOP_PCT = 0.035       # 3.50% minimum daily ATR stop buffer
    MTF_MAX_STOP_PCT = 0.070       # 7.00% maximum stop clamp
    MTF_TARGET1_RR = 1.75          # +1.75R Target 1 (v19.0.12: realizes 35% cash faster, 65% rides uncapped)
    SWING_BE_LOCK_R = 1.25         # +1.25R MFE unlocks True Net BE stop on Swings
    SWING_EMA20_PROTECT_MFE_R = 1.00 # >= +1.00R MFE exits on EOD 20-EMA break before going red
    FREE_RIDE_T1_PROGRESS = 0.70   # 70% progress to T1 triggers True Net BE ratchet (INTRADAY ONLY)
    REALISTIC_FILL_SLIPPAGE_PCT = 0.0003 # 0.03%

    @classmethod
    def is_cas_window(cls, hhmm: int) -> bool:
        """Verifies if current time is inside the NSE Closing Auction Session (15:03–15:14 IST)."""
        return cls.CAS_START_HHMM <= hhmm <= cls.CAS_END_HHMM

    @classmethod
    def is_wave4_window(cls, hhmm: int) -> bool:
        """Verifies if current time is inside Wave 4 AI Event Veto window (14:40–14:58 IST)."""
        return cls.WAVE4_START_HHMM <= hhmm <= cls.WAVE4_END_HHMM

    @classmethod
    def compute_swing_stop_and_targets(
        cls,
        entry_price: float,
        daily_atr: float,
        direction: str = "LONG"
    ) -> Tuple[float, float, float, float]:
        """
        Calculates Stop Loss, Target 1 (+1.75R), and stop distance percent.
        Clamps stop distance to [3.5%, 7.0%] of entry price.
        Returns (stop_loss, target1, target2, stop_dist_pct).
        """
        dir_up = direction.upper()
        atr = daily_atr if daily_atr > 0 else (entry_price * 0.032)
        raw_stop_dist = max(1.25 * atr, entry_price * cls.MTF_MIN_STOP_PCT)
        stop_dist_pct = max(cls.MTF_MIN_STOP_PCT, min(cls.MTF_MAX_STOP_PCT, raw_stop_dist / entry_price))

        if dir_up == "LONG":
            stop_loss = round(entry_price * (1.0 - stop_dist_pct), 2)
            risk_per_share = max(0.50, entry_price - stop_loss)
            target1 = round(entry_price + (risk_per_share * cls.MTF_TARGET1_RR), 2)
            target2 = 0.0 # Uncapped parabolic runner
        else:
            stop_loss = round(entry_price * (1.0 + stop_dist_pct), 2)
            risk_per_share = max(0.50, stop_loss - entry_price)
            target1 = round(entry_price - (risk_per_share * cls.MTF_TARGET1_RR), 2)
            target2 = 0.0

        return stop_loss, target1, target2, round(stop_dist_pct, 4)

    @classmethod
    def compute_safe_protected_stop(
        cls,
        entry_trigger: float,
        live_cmp: float,
        direction: str,
        current_stop: float,
        segment: str,
        qty: int,
        funded_loan: float = 0.0,
        calendar_hold_days: int = 0
    ) -> float:
        """
        Computes True Net Breakeven stop when runner is unchoked at Target 1.
        Includes statutory friction per share + 0.12% buffer.
        Removes the legacy premature halfTrail choke to let winners compound to +5R / +10R.
        """
        from .zerodha_friction import ZerodhaFriction

        dir_up = direction.upper()
        buy_turn = qty * entry_trigger if dir_up == "LONG" else qty * live_cmp
        sell_turn = qty * live_cmp if dir_up == "LONG" else qty * entry_trigger

        friction = ZerodhaFriction.calculate(
            segment=segment,
            buy_turnover=buy_turn,
            sell_turnover=sell_turn,
            funded_loan=funded_loan,
            calendar_hold_days=calendar_hold_days,
            is_true_partial_split=False,
            was_already_partially_booked=True
        )
        fee_per_share = (friction.total / qty) if qty > 0 else 0.0

        if dir_up == "LONG":
            net_be = round(entry_trigger + fee_per_share + (entry_trigger * 0.0012), 2)
            # Ensure stop only ratchets UP, never down
            return max(current_stop, min(net_be, live_cmp - 0.25))
        else:
            net_be = round(entry_trigger - fee_per_share - (entry_trigger * 0.0012), 2)
            # Ensure stop only ratchets DOWN, never up
            return min(current_stop, max(net_be, live_cmp + 0.25))

    @classmethod
    def check_stagnation_exit(
        cls,
        calendar_hold_days: int,
        current_r: float,
        live_cmp: float,
        ema20: float,
        mfe_r: float = 0.0
    ) -> Optional[str]:
        """
        Evaluates systematic stagnation & profit-protect EOD exit rules:
        - Day 1: Protected from premature exit
        - Day >= 2: Below 20-EMA triggers CLOSED_SWING_STAGNATION_EMA20 when current_r <= -0.35,
          OR CLOSED_SWING_20EMA_PROFIT_PROTECT when mfe_r >= +1.00R (locks gains instead of round-tripping)
        - Day >= 7: Capital recycling if current R < +0.50
        """
        if calendar_hold_days < 1:
            return None # Day-1 positions are strictly protected

        if calendar_hold_days >= 2 and ema20 > 0 and live_cmp < ema20:
            if current_r <= -0.35:
                return "CLOSED_SWING_STAGNATION_EMA20"
            if mfe_r >= cls.SWING_EMA20_PROTECT_MFE_R:
                return "CLOSED_SWING_20EMA_PROFIT_PROTECT"

        if calendar_hold_days >= 7 and current_r < 0.50:
            return "CLOSED_SWING_STAGNATION_7D"

        return None

    @classmethod
    def check_parabolic_exit(
        cls,
        calendar_hold_days: int,
        live_cmp: float,
        ema10: float,
        ema20: float,
        is_parabolic: bool = False
    ) -> Optional[str]:
        """
        Evaluates EOD trailing exit at 15:03–15:14 IST:
        - Day 1: Protected
        - Parabolic accelerated: Closes on break below daily 10-EMA
        - Standard runner: Closes on break below daily 20-EMA
        """
        if calendar_hold_days < 1:
            return None

        if is_parabolic and ema10 > 0 and live_cmp < ema10:
            return "CLOSED_SWING_PARABOLIC_10EMA_BREAK"

        if not is_parabolic and ema20 > 0 and live_cmp < ema20:
            return "CLOSED_SWING_20EMA_EOD_BREAK"

        return None

    @classmethod
    def compute_mfe_mae(
        cls,
        entry_price: float,
        high_wm: float,
        low_wm: float,
        initial_stop: float,
        direction: str = "LONG"
    ) -> Tuple[float, float]:
        """
        Computes Maximum Favorable Excursion (MFE_R) and Maximum Adverse Excursion (MAE_R)
        normalized by initial risk unit R = |Entry - InitialStopLoss|.
        Returns (mfe_r, mae_r) rounded to 2 decimal places.
        """
        init_risk = max(0.10, abs(entry_price - initial_stop))
        dir_up = direction.upper()

        if dir_up == "SHORT":
            mfe_r = round((entry_price - low_wm) / init_risk, 2)
            mae_r = round((high_wm - entry_price) / init_risk, 2)
        else:
            mfe_r = round((high_wm - entry_price) / init_risk, 2)
            mae_r = round((entry_price - low_wm) / init_risk, 2)

        return max(0.0, mfe_r), max(0.0, mae_r)

    @classmethod
    def compute_bounded_volatility_parity_size(
        cls,
        equity: float,
        entry_price: float,
        stop_loss_price: float,
        current_active_exposure: float = 0.0,
        is_swing: bool = True,
        conviction_scale: float = 1.0
    ) -> PositionSizingResult:
        """
        Computes volatility-parity position size capped to MAX_SLOT_EXPOSURE_PCT (33.3%).
        Enforces 100% CNC Base sizing when current_active_exposure < equity with zero MTF debt.
        """
        if entry_price > 5000.0:
            return PositionSizingResult(0, 0.0, 0.0, 0.0, "CNC_CASH (1x)")

        conv_mult = min(1.12, max(0.75, conviction_scale))
        target_risk = equity * (cls.MAX_PORTFOLIO_RISK_PER_TRADE if is_swing else 0.0075) * conv_mult
        risk_per_share = max(entry_price * 0.005, abs(entry_price - stop_loss_price))

        qty = int(target_risk // risk_per_share)
        if qty < 1:
            return PositionSizingResult(0, 0.0, 0.0, 0.0, "CNC_CASH (1x)")

        max_slot_exp = equity * cls.MAX_SLOT_EXPOSURE_PCT
        if qty * entry_price > max_slot_exp:
            qty = int(max_slot_exp // entry_price)

        if qty < 1:
            return PositionSizingResult(0, 0.0, 0.0, 0.0, "CNC_CASH (1x)")

        exposure = round(qty * entry_price, 2)
        total_proj_exp = current_active_exposure + exposure

        if is_swing:
            if current_active_exposure < equity:
                rem_cash = max(0.0, equity - current_active_exposure)
                if exposure > rem_cash:
                    if rem_cash < entry_price:
                        return PositionSizingResult(0, 0.0, 0.0, 0.0, "CNC_CASH (1x)")
                    qty = int(rem_cash // entry_price)
                    exposure = round(qty * entry_price, 2)
                    total_proj_exp = current_active_exposure + exposure
                if qty < 1:
                    return PositionSizingResult(0, 0.0, 0.0, 0.0, "CNC_CASH (1x)")
                return PositionSizingResult(
                    qty=qty,
                    exposure=exposure,
                    cash_margin=exposure,
                    funded_loan=0.0,
                    segment="CNC_CASH (1x)"
                )
            elif total_proj_exp <= equity * 2.0:
                cash_margin = round(exposure / 4.0, 2)
                funded_loan = round(exposure - cash_margin, 2)
                return PositionSizingResult(
                    qty=qty,
                    exposure=exposure,
                    cash_margin=cash_margin,
                    funded_loan=funded_loan,
                    segment="MTF_SWING (4x)"
                )
            else:
                return PositionSizingResult(0, 0.0, 0.0, 0.0, "CNC_CASH (1x)")
        else:
            cash_margin = round(exposure / 5.0, 2)
            return PositionSizingResult(
                qty=qty,
                exposure=exposure,
                cash_margin=cash_margin,
                funded_loan=0.0,
                segment="INTRADAY_MIS (5x)"
            )
