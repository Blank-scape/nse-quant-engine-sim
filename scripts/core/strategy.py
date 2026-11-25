"""
================================================================================
NSE PREDATOR STRATEGY & SETUP BUILDER ENGINE
Modular Stage-2 Minervini + VCP + Delivery Surge Quant Screener.
Directly implements:
- Circuit & Surveillance Whitelist Validation (EQ Series, 20% or No Band, zero ASM/GSM/ESM)
- Episodic Pivot Breakout (+5.0% to +14.0% with high volume)
- Sector Cluster Momentum Scoring (+15 pts bonus for >= 3 peer industry advance)
- Microstructure Setup Sizing & Target/Stop Level Generation
- Intraday Closing-Strength Validation (Resolves GFINANCE_DOM_RT high===low bug)
================================================================================
"""

from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional, Set, Tuple


@dataclass
class SetupCandidate:
    symbol: str
    series: str
    cmp: float
    open: float
    high: float
    low: float
    change_pct: float
    turnover_cr: float
    deliv_pct: float
    quant_score: int
    sector: str
    stop_loss: float
    target1: float
    target2: float
    reward_pct: float
    risk_pct: float
    win_prob: float
    catalyst: str
    segment: str = "MTF_SWING (4x)"
    direction: str = "LONG"


class PredatorStrategy:
    MIN_PRICE = 150.0
    MAX_PRICE = 5000.0
    MIN_ADV_TURNOVER_CR = 5.0
    MIN_DELIV_PCT = 35.0
    MIN_QUANT_SCORE = 70

    # NSE Sector Momentum Cluster Dictionary
    SECTOR_MAP = {
        "HAL": "DEFENCE", "BEL": "DEFENCE", "BHEL": "DEFENCE", "MAZDOCK": "DEFENCE", "COCHINSHIP": "DEFENCE", "BDL": "DEFENCE", "DATAPATTNS": "DEFENCE",
        "TRENT": "CONSUMPTION", "DMART": "CONSUMPTION", "VBL": "CONSUMPTION", "ZOMATO": "CONSUMPTION", "ABFRL": "CONSUMPTION", "DEVYANI": "CONSUMPTION",
        "DIXON": "EMS_TECH", "KAYNES": "EMS_TECH", "SYRMA": "EMS_TECH", "PGEL": "EMS_TECH", "AMBER": "EMS_TECH",
        "POLYCAB": "CAP_GOODS", "KEI": "CAP_GOODS", "HAVELLS": "CAP_GOODS", "VOLTAS": "CAP_GOODS", "BLUESTARCO": "CAP_GOODS", "CUMMINSIND": "CAP_GOODS",
        "PERSISTENT": "MIDCAP_IT", "COFORGE": "MIDCAP_IT", "MPHASIS": "MIDCAP_IT", "KPITTECH": "MIDCAP_IT", "LTTS": "MIDCAP_IT", "TATAELXSI": "MIDCAP_IT",
        "CHOLAFIN": "NBFC_FIN", "BAJFINANCE": "NBFC_FIN", "MUTHOOTFIN": "NBFC_FIN", "MANAPPURAM": "NBFC_FIN", "SHRIRAMFIN": "NBFC_FIN", "POONAWALLA": "NBFC_FIN",
        "MCX": "EXCHANGE_INFRA", "BSE": "EXCHANGE_INFRA", "CDSL": "EXCHANGE_INFRA", "CAMS": "EXCHANGE_INFRA", "KFINTECH": "EXCHANGE_INFRA",
        "PIIND": "AGRI_SPEC_CHEM", "DEEPAKNTR": "AGRI_SPEC_CHEM", "SRF": "AGRI_SPEC_CHEM", "AARTIIND": "AGRI_SPEC_CHEM", "NAVINFLUOR": "AGRI_SPEC_CHEM",
        "TORNTPHARM": "PHARMA_HEALTH", "LUPIN": "PHARMA_HEALTH", "AUROPHARMA": "PHARMA_HEALTH", "GLENMARK": "PHARMA_HEALTH", "MANKIND": "PHARMA_HEALTH", "ASTERDM": "PHARMA_HEALTH"
    }

    @classmethod
    def is_circuit_whitelisted(
        cls,
        symbol: str,
        series: str,
        band: str,
        remarks: str
    ) -> bool:
        """
        Validates NSE Equity Whitelist against sec_list.csv:
        - Series must be 'EQ'
        - Band must be '20', 'No Band', or empty (F&O / dynamic bands)
        - Must NOT be under surveillance (GSM, ESM, ASM)
        """
        srs = str(series or "").strip().upper()
        if srs != "EQ":
            return False

        bnd = str(band or "").strip()
        if bnd not in ("20", "No Band", ""):
            return False

        rem = str(remarks or "").strip().upper()
        if any(trap in rem for trap in ("GSM", "ESM", "ASM")):
            return False

        return True

    @classmethod
    def is_closing_strong(
        cls,
        cmp: float,
        open_px: float,
        high_px: float,
        low_px: float,
        vwap_px: Optional[float] = None
    ) -> Tuple[bool, float]:
        """
        Verifies closing strength for Market-On-Close (MOC) execution:
        - CMP must be >= open_px (green on the day)
        - CMP must be >= vwap_px (institutional accumulation above VWAP)
        - rangePos >= 0.75 (closing in top 25% of the day's high-low range)
        - Defends against GFINANCE_DOM_RT high===low bug: callers pass TradingView high/low if fallback detected.
        Returns (is_strong, range_pos).
        """
        day_range = max(0.05, high_px - low_px)
        range_pos = round((cmp - low_px) / day_range, 4)

        if cmp < open_px:
            return False, range_pos

        if vwap_px is not None and cmp < vwap_px:
            return False, range_pos

        if range_pos < 0.75:
            return False, range_pos

        return True, range_pos

    @classmethod
    def score_and_build_candidate(
        cls,
        record: Dict[str, Any],
        cluster_peer_count: int = 1,
        announcements: Optional[List[str]] = None
    ) -> Optional[SetupCandidate]:
        """
        Scores an individual Bhavcopy / scanner record and generates microstructure levels.
        """
        from .risk_governor import RiskGovernor

        sym = record["symbol"].upper()
        cmp = float(record["close"])
        chg_pct = float(record.get("change_pct", 0.0))
        deliv_pct = float(record.get("deliv_pct", 0.0))
        turnover_cr = float(record.get("turnover_cr", 0.0))
        open_px = float(record.get("open", cmp))
        high_px = float(record.get("high", cmp))
        low_px = float(record.get("low", cmp))

        # Basic eligibility
        if cmp < cls.MIN_PRICE or cmp > cls.MAX_PRICE:
            return None
        if turnover_cr < cls.MIN_ADV_TURNOVER_CR:
            return None
        if chg_pct < 0.5 or chg_pct > 17.0:
            return None
        if deliv_pct < cls.MIN_DELIV_PCT:
            return None

        sec = cls.SECTOR_MAP.get(sym, "GENERAL_MIDCAP")
        quant_score = 60
        catalyst_tags = []

        # 1. Delivery Surge Bonus
        if deliv_pct >= 60.0:
            quant_score += 15
            catalyst_tags.append(f"DELIVERY_SPIKE_{round(deliv_pct, 1)}%")
        elif deliv_pct >= 45.0:
            quant_score += 10
            catalyst_tags.append(f"HIGH_DELIV_{round(deliv_pct, 1)}%")

        # 2. Turnover Depth Bonus
        if turnover_cr >= 50.0:
            quant_score += 8
        elif turnover_cr >= 20.0:
            quant_score += 5

        # 3. Episodic Pivot Detection (+5.0% to +14.0% Day Breakout with High Volume)
        if 5.0 <= chg_pct <= 14.0:
            quant_score += 14
            catalyst_tags.append(f"EPISODIC_PIVOT_+{round(chg_pct, 2)}%")
        elif chg_pct >= 2.5:
            quant_score += 6
            catalyst_tags.append(f"STAGE2_BREAKOUT_+{round(chg_pct, 2)}%")

        # 4. Sector Cluster Momentum Bonus
        if sec != "GENERAL_MIDCAP" and cluster_peer_count >= 3:
            quant_score += 15
            catalyst_tags.append(f"SECTOR_CLUSTER_{sec}_({cluster_peer_count}_PEERS)")
        elif sec != "GENERAL_MIDCAP" and cluster_peer_count >= 2:
            quant_score += 6

        # 5. BSE Announcement Catalysts
        if announcements:
            for ann in announcements:
                ann_up = ann.upper()
                if any(w in ann_up for w in ("ORDER", "CONTRACT", "AWARD", "LETTER OF AWARD", "LOA")):
                    quant_score += 12
                    catalyst_tags.append("ORDER_WIN_CATALYST")
                    break
                elif any(w in ann_up for w in ("FINANCIAL RESULTS", "PAT", "PROFIT", "REVENUE", "QUARTERLY")):
                    quant_score += 8
                    catalyst_tags.append("EARNINGS_ANNOUNCEMENT")
                    break

        quant_score = min(98, quant_score)
        if quant_score < cls.MIN_QUANT_SCORE:
            return None

        # Microstructure Levels:
        daily_atr = float(record.get("atr_daily", round(cmp * 0.032, 2)))
        stop_loss, target1, target2, stop_pct = RiskGovernor.compute_swing_stop_and_targets(
            entry_price=cmp,
            daily_atr=daily_atr,
            direction="LONG"
        )
        reward_pct = round(((target1 - cmp) / cmp) * 100.0, 2)
        risk_pct = round(stop_pct * 100.0, 2)
        win_prob = round(0.65 + (quant_score - 70) * 0.0025, 4)
        catalyst = " ".join([f"[{t}]" for t in catalyst_tags]) or "[STAGE2_DAILY_SWING]"

        return SetupCandidate(
            symbol=sym,
            series="EQ",
            cmp=cmp,
            open=open_px,
            high=high_px,
            low=low_px,
            change_pct=chg_pct,
            turnover_cr=turnover_cr,
            deliv_pct=deliv_pct,
            quant_score=quant_score,
            sector=sec,
            stop_loss=stop_loss,
            target1=target1,
            target2=target2,
            reward_pct=reward_pct,
            risk_pct=risk_pct,
            win_prob=win_prob,
            catalyst=catalyst,
            segment="MTF_SWING (4x)",
            direction="LONG"
        )
