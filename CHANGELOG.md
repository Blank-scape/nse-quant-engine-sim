# Changelog — `nse-quant-engine-sim`

Summary of key releases across the Google Apps Script engine, statutory ledger, and Python core.

## Version Summary

| Version | Date | Summary |
| :--- | :--- | :--- |
| **v19.0.10** | 2026-11-26 | Direct `gemini-4-hydrogen` generateContent speed fix, 503 model-wide fast failover, portfolio-aware Event Veto, `MIN_QUANT_SCORE` (74) enforcement, ₹5,000 price cap, and headless quota inspection. |
| **v19.0.9** | 2026-11-25 | Blocked `MTF -> MIS` downgrade when `PAUSE_MIS_ENGINE=true` and fixed sequential radar bucket numbering. |
| **v19.0.7 – v19.0.8** | 2026-11-23 – 11-25 | Added 6s timeout + fallback cache for `nsearchives.nseindia.com`, explicit `timeoutSeconds` across all `UrlFetchApp` calls, wave mutex lock, and midday MIS bypass. |
| **v19.0.6** | 2026-11-23 | Eliminated 360s wave timeouts with in-flight wave mutex and direct model fallback. |
| **v19.0.5** | 2026-11-22 | Fixed Section 5D `candMacroGroup` `ReferenceError`, added strict `remCash < entryPx` sizing clamp, enforced case-insensitive `NO BAND` parsing, and removed legacy model IDs. |
| **v19.0.4** | 2026-11-22 | Switched whitelist ingestion to `Utilities.parseCsv()` + full `CacheService` storage (fixing truncation), isolated 13:30 wave from `VETOED_ALL`, protected Stage-2 swing breakouts from climax auto-flip, and enforced 100% CNC base sizing. |
| **v19.0.2 – v19.0.3** | 2026-11-21 | Preserved `LOW_WM_` across T1 partials, tracked persistent `INIT_SL_` for accurate `MFE_R`/`MAE_R`, added fail-open `VETOED_ALL` guard, added TradingView quote fallback for `GFINANCE_DOM_RT`, and modularized `scripts/core/`. |
| **v19.0 – v19.0.1** | 2026-11-21 | Aligned MOC entries and EOD exits to the NSE CAS window (`15:03–15:14 IST`), added Dual-Index gate (`Nifty 50` + `Midcap 100`), True Net Breakeven stop, and parabolic 20/10-EMA trailing exits. |
| **v18.0 – v18.3** | 2026-11-20 | Rebuilt around swing-first CNC/MTF execution with `1y` daily indicators, Nifty 50-EMA hysteresis, and expanded unit/integration test coverage. |
| **v16.0 – v17.0** | 2026-11-08 – 11-09 | Fixed post-staging watermarks and rolling 5-bar slices; added 5-year multi-regime simulation notebooks and 4.2x fee hurdle enforcement. |
| **v13.0 – v15.0** | 2026-11-05 – 11-07 | Upgraded 1-minute candle fetch to `range=2d`, replaced LLM price estimation with deterministic setup geometry, added 3-role AI committee, bidirectional 5x MIS short engine, OFI/POC metrics, and `Evolutionary_Rulebook_Memory`. |
| **v9.1 – v12.3** | 2026-11-03 – 11-05 | Added `doGet`/`doPost` webhooks for the Tampermonkey bridge, partial T1/T2 runner execution, anti-churn guards, dual-tier API quota counters, and self-healing 1-minute trigger dispatch. |
| **v6.3 – v6.8** | 2026-11-01 | Initial 5-tab Google Sheets ledger, `LockService` 1-minute loop, `15:15 IST` MIS square-off, and Zerodha 2026 statutory friction engine. |
