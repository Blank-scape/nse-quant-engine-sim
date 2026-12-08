# Architecture Reference — `nse-quant-engine-sim`

Technical reference for the Google Apps Script execution engine (`Code.gs`), JavaScript mirror (`src/Code.js`), and Python core (`scripts/core/`).

---

## 1. Execution & Parity Model

The repository maintains **parity between Google Apps Script and Python**:

| Component | Path | Purpose |
| :--- | :--- | :--- |
| Apps Script Master | `Code.gs`, `src/Code.gs` | Cloud execution inside Google Sheets (1-min trigger + wave handlers + `doGet`/`doPost`) |
| Node.js Runtime Mirror | `src/Code.js` | Identical copy of `Code.gs` executed under `vm`/Node for the 26-suite integration harness |
| Python Strategy Core | `scripts/core/strategy.py` | `PredatorStrategy`: Stage-2 trend, VCP, delivery surge, episodic pivots, sector clustering |
| Python Risk Core | `scripts/core/risk_governor.py` | `RiskGovernor`: CAS windows, sizing, True Net BE, stagnation & parabolic exits, MFE/MAE |
| Python Friction Core | `scripts/core/zerodha_friction.py` | `ZerodhaFriction`: CNC / MTF / MIS statutory taxes, CDSL DP, MTF interest, slippage |
| EOD Screener | `scripts/nse_predator_eod.py` | Downloads NSE Bhavcopy, UDiFF ISINs, MTO delivery, `sec_list.csv`, and index closes |

**Mirror Invariant:** `Code.gs`, `src/Code.gs`, and `src/Code.js` must remain byte-for-byte identical before running syntax checks (`node -c src/Code.js`), integration tests (`node test/verify_v19_0_sovereign_predator.js`), or Apps Script deployments.

---

## 2. Google Sheets 5-Tab Contract

1. **`Portfolio_Dashboard`** — Capital, realized/unrealized P&L, statutory friction breakdown (rows 15–21), sleeve caps (`Sleeve A` 75% Swing CNC/MTF, `Sleeve B` 25% MIS), Dual-Index regime state (`M5`), and AI call telemetry (rows 23+).
2. **`Active_Trade_Tickets`** — Open and staged positions (`PENDING_OPEN`, `ACTIVE_LIVE`, `PARTIAL_T1_BOOKED`) with `Ref_Close`, `Entry_Trigger`, `Stop_Loss`, `Target_1`, `Target_2`, `Funded_Loan`, and `Net_Unrealized_MTM`.
3. **`Audited_Ledger_and_Friction`** — Closed trades with exact per-leg statutory breakdown (`Brokerage_DP_Pledge`, `STT_CTT`, `Exchange_Stamp_SEBI`, `GST_18Pct`, `MTF_Interest`, `Slippage_Cost`, `Total_Friction`, `Net_PnL`, `Net_ROI`).
4. **`Opportunity_Rotation_Matrix`** — 16-row, 4-bucket candidate radar plus `M2` dropzone for external JSON webhook/manual ingestion.
5. **`Evolutionary_Rulebook_Memory`** — Bounded parameter table (`ATR_Stop_Multiplier`, `Max_Chase_MIS_Pct`, `Min_Relative_Volume`, `Stagnation_Cut_Days`).

---

## 3. Core Trading & Risk Invariants

### A. Market Session & NSE CAS Timing (`Asia/Kolkata`)
- **Wave 4 AI Event Veto:** `14:40–14:58 IST` (`RiskGovernor.WAVE4_START_HHMM` / `WAVE4_END_HHMM`).
  - Only the `EVENT_VETO` wave may write `"VETOED_ALL"`; midday waves (`13:30`) cannot overwrite or clear an active veto.
- **Pre-CAS Execution Window:** `15:03–15:14 IST` (`RiskGovernor.CAS_START_HHMM` / `CAS_END_HHMM`).
  - Section 5D MOC entries and Section 5C EOD trailing/stagnation exits execute inside this window, completing before the `15:15 IST` NSE continuous-trading halt and `15:15–15:20 IST` freeze.
- **MIS Square-Off:** Unconditional square-off at `>= 15:15 IST` when `PAUSE_MIS_ENGINE=false`.

### B. Dual-Index Regime Gate
- Evaluates `Nifty 50` (`^NSEI`) and `Nifty Midcap 100` (`^NSEMDCP50`) against their respective 50-day EMAs on both fresh fetches and cache hits.
- When both indices breach their 50-EMAs, `NIFTY_REGIME_STATE` switches to `CASH_SHIELD_ACTIVE`, blocking new swing entries.

### C. Whitelist & Screening Filters
- **NSE Circuit & Surveillance Whitelist (`sec_list.csv`):** Parsed via `Utilities.parseCsv()` (handles quoted company names) and stored in `CacheService` (never `ScriptProperties`, which truncates at ~9 KB). Accepts `EQ` series with `20%` or case-insensitive `NO BAND`; rejects `GSM`/`ESM`/`ASM` and `2%`/`5%`/`10%` non-F&O bands.
- **Universe Tiers:** Standalone TradingView scans require `Mcap >= ₹5,000 Cr` and `ADV >= ₹20 Cr`; whitelisted/seed names unlock `Mcap >= ₹1,500 Cr` and `ADV >= ₹5.0 Cr`, capped at `MAX_STOCK_PRICE = ₹5,000`, `MIN_QUANT_SCORE = 74`.
- **Episodic Pivots:** `+5.0%` to `+14.0%` breakouts with volume surge; protected from climax auto-flip via `!isSwingScanItem`.
- **Sector Clustering:** `+15` score bonus when `>= 3` industry peers advance; `MAX_PER_SECTOR_GROUP = 2` open positions per macro sector group.

### D. Position Sizing, Stops & Exit Rules
- **Base Capital Mode:** `100%` CNC Cash Delivery across up to `3` slots (`MAX_SLOT_EXPOSURE_PCT = 0.333`, `MAX_PORTFOLIO_RISK_PER_TRADE = 0.0175`), incurring `₹0` MTF loan/interest.
- **Cash Clamp:** If `activeExp < equity` but `remCash < entryPx`, sizing returns `qty: 0`.
- **Stop Clamping:** Swing stops are clamped between `3.50%` and `7.00%` (`MTF_MIN_STOP_PCT` / `MTF_MAX_STOP_PCT`). `INIT_SL_` is persisted in `ScriptProperties` so `MFE_R` and `MAE_R` remain anchored to initial risk after trailing.
- **Target 1 (`+1.75R`) & 3-Stage Profit-Protect Ladder (`v19.0.12`):** At `+1.25R` MFE (`calendarHoldDays >= 1`, anchored to immutable `INIT_SL_`), ratchets stop to True Net Breakeven; books `35%` partial profit at `T1 = +1.75R` (remaining `65%` trails Daily `20-EMA` / parabolic `10-EMA` + `2.0x ATR` Chandelier).
- **Stagnation & Profit-Protect Exits (`ACTIVE_LIVE` only, never `PARTIAL_T1_BOOKED`):** Day 2 `20-EMA` break exits when `R <= -0.35` (`CLOSED_SWING_STAGNATION_EMA20`) OR when trade peaked `>= +1.00R` MFE (`CLOSED_SWING_20EMA_PROFIT_PROTECT`); Day 7 stale capital recycle if `R < +0.50`.

### E. Zerodha 2026 Statutory Friction Schedule
- **Brokerage:** `₹0` (CNC delivery); `min(₹20, 0.03%)` per leg (MTF / MIS).
- **STT:** `0.10%` on buy + sell (CNC / MTF); `0.025%` on sell only (MIS).
- **Exchange / SEBI / Stamp / GST:** NSE turnover `0.00297%` (code) / `0.00307%` (incl. IPFT where updated), SEBI `0.0001%`, Stamp Duty `0.015%` buy (delivery) / `0.003%` buy (MIS), GST `18%` on `(Brokerage + NSE + SEBI)`.
- **DP & MTF Interest:** CDSL DP `₹15.93` per scrip per distinct sell day; MTF daily interest `0.049%` on funded loan (`₹0` on 0-day holds); slippage `0.03%`.
- **Fee Hurdle:** `MIN_FEE_TO_REWARD_MULTIPLE = 4.2` (rejects setups whose T1 gross reward is `< 4.2x` round-trip friction).

---

## 4. AI Model Routing & Timeout Safeguards

- **Active Allowlist:**
  - Tier 0: `gemini-4-hydrogen` (direct `generateContent` with low thinking and omitted `temperature`, followed by Interactions fallback with 15-min skip cache on failure).
  - Tier 1: `gemini-3.8-flash`, `gemini-3.6-flash`.
  - Tier 2: `gemini-3.5-flash-lite`.
- **Execution Guards:** `WAVE_IN_FLIGHT_` mutex prevents overlapping 1-minute triggers; explicit `timeoutSeconds` (`6s` NSE archives, `8s` market feeds, `25s` AI calls) prevents 360s Apps Script runtime lockouts; 503 responses trigger immediate model-wide failover.

---

## 5. Verification Suites

- **JS Syntax Check:** `node -c src/Code.js`
- **JS Integration Suite (28 Tests):** `node test/verify_v19_0_sovereign_predator.js`
- **Python Unit Suite (17 Tests):** `pytest -v tests`
