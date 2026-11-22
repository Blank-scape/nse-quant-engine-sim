# NSE Quant Engine Sim (`NSE_1L_Aggressive_Trading_Master_Ledger_Nov2026`)

**Current Production Version:** `v19.0.5 CONSENSUS SOVEREIGN SMALL-CAP PREDATOR`  
*(Stage-2 Minervini Swings + 100% CNC Cash Delivery Base (3 Slots) + Realized-Cash MTF Pyramiding + 15:03–15:14 IST Pre-CAS Execution + NSE Archives Pipeline + Dual-Index Gate + Purged Model Rotator + Zerodha 2026 Statutory Friction Engine)*  
**Starting Base Capital:** INR 1,00,000.00 | **Blended Buying Power:** 1.0x (100% CNC Cash) to 2.0x (MTF on Realized Profit)  
**Master Ledger Sheet:** [NSE_1L_Aggressive_Trading_Master_Ledger_Nov2026](https://docs.google.com/spreadsheets/d/<GOOGLE_SHEET_ID>) (5 Synchronized Tabs)  
**Google Apps Script Target File ID:** `<DRIVE_FILE_ID>` (`Code.gs`)  
**GitHub Repository:** [Blank-scape/nse-quant-engine-sim](https://github.com/Blank-scape/nse-quant-engine-sim.git) (`main` branch)

---

## 1. System Architecture & Separation of Powers

The engine operates as a cloud-autonomous institutional trading and statutory accounting terminal on the National Stock Exchange of India (NSE), divided into five synchronized layers:

```
+---------------------------------------------------------------------------------------------------+
|                        LAYER 1: DETERMINISTIC SCANNER & NSE ARCHIVES PIPELINE                     |
|  - NSE Archives sec_list.csv Whitelist: EQ Series, Band 20 / No Band, Zero GSM/ESM/ASM           |
|  - TV Scanner: >= 5,000 Cr & >= 20 Cr ADV (Unlocked to >= 1,500 Cr for Whitelisted Stocks)       |
|  - Real-Time Fallback Rescue: TV intraday high/low rescues GFINANCE_DOM_RT rangePos = 0 trap      |
+---------------------------------------------------------------------------------------------------+
                                                  |
                                                  v
+---------------------------------------------------------------------------------------------------+
|                        LAYER 2: FRONTIER AI ROTATOR & WAVE 4 EVENT VETO                          |
|  - Tier 0 Frontier Reasoning: Gemini 4 Hydrogen (with Gemini 4 Argon fallback via Interactions)  |
|  - Tier 1 Full Flash: Gemini 3.8 Flash, Gemini 3.6 Flash (19 RPD per key)                         |
|  - Tier 2 Parachute: Gemini 3.5 Flash Lite (5,000 RPD)                                            |
|  - 14:40-14:58 IST Wave 4 AI Event Veto: Sets "VETOED_ALL" on high-risk catalysts                 |
+---------------------------------------------------------------------------------------------------+
                                                  |
                                                  v
+---------------------------------------------------------------------------------------------------+
|                        LAYER 3: SIZING, CAS TIMING & HYBRID UNCAPPED EXITS                        |
|  - Single-Mode 100% CNC Base Sizing: 3 slots of 33.3% (₹33,300) with zero MTF debt                |
|  - Sizing Guard: Rejects trades when remaining cash < entry price (no cash over-spending)         |
|  - NSE Closing Auction Session (CAS) Timing: MOC entries & EOD exits strictly at 15:03-15:14 IST  |
|  - Target 1 (+2.5R): Books 35% partial profit, ratchets Stop to True Net Breakeven (entry+fee)    |
|  - Uncapped Parabolic Trailing: 65% runner trails Daily 20-EMA; tightens to 10-EMA if extended    |
|  - Systematic Stagnation: Day 2 EMA20 break (R <= -0.35) & Day 7 capital recycling (R < +0.50)   |
+---------------------------------------------------------------------------------------------------+
                                                  |
                                                  v
+---------------------------------------------------------------------------------------------------+
|                        LAYER 4: STATUTORY FRICTION & AUDIT TELEMETRY                              |
|  - Zerodha 2026 Schedule: STT 0.1% buy+sell, ₹20 brokerage cap, CDSL DP ₹15.93 per distinct day  |
|  - Persistent INIT_SL_ Tracking: Immutable initial risk unit R for exact MFE_R and MAE_R          |
|  - Real CMP AI Veto Audit Log: Records actual live CMPs to evaluate AI veto net alpha             |
+---------------------------------------------------------------------------------------------------+
                                                  |
                                                  v
+---------------------------------------------------------------------------------------------------+
|                        LAYER 5: MODULAR PYTHON DIGITAL TWIN (scripts/core/)                       |
|  - Identical logic shared across GitHub Actions crons, CLI, and Google Colab 2019-2026 backtest   |
|  - strategy.py (Minervini Stage 2, VCP, Episodic Pivots, Sector Clustering)                       |
|  - risk_governor.py (Volatility Parity Sizing, True Net BE, Stagnation, Parabolic Exits)          |
|  - zerodha_friction.py (Complete statutory calculator across CNC, MTF, and MIS)                   |
+---------------------------------------------------------------------------------------------------+
```

---

## 2. Key Mathematical & Operational Specifications

### A. Position Sizing & Zero-MTF Base
- **Base Mode:** 100% CNC Cash Delivery. `MAX_SLOT_EXPOSURE_PCT = 0.333` (₹33,300 per slot).
- **MTF Unlocking:** 4x MTF is strictly reserved for margin expansion and pyramiding **after** booking partial profit at Target 1 (+2.5R), freeing hard cash into the ledger.
- **Cash Deficit Guard:** If `activeExp < equity` but `remCash < entryPx`, the sizing engine strictly returns `qty: 0` without overspending cash.

### B. NSE Closing Auction Session (CAS) Window Alignment
- Following NSE's August 2026 regulatory overhaul, continuous trading for Category I (F&O) stocks stops at **15:15 IST**, followed by a **15:15–15:20 order freeze** and a 15:20–15:30 closing auction.
- **Engine Execution Window:** All MOC fills (Section 5D) and EOD 20-EMA / 10-EMA trailing exits (Section 5C) execute strictly at **`15:03–15:14 IST`**, entirely avoiding the 15:15 IST CAS freeze.
- **AI Event Veto Window:** Wave 4 runs at **`14:40–14:58 IST`**. If all candidates are vetoed, it sets `"VETOED_ALL"`, which cleanly suppresses MOC fills.

### C. Whitelist & Circuit Band Protection
- Live NSE `sec_list.csv` is parsed with `Utilities.parseCsv()` and cached (~26 KB) in `CacheService` without slicing.
- **Gating Rule:** Stocks must have Series `EQ`, price band `20` or `No Band` (case-insensitive), and zero `GSM`, `ESM`, or `ASM` surveillance tags.
- Standalone TradingView scans enforce $\ge \text{₹}5,000\text{ Cr}$ Mcap and $\ge \text{₹}20\text{ Cr}$ ADV. Only whitelisted/seed stocks unlock the $\ge \text{₹}1,500\text{ Cr}$ and $\ge \text{₹}5.0\text{ Cr}$ Tier.

### D. Purged Active AI Model Rotator
All deprecated models have been removed from the engine. The active rotation cascade:
1. **Tier 0 (Frontier Reasoning):** `gemini-4-hydrogen` (with `gemini-4-argon` fallback via Antigravity Interactions API).
2. **Tier 1 (Full Flash):** `gemini-3.8-flash`, `gemini-3.6-flash` (19 RPD per key).
3. **Tier 2 (Flash Lite):** `gemini-3.5-flash-lite` (5,000 RPD parachute).

---

## 3. Directory Layout

```
nse-quant-engine-sim/
├── Code.gs                               # Production Master Apps Script (Unified 5,200+ lines)
├── src/
│   ├── Code.gs                           # Core deployment script mirror
│   └── Code.js                           # JavaScript runtime mirror
├── versions/
│   ├── v16.0_omni_sovereign_apex.gs      # v16.0 release snapshot
│   ├── v17.0_omni_institutional_accelerated.gs # v17.0 release snapshot
│   ├── v18.0_swing_first_sovereign.gs    # v18.0 release snapshot
│   ├── v18.1_swing_first_sovereign.gs    # v18.1 release snapshot
│   ├── v18.2_swing_first_sovereign.gs    # v18.2 release snapshot
│   ├── v18.3_swing_first_sovereign.js    # v18.3 release snapshot
│   ├── v19.0_sovereign_smallcap_predator.js # v19.0 release snapshot
│   ├── v19.0.5_sovereign_smallcap_predator.gs # v19.0.5 Apps Script snapshot
│   └── v19.0.5_sovereign_smallcap_predator.js # v19.0.5 JS snapshot
├── scripts/
│   ├── core/                             # Modular Python Layer 1 Engine
│   │   ├── __init__.py                   # Package exports
│   │   ├── strategy.py                   # Stage-2, VCP, Delivery Surge, Episodic Pivots
│   │   ├── risk_governor.py              # Volatility Parity, CAS timing, Trailing, Sizing
│   │   └── zerodha_friction.py           # 2026 Statutory Friction Model
│   └── nse_predator_eod.py               # EOD Bhavcopy & Delivery MTO Matrix generator
├── test/
│   └── verify_v19_0_sovereign_predator.js # Comprehensive 22-test JavaScript integration suite
├── tests/                                # Automated Python Pytest Suite (15 tests)
│   ├── test_strategy.py                  # Unit tests for PredatorStrategy
│   ├── test_risk_governor.py             # Unit tests for RiskGovernor & sizing
│   └── test_zerodha_friction.py          # Unit tests for Zerodha statutory friction
├── simulations/
│   ├── NSE_Institutional_Quant_Simulation.ipynb    # V1 vs V2 1-Year Multi-Engine Notebook
│   ├── NSE_Institutional_Quant_Simulation_v3.ipynb # V3 5-Year Multi-Regime Stress Test Notebook
│   ├── nse_v2_accelerated_trades.csv               # 711 Verified Trade Records
│   └── nse_v3_multi_regime_trades.csv              # 3,758 Verified Trade Records
├── CHANGELOG.md                          # Exhaustive version history & architectural audit
└── README.md                             # Engine architecture & execution specification
```

---

## 4. Verification & Testing

Both the JavaScript integration test suite and Python unit test suites run in CI/local environments:

### JavaScript Integration Suite (22 Tests)
```bash
node test/verify_v19_0_sovereign_predator.js
```
*Validates CAS timings (15:03–15:14), whitelist A–Z parsing, True Net Breakeven stop, 7% stop clamps, Dual-Index regime gate, Episodic Pivots (+5% to +14%), uncapped trailing exits, systematic stagnation, CDSL DP fees, GFinance DOM rescue, VETOED_ALL fail-open guard, !isSwing choke defense, persistent INIT_SL_ telemetry, 13:30 wave isolation, climax flip defense, 100% CNC base sizing, Section 5D MOC fill write path, remCash < entryPx clamp, model rotator whitelist, and case-insensitive band whitelisting.*

### Python Pytest Suite (15 Tests)
```bash
pytest -v
```
*Validates Stage-2 filters, circuit whitelisting, Episodic Pivot scoring, sector cluster bonus, closing strength, CAS/Wave 4 window verification, swing stop clamps, True Net BE stop calculation, systematic stagnation, MFE/MAE computation, bounded volatility parity sizing, remCash < entryPx rejection, CNC zero brokerage, MTF interest & friction, MIS lower STT, and distinct sell day DP splits.*

---

## 5. Deployment Guide for Monday Morning (08:30 IST)

1. Open [Google Apps Script Editor](https://script.google.com/).
2. Copy the entire contents of [`Code.gs`](file:///<LOCAL_REPO_PATH>) (or download from [Google Drive](https://drive.google.com/file/d/<DRIVE_FILE_ID>/view?usp=drivesdk)).
3. Paste into the editor, replacing existing code, and save (`Ctrl+S`).
4. Select **`quickUpgradeAndDeployV11`** (or `2. Quick Upgrade`) from the run function dropdown and click **Run**.
5. **Autonomous Daily Schedule:**
   - **08:30–09:00 IST:** Macro regime & Dual-Index gate evaluation (`Portfolio_Dashboard!M5`).
   - **14:40–14:58 IST:** Wave 4 AI Event Veto run.
   - **15:03–15:14 IST:** MOC fills and EOD trailing exits cleanly executed before the 15:15 IST continuous trading halt.
