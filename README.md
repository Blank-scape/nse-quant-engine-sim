# NSE Quant Engine Sim

Quantitative equity trading simulation and statutory friction accounting engine for Indian NSE equities, built with **Google Apps Script + Google Sheets**, a **Python core/backtesting twin**, and an optional **Tampermonkey browser bridge**.

**Starting Base Capital:** ₹1,00,000.00 | **Allocation:** 100% CNC Cash Delivery Base (3 slots) + Realized-Profit MTF Pyramiding & 5x MIS Intraday Sleeve

---

## Architecture Overview

The repository pairs a cloud-hosted Google Apps Script execution engine with a matching Python research and backtesting core:

1. **Deterministic Screening & NSE Archives Pipeline**
   - Ingests NSE `sec_list.csv` whitelists (`EQ` series, `20%` or `No Band`, excluding `GSM`/`ESM`/`ASM` surveillance stocks) via `Utilities.parseCsv()` and full `CacheService` storage.
   - Screens Stage-2 trend setups, Volume Contraction Patterns (VCP), delivery surges, episodic pivots (`+5%` to `+14%`), and industry peer clusters.
2. **Dual-Index Regime Gate**
   - Tracks `Nifty 50` and `Nifty Midcap 100` against their 50-day EMAs; shifts to `CASH_SHIELD_ACTIVE` when both break below trend.
3. **Position Sizing, CAS Timing & Trailing Exits**
   - Base swing allocation runs 3 equal slots (`33.3%` each) in `100%` CNC cash delivery; MTF leverage is unlocked only for additive pyramiding on realized gains.
   - Aligns market-on-close entries and EOD trailing exits to `15:03–15:14 IST`, avoiding the `15:15 IST` NSE Closing Auction Session (CAS) continuous-trading halt.
   - Target 1 (`+2.5R`) books `35%` partial profit and moves the stop to true net breakeven; remaining runners trail the `20-EMA` / `10-EMA` with time-based stagnation exits.
4. **Zerodha 2026 Statutory Friction Engine**
   - Models brokerage, STT, NSE transaction charges, SEBI fees, stamp duty, `18%` GST, CDSL DP charges (`₹15.93` per distinct sell day), pledge fees, MTF daily interest, and execution slippage, plus `INIT_SL_` tracking for `MFE_R` / `MAE_R`.
5. **AI Catalyst Filter & Model Router**
   - Runs a `14:40–14:58 IST` pre-close event veto (`"VETOED_ALL"` fail-closed guard) with multi-key rotation across Gemini models (`gemini-4-hydrogen`, `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-3.5-flash-lite`).
6. **Python Core Twin & Simulations (`scripts/core/`, `simulations/`)**
   - `strategy.py`, `risk_governor.py`, and `zerodha_friction.py` mirror the Apps Script rules for EOD screening (`scripts/nse_predator_eod.py`) and multi-year Colab/local backtests.

---

## Repository Layout

```text
nse-quant-engine-sim/
├── Code.gs                                   # Primary Google Apps Script engine
├── appsscript.json                           # Apps Script manifest
├── .clasp.example.json                       # Example clasp binding (copy to .clasp.json)
├── src/
│   ├── Code.gs                               # Synchronized Apps Script source
│   ├── Code.js                               # Node.js-compatible runtime mirror
│   ├── appsscript.json
│   └── tampermonkey_argon_bridge_v9.3.user.js # Optional web-app webhook bridge
├── scripts/
│   ├── core/
│   │   ├── strategy.py                       # Stage-2, VCP, delivery surge & pivot filters
│   │   ├── risk_governor.py                  # Sizing, CAS windows, stagnation & trailing stops
│   │   └── zerodha_friction.py               # CNC / MTF / MIS statutory cost model
│   └── nse_predator_eod.py                   # EOD Bhavcopy & MTO screening script
├── test/
│   └── verify_v19_0_sovereign_predator.js    # 26-suite Node.js verification harness
├── tests/
│   ├── test_risk_governor.py
│   ├── test_strategy.py
│   └── test_zerodha_friction.py
├── simulations/                              # Colab notebooks, trade logs & tearsheets
├── ARCHITECTURE.md                           # Detailed architecture, timing, sizing & friction spec
└── CHANGELOG.md                              # Version-by-version engineering history & bug post-mortems
```

---

## Verification

### JavaScript Integration Suite (26 Suites)

```bash
node -c src/Code.js
node test/verify_v19_0_sovereign_predator.js
```

### Python Core Suite (17 Tests)

```bash
pytest -v
```

---

## Setup

1. Create a Google Sheet and bind a Google Apps Script project (optionally copy `.clasp.example.json` to `.clasp.json` and insert your `scriptId`).
2. Copy `Code.gs` and `appsscript.json` into the Apps Script project and run `setupOrUpgradeV11MasterEngine` (or `quickUpgradeAndDeployV11`).
3. Set `GEMINI_API_KEYS` in Script Properties if using the AI event veto / catalyst screening waves.
4. For the Python EOD screener (`scripts/nse_predator_eod.py`), pass `--sheet-id <YOUR_SHEET_ID>` or set `NSE_SHEET_ID` in your environment.
