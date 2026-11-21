"""
================================================================================
ZERODHA 2026 STATUTORY FRICTION ENGINE
Exact algorithmic mirror of Google Apps Script `calculateZerodhaFriction_`.
Governs real-world regulatory and execution friction across NSE equities:
- CNC: Equity Delivery (1x leverage, 0 brokerage, ₹15.93 CDSL DP charge on sale)
- MTF: Margin Trading Facility (4x leverage, ₹20 max brokerage, MTF carry interest, ₹15.93 DP charge)
- MIS: Intraday Equity (5x leverage, ₹20 max brokerage, zero DP charge, lower stamp duty)
================================================================================
"""

from dataclasses import dataclass
from typing import Dict, Any


@dataclass
class FrictionResult:
    brk: float            # Brokerage (₹0 for CNC; min(₹20, 0.03%) per leg for MTF/MIS)
    stt: float            # Securities Transaction Tax (0.1% buy+sell for delivery; 0.025% sell for MIS)
    nse: float            # NSE Exchange turnover charges (0.00297% on turnover)
    stamp: float          # Stamp Duty (0.015% buy for delivery; 0.003% buy for MIS)
    sebi: float           # SEBI Turnover Fee (0.0001% / ₹10 per Cr)
    gst: float            # 18% GST on (Brokerage + NSE charges + SEBI charges)
    mtf_interest: float    # Daily MTF borrowing cost on funded loan (0.049% per day)
    dp_charges: float      # CDSL Depository Participant charges (₹15.93 flat per distinct sell day)
    slippage: float        # Realistic Execution Slippage (0.03% / 3 bps on turnover)
    total: float           # Total round-trip or leg friction in INR


class ZerodhaFriction:
    # 2026 Statutory Rate Constants
    BROKERAGE_PCT = 0.0003          # 0.03%
    MAX_BROKERAGE_PER_ORDER = 20.0  # ₹20 cap per order leg

    STT_DELIVERY_PCT = 0.0010       # 0.10% on both Buy and Sell legs
    STT_INTRADAY_SELL_PCT = 0.00025 # 0.025% on Sell leg only

    NSE_EXCHANGE_FEE_PCT = 0.0000297 # 0.00297% on turnover
    SEBI_FEE_PCT = 0.0000010         # 0.0001% (₹10 / Crore)

    STAMP_DUTY_DELIVERY_BUY = 0.00015 # 0.015% on Buy turnover
    STAMP_DUTY_INTRADAY_BUY = 0.00003 # 0.003% on Buy turnover

    GST_RATE = 0.18                  # 18% GST on (Brokerage + Exchange + SEBI)

    MTF_DAILY_INTEREST_RATE = 0.00049 # ~17.89% p.a. / 365 days (~0.049% per day)
    CDSL_DP_CHARGE_FLAT = 15.93       # ₹13.50 + 18% GST = ₹15.93 per scrip per sell day
    SLIPPAGE_PCT = 0.0003             # 0.03% (3 bps) realistic fill slippage

    @classmethod
    def calculate(
        cls,
        segment: str,
        buy_turnover: float,
        sell_turnover: float,
        funded_loan: float = 0.0,
        calendar_hold_days: int = 0,
        is_true_partial_split: bool = False,
        was_already_partially_booked: bool = False
    ) -> FrictionResult:
        """
        Calculates exact friction for a trade leg or round-trip exit.
        Matches `calculateZerodhaFriction_` from Code.gs verbatim.
        """
        seg = str(segment or "").upper()
        is_cnc = "CNC" in seg
        is_mtf = ("MTF" in seg or "SWING" in seg) and not is_cnc
        is_mis = ("MIS" in seg or "INTRADAY" in seg)

        total_turnover = buy_turnover + sell_turnover

        # 1. Brokerage
        if is_cnc:
            brk = 0.0
        else:
            buy_brk = min(cls.MAX_BROKERAGE_PER_ORDER, buy_turnover * cls.BROKERAGE_PCT) if buy_turnover > 0 else 0.0
            sell_brk = min(cls.MAX_BROKERAGE_PER_ORDER, sell_turnover * cls.BROKERAGE_PCT) if sell_turnover > 0 else 0.0
            brk = buy_brk + sell_brk

        # 2. STT / CTT
        if is_mis:
            stt = sell_turnover * cls.STT_INTRADAY_SELL_PCT
        else:
            stt = (buy_turnover * cls.STT_DELIVERY_PCT) + (sell_turnover * cls.STT_DELIVERY_PCT)

        # 3. NSE Exchange Fee & SEBI Fee
        nse = total_turnover * cls.NSE_EXCHANGE_FEE_PCT
        sebi = total_turnover * cls.SEBI_FEE_PCT

        # 4. State Stamp Duty (Buy Leg Only)
        if is_mis:
            stamp = buy_turnover * cls.STAMP_DUTY_INTRADAY_BUY
        else:
            stamp = buy_turnover * cls.STAMP_DUTY_DELIVERY_BUY

        # 5. GST (18% on Brokerage + NSE + SEBI)
        gst = (brk + nse + sebi) * cls.GST_RATE

        # 6. MTF Carrying Interest
        if is_mtf and funded_loan > 0 and calendar_hold_days > 0:
            mtf_int = funded_loan * cls.MTF_DAILY_INTEREST_RATE * calendar_hold_days
        else:
            mtf_int = 0.0

        # 7. CDSL DP Charges (₹15.93 per distinct sell day on delivery/MTF positions)
        dp = 0.0
        if not is_mis and sell_turnover > 0:
            if is_true_partial_split:
                dp = cls.CDSL_DP_CHARGE_FLAT
            elif was_already_partially_booked:
                dp = cls.CDSL_DP_CHARGE_FLAT if calendar_hold_days > 0 else 0.0
            else:
                dp = cls.CDSL_DP_CHARGE_FLAT

        # 8. Slippage
        slip = total_turnover * cls.SLIPPAGE_PCT

        total = round(brk + stt + nse + stamp + sebi + gst + mtf_int + dp + slip, 2)

        return FrictionResult(
            brk=round(brk, 2),
            stt=round(stt, 2),
            nse=round(nse, 2),
            stamp=round(stamp, 2),
            sebi=round(sebi, 2),
            gst=round(gst, 2),
            mtf_interest=round(mtf_int, 2),
            dp_charges=round(dp, 2),
            slippage=round(slip, 2),
            total=total
        )
