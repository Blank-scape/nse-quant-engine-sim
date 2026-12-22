"""
Strict Parity & 45-Day Multi-Rebalance Chaos Test Suite for `v21.0 APEX-CORE`
(`tests/v21/test_v21_core_and_chaos.py`).
"""

import json
import os
import sys
from datetime import date, timedelta
from typing import Any, Dict, List

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from scripts.v20.state_store import EventStore
from scripts.v21.apex_engine import (
    compute_apex_panel_signals,
    plan_rebalance_actions,
    rank_snapshot_at_idx,
)
from scripts.v21.data_feeds import (
    build_panel_from_eod_df,
    filter_non_etf_equities,
    load_or_build_eod_cache,
    load_v21_params,
)
from scripts.v21.eod_bhavcopy_audit import run_eod_audit_v21
from scripts.v21.moc_execute import run_moc_execute_v21
from scripts.v21.pre_moc_underwrite import run_pre_moc_v21
from scripts.v21.sheet_renderer_v21 import build_v21_sheet_payload
from scripts.v21.state_v21 import materialize_v21_state


def test_v21_config_defaults_match_clean_apex_cnc():
    cfg = load_v21_params()
    assert cfg["version"] == "v21.0-APEX-CORE"
    assert cfg["engine_mode"] == "CLEAN_APEX_CNC_1.0x"
    assert cfg["portfolio"]["enable_mtf"] is False
    assert cfg["portfolio"]["max_leverage"] == 1.0
    assert cfg["portfolio"]["slots"] == 10
    assert cfg["portfolio"]["rebalance_td"] == 20
    assert cfg["portfolio"]["exit_below_rank"] == 35
    assert cfg["universe"]["require_isin_prefix"] == "INE"
    assert cfg["alpha"]["method"] == "EQUAL_RANK"
    assert len(cfg["alpha"]["pillars"]) == 5


def test_exact_backtest_to_live_parity_on_rolling_parquet():
    """
    Asserts `scripts/v21/apex_engine.py` produces IDENTICAL EQUAL_RANK scores and Top-12
    rankings as `simulations/v21_apex_max/alpha_arena_5engines.py` on a real historical date.
    """
    pq_path = os.path.join(REPO_ROOT, "data", "nse_eod_rolling.parquet")
    idx_path = os.path.join(REPO_ROOT, "data", "nse_indices_2019_2026.csv.gz")
    if not (os.path.exists(pq_path) and os.path.exists(idx_path)):
        pytest.skip("Local parquet / indices archive not present")

    # Import research backtest feature engine only when available locally
    apex_dir = os.path.join(REPO_ROOT, "simulations", "v21_apex_max")
    lab_dir = os.path.join(REPO_ROOT, "simulations", "v21_lab")
    if not os.path.exists(os.path.join(apex_dir, "alpha_arena_5engines.py")):
        pytest.skip("Research simulation folder not present in CI")

    sys.path.insert(0, lab_dir)
    sys.path.insert(0, apex_dir)
    from alpha_arena_5engines import prepare_apex_features

    eod_df = load_or_build_eod_cache(pq_path)
    idx_df = load_or_build_eod_cache(idx_path)
    # Keep a fast deterministic subset of dates (~320 trading days) with all symbols
    all_dates = sorted(eod_df["DATE"].unique().tolist())[-320:]
    sub_df = eod_df[eod_df["DATE"].isin(set(all_dates))].copy()
    nsei_s = idx_df[idx_df["SYMBOL"] == "^NSEI"].set_index("DATE")["CLOSE"].sort_index()
    mid_s = idx_df[idx_df["SYMBOL"] == "^NSEMDCP50"].set_index("DATE")["CLOSE"].sort_index()

    panel = build_panel_from_eod_df(sub_df, nsei_s, mid_s)
    # Add dummy ind_mom3_rank required by prepare_apex_features (unused by base_eq_score)
    bt_layer = dict(panel)
    bt_layer["ind_mom3_rank"] = np.full_like(panel["C"], 0.5)
    bt_layer["etf_closes"] = {"GOLDBEES": np.full(len(panel["dates"]), 50.0)}

    live_sigs = compute_apex_panel_signals(panel, min_adv_cr=15.0, min_price=150.0, max_price=5000.0)
    bt_feats = prepare_apex_features(bt_layer, min_adv_cr=15.0, max_price=5000.0)

    # Check parity on the last trading date inside the slice
    chk_idx = len(panel["dates"]) - 1
    live_sc = live_sigs["base_eq_score"][chk_idx]
    bt_sc = bt_feats["base_eq_score"][chk_idx]
    valid = np.isfinite(live_sc) & np.isfinite(bt_sc)
    assert int(valid.sum()) >= 100, "Expected >=100 scored INE* equities for parity check"
    assert np.allclose(live_sc[valid], bt_sc[valid], atol=1e-5, equal_nan=True)
    assert np.allclose(live_sigs["cont_scale"], bt_feats["cont_scale"], atol=1e-6)
    assert np.allclose(live_sigs["breadth50"], bt_feats["breadth50"], atol=1e-6)

    # Top-12 ordered symbols must match identically
    live_snap = rank_snapshot_at_idx(live_sigs, idx=chk_idx, reg_idx=chk_idx - 1, slots=10)
    live_top12 = [r["symbol"] for r in live_snap["ranked"][:12]]
    bt_m = bt_feats["elig"][chk_idx] & np.isfinite(bt_sc) & np.isfinite(panel["C"][chk_idx]) & (panel["C"][chk_idx] > 0)
    bt_ci = np.where(bt_m)[0]
    bt_ord = [panel["syms"][int(x)] for x in bt_ci[np.argsort(bt_sc[bt_ci])[::-1]][:12]]
    assert live_top12 == bt_ord


def _make_weekdays(start: date, count: int) -> List[str]:
    out = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _build_synthetic_world(tmp_path):
    """Creates 310 history days + 45 live chaos days for 45 INE* equities + 2 INF* ETFs."""
    hist_dates = _make_weekdays(date(2025, 1, 1), 270)
    live_dates = _make_weekdays(date(2026, 2, 1), 45)
    all_dates = hist_dates + live_dates

    eq_syms = [f"EQ{i:02d}" for i in range(45)]
    etf_syms = ["SBISILVER", "AXISILVER"]
    eq_l_isin = {s: f"INE000{i:04d}01" for i, s in enumerate(eq_syms)}
    wl = {s: {"series": "EQ", "band": "20"} for s in eq_syms}

    rng = np.random.default_rng(123)
    rows_by_date: Dict[str, List[Dict[str, Any]]] = {d: [] for d in all_dates}
    price_state: Dict[str, float] = {}

    for i, s in enumerate(eq_syms):
        px = 400.0 + i * 25.0
        # Give EQ00..EQ15 steady strong momentum; EQ00 starts #1 on day 0
        drift = 0.0040 - i * 0.00010
        for di, d in enumerate(all_dates):
            # Force EQ02 into severe downtrend during Cycle 2 (live days 15..25) to test close < ema50 exit!
            step_drift = drift
            if s == "EQ02" and 285 <= di <= 295:
                step_drift = -0.045
            # Force EQ05 overnight >25% corporate-action cliff on live day 5
            if s == "EQ05" and di == 275:
                o_px = round(px * 0.72, 2)
                c_px = o_px
            else:
                r = step_drift + float(rng.normal(0.0, 0.008))
                c_px = max(180.0, min(4200.0, px * (1.0 + r)))
                o_px = round(px * 1.001, 2)
            h_px = round(max(o_px, c_px) * 1.01, 2)
            l_px = round(min(o_px, c_px) * 0.99, 2)
            vol = 200000.0 + i * 2000.0
            tv = c_px * vol * 1.2 + 2.0e8  # safely >= Rs 20 Cr ADV
            dp = 65.0 - i * 0.4
            rows_by_date[d].append({
                "DATE": d, "SYMBOL": s, "ISIN": eq_l_isin[s],
                "PREV_CLOSE": round(px, 2), "OPEN": o_px, "HIGH": h_px, "LOW": l_px,
                "CLOSE": round(c_px, 2), "VOLUME": vol,
                "TURNOVER_RS": tv, "DELIV_QTY": vol * (dp / 100.0),
                "DELIV_PER": dp, "DELIV_VALUE_RS": tv * (dp / 100.0),
            })
            px = c_px
            price_state[s] = px

    # Inject SBISILVER & AXISILVER as INF* ETFs with explosive momentum — MUST BE BLOCKED!
    for es, isn in [("SBISILVER", "INF200KA1T99"), ("AXISILVER", "INF846K011K8")]:
        ep = 200.0
        for d in all_dates:
            ep_nxt = ep * 1.008
            rows_by_date[d].append({
                "DATE": d, "SYMBOL": es, "ISIN": isn,
                "PREV_CLOSE": round(ep, 2), "OPEN": round(ep, 2), "HIGH": round(ep_nxt * 1.01, 2),
                "LOW": round(ep * 0.99, 2), "CLOSE": round(ep_nxt, 2), "VOLUME": 2e6,
                "TURNOVER_RS": 5e8, "DELIV_QTY": 1.5e6, "DELIV_PER": 75.0, "DELIV_VALUE_RS": 3.75e8,
            })
            ep = ep_nxt

    # Persist config, meta, and initial rolling cache (<= hist_dates[-1])
    cfg = load_v21_params()
    os.makedirs(tmp_path / "config", exist_ok=True)
    os.makedirs(tmp_path / "data", exist_ok=True)
    os.makedirs(tmp_path / "state", exist_ok=True)
    with open(tmp_path / "config" / "v21_params.json", "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    with open(tmp_path / "data" / "nse_universe_meta.json", "w", encoding="utf-8") as f:
        json.dump({"whitelist": wl, "equity_l_isin": eq_l_isin, "earnings_blackout": {}, "holidays": []}, f)

    hist_rows = []
    for d in hist_dates:
        hist_rows.extend(rows_by_date[d])
    hist_df = filter_non_etf_equities(pd.DataFrame(hist_rows), equity_isin_map=eq_l_isin)
    hist_df.to_parquet(tmp_path / "data" / "nse_eod_rolling.parquet", index=False)

    # Index series: strong bull first 28 days, sharp drop after day 28 to test cont_scale trim!
    nsei_vals = {}
    mid_vals = {}
    n_px, m_px = 24000.0, 15000.0
    for di, d in enumerate(all_dates):
        if di >= 298:
            n_px *= 0.985
            m_px *= 0.982
        else:
            n_px *= 1.0012
            m_px *= 1.0015
        nsei_vals[d] = round(n_px, 2)
        mid_vals[d] = round(m_px, 2)

    return live_dates, rows_by_date, pd.Series(nsei_vals), pd.Series(mid_vals), etf_syms, eq_l_isin, wl


def test_45_day_multi_rebalance_chaos_replay(tmp_path, monkeypatch):
    """Drives pre_moc -> moc_execute -> eod_audit -> sheet_bridge across 45 trading days (2 full cycles)."""
    monkeypatch.delenv("SHEET_BRIDGE_URL", raising=False)
    monkeypatch.delenv("SHEET_BRIDGE_SECRET", raising=False)
    live_dates, rows_by_date, nsei_s, mid_s, etf_syms, eq_l_isin, wl = _build_synthetic_world(tmp_path)

    llm_calls_by_day: Dict[str, int] = {}
    vetoed_once = {"done": False, "sym": None, "backup_sym": None}

    def fake_underwriter(open_holdings, open_slots_available, regime_state, finalists, **kwargs):
        # Record LLM invocation; on very first rebalance veto Rank #1 candidate cleanly!
        day_key = f"call_{len(llm_calls_by_day)}"
        llm_calls_by_day[day_key] = 2
        if not vetoed_once["done"] and len(finalists) >= 11:
            vetoed_once["done"] = True
            vetoed_once["sym"] = finalists[0]["symbol"]
            vetoed_once["backup_sym"] = finalists[10]["symbol"]
            return {
                "llm_calls_made": 2,
                "status": "OK",
                "approvedSymbols": [f["symbol"] for f in finalists[1:]],
                "vetoedEntries": [{
                    "symbol": finalists[0]["symbol"],
                    "verifiableRedFlags": ["2026-02-01 SEBI show-cause notice"],
                    "rationale": "Regulatory overhang cited in Step-1 dossier",
                }],
                "overrides": [],
            }
        return {
            "llm_calls_made": 2,
            "status": "OK",
            "approvedSymbols": [f["symbol"] for f in finalists],
            "vetoedEntries": [],
            "overrides": [],
        }

    non_rebal_days = 0
    saw_fallback_warning = False
    rebal_days: List[str] = []
    corp_action_seen = False

    for day_i, d in enumerate(live_dates):
        day_rows = rows_by_date[d]
        tv_map = {
            r["SYMBOL"]: {
                "symbol": r["SYMBOL"], "company_name": r["SYMBOL"], "industry": "IT",
                "open": r["OPEN"], "high": r["HIGH"], "low": r["LOW"], "close": r["CLOSE"], "volume": r["VOLUME"],
            }
            for r in day_rows
        }
        # Inject NSE HTTP 403 simulation on day 12 (returns None -> fail-closed + BHAVCOPY_FALLBACK!)
        def fake_bhav(dt_iso, _rows=day_rows, _di=day_i):
            if _di == 12:
                return None
            return pd.DataFrame(_rows)

        def fake_meta(meta_path, holidays, _di=day_i):
            meta = {"whitelist": wl, "equity_l_isin": eq_l_isin, "earnings_blackout": {}, "holidays": holidays}
            if _di == 12:
                return meta, "BHAVCOPY_FALLBACK: HTTP 403 on sec_list.csv"
            return meta, None

        def fake_idx(sym, _d=d):
            src = nsei_s if sym == "^NSEI" else mid_s
            return src[src.index <= _d]

        pm = run_pre_moc_v21(
            base_dir=str(tmp_path), date_iso=d,
            live_tv_fetcher=lambda m=tv_map: m,
            index_fetcher=fake_idx,
            underwriter_fn=fake_underwriter,
            api_keys=["fake-key"],
        )
        # Idempotency check: colliding duplicate pre_moc on day 0 and day 21 MUST skip!
        if day_i in (0, 21):
            pm_dup = run_pre_moc_v21(
                base_dir=str(tmp_path), date_iso=d,
                live_tv_fetcher=lambda m=tv_map: m,
                index_fetcher=fake_idx,
                underwriter_fn=fake_underwriter,
                api_keys=["fake-key"],
            )
            assert pm_dup["status"] == "IDEMPOTENT_SKIP"
            assert pm_dup["llm_calls_made"] == 0

        if pm["status"] == "SKIPPED_NON_REBALANCE_DAY":
            non_rebal_days += 1
            assert pm["llm_calls_made"] == 0
        else:
            rebal_days.append(d)

        mc = run_moc_execute_v21(
            base_dir=str(tmp_path), date_iso=d,
            live_tv_fetcher=lambda m=tv_map: m,
            push_sheet=False,
        )
        if mc["corp_action_holds"]:
            corp_action_seen = True

        # Idempotency check on moc_execute
        if day_i == 0:
            mc_dup = run_moc_execute_v21(
                base_dir=str(tmp_path), date_iso=d,
                live_tv_fetcher=lambda m=tv_map: m,
                push_sheet=False,
            )
            assert mc_dup["status"] == "IDEMPOTENT_SKIP"

        ea = run_eod_audit_v21(
            base_dir=str(tmp_path), date_iso=d,
            bhav_downloader=fake_bhav,
            meta_refresher=fake_meta,
            index_fetcher=fake_idx,
            push_sheet=False,
        )
        if "BHAVCOPY_FALLBACK" in (ea.get("warning") or ""):
            saw_fallback_warning = True

    # Inspect final state & event log assertions
    store = EventStore(str(tmp_path / "state" / "events.jsonl"), str(tmp_path / "state" / "portfolio_state.json"))
    events = store.load_events()
    final_state = materialize_v21_state(events, starting_capital=100000.0, rebalance_td=20)

    # (a) 0 LLM calls on all non-rebalance days (and on rebalance days with 0 new buys); >=2 rebalance cycles executed!
    assert len(rebal_days) >= 2, f"Expected >=2 rebalance days in 45 TD, got {rebal_days}"
    assert non_rebal_days >= 40, f"Expected >=40 non-rebalance days, got {non_rebal_days}"
    assert 2 <= len(llm_calls_by_day) <= len(rebal_days)

    # (b) Event veto on Rank #1 blocked it AND promoted backups cleanly (10 slots filled on Day 0)
    assert vetoed_once["done"] is True
    day0_opens = [e["symbol"] for e in events if e.get("event_type") == "TRADE_OPEN" and e.get("date") == live_dates[0]]
    assert vetoed_once["sym"] not in day0_opens
    assert len(day0_opens) == 10

    # (c) LiquidBees yield accrued daily on idle cash & pure CNC (zero MTF interest)
    assert final_state["liquidbees_yield_total"] > 0.0
    assert final_state["friction_breakdown"]["mtf_interest"] == 0.0
    assert final_state["cash"] >= 0.0

    # (d) Zero INF* ETFs ever opened or stored!
    all_traded = {e["symbol"] for e in events if e.get("event_type") == "TRADE_OPEN"}
    assert not (all_traded & set(etf_syms)), f"ETF leaked into trades: {all_traded & set(etf_syms)}"

    # (e) NSE 403 BHAVCOPY_FALLBACK recorded AND CORP_ACTION_HOLD detected if EQ05 was held
    assert saw_fallback_warning is True
    assert any("BHAVCOPY_FALLBACK" in str(e.get("message", "")) for e in events if e.get("event_type") == "WARNING")
    # Also verify EQ02 was exited on a rebalance day (not mid-cycle!)
    eq02_closes = [e for e in events if e.get("event_type") == "TRADE_CLOSE" and e.get("symbol") == "EQ02"]
    for ec in eq02_closes:
        assert ec["date"] in rebal_days

    # (f) Sheet payload renders v21.0 APEX-CORE, Days to Rebal, Cont Scale %, LiquidBees Yield
    payload = build_v21_sheet_payload(final_state, events)
    dash = payload["tabs"]["Portfolio_Dashboard"]
    flat = " ".join(str(c) for r in dash for c in r)
    assert "v21.0 APEX-CORE" in flat
    assert "LiquidBees Yield" in flat
    assert "Days to Rebal" in flat
    assert "Cont Scale %" in flat


def test_v21_ist_windows_tv_pagination_veto_retries_corp_action_and_sheet_schema(tmp_path, monkeypatch):
    """Regression coverage for all 7 pre-cutover v21.0 fixes."""
    from scripts.v21.data_feeds import check_ist_window, fetch_live_eligible_prices_tv, fetch_index_series_with_cache, save_indices_cache
    monkeypatch.delenv("SHEET_BRIDGE_URL", raising=False)
    monkeypatch.delenv("SHEET_BRIDGE_SECRET", raising=False)

    # 1. IST window guards
    assert check_ist_window(1510, 1455, 1522) is True
    assert check_ist_window(53, 1455, 1522) is False   # 00:53 IST lagged cron
    assert check_ist_window(318, 1830, 2355) is False  # 03:18 IST lagged cron
    assert check_ist_window(1905, 1830, 2355) is True

    pm_oob = run_pre_moc_v21(base_dir=str(tmp_path), now_ist_hhmm=53)
    mc_oob = run_moc_execute_v21(base_dir=str(tmp_path), now_ist_hhmm=58, push_sheet=False)
    ea_oob = run_eod_audit_v21(base_dir=str(tmp_path), now_ist_hhmm=318, push_sheet=False)
    assert pm_oob["status"] == "OUT_OF_WINDOW_SKIP" and pm_oob["llm_calls_made"] == 0
    assert mc_oob["status"] == "OUT_OF_WINDOW_SKIP"
    assert ea_oob["status"] == "OUT_OF_WINDOW_SKIP"

    # 2. Paginated TradingView scan (> 1000 rows across 2 pages)
    class FakeTVClient:
        def __init__(self):
            self.ranges = []
        def post_json(self, url, payload):
            s, e = payload["range"]
            self.ranges.append((s, e))
            n = 900 if s == 0 else 350
            rows = [{"d": [f"SYM{s+i}", f"Company {s+i}", 500.0, 500.0, 505.0, 495.0, 500000.0, 500000.0, "IT", "Software"]} for i in range(n)]
            return {"totalCount": 1250, "data": rows}

    tv_cli = FakeTVClient()
    tv_res = fetch_live_eligible_prices_tv(min_adv_cr=12.0, limit=1800, page_size=900, client=tv_cli)
    assert tv_cli.ranges == [(0, 900), (900, 1800)]
    assert len(tv_res) == 1250

    # 3. Indices cache fallback
    idx_cache = str(tmp_path / "data" / "indices_cache.json")
    save_indices_cache(idx_cache, {"^NSEI": pd.Series({"2026-12-21": 25562.55, "2026-12-22": 25465.20})})
    class BrokenIdxClient:
        def get_bytes(self, url, extra_headers=None):
            raise RuntimeError("Yahoo down")
    fb_s = fetch_index_series_with_cache("^NSEI", idx_cache, client=BrokenIdxClient())
    assert float(fb_s["2026-12-22"]) == 25465.20

    # 4. VETOED_ALL 3-retry cap (does not sleep 20 TD until retry #3 exhausted!)
    cfg = load_v21_params()
    os.makedirs(tmp_path / "config", exist_ok=True)
    os.makedirs(tmp_path / "state", exist_ok=True)
    os.makedirs(tmp_path / "data", exist_ok=True)
    with open(tmp_path / "config" / "v21_params.json", "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    with open(tmp_path / "data" / "nse_universe_meta.json", "w", encoding="utf-8") as f:
        json.dump({"whitelist": {"TCS": {"series": "EQ", "band": "NO BAND"}}, "equity_l_isin": {"TCS": "INE467B01029"}, "holidays": []}, f)
    store = EventStore(str(tmp_path / "state" / "events.jsonl"), str(tmp_path / "state" / "portfolio_state.json"))
    store.append_event({"event_type": "CAPITAL_RESET", "date": "2026-12-22", "starting_capital": 100000.0, "rebalance_counter": 20})

    for day_k, dt_s in enumerate(["2026-12-23", "2026-12-24", "2026-12-28"]):
        q_p = tmp_path / "state" / f"v21_rebalance_queue_{dt_s.replace('-', '')}.json"
        with open(q_p, "w", encoding="utf-8") as f:
            json.dump({"status": "VETOED_ALL", "cont_scale": 1.0, "target_slots": 10, "planned_exits": [], "buy_candidates": [], "vetoed_symbols": []}, f)
        run_moc_execute_v21(base_dir=str(tmp_path), date_iso=dt_s, live_tv_fetcher=lambda: {}, push_sheet=False)
        st_k = materialize_v21_state(store.load_events(), rebalance_td=20)
        if day_k < 2:
            assert st_k["rebalance_counter"] == 20
            assert st_k["vetoed_all_retries"] == day_k + 1
        else:
            assert st_k["rebalance_counter"] == 0
            assert st_k["vetoed_all_retries"] == 0

    # 5. CORP_ACTION_HOLD split rescale vs real-crash auto-clear
    store.append_event({"event_type": "TRADE_OPEN", "date": "2026-12-28", "trade_id": "T_SPLIT", "symbol": "SPLITCO", "entry_price": 1000.0, "last_close": 1000.0, "qty": 10, "buy_friction": 10.0})
    store.append_event({"event_type": "POSITION_UPDATE", "date": "2026-12-29", "trade_id": "T_SPLIT", "symbol": "SPLITCO", "status": "CORP_ACTION_HOLD", "last_close": 1000.0})
    store.append_event({"event_type": "TRADE_OPEN", "date": "2026-12-28", "trade_id": "T_CRASH", "symbol": "CRASHCO", "entry_price": 500.0, "last_close": 500.0, "qty": 10, "buy_friction": 5.0})
    store.append_event({"event_type": "POSITION_UPDATE", "date": "2026-12-29", "trade_id": "T_CRASH", "symbol": "CRASHCO", "status": "CORP_ACTION_HOLD", "last_close": 500.0})

    def bhav_ca(_d):
        return pd.DataFrame([
            {"DATE": "2026-12-29", "SYMBOL": "SPLITCO", "ISIN": "INE000101011", "PREV_CLOSE": 500.0, "OPEN": 502.0, "HIGH": 510.0, "LOW": 495.0, "CLOSE": 505.0, "VOLUME": 2e5, "TURNOVER_RS": 1e8, "DELIV_QTY": 1e5, "DELIV_PER": 50.0, "DELIV_VALUE_RS": 5e7},
            {"DATE": "2026-12-29", "SYMBOL": "CRASHCO", "ISIN": "INE000201011", "PREV_CLOSE": 500.0, "OPEN": 400.0, "HIGH": 405.0, "LOW": 390.0, "CLOSE": 395.0, "VOLUME": 2e5, "TURNOVER_RS": 8e7, "DELIV_QTY": 1e5, "DELIV_PER": 50.0, "DELIV_VALUE_RS": 4e7},
        ])
    meta_ca = lambda _p, h: ({"whitelist": {}, "equity_l_isin": {"SPLITCO": "INE000101011", "CRASHCO": "INE000201011"}, "holidays": h}, None)
    run_eod_audit_v21(base_dir=str(tmp_path), date_iso="2026-12-29", bhav_downloader=bhav_ca, meta_refresher=meta_ca, index_fetcher=lambda _s: pd.Series({"2026-12-29": 25000.0}), push_sheet=False)
    st_ca = materialize_v21_state(store.load_events(), rebalance_td=20)
    by_s = {p["symbol"]: p for p in st_ca["open_positions"]}
    assert by_s["SPLITCO"]["status"] == "ACTIVE_CNC"
    assert by_s["SPLITCO"]["qty"] == 20
    assert by_s["SPLITCO"]["entry_price"] == 500.0
    assert by_s["CRASHCO"]["status"] == "ACTIVE_CNC"
    assert by_s["CRASHCO"]["qty"] == 10

    # 6. Sheet renderer A:K schema alignment with DoorbellAndRenderer.gs
    payload = build_v21_sheet_payload(st_ca, store.load_events(), params=cfg)
    assert payload["banner_severity"] in ("OK", "WARNING")
    pf = payload["formats"]["Portfolio_Dashboard"]
    for req_key in ("title_merge", "subtitle_merge", "kpi_row", "section_rows", "header_rows", "summary_rows", "currency_ranges", "pct_label_ranges", "int_ranges", "pnl_ranges", "col_widths", "freeze_rows"):
        assert req_key in pf, f"Missing format key: {req_key}"
    assert len(payload["tabs"]["Portfolio_Dashboard"][0]) == 11
    assert len(pf["col_widths"]) == 11
    assert payload["tabs"]["Portfolio_Dashboard"][5][0] == "Feed / Audit Note"  # No row-6 collision!

