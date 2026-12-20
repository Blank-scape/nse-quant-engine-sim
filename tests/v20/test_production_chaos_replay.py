"""
Track 1: 10-Day End-to-End Production Chaos Lifecycle Test (v20.0.2).
Drives the real pre_moc_underwrite -> moc_execute -> eod_bhavcopy_audit -> sheet_bridge
pipeline in an isolated tmp_path across 10 simulated trading days covering:
  (a) Real CNC entry fill & Portfolio_Dashboard / Active_Trade_Tickets render
  (b) T1 (+2.25R) 35% partial exit + Chandelier (2.8x ATR14) runner exit
  (c) -10% catastrophe stop + CORP_ACTION_HOLD (>18% overnight split/dividend cliff)
  (d) NSE HTTP 403 failure verifying fail-closed cache fallback + visible BHAVCOPY_FALLBACK banner
  (e) Duplicate backup cron colliding with Doorbell verifying strict (date, phase) idempotency
"""

import json
import os
import shutil
from typing import Dict, List

import numpy as np
import pandas as pd

from scripts.v20.eod_bhavcopy_audit import run_eod_bhavcopy_audit
from scripts.v20.moc_execute import run_moc_execute
from scripts.v20.pre_moc_underwrite import run_pre_moc_underwrite
from scripts.v20.sheet_bridge import save_and_push_sheet_payload
from scripts.v20.state_store import EventStore

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _build_seed_eod_history(symbols: List[str], end_date: str = "2026-12-18", n_days: int = 230) -> pd.DataFrame:
    dates = pd.bdate_range(end=end_date, periods=n_days).strftime("%Y-%m-%d").tolist()
    rows = []
    base_px = {"ALPHA": 1000.0, "BETA": 500.0, "GAMMA": 800.0, "PEER1": 400.0, "PEER2": 600.0, "PEER3": 700.0, "PEER4": 350.0, "PEER5": 450.0, "PEER6": 550.0}
    for s_idx, sym in enumerate(symbols):
        p0 = base_px[sym]
        is_peer = sym.startswith("PEER")
        px = p0 * (0.60 if not is_peer else 0.95)
        for i, dt in enumerate(dates):
            prev = px
            if is_peer:
                drift = 0.0003
                wiggle = 0.006 * np.sin(i * 0.6 + s_idx)
                deliv = 28.0 + s_idx
            else:
                drift = 0.0024 + (0.0001 * (2 - s_idx))
                wiggle = 0.002 * np.sin(i * 0.4 + s_idx)
                deliv = 68.0 - 2.0 * s_idx
            px = round(prev * (1.0 + drift + wiggle), 2)
            rows.append({
                "DATE": dt,
                "SYMBOL": sym,
                "PREV_CLOSE": round(prev, 2),
                "OPEN": round(prev * 1.001, 2),
                "HIGH": round(px * (1.028 if (is_peer and i > n_days - 8) else 1.008), 2),
                "LOW": round(px * (0.972 if (is_peer and i > n_days - 8) else 0.992), 2),
                "CLOSE": px,
                "VOLUME": 350000 + (i * 500),
                "TURNOVER_RS": round(px * (350000 + i * 500), 2),
                "DELIV_QTY": int((350000 + i * 500) * (deliv / 100.0)),
                "DELIV_PER": round(deliv, 2),
                "DELIV_VALUE_RS": round(px * (350000 + i * 500) * (deliv / 100.0), 2),
            })
    return pd.DataFrame(rows)


def _mock_tv_row(sym: str, cmp_px: float, prev_c: float, ema10: float, ema20: float, ema50: float, sma200: float, ind: str) -> Dict:
    return {
        "symbol": sym,
        "name": sym,
        "description": f"{sym} Industries Ltd",
        "close": cmp_px,
        "open": round(prev_c * 1.002, 2),
        "high": round(cmp_px * 1.004, 2),
        "low": round(ema10 * 0.998, 2),
        "prev_close": prev_c,
        "change": round(((cmp_px / prev_c) - 1.0) * 100.0, 2),
        "volume": 500000,
        "average_volume_30d_calc": 400000,
        "relative_volume_10d_calc": 1.35,
        "RSI": 62.0,
        "ATR": round(cmp_px * 0.032, 2),
        "EMA10": ema10,
        "EMA20": ema20,
        "EMA50": ema50,
        "SMA200": sma200,
        "Perf.W": 2.5,
        "Perf.1M": 8.0,
        "Perf.3M": 20.0,
        "Perf.6M": 42.0,
        "price_52_week_high": round(cmp_px * 1.01, 2),
        "High.1M": round(cmp_px * 1.01, 2),
        "sector": "Capital Goods",
        "industry": ind,
        "market_cap_basic": 8000 * 1e7,
        "mcap_cr": 8000.0,
        "adv30_cr": 35.0,
        "earnings_release_next_date": None,
    }


def _fake_llm_approve_all(model, api_key, payload, timeout):
    if "tools" in payload:
        return 200, {"candidates": [{"content": {"parts": [{"text": "No verifiable red flags found."}]}}]}
    txt = json.dumps({
        "regimeSummary": "Healthy risk-on breadth.",
        "rankedDecisions": [
            {
                "priorityRank": 1, "symbol": "ALPHA", "verdict": "APPROVE", "conviction": 90,
                "sizingMultiplier": 1.0, "catalystCategory": "NONE",
                "steelmanBullCase": "Clean Stage-2 coil.", "verifiableRedFlags": [],
                "rationale": "Approve ALPHA.",
            },
            {
                "priorityRank": 2, "symbol": "BETA", "verdict": "APPROVE", "conviction": 86,
                "sizingMultiplier": 1.0, "catalystCategory": "NONE",
                "steelmanBullCase": "Strong delivery trend.", "verifiableRedFlags": [],
                "rationale": "Approve BETA.",
            },
            {
                "priorityRank": 3, "symbol": "GAMMA", "verdict": "APPROVE", "conviction": 84,
                "sizingMultiplier": 1.0, "catalystCategory": "NONE",
                "steelmanBullCase": "Steady base breakout.", "verifiableRedFlags": [],
                "rationale": "Approve GAMMA.",
            },
        ],
    })
    return 200, {"candidates": [{"content": {"parts": [{"text": txt}]}}]}


def test_10_day_production_chaos_replay(tmp_path, monkeypatch):
    # Setup isolated workspace matching repo layout
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    state_dir = tmp_path / "state"
    cfg_dir.mkdir()
    data_dir.mkdir()
    state_dir.mkdir()
    shutil.copy2(os.path.join(REPO_ROOT, "config", "engine_params.json"), cfg_dir / "engine_params.json")
    monkeypatch.setenv("GEMINI_API_KEYS", "k1,k2,k3,k4,k5")

    syms = ["ALPHA", "BETA", "GAMMA"]
    all_syms = syms + ["PEER1", "PEER2", "PEER3", "PEER4", "PEER5", "PEER6"]
    seed_df = _build_seed_eod_history(all_syms, end_date="2026-12-18", n_days=230)
    seed_df.to_csv(data_dir / "nse_eod_cache_rolling_1y.csv.gz", index=False, compression="gzip")
    meta = {
        "whitelist": {s: {"band": "20"} for s in all_syms},
        "nifty500": {
            "ALPHA": {"industry": "Machinery"}, "BETA": {"industry": "Specialty Chem"}, "GAMMA": {"industry": "Auto Parts"},
            "PEER1": {"industry": "Textiles"}, "PEER2": {"industry": "Cement"}, "PEER3": {"industry": "Metals"},
            "PEER4": {"industry": "Paper"}, "PEER5": {"industry": "Sugar"}, "PEER6": {"industry": "Cables"},
        },
        "earnings_blackout": {},
        "holidays": [],
    }
    (data_dir / "nse_universe_meta.json").write_text(json.dumps(meta), encoding="utf-8")

    store = EventStore(str(state_dir / "events.jsonl"), str(state_dir / "portfolio_state.json"))
    store.append_event({"event_type": "REGIME_UPDATE", "date": "2026-12-18", "payload": {"tier": "RISK_ON", "breadth_pct": 60.0, "nsei_close": 25800.0, "nsei_ema50": 25000.0}})

    last_px = {s: float(seed_df[seed_df["SYMBOL"] == s]["CLOSE"].iloc[-1]) for s in all_syms}
    sim_days = pd.bdate_range(start="2026-12-21", periods=10).strftime("%Y-%m-%d").tolist()

    # Day 1: PRE_MOC -> MOC_EXEC (a) fill ALPHA, BETA, GAMMA + (e) duplicate cron collision test
    d1 = sim_days[0]
    tv_d1 = [
        _mock_tv_row("ALPHA", round(last_px["ALPHA"] * 1.006, 2), last_px["ALPHA"], last_px["ALPHA"] * 1.002, last_px["ALPHA"] * 0.99, last_px["ALPHA"] * 0.92, last_px["ALPHA"] * 0.80, "Machinery"),
        _mock_tv_row("BETA", round(last_px["BETA"] * 1.006, 2), last_px["BETA"], last_px["BETA"] * 1.002, last_px["BETA"] * 0.99, last_px["BETA"] * 0.92, last_px["BETA"] * 0.80, "Specialty Chem"),
        _mock_tv_row("GAMMA", round(last_px["GAMMA"] * 1.006, 2), last_px["GAMMA"], last_px["GAMMA"] * 1.002, last_px["GAMMA"] * 0.99, last_px["GAMMA"] * 0.92, last_px["GAMMA"] * 0.80, "Auto Parts"),
        _mock_tv_row("PEER1", round(last_px["PEER1"] * 0.996, 2), last_px["PEER1"], last_px["PEER1"] * 0.99, last_px["PEER1"] * 0.98, last_px["PEER1"] * 0.96, last_px["PEER1"] * 0.94, "Textiles"),
        _mock_tv_row("PEER2", round(last_px["PEER2"] * 0.996, 2), last_px["PEER2"], last_px["PEER2"] * 0.99, last_px["PEER2"] * 0.98, last_px["PEER2"] * 0.96, last_px["PEER2"] * 0.94, "Cement"),
        _mock_tv_row("PEER3", round(last_px["PEER3"] * 0.996, 2), last_px["PEER3"], last_px["PEER3"] * 0.99, last_px["PEER3"] * 0.98, last_px["PEER3"] * 0.96, last_px["PEER3"] * 0.94, "Metals"),
        _mock_tv_row("PEER4", round(last_px["PEER4"] * 0.996, 2), last_px["PEER4"], last_px["PEER4"] * 0.99, last_px["PEER4"] * 0.98, last_px["PEER4"] * 0.96, last_px["PEER4"] * 0.94, "Paper"),
        _mock_tv_row("PEER5", round(last_px["PEER5"] * 0.996, 2), last_px["PEER5"], last_px["PEER5"] * 0.99, last_px["PEER5"] * 0.98, last_px["PEER5"] * 0.96, last_px["PEER5"] * 0.94, "Sugar"),
        _mock_tv_row("PEER6", round(last_px["PEER6"] * 0.996, 2), last_px["PEER6"], last_px["PEER6"] * 0.99, last_px["PEER6"] * 0.98, last_px["PEER6"] * 0.96, last_px["PEER6"] * 0.94, "Cables"),
    ]
    r_pre = run_pre_moc_underwrite(
        date_iso=d1, base_dir=str(tmp_path), tv_fetcher=lambda: tv_d1,
        alerts_fetcher=lambda s: {}, llm_transport=_fake_llm_approve_all, news_fetcher=lambda n, s: [],
    )
    assert r_pre["status"] == "APPROVED_SET"
    assert r_pre["approved_count"] >= 3

    # (e) Duplicate PRE_MOC backup cron skips idempotently
    r_pre_dup = run_pre_moc_underwrite(
        date_iso=d1, base_dir=str(tmp_path), tv_fetcher=lambda: tv_d1,
        alerts_fetcher=lambda s: {}, llm_transport=_fake_llm_approve_all, news_fetcher=lambda n, s: [],
    )
    assert r_pre_dup["status"] == "IDEMPOTENT_SKIP"

    quotes_d1 = {
        row["symbol"]: {
            "symbol": row["symbol"], "cmp": row["close"], "prev_close": row["prev_close"],
            "open": round(row["prev_close"] * 1.005, 2), "high": round(row["close"] * 1.003, 2),
            "low": round(row["EMA10"] * 0.998, 2), "vwap": round(row["close"] * 0.995, 2),
        }
        for row in tv_d1
    }
    r_moc1 = run_moc_execute(date_iso=d1, base_dir=str(tmp_path), quote_fetcher=lambda s: quotes_d1.get(s))
    assert r_moc1["fills"] == 3
    # (e) Duplicate MOC_EXEC backup cron skips idempotently (zero duplicate fills)
    r_moc1_dup = run_moc_execute(date_iso=d1, base_dir=str(tmp_path), quote_fetcher=lambda s: quotes_d1.get(s))
    assert r_moc1_dup["status"] == "IDEMPOTENT_SKIP"

    # (a) Verify Dashboard & Active_Trade_Tickets payload render
    br_d1 = save_and_push_sheet_payload(base_dir=str(tmp_path), dry_run=True)
    assert br_d1["tabs"]["Active_Trade_Tickets"] == 5 + 3  # 5 header rows + 3 live tickets
    dash_d1 = br_d1["payload"]["tabs"]["Portfolio_Dashboard"]
    assert dash_d1[8][8] == 3  # CNC Swing Book Open_Slots == 3

    st_d1 = json.loads((state_dir / "portfolio_state.json").read_text(encoding="utf-8"))
    by_sym = {p["symbol"]: p for p in st_d1["open_positions"]}
    a_entry, a_t1 = by_sym["ALPHA"]["entry_price"], by_sym["ALPHA"]["target1"]
    b_entry = by_sym["BETA"]["entry_price"]
    g_entry = by_sym["GAMMA"]["entry_price"]

    def _bhav_rows(dt_str: str, px_map: Dict[str, float]) -> pd.DataFrame:
        return pd.DataFrame([
            {
                "DATE": dt_str, "SYMBOL": s, "PREV_CLOSE": px_map[s] * 0.99, "OPEN": px_map[s] * 0.995,
                "HIGH": px_map[s] * 1.005, "LOW": px_map[s] * 0.99, "CLOSE": px_map[s],
                "VOLUME": 400000, "TURNOVER_RS": px_map[s] * 400000, "DELIV_QTY": 200000,
                "DELIV_PER": 50.0, "DELIV_VALUE_RS": px_map[s] * 200000,
            }
            for s in syms
        ])

    r_eod1 = run_eod_bhavcopy_audit(
        date_iso=d1, base_dir=str(tmp_path),
        bhav_downloader=lambda dt: _bhav_rows(dt, {s: quotes_d1[s]["cmp"] for s in syms}),
        meta_refresher=lambda p, h: (meta, None), nsei_stats=(25850.0, 25000.0),
    )
    assert r_eod1["drift_audits"] == 3

    # Day 2: (b) ALPHA hits T1 (+2.25R) 35% partial exit; (c) BETA hits -10% catastrophe stop; GAMMA triggers CORP_ACTION_HOLD (>18% cliff)
    d2 = sim_days[1]
    quotes_d2 = {
        "ALPHA": {"symbol": "ALPHA", "cmp": round(a_t1 * 1.02, 2), "prev_close": a_entry, "open": round(a_entry * 1.01, 2), "high": round(a_t1 * 1.03, 2), "low": round(a_entry * 1.005, 2), "vwap": a_t1},
        "BETA": {"symbol": "BETA", "cmp": round(b_entry * 0.88, 2), "prev_close": b_entry, "open": round(b_entry * 0.98, 2), "high": round(b_entry * 0.985, 2), "low": round(b_entry * 0.87, 2), "vwap": round(b_entry * 0.92, 2)},
        "GAMMA": {"symbol": "GAMMA", "cmp": round(g_entry * 0.72, 2), "prev_close": g_entry, "open": round(g_entry * 0.70, 2), "high": round(g_entry * 0.74, 2), "low": round(g_entry * 0.69, 2), "vwap": round(g_entry * 0.72, 2)},
    }
    r_moc2 = run_moc_execute(date_iso=d2, base_dir=str(tmp_path), quote_fetcher=lambda s: quotes_d2.get(s))
    assert r_moc2["partials"] == 1  # ALPHA booked T1 35%
    assert r_moc2["exits"] == 1     # BETA stopped out on -10% catastrophe stop; GAMMA held via CORP_ACTION_HOLD!

    ev_d2 = store.load_events()
    assert any(e.get("event_type") == "PARTIAL_EXIT" and e.get("symbol") == "ALPHA" for e in ev_d2)
    assert any(e.get("event_type") == "FULL_EXIT" and e.get("symbol") == "BETA" for e in ev_d2)
    st_d2 = json.loads((state_dir / "portfolio_state.json").read_text(encoding="utf-8"))
    st_d2_map = {p["symbol"]: p for p in st_d2["open_positions"]}
    assert st_d2_map["ALPHA"]["status"] == "PARTIAL_T1_BOOKED"
    assert st_d2_map["GAMMA"]["corp_action_hold"] is True

    # (d) Day 2 EOD simulates NSE HTTP 403 -> fail-closed meta fallback + visible BHAVCOPY_FALLBACK banner
    r_eod2 = run_eod_bhavcopy_audit(
        date_iso=d2, base_dir=str(tmp_path),
        bhav_downloader=lambda dt: None,
        meta_refresher=lambda p, h: (meta, "BHAVCOPY_FALLBACK: sec_list.csv HTTP 403 simulated"),
        nsei_stats=(25810.0, 25000.0),
    )
    assert r_eod2["status"] == "COMPLETED"
    br_d2 = save_and_push_sheet_payload(base_dir=str(tmp_path), dry_run=True)
    assert br_d2["payload"]["banner_severity"] == "WARNING"
    assert "BHAVCOPY_FALLBACK" in br_d2["payload"]["tabs"]["Portfolio_Dashboard"][1][10]

    # Days 3-5: ALPHA runner pushes higher to raise Chandelier stop (2.8x ATR14)
    alpha_high = round(a_t1 * 1.15, 2)
    for d_mid, bump in [(sim_days[2], 1.06), (sim_days[3], 1.11), (sim_days[4], 1.15)]:
        px_a = round(a_t1 * bump, 2)
        q_mid = {
            "ALPHA": {"symbol": "ALPHA", "cmp": px_a, "prev_close": round(px_a * 0.98, 2), "open": round(px_a * 0.99, 2), "high": px_a, "low": round(px_a * 0.98, 2), "vwap": px_a},
            "GAMMA": {"symbol": "GAMMA", "cmp": round(g_entry * 0.73, 2), "prev_close": round(g_entry * 0.72, 2), "open": round(g_entry * 0.72, 2), "high": round(g_entry * 0.74, 2), "low": round(g_entry * 0.71, 2), "vwap": round(g_entry * 0.72, 2)},
        }
        run_moc_execute(date_iso=d_mid, base_dir=str(tmp_path), quote_fetcher=lambda s, qm=q_mid: qm.get(s))
        run_eod_bhavcopy_audit(
            date_iso=d_mid, base_dir=str(tmp_path),
            bhav_downloader=lambda dt, pa=px_a: _bhav_rows(dt, {"ALPHA": pa, "BETA": b_entry * 0.88, "GAMMA": g_entry * 0.73}),
            meta_refresher=lambda p, h: (meta, None), nsei_stats=(25850.0, 25000.0),
        )

    # Day 6: ALPHA pulls back sharply below Chandelier (2.8x ATR14) & 10/20-EMA -> FULL_EXIT runner!
    d6 = sim_days[5]
    q_d6 = {
        "ALPHA": {"symbol": "ALPHA", "cmp": round(alpha_high * 0.85, 2), "prev_close": alpha_high, "open": round(alpha_high * 0.98, 2), "high": alpha_high, "low": round(alpha_high * 0.84, 2), "vwap": round(alpha_high * 0.90, 2)},
        "GAMMA": {"symbol": "GAMMA", "cmp": round(g_entry * 0.74, 2), "prev_close": round(g_entry * 0.73, 2), "open": round(g_entry * 0.73, 2), "high": round(g_entry * 0.75, 2), "low": round(g_entry * 0.72, 2), "vwap": round(g_entry * 0.74, 2)},
    }
    r_moc6 = run_moc_execute(date_iso=d6, base_dir=str(tmp_path), quote_fetcher=lambda s: q_d6.get(s))
    assert r_moc6["exits"] == 1
    ev_d6 = store.load_events()
    alpha_full = [e for e in ev_d6 if e.get("event_type") == "FULL_EXIT" and e.get("symbol") == "ALPHA"]
    assert len(alpha_full) == 1
    assert alpha_full[0]["net_pnl"] > 0
    run_eod_bhavcopy_audit(
        date_iso=d6, base_dir=str(tmp_path),
        bhav_downloader=lambda dt: _bhav_rows(dt, {"ALPHA": alpha_high * 0.85, "BETA": b_entry * 0.88, "GAMMA": g_entry * 0.74}),
        meta_refresher=lambda p, h: (meta, None), nsei_stats=(25860.0, 25000.0),
    )

    # Days 7-10: Quiet EOD & idempotency sweep across remaining days to complete full 10-day cycle
    for d_rest in sim_days[6:]:
        run_moc_execute(date_iso=d_rest, base_dir=str(tmp_path), quote_fetcher=lambda s: {"symbol": "GAMMA", "cmp": round(g_entry * 0.74, 2), "prev_close": round(g_entry * 0.74, 2), "open": round(g_entry * 0.74, 2), "high": round(g_entry * 0.75, 2), "low": round(g_entry * 0.73, 2), "vwap": round(g_entry * 0.74, 2)} if s == "GAMMA" else None)
        run_eod_bhavcopy_audit(
            date_iso=d_rest, base_dir=str(tmp_path),
            bhav_downloader=lambda dt: _bhav_rows(dt, {"ALPHA": alpha_high * 0.90, "BETA": b_entry * 0.88, "GAMMA": g_entry * 0.74}),
            meta_refresher=lambda p, h: (meta, None), nsei_stats=(25900.0, 25000.0),
        )

    final_state = json.loads((state_dir / "portfolio_state.json").read_text(encoding="utf-8"))
    assert len(final_state["completed_phases"]) == 1 + 10 + 10  # 1 PRE_MOC + 10 MOC_EXEC + 10 EOD_AUDIT
    # Verify exact single open GAMMA (CORP_ACTION_HOLD) and 3 closed ledger legs (BETA full, ALPHA partial, ALPHA runner)
    assert [p["symbol"] for p in final_state["open_positions"]] == ["GAMMA"]
    assert final_state["closed_trades_count"] == 3
    assert final_state["total_friction"] > 0
