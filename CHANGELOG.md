# Detailed Changelog — `nse-quant-engine-sim`

Technical version history of the NSE quantitative swing and intraday simulation engine (`Code.gs`, `src/Code.js`, and `scripts/core/`), including bug post-mortems, regression fixes, and architectural invariants.

---

## Version Matrix (`v6.3` – `v19.0.12`)

| Version | Date | Focus / Summary |
| :--- | :--- | :--- |
| **v19.0.12** | 2026-12-08 | 3-Stage Swing Profit-Protect Ladder (`+1.25R` BE lock anchored to `INIT_SL_`, `T1` calibrated to `+1.75R`, `>= +1.0R` MFE EOD 20-EMA profit-protect exit), `PARTIAL_T1_BOOKED` same-tick `data[i][16]` + intra-bar `trailSlHit`, and automatic once-per-version header self-sync (`LAST_HEADER_SYNC_VER`). |
| **v19.0.11** | 2026-12-07 | Intra-bar `lastBarLow`/`lastBarHigh` SL/T1 exit check (`held >= 2m` or `>= 1d`, pessimistic SL fill), same-tick Section 5C→5D `data[i][16]` slot refill coherence, pure-`LONG_MTF` prompt/ingest enforcement under `PAUSE_MIS_ENGINE`, and zero-candidate Wave 4 LLM skip. |
| **v19.0.10** | 2026-11-26 | Direct `gemini-4-hydrogen` `generateContent` fast path, 503 model-wide failover, headless `inspectAllKeyQuotas`, portfolio-aware Event Veto, `MIN_QUANT_SCORE` (74), ₹5,000 cap, `^NSEMDCP50` dual-index wire. |
| **v19.0.9** | 2026-11-25 | Blocked `MTF -> MIS` downgrade when `PAUSE_MIS_ENGINE=true`; fixed sequential radar bucket numbering. |
| **v19.0.8** | 2026-11-25 | Excluded held `activeSwingSyms` and capped `activeMacroGroups` from Event Veto slots; enforced `MIN_QUANT_SCORE >= 74` across scanners and MOC fills; prioritized swing feeds when MIS is paused. |
| **v19.0.7** | 2026-11-23 | Eliminated 360s `nsearchives.nseindia.com` hangs with `timeoutSeconds: 6` + fallback cache (`"[]"` for 3600s); added explicit `timeoutSeconds` across all `UrlFetchApp` calls. |
| **v19.0.6** | 2026-11-23 | Added `WAVE_IN_FLIGHT_` mutex to stop overlapping 1-minute triggers; added deterministic 2s midday fast-seed when `PAUSE_MIS_ENGINE=true`; removed synchronous AI calls from `quickUpgradeAndDeployV11()`. |
| **v19.0.5** | 2026-11-22 | Fixed `candMacroGroup` `ReferenceError` in Section 5D; added strict `remCash < entryPx` sizing clamp; enforced case-insensitive `NO BAND` matching; purged legacy model IDs (`1.5`/`2.0`/`2.5`/`3.1`). |
| **v19.0.4** | 2026-11-22 | Fixed `fetchNseCircuitWhitelist_()` A–E truncation (switched to `Utilities.parseCsv()` + full `CacheService`); isolated 13:30 wave from `VETOED_ALL`; protected Stage-2 breakouts from climax auto-flip; enforced 100% CNC base sizing (`0.333` cap). |
| **v19.0.3** | 2026-11-22 | Preserved `LOW_WM_` across T1 partial exits; persisted `INIT_SL_` for accurate `MFE_R`/`MAE_R`; fetched live CMP for AI veto audit log; bounded CAS surge high/low evaluation. |
| **v19.0.2** | 2026-11-21 | Rescued `GFINANCE_DOM_RT` `rangePos = 0` via TradingView quotes; fixed fail-open `AI_VETO_APPROVED_` bug with explicit `"VETOED_ALL"`; guarded intraday T1 logic with `!isSwing`; extracted Python `scripts/core/` twin. |
| **v19.0 – v19.0.1** | 2026-11-21 | Shifted MOC entries and EOD exits to NSE CAS window (`15:03–15:14 IST`); added Dual-Index gate (`Nifty 50` + `Midcap 100`), True Net BE stop, uncapped 20/10-EMA exits, and `activeSwingSyms` `ReferenceError` fix. |
| **v18.3** | 2026-11-21 | Added Wave 4 retry guard (only marks `"DONE"` on confirmed success), MOC `LONG` + swing segment guard, legacy MEESHO date scope, NSE weekday holiday detector, MIS partial T1 `fundedLoan = 0` fix, and 100% CNC cap expansion when MIS paused. |
| **v18.2** | 2026-11-20 | Fixed `const totalActiveExp` reassignment `TypeError` in Section 5D, propagated `cand.dailyAtr`, preserved `ACTIVE_LIVE`/`PARTIAL_T1_BOOKED` swings in `prepareMondayCleanStart()`, fixed IEEE-754 fee-hurdle rounding (`1.999999999999995 < 2.0`). |
| **v18.1** | 2026-11-20 | Hotfixed 10 items: `dailyAtrPct` ref, `props` TDZ `ReferenceError`, `estMargin`, TradingView `High.1M` alignment, MOC Event Veto wiring, `PAUSE_MIS_ENGINE=true` toggle, Dashboard Row 9 guard. |
| **v18.0** | 2026-11-20 | Rebuilt around Stage-2 daily MTF/CNC swings, 1x CNC cash base, `range=1y` daily indicators, Nifty 50-EMA hysteresis, and frozen FinMem self-mutation. |
| **v17.0** | 2026-11-09 | Added 5-year multi-regime backtest calibration, `MIN_FEE_TO_REWARD_MULTIPLE = 4.2`, `MIN_MARKET_CAP_CR = 10000` for shorts, gap-and-go margin rescaling, and `STAGE_INIT_<tradeId>` watermark. |
| **v16.0** | 2026-11-08 | Fixed 5 execution bugs: post-staging watermarks (`STAGE_HIGH`/`STAGE_LOW`), rolling 5-bar burst slices, ATR-buffered 70% T1 shield, and variable wiring. |
| **v14.0 – v15.0** | 2026-11-06 – 11-07 | Added bidirectional `SHORT_MIS (5x)` engine, 16-row 4-bucket radar, WickBP chop gates, unconditional `>= 15:15 IST` MIS square-off, OFI/POC metrics, and `Evolutionary_Rulebook_Memory`. |
| **v13.0 – v13.1** | 2026-11-05 – 11-06 | Upgraded Yahoo fetch to `range=2d` (`PDH`, `PDL`, `prevVwap`, `orl15m`), replaced LLM price estimation with deterministic setup math, added 3-role AI committee, and fixed `CacheService` >100KB overflow. |
| **v10.0 – v12.3** | 2026-11-03 – 11-05 | Added `factoryResetMasterEngine()`, dual-tier quota counters, forward-pass deduplication, ABCD playbooks, self-healing 1m dispatcher, and JSON-only `thinkingConfig` fix. |
| **v9.1 – v9.5** | 2026-11-03 | Added `doGet`/`doPost` webhooks, T2 runner execution, anti-churn guard, 36h MIS loss cooldown, date serial healer (`46328`/`46329`), sleeve cap normalization, and 1m tape sniper. |
| **v6.3 – v6.8** | 2026-11-01 | Initial 5-tab ledger, `LockService` 1m loop (`LAST_BAR_<tradeId>`), `15:15 IST` MIS square-off, and Zerodha 2026 statutory friction engine. |

---

## Detailed Engineering Notes & Regression Post-Mortems

### Phase I: Foundation & Statutory Accounting (`v6.3` – `v6.8`)
- **Separation of Execution (`Code.gs`):** Apps Script acts as the sole execution engine under `LockService`, stamping `LAST_BAR_<tradeId> = YYYY-MM-DD:HHMM` so only newly closed 1-minute candles are evaluated.
- **Entry & Square-Off Guardrails:** Enforced `09:21 IST` minimum entry time (`09:45 IST` when opening gap > `2.5%`), `CANCELLED_GAP_EXCEEDED` protection, mandatory `15:15 IST` MIS auto-square-off (`CLOSED_MIS_315PM`), and `15:34 IST` post-market audit hook (`EOD_AUDIT_DONE_YYYY-MM-DD`).
- **Zerodha 2026 Friction Calibration:** Verified `0`-day MTF interest = `₹0`, `₹35.40` pledge + `₹15.93` CDSL DP charged once per distinct sell day without double-GST, and `50%` margin/loan reduction on partial Target 1 exits.

### Phase II: Webhooks, Runner Execution & Data Healing (`v9.1` – `v9.5`)
- **`v9.1`:** Replaced literal backticks in regexes with `\x60` to prevent markdown fence splitting; added `doGet(e)`/`doPost(e)` endpoints for the browser bridge (`src/tampermonkey_argon_bridge_v9.3.user.js`) and `Opportunity_Rotation_Matrix!M2` JSON dropzone.
- **`v9.2`:** Fixed `ReferenceError: ru is not defined` in `ingestArgonJsonPacket`; implemented `PARTIAL_T1_BOOKED` runner exits (`CLOSED_T2_FULL`, `CLOSED_TRAIL_SL`); added anti-churn guard on `EXIT_AT_CMP` (`belowVwap && currentR <= -0.35`) to stop sub-tick panic exits; added 36-hour MIS loser cooldown and `.35/.65` odd-decimal stop snapping (`snapToAntiHftDecimal_`).
- **`v9.4`:** Added `purgeFalseTradesAndReconcileSheet_` to clean impossible midday `CLOSED_MIS_315PM` rows and fake `dayHigh` bookings; normalized Google Sheets serial dates (`46328`/`46329`) to `yyyy-mm-dd`.
- **`v9.5`:** Capped sleeve allocations (`<= 65%` MTF / `<= 35%` MIS) via `reconcileAndNormalizePortfolioCaps_`; added `buildCandleTapeSummary_` (5m OHLCV structure + Volume POC) and `consultFlashTapeSniper_` for entry and T1 runner checks.

### Phase III–VI: Quotas, Deterministic Geometry & Short Sleeve (`v10.0` – `v15.0`)
- **`v10.5 -> v11.0` Regressions Fixed:** Prevented `ACTIVE_LIVE` share-quantity scaling (throttling only `PENDING_OPEN`), added `DD/MM/YYYY` regex parsing to avoid false 237-day interest calculations, and corrected MTF brokerage to `0.03%` (`0.0003`, ₹20 cap).
- **`v12.2 / v12.3`:** Resolved HTTP 400 conflict between `google_search` grounding and `thinkingConfig` + `responseMimeType: "application/json"`.
- **`v13.0 / v13.1`:** Following peak-chase losses (`LGEINDIA`), upgraded Yahoo fetch to `range=2d` (`PDH`, `PDL`, `prevVwap`, `orl15m`), replaced LLM price estimation with deterministic setup geometry, and fixed `CacheService` `>100KB` (`Argument too large`) crashes in `fetchBatch1MinCandles_`.
- **`v14.0`:** Added bidirectional `SHORT_MIS (5x)` (`Mcap >= ₹10,000 Cr`), 16-row 4-bucket radar, and `WickBP` chop gates.

### Phase VII–X: 5-Year Calibration & Swing-First Overhaul (`v16.0` – `v18.0`)
- **`v17.0` Multi-Regime Calibration:** Stress-tested 36 parameter combinations over 5 years of NSE data; found unrestricted intraday churn accumulated >₹2.2L in statutory charges on a ₹1L base. Added `MIN_FEE_TO_REWARD_MULTIPLE = 4.2`, gap-and-go quantity rescaling (`Math.floor((oldEntry * qty) / entryTrigger)`), and `STAGE_INIT_<tradeId>` watermarks so limit pullbacks aren't cancelled on entry-bar touches.
- **`v18.0` Swing-First Rebuild:** Shifted base allocation to daily Stage-2 CNC/MTF swings with `range=1y` daily indicators, Nifty 50-EMA hysteresis, and frozen FinMem auto-mutation.

### Phase XI: Hardening & Audit Remediations (`v18.1` – `v18.3`)
- **`v18.1`:** Restored `dailyAtrPct` reference in `buildDeterministicSetupCandidates_`; fixed TDZ `ReferenceError` on `props` in `executeAiTacticalCommander_`; fixed `estMargin` and TradingView `High.1M` alignment; introduced `PAUSE_MIS_ENGINE=true` mode.
- **`v18.2`:** Fixed `const totalActiveExp` reassignment `TypeError` in Section 5D MOC loop; propagated `cand.dailyAtr`; preserved `ACTIVE_LIVE` and `PARTIAL_T1_BOOKED` swings in `prepareMondayCleanStart()`; fixed IEEE-754 floating-point boundary (`1.999999999999995 < 2.0`) in fee-hurdle checks.
- **`v18.3`:**
  1. Wave 4 retry guard (`waveKey = "DONE"` only on confirmed success so transient 429/timeouts don't kill the 14:50 Event Veto).
  2. Section 5D MOC guard enforcing `cand.direction === "LONG"`, `isSwingSegment_(cand.segment)`, max 2 positions per `activeMacroGroups` sector, and deterministic Stage-2 fallback if AI is unreachable.
  3. Weekday NSE holiday detector (`MARKET_HOLIDAY_<date>`) when Nifty's latest bar lags past `09:22 IST`.
  4. Corrected MIS partial T1 `fundedLoan = 0` and expanded `maxMtfCap` to `100%` of cash equity when `PAUSE_MIS_ENGINE=true`.
  5. Enforced numeric formatting on `Hold_Days` (`#,##0`) and `Evolutionary_Rulebook_Memory!B6:C6` (`1.50`).

### Phase XII: CAS Alignment, Python Twin & Production Reliability (`v19.0` – `v19.0.10`)
- **`v19.0 / v19.0.1`:** Shifted MOC entries and EOD trailing exits to `15:03–15:14 IST` ahead of NSE's `15:15 IST` CAS freeze; added Dual-Index regime gate (`Nifty 50` + `Nifty Midcap 100` vs 50-EMAs), True Net BE stop, uncapped 20/10-EMA exits, and cured `activeSwingSyms` `ReferenceError`.
- **`v19.0.2 / v19.0.3`:** Fixed `GFINANCE_DOM_RT` `rangePos = 0` using TradingView intraday high/low; fixed fail-open `AI_VETO_APPROVED_` by writing explicit `"VETOED_ALL"`; guarded 5m intraday T1 chokes with `!isSwing`; added persistent `INIT_SL_` and preserved `LOW_WM_` for accurate `MFE_R`/`MAE_R`; built modular `scripts/core/` Python twin (`strategy.py`, `risk_governor.py`, `zerodha_friction.py`) with pytest suite.
- **`v19.0.4`:** Fixed alphabetical A–E truncation in `fetchNseCircuitWhitelist_()` caused by `ScriptProperties` 9KB limit and naive comma-splitting (switched to `Utilities.parseCsv()` + full ~2,200-symbol `CacheService` storage); stopped `DEEP_WAVE4_1330` from writing `VETOED_ALL`; protected Stage-2 breakouts (`+5%` to `+14%`) from climax auto-flip (`!isSwingScanItem`); enforced 100% CNC base sizing (`0.333` cap).
- **`v19.0.5`:** Fixed Section 5D `candMacroGroup` `ReferenceError`; added strict `remCash < entryPx -> qty: 0` guard; enforced case-insensitive `NO BAND` matching; purged legacy model IDs (`1.5`/`2.0`/`2.5`/`3.1`).
- **`v19.0.6 – v19.0.10`:**
  - Added `WAVE_IN_FLIGHT_` mutex and 2s deterministic matrix fast-seed when `PAUSE_MIS_ENGINE=true`.
  - Added `timeoutSeconds: 6` on `nsearchives.nseindia.com` (caching `"[]"` for 3600s on timeout) and explicit `timeoutSeconds` across all `UrlFetchApp` calls to eliminate 360s Apps Script tarpit hangs.
  - Prioritized direct `gemini-4-hydrogen` `generateContent` (low thinking, omitted `temperature` to avoid 400 errors, 503 model-wide fast failover) ahead of Interactions fallback.
  - Enforced `MIN_QUANT_SCORE >= 74`, raised `MAX_STOCK_PRICE` to `₹5,000`, wired `^NSEMDCP50` midcap closes, excluded held tickers/capped sectors from Event Veto slots, and blocked `MTF -> MIS` downgrade when `PAUSE_MIS_ENGINE=true`.
