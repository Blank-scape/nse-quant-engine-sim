"""
Exact Zerodha 2026 CNC & MTF Statutory Friction Schedule (v20.0.1).
Rules per spec:
- Single-counted slippage (5 bps per leg, inside ledger only — NEVER also padded on entry price).
- CNC (1x): Rs 0 brokerage, 0.10% STT (buy+sell, rounded to nearest rupee), 0.00307% NSE (incl. IPFT),
  0.0001% SEBI, 0.015% Stamp Duty (buy), 18% GST on (brk+nse+sebi), Rs 15.93 CDSL DP per ISIN per distinct sell day.
- MTF (4x): min(Rs 20, 0.3%) brokerage per order leg, Rs 17.70 pledge + Rs 17.70 unpledge per sell txn,
  0.04%/day interest on funded loan over CALENDAR days (0-day = Rs 0), plus statutory taxes above.
"""

from dataclasses import dataclass
from typing import Any, Dict, Optional


@dataclass
class FrictionBreakdown:
    brokerage: float
    stt: float
    nse_txn: float
    sebi: float
    stamp_duty: float
    gst: float
    dp_charges: float
    mtf_pledge_unpledge: float
    mtf_interest: float
    slippage: float
    total: float


class ZerodhaFrictionV20:
    def __init__(self, params: Optional[Dict[str, Any]] = None):
        f = (params or {}).get("friction", {}) if params and "friction" in params else (params or {})
        self.slippage_rate = float(f.get("slippage_bps_per_leg", 5.0)) / 10000.0
        self.cnc_brokerage = float(f.get("cnc_brokerage", 0.0))
        self.mtf_brk_pct = float(f.get("mtf_brokerage_pct", 0.003))
        self.mtf_brk_cap = float(f.get("mtf_brokerage_cap", 20.0))
        self.stt_pct = float(f.get("stt_delivery_pct", 0.0010))
        self.nse_pct = float(f.get("nse_txn_pct", 0.0000307))
        self.sebi_pct = float(f.get("sebi_pct", 0.0000010))
        self.stamp_buy_pct = float(f.get("stamp_duty_buy_pct", 0.00015))
        self.gst_pct = float(f.get("gst_pct", 0.18))
        self.dp_flat = float(f.get("cdsl_dp_flat", 15.93))
        self.mtf_pledge_flat = float(f.get("mtf_pledge_flat", 17.70))
        self.mtf_unpledge_flat = float(f.get("mtf_unpledge_flat", 17.70))
        self.mtf_daily_interest = float(f.get("mtf_daily_interest_pct", 0.0004))
        self.min_fee_reward_multiple = float(f.get("min_fee_reward_multiple", 4.2))

    def calculate(
        self,
        segment: str,
        buy_turnover: float,
        sell_turnover: float,
        funded_loan: float = 0.0,
        calendar_hold_days: int = 0,
        charge_dp: bool = True,
        charge_mtf_pledge: bool = True,
        charge_mtf_unpledge: bool = True,
    ) -> FrictionBreakdown:
        seg_up = str(segment or "CNC").upper()
        is_mtf = ("MTF" in seg_up) and ("CNC" not in seg_up)
        buy_t = max(0.0, float(buy_turnover))
        sell_t = max(0.0, float(sell_turnover))
        tot_t = buy_t + sell_t

        # 1. Brokerage
        if not is_mtf:
            brk = self.cnc_brokerage * ((1 if buy_t > 0 else 0) + (1 if sell_t > 0 else 0))
        else:
            b_leg = min(self.mtf_brk_cap, buy_t * self.mtf_brk_pct) if buy_t > 0 else 0.0
            s_leg = min(self.mtf_brk_cap, sell_t * self.mtf_brk_pct) if sell_t > 0 else 0.0
            brk = b_leg + s_leg

        # 2. STT (0.10% buy + sell, rounded to nearest rupee)
        stt = float(round((buy_t * self.stt_pct) + (sell_t * self.stt_pct)))

        # 3. NSE exchange + IPFT (0.00307%) & SEBI (0.0001%)
        nse = tot_t * self.nse_pct
        sebi = tot_t * self.sebi_pct

        # 4. Stamp duty on buy leg only (0.015%, rounded to nearest rupee per Indian stamp rules or exact? Keep exact/nearest-paisa)
        stamp = buy_t * self.stamp_buy_pct

        # 5. GST 18% on (brokerage + nse + sebi)
        gst = (brk + nse + sebi) * self.gst_pct

        # 6. CDSL DP charge per ISIN per distinct sell day
        dp = self.dp_flat if (sell_t > 0 and charge_dp) else 0.0

        # 7. MTF Pledge + Unpledge & Calendar-day Interest
        pledge_fees = 0.0
        mtf_int = 0.0
        if is_mtf:
            if buy_t > 0 and charge_mtf_pledge:
                pledge_fees += self.mtf_pledge_flat
            if sell_t > 0 and charge_mtf_unpledge:
                pledge_fees += self.mtf_unpledge_flat
            if funded_loan > 0 and calendar_hold_days > 0:
                mtf_int = funded_loan * self.mtf_daily_interest * int(calendar_hold_days)

        # 8. Single-counted slippage (5 bps per active leg)
        slip = tot_t * self.slippage_rate

        total = round(brk + stt + nse + sebi + stamp + gst + dp + pledge_fees + mtf_int + slip, 2)
        return FrictionBreakdown(
            brokerage=round(brk, 2),
            stt=round(stt, 2),
            nse_txn=round(nse, 2),
            sebi=round(sebi, 2),
            stamp_duty=round(stamp, 2),
            gst=round(gst, 2),
            dp_charges=round(dp, 2),
            mtf_pledge_unpledge=round(pledge_fees, 2),
            mtf_interest=round(mtf_int, 2),
            slippage=round(slip, 2),
            total=total,
        )

    def passes_fee_hurdle(
        self,
        segment: str,
        qty: int,
        entry_price: float,
        target1_price: float,
        funded_loan: float = 0.0,
        est_hold_calendar_days: int = 5,
    ) -> bool:
        if qty < 1 or entry_price <= 0:
            return False
        gross_t1_reward = qty * max(0.0, target1_price - entry_price)
        buy_t = qty * entry_price
        sell_t = qty * target1_price
        est_rt = self.calculate(
            segment=segment,
            buy_turnover=buy_t,
            sell_turnover=sell_t,
            funded_loan=funded_loan,
            calendar_hold_days=est_hold_calendar_days,
        ).total
        return gross_t1_reward + 1e-9 >= (self.min_fee_reward_multiple * est_rt)
