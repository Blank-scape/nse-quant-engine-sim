import json
import os
import pandas as pd
import pytest

from scripts.v20.gemini_underwriter import (
    run_underwriter_pipeline,
    score_counterfactual_vetoes,
    summarize_veto_precision_30d,
    UNDERWRITER_RESPONSE_SCHEMA,
)
from scripts.v20.pre_moc_underwrite import run_pre_moc_underwrite
from scripts.v20.moc_execute import run_moc_execute
from scripts.v20.eod_bhavcopy_audit import run_eod_bhavcopy_audit
from scripts.v20.state_store import EventStore


def _sample_finalists():
    return [
        {
            "symbol": "TESTA",
            "company_name": "Test Alpha Ltd",
            "industry": "Electronic Equip",
            "swing_alpha_score": 88.5,
            "perf_6m": 0.42,
            "pct_from_52w_high": 2.5,
            "atr5_atr20_ratio": 0.71,
            "deliv_pct_5d": 58.2,
            "next_earnings_date": "",
            "max_corr_vs_portfolio": 0.31,
            # Intraday noise fields that MUST be stripped before reaching Gemini
            "vwap": 995.0,
            "ofi": 0.8,
            "rsi": 72.0,
        },
        {
            "symbol": "TESTB",
            "company_name": "Test Beta Ltd",
            "industry": "Auto Ancillaries",
            "swing_alpha_score": 84.0,
            "perf_6m": 0.35,
            "pct_from_52w_high": 4.0,
            "atr5_atr20_ratio": 0.78,
            "deliv_pct_5d": 52.0,
            "next_earnings_date": "2026-12-15",
            "max_corr_vs_portfolio": 0.40,
            "rs30m": 1.2,
        },
    ]


def test_zero_llm_calls_when_no_slots_or_cash_shield():
    calls = []

    def fail_if_called(model, key, payload, timeout):
        calls.append((model, payload))
        return 200, {}

    res1 = run_underwriter_pipeline(
        open_holdings=[],
        open_slots_available=0,
        regime_state="RISK_ON",
        finalists=_sample_finalists(),
        nse_bse_alerts={},
        veto_precision_summary={},
        api_keys=["fake-key"],
        transport=fail_if_called,
    )
    assert res1["llm_calls_made"] == 0
    assert res1["status"] == "SKIPPED_NO_DEMAND"

    res2 = run_underwriter_pipeline(
        open_holdings=[],
        open_slots_available=3,
        regime_state="CASH_SHIELD",
        finalists=_sample_finalists(),
        nse_bse_alerts={},
        veto_precision_summary={},
        api_keys=["fake-key"],
        transport=fail_if_called,
    )
    assert res2["llm_calls_made"] == 0
    assert res2["status"] == "SKIPPED_NO_DEMAND"
    assert calls == []


def test_step1_search_and_step2_hydrogen_payload_invariants_and_veto_overrides():
    captured = []

    def fake_transport(model, key, payload, timeout):
        captured.append((model, payload))
        if "tools" in payload:
            # Step 1 Search Harvester: MUST NOT include responseMimeType alongside google_search
            assert payload["tools"] == [{"google_search": {}}]
            assert "responseMimeType" not in payload.get("generationConfig", {})
            return 200, {
                "candidates": [{"content": {"parts": [{"text": "## TESTA\nNo negative events.\n## TESTB\nQ3 earnings board meeting on 2026-12-15."}]}}]
            }

        # Step 2 High-Thinking Event Underwriter: MUST omit temperature on gemini-4-hydrogen & validate schema
        gen_cfg = payload.get("generationConfig", {})
        assert model == "gemini-4-hydrogen"
        assert "temperature" not in gen_cfg
        assert gen_cfg["thinkingConfig"]["thinkingLevel"] == "high"
        assert gen_cfg["responseMimeType"] == "application/json"
        assert gen_cfg["responseSchema"] == UNDERWRITER_RESPONSE_SCHEMA

        # Verify intraday microstructure keys were stripped from Step-2 prompt
        user_txt = payload["contents"][0]["parts"][0]["text"]
        assert '"vwap"' not in user_txt
        assert '"ofi"' not in user_txt
        assert '"rs30m"' not in user_txt

        # Return 1 unsupported technical veto (TESTA: cites VWAP + empty red flags) and 1 valid veto (TESTB)
        decision = {
            "regimeSummary": "Healthy Stage-2 breadth.",
            "rankedDecisions": [
                {
                    "priorityRank": 1,
                    "symbol": "TESTA",
                    "verdict": "VETO",
                    "conviction": 65,
                    "sizingMultiplier": 1.0,
                    "catalystCategory": "TECHNICAL_FADE",
                    "steelmanBullCase": "Strong delivery & VCP coil.",
                    "verifiableRedFlags": [],
                    "rationale": "Fading below VWAP with lower highs on intraday chart.",
                },
                {
                    "priorityRank": 2,
                    "symbol": "TESTB",
                    "verdict": "VETO",
                    "conviction": 90,
                    "sizingMultiplier": 1.0,
                    "catalystCategory": "EARNINGS_BLACKOUT",
                    "steelmanBullCase": "Strong 6M RS.",
                    "verifiableRedFlags": ["Board meeting for Q3 results scheduled on 2026-12-15"],
                    "rationale": "Upcoming Q3 earnings within 2 trading days.",
                },
            ],
        }
        return 200, {"candidates": [{"content": {"parts": [{"text": json.dumps(decision)}]}}]}

    res = run_underwriter_pipeline(
        open_holdings=[],
        open_slots_available=2,
        regime_state="RISK_ON",
        finalists=_sample_finalists(),
        nse_bse_alerts={"TESTB": ["Board Meeting 2026-12-15"]},
        veto_precision_summary={"scored_count_30d": 0},
        api_keys=["fake-key"],
        transport=fake_transport,
        news_fetcher=lambda name, sym: [f"{name} quarterly update"],
        dry_run=True,
    )
    assert len(captured) == 2
    assert res["llm_calls_made"] == 2
    assert res["model_used"] == "gemini-4-hydrogen"
    assert res["status"] == "APPROVED_SET"
    assert res["approvedSymbols"] == ["TESTA"]
    assert len(res["vetoedEntries"]) == 1 and res["vetoedEntries"][0]["symbol"] == "TESTB"
    assert len(res["overrides"]) == 1 and res["overrides"][0]["symbol"] == "TESTA"


def test_legitimate_all_vetoed_writes_vetoed_all_and_blocks_moc_fill(tmp_path):
    cfg_src = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "config", "engine_params.json"))
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    with open(cfg_src, "r", encoding="utf-8") as f:
        (tmp_path / "config" / "engine_params.json").write_text(f.read(), encoding="utf-8")

    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    meta = {
        "whitelist": {"TESTB": {"series": "EQ", "band": "20%"}},
        "earnings_blackout": {},
        "holidays": [],
        "nifty500": {"TESTB": True},
    }
    (tmp_path / "data" / "nse_universe_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (tmp_path / ".env").write_text("GEMINI_API_KEYS=dummy-key-1\n", encoding="utf-8")

    def tv_mock():
        return [
            {
                "symbol": "TESTB", "company_name": "Test Beta Ltd", "industry": "Auto Ancillaries",
                "close": 1000.0, "open": 960.0, "high": 1010.0, "low": 958.0, "prev_close": 950.0,
                "change": 5.26, "rvol": 2.6, "volume": 400000, "max_dn_vol_10d": 200000,
                "ema10": 970.0, "ema20": 950.0, "ema50": 900.0, "sma200": 820.0, "sma200_20d_ago": 800.0,
                "atr14": 30.0, "atr5_atr20_ratio": 0.72, "high_52w": 1020.0, "perf_1m": 0.14, "perf_3m": 0.32, "perf_6m": 0.55,
                "vol_20d": 0.25, "deliv_val_zscore": 2.0, "ud_vol_10d": 1.6, "mcap_cr": 5000.0, "adv30_cr": 30.0,
            }
        ]

    def llm_mock(model, key, payload, timeout):
        if "tools" in payload:
            return 200, {"candidates": [{"content": {"parts": [{"text": "## TESTB\nSEBI interim penalty order issued 2026-12-10."}]}}]}
        dec = {
            "regimeSummary": "All finalists carry regulatory risk.",
            "rankedDecisions": [{
                "priorityRank": 1, "symbol": "TESTB", "verdict": "VETO", "conviction": 95,
                "sizingMultiplier": 1.0, "catalystCategory": "SEBI_ORDER",
                "steelmanBullCase": "High RS.", "verifiableRedFlags": ["SEBI penalty order dated 2026-12-10"],
                "rationale": "Active SEBI enforcement order.",
            }],
        }
        return 200, {"candidates": [{"content": {"parts": [{"text": json.dumps(dec)}]}}]}

    pre_res = run_pre_moc_underwrite(
        date_iso="2026-12-11",
        base_dir=str(tmp_path),
        tv_fetcher=tv_mock,
        alerts_fetcher=lambda syms: {},
        llm_transport=llm_mock,
        news_fetcher=lambda n, s: ["SEBI order 2026-12-10"],
    )
    assert pre_res["status"] == "VETOED_ALL"
    assert pre_res["approved_count"] == 0

    # Idempotency check on PRE_MOC
    pre_dup = run_pre_moc_underwrite(date_iso="2026-12-11", base_dir=str(tmp_path), tv_fetcher=tv_mock, alerts_fetcher=lambda s: {}, llm_transport=llm_mock)
    assert pre_dup["status"] == "IDEMPOTENT_SKIP"

    # MOC execute MUST NOT fail-open when queue is VETOED_ALL
    moc_res = run_moc_execute(
        date_iso="2026-12-11",
        base_dir=str(tmp_path),
        quote_fetcher=lambda s: {"cmp": 1005.0, "prev_close": 950.0, "open": 960.0, "high": 1010.0, "low": 958.0, "vwap": 990.0},
    )
    assert moc_res["status"] == "COMPLETED"
    assert moc_res["fills"] == 0

    # Idempotency check on MOC_EXEC
    moc_dup = run_moc_execute(date_iso="2026-12-11", base_dir=str(tmp_path), quote_fetcher=lambda s: None)
    assert moc_dup["status"] == "IDEMPOTENT_SKIP"

    # EOD Audit run + Idempotency check
    day_df = pd.DataFrame([{"SYMBOL": "TESTB", "SERIES": "EQ", "DATE": "2026-12-11", "OPEN": 960.0, "HIGH": 1010.0, "LOW": 958.0, "CLOSE": 1002.0, "DELIV_QTY": 200000, "DELIV_PER": 50.0, "DELIV_VALUE_RS": 2e8}])
    eod_res = run_eod_bhavcopy_audit(
        date_iso="2026-12-11",
        base_dir=str(tmp_path),
        bhav_downloader=lambda d: day_df,
        meta_refresher=lambda p, h: (meta, None),
        nsei_stats=(25800.0, 25200.0),
    )
    assert eod_res["status"] == "COMPLETED"
    eod_dup = run_eod_bhavcopy_audit(date_iso="2026-12-11", base_dir=str(tmp_path), bhav_downloader=lambda d: None, meta_refresher=lambda p, h: (meta, None))
    assert eod_dup["status"] == "IDEMPOTENT_SKIP"


def test_counterfactual_veto_scorer_t5_and_t10():
    dates = [f"2026-12-{i:02d}" for i in range(1, 16)]  # 15 consecutive trading labels
    events = [
        {"event_type": "VETO_RECORDED", "veto_id": "v1", "date": dates[0], "symbol": "SAVE", "cmp_at_veto": 100.0, "rationale": "QIP"},
        {"event_type": "VETO_RECORDED", "veto_id": "v2", "date": dates[0], "symbol": "MISS", "cmp_at_veto": 100.0, "rationale": "Noise"},
        {"event_type": "VETO_RECORDED", "veto_id": "v3", "date": dates[0], "symbol": "FLAT", "cmp_at_veto": 100.0, "rationale": "Minor"},
    ]
    px = {
        ("SAVE", dates[5]): 95.0,   # -5% -> GOOD_SAVE
        ("SAVE", dates[10]): 91.0,  # -9% -> GOOD_SAVE
        ("MISS", dates[5]): 106.0,  # +6% -> FALSE_VETO
        ("MISS", dates[10]): 112.0, # +12% -> FALSE_VETO
        ("FLAT", dates[5]): 101.0,  # +1% -> NEUTRAL
        ("FLAT", dates[10]): 102.0, # +2% -> NEUTRAL
    }
    scored = score_counterfactual_vetoes(events, px, dates)
    assert len(scored) == 6
    by_pair = {(s["symbol"], s["horizon"]): s["classification"] for s in scored}
    assert by_pair[("SAVE", "T+5")] == "GOOD_SAVE"
    assert by_pair[("SAVE", "T+10")] == "GOOD_SAVE"
    assert by_pair[("MISS", "T+5")] == "FALSE_VETO"
    assert by_pair[("MISS", "T+10")] == "FALSE_VETO"
    assert by_pair[("FLAT", "T+5")] == "NEUTRAL"
    assert by_pair[("FLAT", "T+10")] == "NEUTRAL"

    summary = summarize_veto_precision_30d(scored, dates[10])
    assert summary["good_saves_count"] == 2
    assert summary["false_vetoes_count"] == 2
    assert summary["precision_pct"] == 50.0

    # Regression: MIGRATED_VETO with YYYY-MM-DD HH:MM:SS timestamp must also score T+5/T+10
    mig_events = [
        {
            "event_type": "MIGRATED_VETO",
            "veto_id": "v19-mig-1",
            "timestamp": f"{dates[0]} 14:46:43",
            "symbol": "VIJAYA",
            "cmp_at_veto": 1000.0,
            "rationale": "Legacy migrated veto",
        },
        {
            "event_type": "MIGRATED_VETO",
            "veto_id": "v19-mig-2",
            "date": f"{dates[0]} 14:44:12",
            "symbol": "DHOOTTRANS",
            "cmp_at_veto": 1000.0,
            "rationale": "Legacy migrated veto with datetime date field",
        },
    ]
    mig_px = {
        ("VIJAYA", dates[5]): 960.0,
        ("DHOOTTRANS", dates[5]): 1060.0,
    }
    mig_scored = score_counterfactual_vetoes(mig_events, mig_px, dates[:7])
    assert len(mig_scored) == 2
    m_map = {s["symbol"]: s["classification"] for s in mig_scored}
    assert m_map == {"VIJAYA": "GOOD_SAVE", "DHOOTTRANS": "FALSE_VETO"}


def test_step1_429_rotates_all_5_keys_and_fails_over_models():
    attempts = []

    def transport(model, key, payload, timeout):
        attempts.append((model, key, "tools" in payload))
        if "tools" in payload:
            # Fail all 5 keys on 3.8-flash and 3.6-flash with 429, fail k1/k2 on 3.5-flash-lite, succeed on k3
            if model in ("gemini-3.8-flash", "gemini-3.6-flash"):
                return 429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}}
            if model == "gemini-3.5-flash-lite" and key in ("k1", "k2"):
                return 429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}}
            return 200, {"candidates": [{"content": {"parts": [{"text": "## TESTA\nNo red flags."}]}}]}

        dec = {
            "regimeSummary": "Healthy.",
            "rankedDecisions": [{
                "priorityRank": 1, "symbol": "TESTA", "verdict": "APPROVE", "conviction": 85,
                "sizingMultiplier": 1.15, "catalystCategory": "NONE",
                "steelmanBullCase": "Strong Stage-2.", "verifiableRedFlags": [],
                "rationale": "Clean fundamentals.",
            }],
        }
        return 200, {"candidates": [{"content": {"parts": [{"text": json.dumps(dec)}]}}]}

    res = run_underwriter_pipeline(
        open_holdings=[],
        open_slots_available=2,
        regime_state="RISK_ON",
        finalists=_sample_finalists()[:1],
        nse_bse_alerts={},
        veto_precision_summary={"scored_count_30d": 0},
        api_keys=["k1", "k2", "k3", "k4", "k5"],
        transport=transport,
        news_fetcher=lambda n, s: [],
    )
    step1_calls = [(m, k) for m, k, is_s1 in attempts if is_s1]
    assert len(step1_calls) == 13  # 5 on 3.8 + 5 on 3.6 + 3 on 3.5-lite
    assert step1_calls[-1] == ("gemini-3.5-flash-lite", "k3")
    assert res["approvedSymbols"] == ["TESTA"]


def test_step1_step2_120s_wall_clock_cap():
    t_now = [0.0]

    def fake_clock():
        return t_now[0]

    def slow_429_transport(model, key, payload, timeout):
        t_now[0] += 30.0
        return 429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}}

    with pytest.raises(RuntimeError, match="WALL_CLOCK_CAP_120S_EXCEEDED"):
        run_underwriter_pipeline(
            open_holdings=[],
            open_slots_available=2,
            regime_state="RISK_ON",
            finalists=_sample_finalists()[:1],
            nse_bse_alerts={},
            veto_precision_summary={"scored_count_30d": 0},
            api_keys=["k1", "k2", "k3", "k4", "k5"],
            transport=slow_429_transport,
            news_fetcher=lambda n, s: [],
            max_wall_clock_seconds=120.0,
            clock=fake_clock,
        )
    # 4 calls x 30s = 120s hard stop (Step 1 stops early to reserve budget, Step 2 stops at 120s)
    assert t_now[0] <= 120.0


def test_pre_moc_underwrite_imports_and_runs_cleanly(tmp_path):
    import shutil
    from typing import get_type_hints
    from scripts.v20.pre_moc_underwrite import _slots_for_regime, run_pre_moc_underwrite

    assert get_type_hints(_slots_for_regime)
    assert get_type_hints(run_pre_moc_underwrite)
    assert _slots_for_regime("RISK_ON") == (5, 1.0, 80)
    assert _slots_for_regime("CAUTION") == (2, 0.50, 76)
    assert _slots_for_regime("CASH_SHIELD") == (0, 0.0, 100)

    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    cfg_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir()
    state_dir.mkdir()
    data_dir.mkdir()
    shutil.copy2(os.path.join(repo_root, "config", "engine_params.json"), cfg_dir / "engine_params.json")
    (data_dir / "nse_universe_meta.json").write_text(json.dumps({"whitelist": {"TESTA": {}}, "nifty500": {}}), encoding="utf-8")

    res = run_pre_moc_underwrite(
        date_iso="2026-12-18",
        base_dir=str(tmp_path),
        tv_fetcher=lambda: [],
        alerts_fetcher=lambda syms: {},
    )
    assert res["status"] == "NO_CANDIDATES"
    assert res["llm_calls_made"] == 0
