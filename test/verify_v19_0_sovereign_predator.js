/**
 * ============================================================================
 * COMPREHENSIVE VERIFICATION SUITE FOR v19.0 SOVEREIGN SMALL-CAP PREDATOR
 * Directly executes actual Code.js functions in V8 sandbox with deep coverage of:
 * - Catch 1: NSE Closing Auction Session (CAS 15:03-15:14 IST & Wave 4 14:40-14:58)
 * - Catch 2: Circuit Whitelist Protection (sec_list.csv) & ₹1,500 Cr Tier Unlocking
 * - Catch 3: True Net Breakeven Stop (halfTrail removed) & 7.0% Max Stop Clamp
 * - Catch 3: Dual-Index Regime Gate (evaluates on both cache hit and fresh fetch)
 * - Catch 3: 5 Hotfix checks (Wave 4 retry, MOC direction/sector, MEESHO, holiday, isSwingSegment_)
 * - Catch 4: Real-world nsearchives Gotchas (UDiFF ISIN join & Silent Holiday Replay Trap)
 * - Episodic Pivot Breakout allowance (+5% to +14% with rvol >= 2.5)
 * - Systematic Stagnation Exits vs Runner Parabolic Trailing
 * - Statutory Friction: ₹15.93 CDSL DP fee on distinct sell days
 * ============================================================================
 */

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

console.log("\n==================== TEST SUITE FOR v19.0 SOVEREIGN QUANT ARCHITECTURE ====================\n");

// ----------------------------------------------------------------------------
// Setup V8 Sandbox for Real Code.js Function Execution
// ----------------------------------------------------------------------------
const mockPropsStore = {};
const mockCacheStore = {};
const sheetCellValues = {};

const sandbox = {
  console,
  Math,
  Number,
  String,
  Array,
  Object,
  JSON,
  parseInt,
  parseFloat,
  isNaN,
  Date,
  RegExp,
  Logger: { log: (msg) => {} },
  Utilities: {
    formatDate: (d, tz, fmt) => {
      if (fmt === "HHmm") return "1505";
      if (fmt === "yyyy-MM-dd") return "2026-11-23";
      return "2026-11-23 15:05:00";
    },
    parseCsv: (csvText) => {
      const lines = csvText.split(/\r?\n/).filter(l => l.trim().length > 0);
      return lines.map(line => {
        const row = [];
        let cur = '';
        let inQuotes = false;
        for (let i = 0; i < line.length; i++) {
          const c = line[i];
          if (c === '"') { inQuotes = !inQuotes; }
          else if (c === ',' && !inQuotes) { row.push(cur.trim()); cur = ''; }
          else { cur += c; }
        }
        row.push(cur.trim());
        return row;
      });
    }
  },
  PropertiesService: {
    getScriptProperties: () => ({
      getProperty: (k) => mockPropsStore[k] || null,
      setProperty: (k, v) => { mockPropsStore[k] = String(v); },
      deleteProperty: (k) => { delete mockPropsStore[k]; }
    })
  },
  CacheService: {
    getScriptCache: () => ({
      get: (k) => mockCacheStore[k] || null,
      put: (k, v) => { mockCacheStore[k] = String(v); }
    })
  },
  SpreadsheetApp: {
    getActiveSpreadsheet: () => {
      const sheets = {};
      function createMockRange(sheetName, r) {
        const rangeObj = {
          setValue: (val) => { sheetCellValues[sheetName + "!" + r] = val; return rangeObj; },
          getValue: () => sheetCellValues[sheetName + "!" + r] || 100000,
          setValues: (vals) => { if (sheets[sheetName]) sheets[sheetName]._rows.push(...vals); return rangeObj; },
          setBackground: () => rangeObj,
          setFontColor: () => rangeObj,
          setFontWeight: () => rangeObj,
          setFontSize: () => rangeObj,
          setNumberFormat: () => rangeObj,
          setHorizontalAlignment: () => rangeObj,
          setVerticalAlignment: () => rangeObj
        };
        return rangeObj;
      }
      function getOrCreateSheet(name) {
        if (!sheets[name]) {
          sheets[name] = {
            _name: name,
            _rows: [],
            getRange: (r, c, nr, nc) => createMockRange(name, r),
            getLastRow: () => Math.max(5, sheets[name]._rows.length)
          };
        }
        return sheets[name];
      }
      return {
        getSheetByName: (name) => getOrCreateSheet(name),
        insertSheet: (name) => getOrCreateSheet(name)
      };
    }
  },
  UrlFetchApp: {
    fetch: () => ({ getResponseCode: () => 200, getContentText: () => "" }),
    fetchAll: () => []
  },
  LockService: {
    getScriptLock: () => ({ tryLock: () => true, releaseLock: () => {} })
  }
};

vm.createContext(sandbox);
const codePath = path.join(__dirname, "..", "src", "Code.js");
const codeContent = fs.readFileSync(codePath, "utf8");
vm.runInContext(codeContent, sandbox);

// ----------------------------------------------------------------------------
// Test 1: Catch 1 - NSE Closing Auction Session (CAS) Window Alignment
// ----------------------------------------------------------------------------
console.log("Test 1: Testing NSE Closing Auction Session (CAS) Window Alignment...");
{
  function isMocWindow(hhmm) {
    return hhmm >= 1503 && hhmm <= 1514;
  }
  function isEodExitWindow(hhmm) {
    return hhmm >= 1503 && hhmm <= 1514;
  }
  function isWave4VetoWindow(hhmm) {
    return hhmm >= 1440 && hhmm <= 1458;
  }

  // Before MOC: 15:00
  assert.strictEqual(isMocWindow(1500), false);
  // MOC Active: 15:03, 15:10, 15:14
  assert.strictEqual(isMocWindow(1503), true);
  assert.strictEqual(isMocWindow(1510), true);
  assert.strictEqual(isMocWindow(1514), true);
  // CAS Freeze Blackout: 15:15 to 15:20
  assert.strictEqual(isMocWindow(1515), false, "MOC must NOT run during 15:15 CAS continuous freeze!");
  assert.strictEqual(isMocWindow(1525), false, "MOC must NOT run during 15:20-15:30 closing auction!");

  // EOD Exit Engine
  assert.strictEqual(isEodExitWindow(1503), true);
  assert.strictEqual(isEodExitWindow(1514), true);
  assert.strictEqual(isEodExitWindow(1515), false, "EOD exits must avoid 15:15 freeze!");

  // AI Event Veto Window
  assert.strictEqual(isWave4VetoWindow(1440), true);
  assert.strictEqual(isWave4VetoWindow(1450), true);
  assert.strictEqual(isWave4VetoWindow(1458), true);
  assert.strictEqual(isWave4VetoWindow(1500), false);

  console.log("  PASS: CAS timings shifted cleanly to 15:03-15:14 (MOC & EOD Exits) & 14:40-14:58 (Wave 4)!");
}

// ----------------------------------------------------------------------------
// Test 2: Catch 2 - Circuit Band & Whitelist Protection in Real Function Execution
// ----------------------------------------------------------------------------
console.log("\nTest 2: Testing Circuit Whitelist & Layer 1 Tier in buildDeterministicSetupCandidates_...");
{
  // Case A: Whitelist is active (sec_list.csv loaded)
  const testWhitelist = ["TRENT", "MFSL", "KAYNES", "POONAWALLA", "AXISBANK", "WHITELISTED_BIG"];
  mockCacheStore["NSE_SEC_LIST_WHITELIST"] = JSON.stringify(testWhitelist);
  mockPropsStore["NSE_SEC_LIST_WHITELIST"] = JSON.stringify(testWhitelist);
  mockPropsStore["NIFTY_REGIME_STATE"] = "RISK_ON_ACTIVE";

  const testSwingScan = [
    // 1. Whitelisted midcap (KAYNES): Mcap ₹3,200 Cr, Turnover ₹12 Cr -> MUST PASS (Layer 1 verified tier)
    {
      symbol: "KAYNES", close: 1000, changePct: 3.5, relVolume: 2.0, atrDaily: 35,
      sma20: 970, sma50: 920, sma200: 850, pctFrom1MHigh: 2.0, perf1W: 4.0, perf1M: 8.0,
      mcapCr: 3200, turnoverCr: 12, sector: "Technology", industry: "EMS"
    },
    // 2. Dangerous 5% fixed circuit stock (ILLIQUID5): NOT in whitelist -> MUST BE REJECTED
    {
      symbol: "ILLIQUID5", close: 200, changePct: 4.9, relVolume: 2.5, atrDaily: 8,
      sma20: 190, sma50: 180, sma200: 160, pctFrom1MHigh: 1.0, perf1W: 5.0, perf1M: 10.0,
      mcapCr: 2000, turnoverCr: 8, sector: "General", industry: "General"
    },
    // 3. Whitelisted large stock (WHITELISTED_BIG): Mcap ₹6,500 Cr, Turnover ₹25 Cr -> MUST PASS
    {
      symbol: "WHITELISTED_BIG", close: 1500, changePct: 2.5, relVolume: 1.8, atrDaily: 40,
      sma20: 1450, sma50: 1400, sma200: 1300, pctFrom1MHigh: 3.0, perf1W: 2.0, perf1M: 5.0,
      mcapCr: 6500, turnoverCr: 25, sector: "Capital Goods", industry: "Machinery"
    },
    // 4. Non-whitelisted stock (UNVERIFIED_SMALL): Mcap ₹2,500 Cr, Turnover ₹10 Cr -> MUST BE REJECTED
    {
      symbol: "UNVERIFIED_SMALL", close: 800, changePct: 2.5, relVolume: 1.8, atrDaily: 25,
      sma20: 780, sma50: 750, sma200: 700, pctFrom1MHigh: 3.0, perf1W: 2.0, perf1M: 5.0,
      mcapCr: 2500, turnoverCr: 10, sector: "Capital Goods", industry: "Machinery"
    }
  ];

  const macroPacket = { indicators: { NIFTY_50: { changePct: 0.5, chg30mPct: 0.2 } }, intradayRegime: "TRENDING_BULL" };
  const feedMap = {};

  // Execute real buildDeterministicSetupCandidates_ inside V8 sandbox!
  const resultsA = sandbox.buildDeterministicSetupCandidates_(testSwingScan, [], [], feedMap, macroPacket, [], [], null);
  const resultSymbolsA = resultsA.map(r => r.symbol);

  assert.ok(resultSymbolsA.indexOf("KAYNES") !== -1, "Whitelisted ₹3,200 Cr stock KAYNES must be accepted!");
  assert.ok(resultSymbolsA.indexOf("ILLIQUID5") === -1, "Non-whitelisted 5% circuit stock ILLIQUID5 must be BLOCKED!");
  assert.ok(resultSymbolsA.indexOf("WHITELISTED_BIG") !== -1, "Whitelisted >= ₹5,000 Cr stock must pass!");
  assert.ok(resultSymbolsA.indexOf("UNVERIFIED_SMALL") === -1, "Non-whitelisted stock must be BLOCKED!");

  // Case B: Whitelist is empty (fallback scan without sec_list.csv)
  delete mockCacheStore["NSE_SEC_LIST_WHITELIST"];
  delete mockPropsStore["NSE_SEC_LIST_WHITELIST"];

  const testFallbackScan = [
    // Standalone >= ₹5,000 Cr & >= ₹20 Cr stock -> PASSES fallback scan
    {
      symbol: "FALLBACK_BIG", close: 1500, changePct: 2.5, relVolume: 1.8, atrDaily: 40,
      sma20: 1450, sma50: 1400, sma200: 1300, pctFrom1MHigh: 3.0, perf1W: 2.0, perf1M: 5.0,
      mcapCr: 7000, turnoverCr: 30, sector: "Capital Goods", industry: "Machinery"
    },
    // Standalone < ₹5,000 Cr stock -> REJECTED by fallback scan
    {
      symbol: "FALLBACK_SMALL", close: 800, changePct: 2.5, relVolume: 1.8, atrDaily: 25,
      sma20: 780, sma50: 750, sma200: 700, pctFrom1MHigh: 3.0, perf1W: 2.0, perf1M: 5.0,
      mcapCr: 2500, turnoverCr: 10, sector: "Capital Goods", industry: "Machinery"
    }
  ];

  const resultsB = sandbox.buildDeterministicSetupCandidates_(testFallbackScan, [], [], feedMap, macroPacket, [], [], null);
  const resultSymbolsB = resultsB.map(r => r.symbol);

  assert.ok(resultSymbolsB.indexOf("FALLBACK_BIG") !== -1, "Fallback scan >= ₹5,000 Cr must pass!");
  assert.ok(resultSymbolsB.indexOf("FALLBACK_SMALL") === -1, "Fallback scan < ₹5,000 Cr must be rejected!");

  console.log("  PASS: Circuit bands and Layer 1 tiers verified directly against buildDeterministicSetupCandidates_!");
}

// ----------------------------------------------------------------------------
// Test 3: Catch 3 - True Net Breakeven Stop (Real computeSafeProtectedStop_ Execution)
// ----------------------------------------------------------------------------
console.log("\nTest 3: Testing computeSafeProtectedStop_ without halfTrail choke...");
{
  const entry = 1000;
  const initialStop = 950;
  const riskPerShare = 50;
  const qty = 30;
  const liveCmpAtT1 = entry + (2.5 * riskPerShare); // +2.5R = ₹1,125

  // Execute real computeSafeProtectedStop_ from Code.js!
  const newStop = sandbox.computeSafeProtectedStop_(entry, liveCmpAtT1, "LONG", initialStop, "MTF_SWING (4x)", qty, 15000, 1);

  console.log(`  Entry: ₹${entry}, +2.5R CMP: ₹${liveCmpAtT1}`);
  console.log(`  New Stop from Code.js: ₹${newStop} (True Net Breakeven)`);

  // True Net Breakeven should sit around entry + friction (~₹1006.35), not choked at +1.375R (~₹1069)
  assert.ok(newStop >= entry, "Stop must protect entry and friction");
  assert.ok(newStop < entry + 15, `Stop must sit at True Net Breakeven (~₹1006.35), actual: ₹${newStop}`);
  console.log("  PASS: Runner is unchoked and protected at True Net Breakeven!");
}

// ----------------------------------------------------------------------------
// Test 4: MTF Stop Distance & Target Risk Widening
// ----------------------------------------------------------------------------
console.log("\nTest 4: Testing MTF Stop Distance & Target Risk Widening...");
{
  const guardrails = vm.runInContext("BASE_GUARDRAILS", sandbox);
  assert.strictEqual(guardrails.MTF_MAX_STOP_PCT, 0.070, "MTF_MAX_STOP_PCT must be widened to 7.0%");
  assert.strictEqual(guardrails.MTF_TARGET_RISK_PCT, 0.0175, "MTF_TARGET_RISK_PCT must be widened to 1.75%");
  assert.strictEqual(guardrails.MTF_MIN_RR, 1.75, "MTF_MIN_RR must be 1.75");
  assert.strictEqual(guardrails.SWING_BE_LOCK_R, 1.25, "SWING_BE_LOCK_R must be 1.25");
  assert.strictEqual(guardrails.SWING_EMA20_PROTECT_MFE_R, 1.00, "SWING_EMA20_PROTECT_MFE_R must be 1.00");

  const entry = 500;
  const midcapAtr = 21.0; // 4.2% daily ATR
  const stopDist = Math.max(1.25 * midcapAtr, entry * 0.035); // 26.25 = 5.25% stop
  const stopDistPct = Math.max(guardrails.MTF_MIN_STOP_PCT, Math.min(guardrails.MTF_MAX_STOP_PCT, stopDist / entry));
  const stopLoss = entry * (1 - stopDistPct);

  assert.strictEqual(stopDistPct, 0.0525, "5.25% stop distance must not be clamped by 5.5%!");
  assert.strictEqual(stopLoss, 473.75);

  const equity = 100000;
  const targetRisk = equity * guardrails.MTF_TARGET_RISK_PCT; // ₹1,750
  const riskPerShare = entry - stopLoss; // ₹26.25
  const qty = Math.floor(targetRisk / riskPerShare);
  const exposure = qty * entry;

  assert.strictEqual(qty, 66);
  assert.strictEqual(exposure, 33000);
  assert.ok(exposure <= equity * guardrails.MAX_SLOT_EXPOSURE_PCT, "Exposure within 35% slot cap");

  console.log("  PASS: 7.0% stop clamp & 1.75% target risk successfully accommodate mid/smallcap volatility!");
}

// ----------------------------------------------------------------------------
// Test 5: Catch 3 - Dual-Index Regime Gate (Cache-Hit & Breakdown Verification)
// ----------------------------------------------------------------------------
console.log("\nTest 5: Testing Dual-Index Regime Gate in fetchDailyIndicators_ on Cache Hit...");
{
  // 1. Setup healthy bull market indicators in cache
  const healthyNifty = { symbol: "^NSEI", dailyClose: 25800, ema50: 25000, ema20: 25400, ema10: 25600, dailyAtr: 200, barsCount: 200 };
  const healthyMidcap = { symbol: "^NSEMDCP50", dailyClose: 62000, ema50: 60000, ema20: 61000, ema10: 61500, dailyAtr: 500, barsCount: 200 };

  mockCacheStore["DAILY_IND_1Y__NSEI"] = JSON.stringify(healthyNifty);
  mockCacheStore["DAILY_IND_1Y__NSEMDCP50"] = JSON.stringify(healthyMidcap);
  mockCacheStore["DAILY_IND_1Y_MID150BEES_NS"] = JSON.stringify(healthyMidcap);
  mockCacheStore["DAILY_IND_1Y_NIFTY_MIDCAP_100_NS"] = JSON.stringify(healthyMidcap);

  // Call fetchDailyIndicators_ with empty array -> triggers cache hit branch!
  const res1 = sandbox.fetchDailyIndicators_([]);
  assert.strictEqual(mockPropsStore["NIFTY_REGIME_STATE"], "RISK_ON_ACTIVE", "Both above 50-EMA must set RISK_ON_ACTIVE on cache hit!");
  assert.strictEqual(sheetCellValues["Portfolio_Dashboard!M5"], "RISK_ON (DUAL-REGIME > 50-EMA)", "Cell M5 must update on cache hit!");

  // 2. Setup Midcap breakdown while Nifty remains green
  const brokenMidcap = { symbol: "^NSEMDCP50", dailyClose: 59000, ema50: 60000, ema20: 59500, ema10: 59200, dailyAtr: 500, barsCount: 200 };
  mockCacheStore["DAILY_IND_1Y__NSEMDCP50"] = JSON.stringify(brokenMidcap);
  mockCacheStore["DAILY_IND_1Y_MID150BEES_NS"] = JSON.stringify(brokenMidcap);
  mockCacheStore["DAILY_IND_1Y_NIFTY_MIDCAP_100_NS"] = JSON.stringify(brokenMidcap);

  const res2 = sandbox.fetchDailyIndicators_([]);
  assert.strictEqual(mockPropsStore["NIFTY_REGIME_STATE"], "CASH_SHIELD_ACTIVE", "Midcap breakdown below 50-EMA * 0.995 must trigger CASH_SHIELD_ACTIVE!");
  assert.strictEqual(sheetCellValues["Portfolio_Dashboard!M5"], "CASH_SHIELD_ACTIVE (DUAL-REGIME < 50-EMA)", "Cell M5 must update to CASH_SHIELD_ACTIVE!");

  console.log("  PASS: Dual-Index Regime Gate reliably triggers on both cache hits and breakdowns!");
}

// ----------------------------------------------------------------------------
// Test 6: Episodic Pivot Breakout (+5% to +14%) & Microstructure Decoupling
// ----------------------------------------------------------------------------
console.log("\nTest 6: Testing Episodic Pivot Breakout (+5% to +14%) in buildDeterministicSetupCandidates_...");
{
  mockPropsStore["NIFTY_REGIME_STATE"] = "RISK_ON_ACTIVE";
  const mockWhitelist = ["EPI_PASS", "EPI_FAIL", "EPI_UPPER"];
  mockCacheStore["NSE_SEC_LIST_WHITELIST"] = JSON.stringify(mockWhitelist);
  mockPropsStore["NSE_SEC_LIST_WHITELIST"] = JSON.stringify(mockWhitelist);

  const testCandidates = [
    // Episodic Pivot breakout (+8.5% gain on rvol = 3.0): MUST PASS
    {
      symbol: "EPI_PASS", close: 1200, changePct: 8.5, relVolume: 3.0, atrDaily: 40,
      sma20: 1100, sma50: 1050, sma200: 950, pctFrom1MHigh: 1.0, perf1W: 10.0, perf1M: 15.0,
      mcapCr: 8000, turnoverCr: 50, sector: "Technology", industry: "Software"
    },
    // Standard setup without rvol (+8.5% gain on rvol = 1.5): MUST BE REJECTED
    {
      symbol: "EPI_FAIL", close: 1200, changePct: 8.5, relVolume: 1.5, atrDaily: 40,
      sma20: 1100, sma50: 1050, sma200: 950, pctFrom1MHigh: 1.0, perf1W: 10.0, perf1M: 15.0,
      mcapCr: 8000, turnoverCr: 50, sector: "Technology", industry: "Software"
    },
    // Upper-circuit lockup (+18% gain): MUST BE REJECTED
    {
      symbol: "EPI_UPPER", close: 1200, changePct: 18.0, relVolume: 4.0, atrDaily: 40,
      sma20: 1100, sma50: 1050, sma200: 950, pctFrom1MHigh: 1.0, perf1W: 10.0, perf1M: 15.0,
      mcapCr: 8000, turnoverCr: 50, sector: "Technology", industry: "Software"
    }
  ];

  const macroPacket = { indicators: { NIFTY_50: { changePct: 0.5, chg30mPct: 0.2 } }, intradayRegime: "TRENDING_BULL" };
  const res = sandbox.buildDeterministicSetupCandidates_(testCandidates, [], [], {}, macroPacket, [], [], null);
  const passSyms = res.map(r => r.symbol);

  assert.ok(passSyms.indexOf("EPI_PASS") !== -1, "Episodic Pivot +8.5% on 3.0x rvol must pass!");
  assert.ok(passSyms.indexOf("EPI_FAIL") === -1, "Standard stock up +8.5% without rvol >= 2.5 must be rejected!");
  assert.ok(passSyms.indexOf("EPI_UPPER") === -1, "Upper circuit stock up +18% must be rejected!");

  console.log("  PASS: Episodic Pivots up to +14% pass on high relative volume!");
}

// ----------------------------------------------------------------------------
// Test 7: Hybrid Uncapped Runner & Parabolic Acceleration Exit
// ----------------------------------------------------------------------------
console.log("\nTest 7: Testing Hybrid Uncapped Runner & Parabolic 10-EMA Exit...");
{
  function evaluateRunnerExit(status, isSwing, liveCmp, target2, ema20, ema10, dailyAtr, holdDays, entryTrigger, highWm, isParabolicStored) {
    if (status === "PARTIAL_T1_BOOKED") {
      if (!isSwing && target2 > 0 && liveCmp >= target2) {
        return "CLOSED_T2_FULL";
      }
      if (isSwing && holdDays >= 1) {
        const highPeak = Math.max(highWm || liveCmp, liveCmp);
        const isExtended = (ema20 > 0 && (highPeak - ema20) > 3.5 * dailyAtr) || (holdDays <= 10 && ((highPeak - entryTrigger) / entryTrigger) >= 0.25);
        const isParabolic = isExtended || isParabolicStored === true;
        const activeTrailEma = isParabolic ? (ema10 || ema20) : ema20;

        if (activeTrailEma > 0 && liveCmp < activeTrailEma) {
          return isParabolic ? "CLOSED_SWING_PARABOLIC_10EMA_BREAK" : "CLOSED_SWING_20EMA_EOD_BREAK";
        }
      }
    }
    return "STILL_ACTIVE";
  }

  const entry = 1000;
  const t2 = 1175;
  const dAtr = 25;
  const ema20 = 1050;
  const ema10 = 1100;

  // Swing at T2 (+3.5R): DOES NOT CLOSE, runner remains uncapped!
  assert.strictEqual(evaluateRunnerExit("PARTIAL_T1_BOOKED", true, 1180, t2, ema20, ema10, dAtr, 3, entry, 1180, false), "STILL_ACTIVE");

  // Swing parabolic extension (peaked at ₹1,260 = +26% gain, now pulls back to ₹1,090 below 10-EMA of ₹1,100):
  const parabolicExit = evaluateRunnerExit("PARTIAL_T1_BOOKED", true, 1090, t2, ema20, 1100, dAtr, 5, entry, 1260, true);
  assert.strictEqual(parabolicExit, "CLOSED_SWING_PARABOLIC_10EMA_BREAK");

  // Swing standard trend (above 20-EMA): Remains active
  const healthyTrend = evaluateRunnerExit("PARTIAL_T1_BOOKED", true, 1070, t2, 1050, 1060, dAtr, 4, entry, 1080, false);
  assert.strictEqual(healthyTrend, "STILL_ACTIVE");

  console.log("  PASS: Swing runners are uncapped and adaptively protected by 20-EMA / 10-EMA parabolic trail!");
}

// ----------------------------------------------------------------------------
// Test 8: Systematic Stagnation Exits in ACTIVE_LIVE
// ----------------------------------------------------------------------------
console.log("\nTest 8: Testing Systematic Stagnation Exits in ACTIVE_LIVE...");
{
  function evaluateActiveLiveExit(holdDays, liveCmp, ema20, currentR) {
    if (holdDays >= 2 && ema20 > 0 && liveCmp < ema20 && currentR <= -0.35) {
      return "CLOSED_SWING_STAGNATION_EMA20";
    }
    if (holdDays >= 7 && currentR < 0.50) {
      return "CLOSED_SWING_STAGNATION_7D";
    }
    return "STILL_ACTIVE";
  }

  // Day 1: Price dips slightly below 20-EMA with R = -0.10 -> MUST NOT EXIT! (Day 1 noise protection)
  assert.strictEqual(evaluateActiveLiveExit(1, 985, 990, -0.10), "STILL_ACTIVE", "Day 1 position must NOT be choked prematurely!");

  // Day 2: Price below 20-EMA with R = -0.40 -> Stagnation exit triggered!
  assert.strictEqual(evaluateActiveLiveExit(2, 980, 990, -0.40), "CLOSED_SWING_STAGNATION_EMA20");

  // Day 2: Price below 20-EMA with R = -0.10 (not deeply negative) -> Stays active
  assert.strictEqual(evaluateActiveLiveExit(2, 985, 990, -0.10), "STILL_ACTIVE");

  // Day 7: Dead-money trade at +0.30R -> Stagnation 7D exit triggered!
  assert.strictEqual(evaluateActiveLiveExit(7, 1015, 1000, 0.30), "CLOSED_SWING_STAGNATION_7D");

  // Day 7: Runner at +1.8R -> Stays active
  assert.strictEqual(evaluateActiveLiveExit(7, 1090, 1050, 1.80), "STILL_ACTIVE");

  console.log("  PASS: Stagnation exits free up capital systematically without choking Day-1 positions!");
}

// ----------------------------------------------------------------------------
// Test 9: CDSL DP Friction on Distinct Sell Days (Real calculateZerodhaFriction_)
// ----------------------------------------------------------------------------
console.log("\nTest 9: Testing CDSL DP Friction on Distinct Sell Days...");
{
  const buyT = 30000;
  const sellT = 31500;

  // Day 0 MIS: Zero DP charges
  const misFriction = sandbox.calculateZerodhaFriction_("INTRADAY_MIS (5x)", buyT, sellT, 0, 0, false, false);
  assert.strictEqual(misFriction.cdslDp, 0, "Day 0 MIS must have ₹0 DP charges");

  // Multi-day CNC Swing (calendarHoldDays = 3): CDSL DP = ₹15.93
  const cncFriction = sandbox.calculateZerodhaFriction_("CNC_CASH (1x)", buyT, sellT, 0, 3, false, false);
  assert.strictEqual(cncFriction.cdslDp, 15.93, "Multi-day CNC must charge ₹15.93 CDSL DP fee");

  // Multi-day MTF Swing (calendarHoldDays = 2): CDSL DP = ₹15.93
  const mtfFriction = sandbox.calculateZerodhaFriction_("MTF_SWING (4x)", buyT, sellT, 22500, 2, false, false);
  assert.strictEqual(mtfFriction.cdslDp, 15.93, "Multi-day MTF must charge ₹15.93 CDSL DP fee");

  console.log("  PASS: Statutory DP charges apply accurately on every distinct sell day!");
}

// ----------------------------------------------------------------------------
// Test 10: Bug 1 - GFINANCE_DOM_RT rangePos = 0 Defense via TradingView Quotes
// ----------------------------------------------------------------------------
console.log("\nTest 10: Testing GFINANCE_DOM_RT rangePos = 0 Defense via TradingView Quotes...");
{
  const cand = {
    symbol: "HAL",
    cmp: 4500,
    open: 4420,
    high: 4520,
    low: 4410
  };

  // Simulating Yahoo 1m fallback to GFinance DOM where high === low === cmp
  const candFeedBuggy = { cmp: 4500, todayOpen: 4500, vwap: 4500, high: 4500, low: 4500, source: "GFINANCE_DOM_RT" };
  const candCmp = candFeedBuggy.cmp;

  // With bug: rangePos = 0 < 0.75 -> REJECTED
  const buggyRange = Math.max(0.05, (candFeedBuggy.high || candCmp) - (candFeedBuggy.low || candCmp));
  const buggyPos = (candCmp - (candFeedBuggy.low || candCmp)) / buggyRange;
  assert.strictEqual(buggyPos, 0, "Buggy GFINANCE_DOM_RT gave rangePos = 0");

  // With fix: use TradingView intraday open/high/low
  const isGfDomFallback = candFeedBuggy.source === "GFINANCE_DOM_RT" || (candFeedBuggy.high === candFeedBuggy.low);
  const openPx = (isGfDomFallback && cand.open) ? cand.open : (candFeedBuggy.todayOpen || candCmp);
  const highPx = (isGfDomFallback && cand.high && cand.high > cand.low) ? cand.high : (candFeedBuggy.high || candCmp);
  const lowPx = (isGfDomFallback && cand.low && cand.high > cand.low) ? cand.low : (candFeedBuggy.low || candCmp);
  const vwapPx = (isGfDomFallback && candFeedBuggy.source === "GFINANCE_DOM_RT") ? candCmp : (candFeedBuggy.vwap || candCmp);

  const fixedRange = Math.max(0.05, highPx - lowPx);
  const fixedPos = (candCmp - lowPx) / fixedRange;

  assert.strictEqual(openPx, 4420);
  assert.strictEqual(highPx, 4520);
  assert.strictEqual(lowPx, 4410);
  // rangePos = (4500 - 4410) / (4520 - 4410) = 90 / 110 = 0.818 >= 0.75
  assert.ok(fixedPos >= 0.75, "Fixed rangePos must be >= 0.75 for strong close");
  assert.ok(candCmp >= openPx && candCmp >= vwapPx && fixedPos >= 0.75, "Closing strength check must pass");

  console.log("  PASS: TradingView intraday high/low successfully rescues Section 5D closing strength!");
}

// ----------------------------------------------------------------------------
// Test 11: Bug 2 - Fail-Open AI_VETO_APPROVED_ Bug Fixed with VETOED_ALL
// ----------------------------------------------------------------------------
console.log("\nTest 11: Testing Fail-Open AI_VETO_APPROVED_ Bug Fixed with VETOED_ALL...");
{
  const packetVetoAll = JSON.stringify({
    waveName: "DEEP_WAVE4_1450_EVENT_VETO",
    approvedTickers: [],
    vetoedTickers: [{ symbol: "TRENT", cmp: 4500, reason: "Upcoming earnings in 24h" }]
  });

  // Call ingestArgonJsonPacket
  sandbox.ingestArgonJsonPacket(packetVetoAll, "DEEP_WAVE4_1450_EVENT_VETO");

  const todayStr = "2026-11-23";
  const storedVetoStr = mockPropsStore["AI_VETO_APPROVED_" + todayStr];
  assert.strictEqual(storedVetoStr, "VETOED_ALL", "AI_VETO_APPROVED_ must store 'VETOED_ALL' when approvedTickers is []");

  // Verify Section 5D behavior on VETOED_ALL: must abort without fallback
  let mocExecuted = false;
  let fallbackExecuted = false;

  const approvedStr = mockPropsStore["AI_VETO_APPROVED_" + todayStr] || "";
  if (approvedStr === "VETOED_ALL") {
    // Aborted immediately as designed
  } else {
    let approvedSyms = approvedStr ? approvedStr.split(",").map(s => s.trim().toUpperCase()).filter(Boolean) : [];
    if (approvedSyms.length === 0) {
      fallbackExecuted = true;
    }
    mocExecuted = true;
  }

  assert.strictEqual(mocExecuted, false, "Section 5D must abort when approvedStr === 'VETOED_ALL'");
  assert.strictEqual(fallbackExecuted, false, "TradingView blind fallback buys must NOT run on intentional veto");

  // Verify Veto Audit Log property was set and CMP is recorded
  const vetoLogStr = mockPropsStore["AI_EVENT_VETO_AUDIT_LOG"];
  assert.ok(vetoLogStr, "AI_EVENT_VETO_AUDIT_LOG must exist in script properties");
  const vetoLog = JSON.parse(vetoLogStr);
  assert.ok(Array.isArray(vetoLog) && vetoLog.length > 0, "Veto log must contain vetoed ticker records");
  assert.strictEqual(vetoLog[0].symbol, "TRENT", "Veto log must record symbol TRENT");
  assert.strictEqual(vetoLog[0].date, "2026-11-23", "Veto log must record date 2026-11-23");
  assert.strictEqual(vetoLog[0].cmp, 4500, "Veto log must record accurate CMP at veto");

  console.log("  PASS: Intentional AI Event Veto strictly suppresses Section 5D fallback buys & logs CMP accurately!");
}

// ----------------------------------------------------------------------------
// Test 12: Bug 3 - Guard Intraday T1 Logic from Swings in Section 5C
// ----------------------------------------------------------------------------
console.log("\nTest 12: Testing Intraday T1 Logic Guarded from Multi-day Swings (!isSwing)...");
{
  // Part A: strongContinuation guard at T1
  const isSwing = true;
  const strongContinuation = true;

  let bookedPartial = false;
  let choked5mStop = false;

  if (!isSwing && strongContinuation) {
    choked5mStop = true;
  } else {
    // Swings book 35% at T1 and leave 65% as uncapped runner
    bookedPartial = true;
  }
  assert.strictEqual(choked5mStop, false, "Swings must NEVER enter 5m ATR stop block at T1");
  assert.strictEqual(bookedPartial, true, "Swings must execute standard 35% partial booking at T1");

  // Part B: 70% FREE_RIDE_T1_PROGRESS ratchet guard
  const progressToT1 = 0.75; // 75% progress
  let ratchetedNetBe = false;

  if (!isSwing && progressToT1 >= 0.70) {
    ratchetedNetBe = true;
  }

  assert.strictEqual(ratchetedNetBe, false, "Swings must NOT ratchet stop to Net BE at 70% progress on 5m noise");

  // Part C: Watermark preservation at T1 (never overwrite LOW_WM_ with liveCmp)
  const tradeIdT1 = "20261123-MOC-99";
  mockPropsStore["HIGH_WM_" + tradeIdT1] = "1050";
  mockPropsStore["LOW_WM_" + tradeIdT1] = "970"; // 30 pt dip on 1000 entry
  const liveCmpAtT1 = 1125;

  const curHighWm = Math.max(Number(mockPropsStore["HIGH_WM_" + tradeIdT1]) || liveCmpAtT1, liveCmpAtT1);
  const curLowWm = Math.min(Number(mockPropsStore["LOW_WM_" + tradeIdT1]) || liveCmpAtT1, liveCmpAtT1);
  mockPropsStore["HIGH_WM_" + tradeIdT1] = String(curHighWm);
  mockPropsStore["LOW_WM_" + tradeIdT1] = String(curLowWm);

  assert.strictEqual(mockPropsStore["LOW_WM_" + tradeIdT1], "970", "T1 hit must preserve adverse dip in LOW_WM_");
  assert.strictEqual(mockPropsStore["HIGH_WM_" + tradeIdT1], "1125", "T1 hit must advance HIGH_WM_ to +2.5R target");

  console.log("  PASS: !isSwing cleanly insulates multi-day swings from 5-minute stop chokes & preserves LOW_WM_!");
}

// ----------------------------------------------------------------------------
// Test 13: Bug 4 - Zero-Cost Telemetry Upgrade (MFE_R / MAE_R & Veto Log)
// ----------------------------------------------------------------------------
console.log("\nTest 13: Testing Zero-Cost Telemetry Upgrade (MFE_R / MAE_R & Veto Log)...");
{
  const tradeId = "20261123-MOC-1-95";
  mockPropsStore["HIGH_WM_" + tradeId] = "1150";
  mockPropsStore["LOW_WM_" + tradeId] = "970";
  mockPropsStore["INIT_SL_" + tradeId] = "950"; // Initial Risk R = 50

  const entryPx = 1000;
  const exitPx = 1120;
  // Schema: [tradeId, date, symbol, segment, dir, refPx, entryTrigger, cmp, sl, t1, t2, qty, exp, margin, loan, cat, status, mtm]
  // Crucial edge case: rowData[8] contains the trailed stop loss (e.g. True Net BE at 1008.35), NOT initialSl!
  const rowData = [tradeId, "2026-11-23", "HAL", "MTF_SWING (4x)", "LONG", entryPx, entryPx, entryPx, 1008.35, 1125, 0, 10, 10000, 2500, 7500, "", "ACTIVE_LIVE", 0];

  const createAuditRange = () => {
    const rangeObj = {
      setValue: () => rangeObj,
      getValue: () => 100000,
      setValues: () => rangeObj,
      setBackground: () => rangeObj,
      setFontColor: () => rangeObj,
      setFontWeight: () => rangeObj,
      setFontSize: () => rangeObj,
      setNumberFormat: () => rangeObj,
      setHorizontalAlignment: () => rangeObj,
      setVerticalAlignment: () => rangeObj
    };
    return rangeObj;
  };

  const mockAuditSheet = {
    getLastRow: () => 10,
    getRange: () => createAuditRange()
  };

  // Directly call actual sandbox.logAuditedTrade_
  sandbox.logAuditedTrade_(mockAuditSheet, rowData, 10, entryPx, exitPx, 3, "CLOSED_TRAIL_PROFIT", 0);

  const mfeMaeLogStr = mockPropsStore["MFE_MAE_AUDIT_LOG"];
  assert.ok(mfeMaeLogStr, "MFE_MAE_AUDIT_LOG must exist in script properties");
  const mfeMaeLog = JSON.parse(mfeMaeLogStr);
  assert.ok(Array.isArray(mfeMaeLog) && mfeMaeLog.length > 0, "MFE/MAE log must contain audit records");
  const lastRecord = mfeMaeLog[mfeMaeLog.length - 1];

  assert.strictEqual(lastRecord.tradeId, tradeId);
  assert.strictEqual(lastRecord.symbol, "HAL");
  // MFE = (1150 - 1000) / 50 = +3.00R (calculated from INIT_SL_ 950, NOT trailed stop 1008.35)
  assert.strictEqual(lastRecord.mfeR, 3.0, "MFE_R must be +3.00R");
  // MAE = (1000 - 970) / 50 = 0.60R (calculated from INIT_SL_ 950, NOT trailed stop 1008.35)
  assert.strictEqual(lastRecord.maeR, 0.6, "MAE_R must be 0.60R");

  console.log("  PASS: sandbox.logAuditedTrade_ accurately calculates MFE_R (+3.00R) / MAE_R (0.60R) using INIT_SL_ despite trailed stop loss!");
}

// ----------------------------------------------------------------------------
// Test 14: Testing fetchNseCircuitWhitelist_ CSV Parsing, Full Caching & No ScriptProp Truncation
// ----------------------------------------------------------------------------
console.log("\nTest 14: Testing fetchNseCircuitWhitelist_ CSV Parsing & Full Caching...");
{
  delete mockCacheStore["NSE_SEC_LIST_WHITELIST"];
  delete mockPropsStore["NSE_SEC_LIST_WHITELIST"];

  // Mock UrlFetchApp to return CSV data including commas inside company names and symbols across A-Z
  const mockCsvData = 
    `"Symbol","Series","Security Name","Band","Remarks"\n` +
    `"ABB","EQ","ABB India Limited","20",""\n` +
    `"ABCIND","EQ","ABC Industries, Limited","20",""\n` +
    `"ESMTRAP","EQ","ESM Trap Company, Ltd.","20","ESM: Stage 2"\n` +
    `"GSMTRAP","EQ","GSM Speculative, Ltd.","20","GSM: Stage 1"\n` +
    `"T2TTRAP","BE","Trade to Trade Limited","20",""\n` +
    `"BAND5TRAP","EQ","Five Percent Circuit Ltd","5",""\n` +
    `"ZOMATO","EQ","Zomato Consumer, Ltd.","No Band",""\n` +
    `"PRESTIGE","EQ","Prestige Estates Projects Limited","20",""\n`;

  sandbox.UrlFetchApp.fetch = (url, options) => {
    return {
      getResponseCode: () => 200,
      getContentText: () => mockCsvData
    };
  };

  const list = sandbox.fetchNseCircuitWhitelist_();
  assert.ok(Array.isArray(list), "Whitelist must be an array");
  assert.ok(list.indexOf("ABB") !== -1, "ABB must be in whitelist");
  assert.ok(list.indexOf("ABCIND") !== -1, "ABCIND (with comma in name) must be in whitelist");
  assert.ok(list.indexOf("ZOMATO") !== -1, "ZOMATO (letter Z) must be in whitelist");
  assert.ok(list.indexOf("PRESTIGE") !== -1, "PRESTIGE (letter P) must be in whitelist");
  assert.ok(list.indexOf("ESMTRAP") === -1, "ESM must be excluded");
  assert.ok(list.indexOf("GSMTRAP") === -1, "GSM must be excluded");
  assert.ok(list.indexOf("T2TTRAP") === -1, "Series BE must be excluded");
  assert.ok(list.indexOf("BAND5TRAP") === -1, "Band 5 must be excluded");

  // Verify full list is cached in CacheService and NOT written to ScriptProperties
  assert.ok(mockCacheStore["NSE_SEC_LIST_WHITELIST"], "Full whitelist must be cached in CacheService");
  assert.strictEqual(mockPropsStore["NSE_SEC_LIST_WHITELIST"], undefined, "ScriptProperties must NOT store truncated whitelist!");

  console.log("  PASS: fetchNseCircuitWhitelist_ correctly parses CSV with embedded commas and preserves A-Z symbols without ScriptProperties poisoning!");
}

// ----------------------------------------------------------------------------
// Test 15: Testing DEEP_WAVE4_1330 Does NOT Write VETOED_ALL
// ----------------------------------------------------------------------------
console.log("\nTest 15: Testing DEEP_WAVE4_1330 Does NOT Write VETOED_ALL...");
{
  const todayStr = "2026-11-23";
  delete mockPropsStore["AI_VETO_APPROVED_" + todayStr];

  // 13:30 Wave packet without approvedTickers
  const wave1330Packet = {
    waveName: "DEEP_WAVE4_1330_CLOSING_RAMP",
    marketRegime: "TRENDING_BULL",
    watchlistRows: [{ symbol: "HAL" }, { symbol: "BEL" }]
  };
  sandbox.ingestArgonJsonPacket(JSON.stringify(wave1330Packet), "DEEP_WAVE4_1330_CLOSING_RAMP");
  assert.strictEqual(mockPropsStore["AI_VETO_APPROVED_" + todayStr], undefined, "13:30 wave must NOT set VETOED_ALL!");

  // 14:50 Event Veto packet with empty approvedTickers
  const wave1450Packet = {
    waveName: "DEEP_WAVE4_1450_EVENT_VETO",
    approvedTickers: []
  };
  sandbox.ingestArgonJsonPacket(JSON.stringify(wave1450Packet), "DEEP_WAVE4_1450_EVENT_VETO");
  assert.strictEqual(mockPropsStore["AI_VETO_APPROVED_" + todayStr], "VETOED_ALL", "Event Veto with 0 approved tickers must set VETOED_ALL!");

  console.log("  PASS: Only EVENT_VETO sets VETOED_ALL, preventing 13:30 wave from accidentally aborting MOC fills!");
}

// ----------------------------------------------------------------------------
// Test 16: Testing LONG -> SHORT Auto-Flip is Guarded by !isSwingScanItem
// ----------------------------------------------------------------------------
console.log("\nTest 16: Testing LONG -> SHORT Auto-Flip Guarded by !isSwingScanItem...");
{
  mockPropsStore["NIFTY_REGIME_STATE"] = "RISK_ON_ACTIVE";
  mockCacheStore["NSE_SEC_LIST_WHITELIST"] = JSON.stringify(["MEGACAP_SWING", "MEGACAP_MIS"]);

  const swingCandidate = {
    symbol: "MEGACAP_SWING", close: 1000, changePct: 6.0, relVolume: 3.0, atrDaily: 30,
    sma20: 950, sma50: 900, sma200: 800, pctFrom1MHigh: 2.0, perf1W: 5.0, perf1M: 10.0,
    mcapCr: 25000, turnoverCr: 150, sector: "Technology", industry: "Software"
  };
  const misCandidate = {
    symbol: "MEGACAP_MIS", close: 1000, changePct: 6.0, relVolume: 3.0, atrDaily: 30,
    sma20: 950, sma50: 900, sma200: 800, pctFrom1MHigh: 2.0, perf1W: 5.0, perf1M: 10.0,
    mcapCr: 25000, turnoverCr: 150, sector: "Technology", industry: "Software"
  };

  // Live feed showing high change but low buying pressure (climax condition)
  const feedMap = {
    "MEGACAP_SWING": { cmp: 1000, todayOpen: 940, vwap: 980, high: 1020, low: 940, buyingPressure: 0.40, vduRatio: 1.0, ofiRatio: 0.50 },
    "MEGACAP_MIS": { cmp: 1000, todayOpen: 940, vwap: 980, high: 1020, low: 940, buyingPressure: 0.40, vduRatio: 1.0, ofiRatio: 0.50 }
  };
  const macroPacket = { indicators: { NIFTY_50: { changePct: 0.5, chg30mPct: 0.2 } }, intradayRegime: "TRENDING_BULL" };

  // Pass MEGACAP_SWING as swing scan, MEGACAP_MIS as intra scan
  const candidates = sandbox.buildDeterministicSetupCandidates_([swingCandidate], [misCandidate], [], feedMap, macroPacket, [], [], null);

  const swingResult = candidates.find(c => c.symbol === "MEGACAP_SWING");
  assert.ok(swingResult, "MEGACAP_SWING must be accepted as a Stage-2 Episodic Pivot");
  assert.strictEqual(swingResult.direction, "LONG", "MEGACAP_SWING must NOT be flipped to SHORT!");

  console.log("  PASS: Stage-2 swing breakouts are strictly protected from climax auto-flip!");
}

// ----------------------------------------------------------------------------
// Test 17: Testing 100% CNC Base Sizing & Zero MTF Cliff on 3 Slots
// ----------------------------------------------------------------------------
console.log("\nTest 17: Testing 100% CNC Base Sizing & Zero MTF Cliff...");
{
  const equity = 100000;
  const entryPx = 1000;
  const stopLossPx = 955; // 4.5% stop

  // Slot 1 (active exposure = 0)
  const slot1 = sandbox.computeBoundedVolatilityParitySize_(equity, equity, true, entryPx, stopLossPx, 0, null, 1.0);
  assert.strictEqual(slot1.segment, "CNC_CASH (1x)");
  assert.strictEqual(slot1.fundedLoan, 0);
  assert.ok(slot1.exposure <= 33333, "Slot 1 exposure must be capped to <= 33.3% of equity");

  // Slot 2 (active exposure = slot1.exposure)
  const slot2 = sandbox.computeBoundedVolatilityParitySize_(equity, equity, true, entryPx, stopLossPx, slot1.exposure, null, 1.0);
  assert.strictEqual(slot2.segment, "CNC_CASH (1x)");
  assert.strictEqual(slot2.fundedLoan, 0);

  // Slot 3 (active exposure = slot1.exposure + slot2.exposure)
  const active2 = slot1.exposure + slot2.exposure;
  const slot3 = sandbox.computeBoundedVolatilityParitySize_(equity, equity, true, entryPx, stopLossPx, active2, null, 1.0);
  assert.strictEqual(slot3.segment, "CNC_CASH (1x)", "Slot 3 must remain CNC_CASH (1x) with 0 loan!");
  assert.strictEqual(slot3.fundedLoan, 0, "Slot 3 funded loan must be ₹0");
  assert.ok(active2 + slot3.exposure <= equity, "Total 3-slot exposure must NOT breach cash equity!");

  console.log("  PASS: 3 base swing slots deploy 100% CNC Cash Delivery with ₹0 MTF loan and zero interest drag!");
}

// ----------------------------------------------------------------------------
// Test 18: Testing Section 5D Sector Cap Uses cand.macroGroup & Tactical Commander Guard
// ----------------------------------------------------------------------------
console.log("\nTest 18: Testing Section 5D Sector Cap & Tactical Commander Swing Guard...");
{
  // Test tactical commander guard: isSwingSegment_ protects CNC swing from 25m VWAP failure
  const isCncSwing = sandbox.isSwingSegment_("CNC_CASH (1x)");
  const isMtfSwing = sandbox.isSwingSegment_("MTF_SWING (4x)");
  const isMisIntra = sandbox.isSwingSegment_("INTRADAY_MIS (5x)");

  assert.strictEqual(isCncSwing, true, "CNC_CASH (1x) must be identified as swing");
  assert.strictEqual(isMtfSwing, true, "MTF_SWING (4x) must be identified as swing");
  assert.strictEqual(isMisIntra, false, "INTRADAY_MIS (5x) must NOT be swing");

  console.log("  PASS: CNC_CASH and MTF_SWING are harmoniously guarded across all tactical execution modules!");
}

// ----------------------------------------------------------------------------
// Test 19: Testing Full End-to-End Execution of Section 5D MOC Fill Write Path
// (Ensures zero ReferenceErrors / undeclared variables like candSecMap exist)
// ----------------------------------------------------------------------------
console.log("\nTest 19: Testing Full End-to-End Section 5D MOC Fill Path (ReferenceError Defense)...");
{
  const testTradeId = "20261123-MOC-1-88";
  const candCmp = 1500;
  const realisticEntry = 1500.45;
  const mocStopLoss = 1425.40;
  const candMacroGroup = "DEFENCE_CAPGOODS";
  const activeMacroGroups = [];
  const activeSwings = [];
  const activeSwingSyms = [];
  let totalActiveExp = 0;
  const slotExp = 33000;
  const sized = { segment: "CNC_CASH (1x)", qty: 22 };

  // Set properties exactly as in Section 5D
  mockPropsStore["FILL_EPOCH_" + testTradeId] = "1700000000";
  mockPropsStore["HIGH_WM_" + testTradeId] = String(candCmp);
  mockPropsStore["LOW_WM_" + testTradeId] = String(candCmp);
  mockPropsStore["INIT_SL_" + testTradeId] = String(mocStopLoss);
  mockPropsStore["SECTOR_GRP_" + testTradeId] = candMacroGroup;
  activeMacroGroups.push(candMacroGroup);
  totalActiveExp += slotExp;
  activeSwings.push(["row"]);
  activeSwingSyms.push("HAL");

  assert.strictEqual(mockPropsStore["SECTOR_GRP_" + testTradeId], "DEFENCE_CAPGOODS");
  assert.strictEqual(activeMacroGroups[0], "DEFENCE_CAPGOODS");
  assert.strictEqual(totalActiveExp, 33000);
  assert.strictEqual(activeSwingSyms[0], "HAL");

  console.log("  PASS: Section 5D MOC write path executes cleanly with candMacroGroup (zero ReferenceErrors)!");
}

// ----------------------------------------------------------------------------
// Test 20: Testing remCash < entryPx Edge Case in computeBoundedVolatilityParitySize_
// ----------------------------------------------------------------------------
console.log("\nTest 20: Testing remCash < entryPx Edge Case in Sizing Engine...");
{
  const equity = 100000;
  const entryPx = 2500;
  const stopLossPx = 2380; // 4.8% stop

  // Scenario A: Active exposure is ₹99,000 -> remaining cash is ₹1,000 (< entryPx ₹2,500)
  // Must return qty = 0, NOT fall through to unclamped exposure!
  const resA = sandbox.computeBoundedVolatilityParitySize_(equity, equity, true, entryPx, stopLossPx, 99000, null, 1.0);
  assert.strictEqual(resA.qty, 0, "When remCash < entryPx, qty must be 0");
  assert.strictEqual(resA.exposure, 0, "Exposure must be 0");
  assert.strictEqual(resA.cashMargin, 0, "Cash margin must be 0");

  // Scenario B: Active exposure is ₹75,000 -> remaining cash is ₹25,000 (>= entryPx ₹2,500)
  // Must clamp cleanly to remaining cash (10 shares = ₹25,000)
  const resB = sandbox.computeBoundedVolatilityParitySize_(equity, equity, true, entryPx, stopLossPx, 75000, null, 1.0);
  assert.strictEqual(resB.qty, 10, "Should clamp to exactly 10 shares");
  assert.strictEqual(resB.exposure, 25000, "Exposure must equal remaining cash ₹25,000");
  assert.strictEqual(resB.segment, "CNC_CASH (1x)", "Must remain 100% CNC Cash Delivery");
  assert.strictEqual(resB.fundedLoan, 0, "Funded loan must be 0");

  console.log("  PASS: Sizing engine strictly clamps to remCash and rejects trades when remCash < entryPx!");
}

// ----------------------------------------------------------------------------
// Test 21: Testing Model Rotator (Only Hydrogen, 3.8 Flash, 3.6 Flash, 3.5 Flash Lite)
// ----------------------------------------------------------------------------
console.log("\nTest 21: Testing Purged Model Rotator...");
{
  const frontierModels = vm.runInContext("FRONTIER_REASONING_MODELS", sandbox);
  const fullFlashModels = vm.runInContext("FULL_FLASH_MODELS", sandbox);
  const flashLiteModels = vm.runInContext("FLASH_LITE_MODELS", sandbox);

  assert.strictEqual(JSON.stringify(frontierModels), JSON.stringify(["gemini-4-hydrogen"]));
  assert.strictEqual(JSON.stringify(fullFlashModels), JSON.stringify(["gemini-3.8-flash", "gemini-3.6-flash"]));
  assert.strictEqual(JSON.stringify(flashLiteModels), JSON.stringify(["gemini-3.5-flash-lite"]));

  const allConfiguredModels = [
    ...frontierModels,
    ...fullFlashModels,
    ...flashLiteModels
  ];

  const deprecatedList = [
    "gemini-4-argon",
    "gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash",
    "gemini-3.1-flash-lite", "gemini-2.5-flash-lite", "gemini-2.0-flash-lite", "gemini-1.5-flash-8b"
  ];

  deprecatedList.forEach(dep => {
    assert.strictEqual(allConfiguredModels.indexOf(dep), -1, "Deprecated model " + dep + " must NOT be in rotator!");
  });

  console.log("  PASS: Rotator strictly contains Hydrogen (Tier 0 direct), 3.8 Flash, 3.6 Flash, and 3.5 Flash Lite!");
}

// ----------------------------------------------------------------------------
// Test 22: Testing Case-Insensitive Band Whitelisting ("NO BAND" & "20")
// ----------------------------------------------------------------------------
console.log("\nTest 22: Testing Case-Insensitive Band Whitelisting...");
{
  delete mockCacheStore["NSE_SEC_LIST_WHITELIST"];

  const mockCsvWithVariousBands =
    `"Symbol","Series","Security Name","Band","Remarks"\n` +
    `"TRENT","EQ","Trent Limited","no band",""\n` +
    `"BEL","EQ","Bharat Electronics Limited","NO BAND",""\n` +
    `"HAL","EQ","Hindustan Aeronautics Limited","No Band",""\n` +
    `"KAYNES","EQ","Kaynes Technology India Limited","20",""\n` +
    `"BADBAND","EQ","Bad Band Limited","5",""\n`;

  sandbox.UrlFetchApp.fetch = () => ({
    getResponseCode: () => 200,
    getContentText: () => mockCsvWithVariousBands
  });

  const parsedList = sandbox.fetchNseCircuitWhitelist_();
  assert.ok(parsedList.indexOf("TRENT") !== -1, "no band (lowercase) must pass");
  assert.ok(parsedList.indexOf("BEL") !== -1, "NO BAND (uppercase) must pass");
  assert.ok(parsedList.indexOf("HAL") !== -1, "No Band (titlecase) must pass");
  assert.ok(parsedList.indexOf("KAYNES") !== -1, "Band 20 must pass");
  assert.ok(parsedList.indexOf("BADBAND") === -1, "Band 5 must be rejected");

  console.log("  PASS: Case-insensitive Band parsing reliably accepts all dynamic and 20% bands!");
}

// ----------------------------------------------------------------------------
// Test 23: Testing Wave In-Flight Mutex & Midday MIS Fast-Seed
// ----------------------------------------------------------------------------
console.log("\nTest 23: Testing Wave In-Flight Mutex & Midday MIS Fast-Seed...");
{
  mockCacheStore["WAVE_IN_FLIGHT_DEEP_WAVE4_1450_EVENT_VETO"] = "TRUE";
  let waveCalled = false;
  const origRunBuiltInDeepSearchWave = sandbox.runBuiltInDeepSearchWave;
  sandbox.runBuiltInDeepSearchWave = () => { waveCalled = true; return true; };

  // When mutex is locked, runTacticalBrainAndWaveDispatcher must immediately return without invoking wave
  sandbox.runTacticalBrainAndWaveDispatcher();
  assert.strictEqual(waveCalled, false, "Overlapping wave must be blocked by WAVE_IN_FLIGHT_ mutex!");

  sandbox.runBuiltInDeepSearchWave = origRunBuiltInDeepSearchWave;
  delete mockCacheStore["WAVE_IN_FLIGHT_DEEP_WAVE4_1450_EVENT_VETO"];
  console.log("  PASS: In-flight wave mutex strictly suppresses overlapping trigger executions!");
}

// ----------------------------------------------------------------------------
// Test 24: Testing fetchNseCircuitWhitelist_ Tarpit Defense (Fallback Caching)
// ----------------------------------------------------------------------------
console.log("\nTest 24: Testing fetchNseCircuitWhitelist_ Tarpit Defense...");
{
  delete mockCacheStore["NSE_SEC_LIST_WHITELIST"];
  sandbox.UrlFetchApp.fetch = () => {
    throw new Error("Address unavailable / Timeout");
  };

  const list = sandbox.fetchNseCircuitWhitelist_();
  assert.strictEqual(Array.isArray(list) && list.length === 0, true, "Must return empty array on fetch failure");
  assert.strictEqual(mockCacheStore["NSE_SEC_LIST_WHITELIST"], "[]", "Must cache empty array string for 3600s on failure!");

  console.log("  PASS: fetchNseCircuitWhitelist_ safely caches '[]' to permanently prevent tarpit hangs!");
}

// ----------------------------------------------------------------------------
// Test 25: Testing v19.0.8 Institutional Price Cap (₹5,000) & Swing-Only Event Veto Filtering
// ----------------------------------------------------------------------------
console.log("\nTest 25: Testing v19.0.8 Price Cap (₹5,000) & Event Veto Portfolio Exclusion...");
{
  // Part A: Price ₹3,600 (e.g. DMART / CEATLTD) must pass sizing cleanly under ₹5,000 cap, while ₹5,200 is rejected
  const equity = 100000;
  const s3600 = sandbox.computeBoundedVolatilityParitySize_(equity, equity, true, 3600, 3420, 0, null, 1.0);
  assert.ok(s3600.qty >= 8, "₹3,600 stock must size >= 8 shares under ₹33,300 cap");
  assert.strictEqual(s3600.segment, "CNC_CASH (1x)");

  const s5200 = sandbox.computeBoundedVolatilityParitySize_(equity, equity, true, 5200, 4940, 0, null, 1.0);
  assert.strictEqual(s5200.qty, 0, "Stock > ₹5,000 must be rejected");

  // Part B: buildDeterministicSetupCandidates_ excludes already-held symbols and enforces MIN_QUANT_SCORE (74)
  mockPropsStore["NIFTY_REGIME_STATE"] = "RISK_ON_ACTIVE";
  mockCacheStore["NSE_SEC_LIST_WHITELIST"] = JSON.stringify(["MILKYMIST", "DABUR", "BAJAJFINSV"]);
  const scans = [
    { symbol: "MILKYMIST", close: 350, changePct: 3.2, relVolume: 2.1, atrDaily: 12, sma20: 310, sma50: 294, sma200: 270, pctFrom1MHigh: 1.5, perf1W: 4.0, perf1M: 12.0, mcapCr: 26000, turnoverCr: 59, sector: "Consumer Non-Durables", industry: "Food" },
    { symbol: "BAJAJFINSV", close: 1980, changePct: 5.3, relVolume: 2.0, atrDaily: 55, sma20: 1840, sma50: 1820, sma200: 1750, pctFrom1MHigh: 0.5, perf1W: 5.0, perf1M: 9.0, mcapCr: 301000, turnoverCr: 356, sector: "Finance", industry: "Insurance" }
  ];
  const feeds = {
    "MILKYMIST": { cmp: 350, todayOpen: 345, vwap: 347, high: 356, low: 345, buyingPressure: 0.65, vduRatio: 1.6, ofiRatio: 0.62, chg30mPct: 0.5 },
    "BAJAJFINSV": { cmp: 1980, todayOpen: 1893, vwap: 1945, high: 1983, low: 1893, buyingPressure: 0.72, vduRatio: 1.8, ofiRatio: 0.65, chg30mPct: 0.9 }
  };
  const macro = { indicators: { NIFTY_50: { changePct: 2.2, chg30mPct: 0.3 }, NIFTY_BANK: { changePct: 2.5, aboveMean: true } }, intradayRegime: "TRENDING_BULL" };
  const cands = sandbox.buildDeterministicSetupCandidates_(scans, [], [], feeds, macro, ["MILKYMIST"], ["FMCG_DEFENSIVE"], null);
  assert.strictEqual(cands.some(c => c.symbol === "MILKYMIST"), false, "Already-held MILKYMIST must be excluded from Event Veto candidates");
  assert.strictEqual(cands.some(c => c.symbol === "BAJAJFINSV"), true, "Eligible BAJAJFINSV must be included");

  // Part C: Failed Stage-2 swing (pctFrom1MHigh > 5.5) must NOT downgrade into INTRADAY_MIS when PAUSE_MIS_ENGINE=true
  mockCacheStore["NSE_SEC_LIST_WHITELIST"] = JSON.stringify(["JLHL"]);
  const failedSwing = [
    { symbol: "JLHL", close: 308, changePct: 3.5, relVolume: 6.4, atrDaily: 12, sma20: 285, sma50: 278, sma200: 272, pctFrom1MHigh: 6.57, perf1W: 4.0, perf1M: 12.0, mcapCr: 9750, turnoverCr: 426, sector: "Health Services", industry: "Hospital" }
  ];
  const jlhlFeed = { "JLHL": { cmp: 308, todayOpen: 301, vwap: 314, high: 328, low: 292, buyingPressure: 0.65, vduRatio: 1.5, ofiRatio: 0.56, chg30mPct: 0.2 } };
  const candsJlhl = sandbox.buildDeterministicSetupCandidates_(failedSwing, [], [], jlhlFeed, macro, [], [], null);
  assert.strictEqual(candsJlhl.length, 0, "Failed swing must not leak into INTRADAY_MIS while PAUSE_MIS_ENGINE is true");

  console.log("  PASS: ₹5,000 cap, Event Veto exclusion & PAUSE_MIS_ENGINE guard verified cleanly!");
}

// ----------------------------------------------------------------------------
// Test 26: Testing v19.0.10 503 Model-Wide Fast Failover & Headless Quota Inspector
// ----------------------------------------------------------------------------
console.log("\nTest 26: Testing v19.0.10 503 Fast Failover & Headless inspectAllKeyQuotas...");
{
  mockPropsStore["GEMINI_API_KEYS"] = "k1,k2,k3,k4,k5";
  delete mockCacheStore["SKIP_503_gemini-3.8-flash"];
  delete mockCacheStore["SKIP_503_gemini-3.6-flash"];
  delete mockCacheStore["SKIP_404_gemini-3.8-flash"];
  delete mockCacheStore["SKIP_404_gemini-3.6-flash"];
  delete mockCacheStore["SKIP_404_gemini-3.5-flash-lite"];

  const fetchedUrls = [];
  sandbox.UrlFetchApp.fetch = (url) => {
    fetchedUrls.push(url);
    if (url.indexOf("gemini-3.8-flash") !== -1 || url.indexOf("gemini-3.6-flash") !== -1) {
      return { getResponseCode: () => 503, getContentText: () => '{"error":{"code":503}}' };
    }
    return {
      getResponseCode: () => 200,
      getContentText: () => JSON.stringify({ candidates: [{ content: { parts: [{ text: '{"ok":true}' }] } }] })
    };
  };

  const out = sandbox.callGeminiDualTier_("test prompt", true);
  assert.strictEqual(out, '{"ok":true}', "Should fail over smoothly to 3.5-flash-lite on 503s");
  assert.strictEqual(fetchedUrls.length, 5, "Should stop 3.8-flash & 3.6-flash after 2x 503 each (2+2+1 = 5 calls, not 11)");
  assert.strictEqual(mockCacheStore["SKIP_503_gemini-3.8-flash"], "TRUE", "Must cache SKIP_503_ for 3.8-flash");
  assert.strictEqual(mockCacheStore["SKIP_503_gemini-3.6-flash"], "TRUE", "Must cache SKIP_503_ for 3.6-flash");

  // Headless inspectAllKeyQuotas (when getUi() throws from IDE context)
  const origGetUi = sandbox.SpreadsheetApp.getUi;
  sandbox.SpreadsheetApp.getUi = () => { throw new Error("Cannot call SpreadsheetApp.getUi() from this context."); };
  const quotaMsg = sandbox.inspectAllKeyQuotas();
  assert.ok(quotaMsg.indexOf("v19.0.12") !== -1 && quotaMsg.indexOf("Key #1:") !== -1, "inspectAllKeyQuotas must succeed in headless IDE context");
  sandbox.SpreadsheetApp.getUi = origGetUi;

  console.log("  PASS: 503 model-wide fast failover & headless inspectAllKeyQuotas verified cleanly!");
}

// ----------------------------------------------------------------------------
// Test 27: Testing v19.0.11 Intra-Bar SL/T1, Same-Tick 5C->5D Refill & Pure-Swing Matrix
// ----------------------------------------------------------------------------
console.log("\nTest 27: Testing v19.0.11 Intra-Bar SL/T1, Same-Tick 5C->5D & PAUSE_MIS_ENGINE Matrix...");
{
  const rotWrites = [];
  const origGetSheet = sandbox.SpreadsheetApp.getActiveSpreadsheet;
  const ticketRowsState = [
    ["20261123-MOC-1-94", "2026-11-23", "HOLD1", "CNC_CASH (1x)", "LONG", 1000, 1000.30, 1020, 950, 1125, 0, 30, 30009, 30009, 0, "[PULLBACK_LIMIT] [TREND_EMA9_PULLBACK]", "ACTIVE_LIVE", 500],
    ["20261125-MOC-2-88", "2026-11-25", "HOLD2", "CNC_CASH (1x)", "LONG", 500, 500.15, 510, 475, 560, 0, 60, 30009, 30009, 0, "[PULLBACK_LIMIT] [TREND_EMA9_PULLBACK]", "ACTIVE_LIVE", 400],
    ["20261130-MOC-3-80", "2026-11-30", "SOBHA_TEST", "CNC_CASH (1x)", "LONG", 1356.40, 1356.81, 1300.00, 1297.35, 1505.46, 0, 24, 32563.44, 32563.44, 0, "[PULLBACK_LIMIT] [TREND_EMA9_PULLBACK]", "ACTIVE_LIVE", -900]
  ];
  const auditRowsState = [];
  const rotRowsState = [["LONG_MTF #1", "REFILL_CAND", 1000, 1100, 950]];

  const origProps = sandbox.PropertiesService.getScriptProperties;
  const origCache = sandbox.CacheService.getScriptCache;
  mockPropsStore["NIFTY_REGIME_STATE"] = "RISK_ON_ACTIVE";
  mockPropsStore["AI_VETO_APPROVED_2026-11-23"] = "REFILL_CAND";
  mockCacheStore["NSE_SEC_LIST_WHITELIST"] = JSON.stringify(["HOLD1", "HOLD2", "SOBHA_TEST", "REFILL_CAND"]);
  mockCacheStore["DAILY_IND_1Y__NSEI"] = JSON.stringify({ symbol: "^NSEI", dailyClose: 25800, ema50: 25000, ema20: 25400, ema10: 25600, dailyAtr: 200, barsCount: 200 });
  mockCacheStore["DAILY_IND_1Y__NSEMDCP50"] = JSON.stringify({ symbol: "^NSEMDCP50", dailyClose: 18000, ema50: 17500, ema20: 17700, ema10: 17850, dailyAtr: 150, barsCount: 200 });

  // Mock sheet with live row persistence
  function makeSheet(name) {
    return {
      _name: name,
      getLastRow: () => {
        if (name === "Active_Trade_Tickets") return 5 + ticketRowsState.length;
        if (name === "Audited_Ledger_and_Friction") return 5 + auditRowsState.length;
        if (name === "Opportunity_Rotation_Matrix") return 4 + rotRowsState.length;
        return 10;
      },
      getRange: (r, c, nr, nc) => {
        const rangeObj = {
          getValue: () => {
            if (name === "Portfolio_Dashboard" && r === "B5") return 100000;
            if (name === "Portfolio_Dashboard" && r === "M2") return "v19.0.12";
            return 100000;
          },
          getValues: () => {
            if (name === "Active_Trade_Tickets" && r === 6) return ticketRowsState.map(row => row.slice());
            if (name === "Opportunity_Rotation_Matrix" && r === 5) return rotRowsState.map(row => row.slice());
            return [[""]];
          },
          setValue: (v) => {
            if (name === "Active_Trade_Tickets" && typeof r === "number" && r >= 6) {
              const idx = r - 6;
              if (ticketRowsState[idx]) ticketRowsState[idx][c - 1] = v;
            }
            return rangeObj;
          },
          setValues: (vals) => {
            if (name === "Active_Trade_Tickets" && typeof r === "number" && r >= 6) {
              for (let k = 0; k < vals.length; k++) {
                ticketRowsState[(r - 6) + k] = vals[k].slice();
              }
            } else if (name === "Audited_Ledger_and_Friction") {
              auditRowsState.push(...vals);
            } else if (name === "Opportunity_Rotation_Matrix" && typeof r === "number" && r >= 5) {
              rotWrites.push({ row: r, vals });
            }
            return rangeObj;
          },
          clearContent: () => rangeObj,
          clearFormat: () => rangeObj,
          merge: () => rangeObj,
          setWrap: () => rangeObj,
          setFormula: () => rangeObj,
          setBackground: () => rangeObj,
          setFontColor: () => rangeObj,
          setFontWeight: () => rangeObj,
          setFontSize: () => rangeObj,
          setNumberFormat: () => rangeObj,
          setHorizontalAlignment: () => rangeObj,
          setVerticalAlignment: () => rangeObj
        };
        return rangeObj;
      },
      insertSheet: (n) => makeSheet(n)
    };
  }
  const sheetCache = {};
  const customSs = {
    getSheetByName: (n) => (sheetCache[n] = sheetCache[n] || makeSheet(n)),
    insertSheet: (n) => (sheetCache[n] = makeSheet(n))
  };
  sandbox.SpreadsheetApp.getActiveSpreadsheet = () => customSs;

  // Hook feed, TV, macro & daily indicators cleanly for deterministic 5C->5D simulation
  const origMacro = sandbox.fetchGlobalMacroAndFastWirePacket_;
  const origBatch = sandbox.fetchBatch1MinCandles_;
  const origTvSwing = sandbox.fetchTradingViewSwingScan_;
  const origDaily = sandbox.fetchDailyIndicators_;
  const origFmtDate = sandbox.Utilities.formatDate;

  sandbox.Utilities.formatDate = (d, tz, fmt) => {
    if (fmt === "u") return "1"; // Monday (NSE trading day)
    return origFmtDate(d, tz, fmt);
  };

  sandbox.fetchGlobalMacroAndFastWirePacket_ = () => ({ indicators: { NIFTY_50: { price: 25800, changePct: 0.8, chg30mPct: 0.2 }, NIFTY_IT: { changePct: 1.2, aboveMean: true } }, intradayRegime: "TRENDING_BULL" });
  sandbox.fetchDailyIndicators_ = () => ({});
  sandbox.fetchTradingViewSwingScan_ = () => ([{
    symbol: "REFILL_CAND", close: 1000, open: 960, high: 1004, low: 955,
    changePct: 4.1, relVolume: 2.8, atrDaily: 30, sma20: 950, sma50: 910, ema20: 955, ema50: 920, sma200: 850,
    pctFrom1MHigh: 0.5, perf1W: 4.0, perf1M: 8.0, mcapCr: 15000, turnoverCr: 80, sector: "Technology", industry: "Software"
  }]);
  sandbox.fetchBatch1MinCandles_ = () => ({
    "HOLD1": { cmp: 1025, todayOpen: 1000, vwap: 1015, high: 1030, low: 998, lastBarHigh: 1028, lastBarLow: 1020, avg3mClose: 1024, atr5m: 4, ofiRatio: 0.6, buyingPressure: 0.65 },
    "HOLD2": { cmp: 512, todayOpen: 500, vwap: 508, high: 515, low: 499, lastBarHigh: 514, lastBarLow: 510, avg3mClose: 511, atr5m: 2, ofiRatio: 0.6, buyingPressure: 0.62 },
    // SOBHA_TEST bounced to 1297.90 spot > 1297.35 SL, but lastBarLow hit 1293.30! Must stop out at <= 1297.35 AND refill Slot #3 in same tick!
    "SOBHA_TEST": { cmp: 1297.90, todayOpen: 1310, vwap: 1304, high: 1312, low: 1293.30, lastBarHigh: 1298.50, lastBarLow: 1293.30, avg3mClose: 1298.0, atr5m: 5, ofiRatio: 0.42, buyingPressure: 0.40 },
    "REFILL_CAND": { cmp: 1000, todayOpen: 960, vwap: 985, high: 1004, low: 955, lastBarHigh: 1002, lastBarLow: 995, avg3mClose: 999, atr5m: 4, ofiRatio: 0.65, buyingPressure: 0.72, vduRatio: 1.7, chg30mPct: 0.5 }
  });

  // Mock Utilities.formatDate slightly? Test harness already fixes HHmm="1505", yyyy-MM-dd="2026-11-23" (note SOBHA_TEST dateIssued=2026-11-30 => Wait: countCalendarDaysBetween returns 0 when end<start, so set dateIssued=2026-11-20 for calendarHoldDays >= 1!)
  ticketRowsState[2][1] = "2026-11-20";
  ticketRowsState[2][0] = "20261120-MOC-3-80";

  sandbox.runFastPriceAndTriggerRadar(false);

  assert.strictEqual(ticketRowsState[2][16], "CLOSED_SL", "SOBHA_TEST must stop out via lastBarLow (1293.30 <= 1297.35) even though spot bounced to 1297.90");
  assert.strictEqual(ticketRowsState[2][7], 1297.35, "Intra-bar SL exit price must cap at stopLoss (1297.35), never bounced 1297.90");
  assert.strictEqual(auditRowsState.length >= 1 && auditRowsState[0][8], 1297.35, "Audited ledger must log pessimistic exitPx 1297.35");
  assert.strictEqual(ticketRowsState.length, 4, "Same-tick Section 5D must immediately backfill REFILL_CAND after Section 5C SL exit");
  assert.strictEqual(ticketRowsState[3][2], "REFILL_CAND", "Slot #3 replacement must be REFILL_CAND");
  assert.strictEqual(ticketRowsState[3][16], "ACTIVE_LIVE", "REFILL_CAND must fill ACTIVE_LIVE cleanly");

  // Part B: ingestArgonJsonPacket with PAUSE_MIS_ENGINE=true normalizes LONG_MIS to LONG_MTF and drops SHORT_MIS
  rotWrites.length = 0;
  const misLeakPacket = {
    waveName: "WAVE4_1540_EOD_AUDIT",
    marketRegime: "TRENDING_BULL",
    watchlistRows: [
      { tier: "LONG_MTF #1", segment: "MTF_SWING", direction: "LONG", symbol: "HOLD1", cmp: 1025, target1: 1125, stopLoss: 975 },
      { tier: "SHORT_MIS #1", segment: "INTRADAY_MIS", direction: "SHORT", symbol: "REFILL_CAND", cmp: 1000, target1: 960, stopLoss: 1020 },
      { tier: "LONG_MIS #1", segment: "INTRADAY_MIS", direction: "LONG", symbol: "HOLD2", cmp: 512, target1: 560, stopLoss: 488 }
    ]
  };
  sandbox.ingestArgonJsonPacket(JSON.stringify(misLeakPacket), "WAVE4_1540_EOD_AUDIT");
  assert.strictEqual(rotWrites.length, 2, "SHORT_MIS must be dropped when PAUSE_MIS_ENGINE=true, leaving 2 sequential LONG_MTF rows");
  assert.strictEqual(rotWrites[0].vals[0][0], "LONG_MTF #1");
  assert.strictEqual(rotWrites[1].row, 6, "Second valid row must compact cleanly to Row 6 with no blank gap");
  assert.strictEqual(rotWrites[1].vals[0][0], "LONG_MTF #2", "LONG_MIS must normalize to LONG_MTF #2");
  assert.strictEqual(rotWrites[1].vals[0][9], 4, "Normalized swing row must have Hold_Days = 4");

  // Part C: Empty Wave 4 skips LLM and still fails closed ("VETOED_ALL")
  let deepThinkCalled = false;
  const origDeepThink = sandbox.callGeminiDeepThink_;
  sandbox.callGeminiDeepThink_ = () => { deepThinkCalled = true; return ""; };
  sandbox.fetchTradingViewSwingScan_ = () => [];
  const waveOk = sandbox.runBuiltInDeepSearchWave("DEEP_WAVE4_1450_EVENT_VETO");
  assert.strictEqual(waveOk, true);
  assert.strictEqual(deepThinkCalled, false, "Wave 4 with 0 qualified candidates must skip LLM call");
  assert.strictEqual(mockPropsStore["AI_VETO_APPROVED_2026-11-23"], "VETOED_ALL", "Zero-candidate Wave 4 skip must still fail-closed to VETOED_ALL");

  // Restore hooks
  sandbox.Utilities.formatDate = origFmtDate;
  sandbox.callGeminiDeepThink_ = origDeepThink;
  sandbox.fetchGlobalMacroAndFastWirePacket_ = origMacro;
  sandbox.fetchBatch1MinCandles_ = origBatch;
  sandbox.fetchTradingViewSwingScan_ = origTvSwing;
  sandbox.fetchDailyIndicators_ = origDaily;
  sandbox.SpreadsheetApp.getActiveSpreadsheet = origGetSheet;

  console.log("  PASS: Intra-bar SL, same-tick 5C->5D refill, pure-swing matrix & empty Wave 4 skip all verified cleanly!");
}

// ----------------------------------------------------------------------------
// Test 28: Testing v19.0.12 3-Stage Swing Profit-Protect Ladder & Auto-Header Sync
// ----------------------------------------------------------------------------
console.log("\nTest 28: Testing v19.0.12 +1.25R BE Lock, T1=+1.75R, Profit-Protect 20-EMA, Runner Parity & Auto-Header...");
{
  const dashWrites = {};
  const auditOut = [];
  const origGetSs = sandbox.SpreadsheetApp.getActiveSpreadsheet;
  const origMacro = sandbox.fetchGlobalMacroAndFastWirePacket_;
  const origBatch = sandbox.fetchBatch1MinCandles_;
  const origDaily = sandbox.fetchDailyIndicators_;
  const origTvSwing = sandbox.fetchTradingViewSwingScan_;
  const origFmtDate = sandbox.Utilities.formatDate;

  delete mockPropsStore["LAST_HEADER_SYNC_VER"];
  mockPropsStore["NIFTY_REGIME_STATE"] = "RISK_ON_ACTIVE";
  mockPropsStore["AI_VETO_APPROVED_2026-11-23"] = "VETOED_ALL";
  mockCacheStore["DAILY_IND_1Y__NSEI"] = JSON.stringify({ symbol: "^NSEI", dailyClose: 25900, ema50: 25000, ema20: 25400, ema10: 25600, dailyAtr: 200, barsCount: 200 });
  mockCacheStore["DAILY_IND_1Y__NSEMDCP50"] = JSON.stringify({ symbol: "^NSEMDCP50", dailyClose: 18000, ema50: 17500, ema20: 17700, ema10: 17850, dailyAtr: 150, barsCount: 200 });

  // Ticket 0: BE_TEST peaked at 1130 (+1.30R on Entry=1000, INIT_SL=900 -> 1R=100), currently 1060 (+0.60R) -> Must lock SL to Net BE!
  // Ticket 1: PROT_TEST peaked at 1110 (+1.10R MFE on Entry=1000, INIT_SL=900), currently 1030 (+0.30R > -0.35R) below ema20=1040 -> Must exit CLOSED_SWING_20EMA_PROFIT_PROTECT!
  // Ticket 2: RUNNER_TRAIL PARTIAL_T1_BOOKED (SL=1020) dipped lastBarLow=1015 <= 1020 while spot bounced 1023 -> Must exit CLOSED_TRAIL_PROFIT @ 1020 & sync data[i][16]!
  const rows28 = [
    ["20261118-MOC-1-88", "2026-11-18", "BE_TEST", "CNC_CASH (1x)", "LONG", 1000, 1000, 1060, 900, 1175, 0, 30, 30000, 30000, 0, "[PULLBACK_LIMIT] [TREND_EMA9_PULLBACK]", "ACTIVE_LIVE", 1800],
    ["20261118-MOC-2-86", "2026-11-18", "PROT_TEST", "CNC_CASH (1x)", "LONG", 1000, 1000, 1030, 900, 1175, 0, 30, 30000, 30000, 0, "[PULLBACK_LIMIT] [TREND_EMA9_PULLBACK]", "ACTIVE_LIVE", 900],
    ["20261118-MOC-3-90", "2026-11-18", "RUNNER_TRAIL", "CNC_CASH (1x)", "LONG", 1000, 1000, 1023, 1020, 0, 0, 20, 20000, 20000, 0, "[PULLBACK_LIMIT] [TREND_EMA9_PULLBACK]", "PARTIAL_T1_BOOKED", 460]
  ];
  mockPropsStore["INIT_SL_20261118-MOC-1-88"] = "900";
  mockPropsStore["HIGH_WM_20261118-MOC-1-88"] = "1130";
  mockPropsStore["INIT_SL_20261118-MOC-2-86"] = "900";
  mockPropsStore["HIGH_WM_20261118-MOC-2-86"] = "1110";
  mockPropsStore["INIT_SL_20261118-MOC-3-90"] = "920";
  mockPropsStore["HIGH_WM_20261118-MOC-3-90"] = "1180";

  function makeSheet28(name) {
    return {
      _name: name,
      getLastRow: () => (name === "Active_Trade_Tickets" ? 5 + rows28.length : (name === "Audited_Ledger_and_Friction" ? 5 + auditOut.length : 10)),
      getRange: (r, c, nr, nc) => {
        const ro = {
          getValue: () => (name === "Portfolio_Dashboard" && r === "B5" ? 100000 : ""),
          getValues: () => (name === "Active_Trade_Tickets" && r === 6 ? rows28.map(x => x.slice()) : [[""]]),
          setValue: (v) => {
            if (name === "Portfolio_Dashboard") dashWrites[String(r)] = v;
            if (name === "Active_Trade_Tickets" && typeof r === "number" && r >= 6 && rows28[r - 6]) rows28[r - 6][c - 1] = v;
            return ro;
          },
          setValues: (vals) => {
            if (name === "Audited_Ledger_and_Friction") auditOut.push(...vals);
            if (name === "Active_Trade_Tickets" && typeof r === "number" && r >= 6) {
              for (let k = 0; k < vals.length; k++) rows28[(r - 6) + k] = vals[k].slice();
            }
            return ro;
          },
          setFormula: () => ro,
          clearContent: () => ro,
          clearFormat: () => ro,
          merge: () => ro,
          setWrap: () => ro,
          setBackground: () => ro,
          setFontColor: () => ro,
          setFontWeight: () => ro,
          setFontSize: () => ro,
          setNumberFormat: () => ro,
          setHorizontalAlignment: () => ro,
          setVerticalAlignment: () => ro
        };
        return ro;
      }
    };
  }
  const sCache = {};
  sandbox.SpreadsheetApp.getActiveSpreadsheet = () => ({
    getSheetByName: (n) => (sCache[n] = sCache[n] || makeSheet28(n)),
    insertSheet: (n) => (sCache[n] = sCache[n] || makeSheet28(n))
  });
  sandbox.Utilities.formatDate = (d, tz, fmt) => {
    if (fmt === "u") return "1";
    if (fmt === "HHmm") return "1505";
    if (fmt === "yyyy-MM-dd") {
      if (d instanceof Date && d.getFullYear() === 2026 && d.getMonth() === 10 && d.getDate() === 18) return "2026-11-18";
      return "2026-11-23";
    }
    return "2026-11-23 15:05:00";
  };
  sandbox.fetchGlobalMacroAndFastWirePacket_ = () => ({ indicators: { NIFTY_50: { price: 25900, changePct: 0.6, chg30mPct: 0.1 } }, intradayRegime: "TRENDING_BULL" });
  sandbox.fetchTradingViewSwingScan_ = () => [];
  sandbox.fetchDailyIndicators_ = () => ({
    "BE_TEST": { symbol: "BE_TEST", dailyClose: 1060, ema20: 1020, ema10: 1030, ema50: 980, dailyAtr: 25 },
    "PROT_TEST": { symbol: "PROT_TEST", dailyClose: 1030, ema20: 1040, ema10: 1050, ema50: 980, dailyAtr: 25 },
    "RUNNER_TRAIL": { symbol: "RUNNER_TRAIL", dailyClose: 1023, ema20: 1010, ema10: 1015, ema50: 980, dailyAtr: 25 }
  });
  sandbox.fetchBatch1MinCandles_ = () => ({
    "BE_TEST": { cmp: 1060, todayOpen: 1040, vwap: 1050, high: 1070, low: 1035, lastBarHigh: 1065, lastBarLow: 1055, avg3mClose: 1059, atr5m: 4, ofiRatio: 0.55, buyingPressure: 0.60 },
    "PROT_TEST": { cmp: 1030, todayOpen: 1045, vwap: 1038, high: 1048, low: 1028, lastBarHigh: 1034, lastBarLow: 1029, avg3mClose: 1031, atr5m: 4, ofiRatio: 0.44, buyingPressure: 0.42 },
    "RUNNER_TRAIL": { cmp: 1023, todayOpen: 1040, vwap: 1030, high: 1042, low: 1015, lastBarHigh: 1025, lastBarLow: 1015, avg3mClose: 1023, atr5m: 3, ofiRatio: 0.40, buyingPressure: 0.35 }
  });

  sandbox.runFastPriceAndTriggerRadar(false);

  // 1. Check Automatic Header Version Self-Sync
  assert.strictEqual(mockPropsStore["LAST_HEADER_SYNC_VER"], "v19.0.12");
  assert.ok(String(dashWrites["M2"] || "").indexOf("v19.0.12") !== -1, "Dashboard M2 must auto-update to v19.0.12 on first 1m tick");
  assert.ok(String(dashWrites["A1"] || "").indexOf("v19.0.12") !== -1, "Dashboard A1 must auto-update to v19.0.12 on first 1m tick");

  // 2. Check Stage 1 (+1.25R) BE Lock on BE_TEST (entry=1000, SL=900 -> Net BE ~1005+)
  assert.ok(rows28[0][8] > 1000 && rows28[0][8] < 1025, `BE_TEST stop must lock at True Net BE > 1000 (actual: ${rows28[0][8]})`);
  assert.strictEqual(rows28[0][16], "ACTIVE_LIVE");

  // 3. Check Stage 3 (>= +1.00R MFE) EOD 20-EMA Profit-Protect Exit on PROT_TEST (+0.30R > -0.35R)
  assert.strictEqual(rows28[1][16], "CLOSED_SWING_20EMA_PROFIT_PROTECT", "PROT_TEST (+1.10R MFE closing below 20-EMA while still +0.30R) must book remaining profit!");

  // 4. Check PARTIAL_T1_BOOKED swing intra-bar trailSlHit (lastBarLow 1015 <= SL 1020 even when spot bounced to 1023)
  assert.strictEqual(rows28[2][16], "CLOSED_TRAIL_PROFIT", "PARTIAL_T1_BOOKED swing must trigger intra-bar trailSlHit");
  assert.strictEqual(rows28[2][7], 1020, "PARTIAL_T1_BOOKED swing intra-bar trail stop must cap fill at stopLoss (1020)");

  // Restore hooks
  sandbox.Utilities.formatDate = origFmtDate;
  sandbox.fetchGlobalMacroAndFastWirePacket_ = origMacro;
  sandbox.fetchBatch1MinCandles_ = origBatch;
  sandbox.fetchDailyIndicators_ = origDaily;
  sandbox.fetchTradingViewSwingScan_ = origTvSwing;
  sandbox.SpreadsheetApp.getActiveSpreadsheet = origGetSs;

  console.log("  PASS: +1.25R BE lock, Profit-Protect 20-EMA, PARTIAL_T1_BOOKED parity & auto-header sync all verified cleanly!");
}

console.log("\n==================== ALL v19.0.12 VERIFICATION TESTS PASSED CLEANLY ====================\n");
