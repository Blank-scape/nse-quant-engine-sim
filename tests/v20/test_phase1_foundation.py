import io
import json
import os
import zipfile
import pytest
import pandas as pd

from scripts.v20.config_loader import load_engine_params
from scripts.v20.zerodha_friction import ZerodhaFrictionV20
from scripts.v20.data_feeds import (
    parse_sec_bhavdata_full_bytes,
    parse_isin_map_from_bhav_zip,
    parse_mto_delivery_dat,
    parse_sec_list_whitelist,
    apply_split_bonus_adjustments,
    refresh_universe_meta,
)
from scripts.v20.state_store import EventStore


def test_config_schema_and_v20_0_2_defaults():
    cfg = load_engine_params()
    assert cfg["version"] == "v20.0.2"
    assert cfg["schedule_ist"]["pre_moc_underwrite"] == "15:10"
    assert cfg["schedule_ist"]["moc_execute"] == "15:24"
    assert cfg["schedule_ist"]["continuous_close"] == "15:30"
    assert cfg["alpha_scoring"]["score_mode"] == "IC_CLEAN"
    assert cfg["alpha_scoring"]["deliv_lookback_mode"] == "LAGGED_T_MINUS_1"
    assert cfg["sizing"]["max_cnc_slots"] == 5
    assert cfg["sizing"]["max_slot_exposure_pct"] == 0.20
    assert cfg["stops_and_exits"]["step3_t1_r"] == 2.25
    assert cfg["stops_and_exits"]["catastrophe_stop_pct"] == 0.10
    assert cfg["stops_and_exits"]["step4_chandelier_atr_mult"] == 2.8
    assert cfg["regime_3state"]["RISK_ON"]["enable_slot4_mtf"] is False
    assert cfg["regime_tiers"]["T1_FULL_RISK_ON"]["enable_slot4_mtf"] is False


def test_zerodha_cnc_and_mtf_friction_exact():
    cfg = load_engine_params()
    fric = ZerodhaFrictionV20(cfg)

    # CNC Rs 30,000 buy & Rs 33,000 sell
    cnc = fric.calculate("CNC_CASH (1x)", buy_turnover=30000.0, sell_turnover=33000.0)
    assert cnc.brokerage == 0.0
    assert cnc.stt == 63.0  # round(0.001 * 63000)
    assert cnc.dp_charges == 15.93
    assert cnc.mtf_pledge_unpledge == 0.0
    assert cnc.mtf_interest == 0.0
    assert cnc.slippage == round(63000.0 * 0.0005, 2)  # 31.50 (single-counted 5bps per leg)

    # MTF Rs 30,000 buy (7500 margin, 22500 loan) & Rs 33,000 sell held 5 calendar days
    mtf = fric.calculate("MTF_SWING (4x)", buy_turnover=30000.0, sell_turnover=33000.0, funded_loan=22500.0, calendar_hold_days=5)
    assert mtf.brokerage == 40.0  # Rs 20 + Rs 20
    assert mtf.mtf_pledge_unpledge == 35.40  # 17.70 pledge + 17.70 unpledge
    assert mtf.mtf_interest == round(22500.0 * 0.0004 * 5, 2)  # Rs 45.00
    assert mtf.dp_charges == 15.93

    # 0-day MTF = 0 interest
    mtf_0 = fric.calculate("MTF_SWING (4x)", buy_turnover=30000.0, sell_turnover=33000.0, funded_loan=22500.0, calendar_hold_days=0)
    assert mtf_0.mtf_interest == 0.0

    # Fee hurdle
    assert fric.passes_fee_hurdle("CNC_CASH (1x)", 30, 1000.0, 1100.0) is True
    assert fric.passes_fee_hurdle("MTF_SWING (4x)", 30, 1000.0, 1012.0, funded_loan=22500.0, est_hold_calendar_days=5) is False


def test_sec_bhavdata_parser_strips_whitespace_and_guards_holiday_and_drift():
    csv_ok = (
        "SYMBOL , SERIES , DATE1 , PREV_CLOSE , OPEN_PRICE , HIGH_PRICE , LOW_PRICE , LAST_PRICE , CLOSE_PRICE , AVG_PRICE , TTL_TRD_QNTY , TURNOVER_LACS , NO_OF_TRADES , DELIV_QTY , DELIV_PER\n"
        " RELIANCE , EQ , 11-Dec-2026 , 1200.00 , 1205.00 , 1220.00 , 1198.00 , 1215.00 , 1216.00 , 1210.00 , 1000000 , 12100.00 , 50000 , 550000 , 55.00\n"
        " BADCO , BE , 11-Dec-2026 , 100.00 , 100.00 , 102.00 , 99.00 , 101.00 , 101.00 , 100.50 , 10000 , 10.05 , 100 , 5000 , 50.00\n"
    ).encode("utf-8")
    df = parse_sec_bhavdata_full_bytes(csv_ok, "2026-12-11")
    assert len(df) == 1
    assert df.loc[0, "SYMBOL"] == "RELIANCE"
    assert df.loc[0, "CLOSE"] == 1216.0
    assert df.loc[0, "DELIV_VALUE_RS"] == pytest.approx(550000.0 * 1216.0)

    # Holiday duplicate guard: file contains Dec 10 when Dec 11 was requested
    with pytest.raises(ValueError, match="Holiday/Stale DATE1 guard"):
        parse_sec_bhavdata_full_bytes(csv_ok, "2026-12-14")

    # Schema drift guard (all NULL numeric col)
    csv_null = (
        "SYMBOL,SERIES,DATE1,PREV_CLOSE,OPEN_PRICE,HIGH_PRICE,LOW_PRICE,LAST_PRICE,CLOSE_PRICE,AVG_PRICE,TTL_TRD_QNTY,TURNOVER_LACS,NO_OF_TRADES,DELIV_QTY,DELIV_PER\n"
        "ABC,EQ,11-Dec-2026,100,101,102,99,100,-,100,1000,1,10,500,50\n"
    ).encode("utf-8")
    # CLOSE_PRICE is NULL ('-') -> fails loudly
    csv_null_close = (
        "SYMBOL,SERIES,DATE1,PREV_CLOSE,OPEN_PRICE,HIGH_PRICE,LOW_PRICE,LAST_PRICE,CLOSE_PRICE,AVG_PRICE,TTL_TRD_QNTY,TURNOVER_LACS,NO_OF_TRADES,DELIV_QTY,DELIV_PER\n"
        "ABC,EQ,11-Dec-2026,100,101,102,99,100,-,100,1000,1,10,500,50\n"
    ).encode("utf-8")
    with pytest.raises(ValueError, match="all-NULL"):
        parse_sec_bhavdata_full_bytes(csv_null_close, "2026-12-11")


def test_isin_zip_joins_and_mto_and_seclist_parsers():
    buf_udiff = io.BytesIO()
    with zipfile.ZipFile(buf_udiff, "w") as zf:
        zf.writestr("BhavCopy_NSE_CM.csv", "TckrSymb,SctySrs,ISIN\nTCS,EQ,INE467B01029\nTCS,BE,BADISIN\n")
    imap = parse_isin_map_from_bhav_zip(buf_udiff.getvalue())
    assert imap[("TCS", "EQ")] == "INE467B01029"

    buf_leg = io.BytesIO()
    with zipfile.ZipFile(buf_leg, "w") as zf:
        zf.writestr("cm14JUN2024bhav.csv", "SYMBOL,SERIES,ISIN\nINFY,EQ,INE009A01021\n")
    imap_leg = parse_isin_map_from_bhav_zip(buf_leg.getvalue())
    assert imap_leg[("INFY", "EQ")] == "INE009A01021"

    mto_raw = b"10,HEADER\n20,1,RELIANCE,EQ,1000,620,62.00\n20,2,OLDCO,BE,500,250,50.00\n"
    mto = parse_mto_delivery_dat(mto_raw)
    assert mto == {"RELIANCE": (620.0, 62.0)}

    sec_csv = (
        "Symbol,Series,Security Name,Band,Remarks\n"
        "TCS,EQ,Tata Consultancy,No Band,\n"
        "MIDCAP20,EQ,Good Stock,20,\n"
        "TRAP5,EQ,Upper Circuit Trap,5,\n"
        "ASMTRAP,EQ,Surveillance Trap,20,ASM Stage 1\n"
        "BESERIES,BE,Trade To Trade,No Band,\n"
    ).encode("utf-8")
    wl = parse_sec_list_whitelist(sec_csv)
    assert set(wl.keys()) == {"TCS", "MIDCAP20"}


def test_split_bonus_backward_adjustment():
    # Simulate 1:2 stock split on 2024-06-10: day before close=2000, split day prev_close=1000
    df = pd.DataFrame([
        {"DATE": "2024-06-06", "SYMBOL": "SPLITCO", "PREV_CLOSE": 1950.0, "OPEN": 1960.0, "HIGH": 2000.0, "LOW": 1940.0, "CLOSE": 1980.0, "VOLUME": 10000.0, "DELIV_QTY": 5000.0},
        {"DATE": "2024-06-07", "SYMBOL": "SPLITCO", "PREV_CLOSE": 1980.0, "OPEN": 1980.0, "HIGH": 2020.0, "LOW": 1970.0, "CLOSE": 2000.0, "VOLUME": 12000.0, "DELIV_QTY": 6000.0},
        {"DATE": "2024-06-10", "SYMBOL": "SPLITCO", "PREV_CLOSE": 1000.0, "OPEN": 1005.0, "HIGH": 1040.0, "LOW": 995.0, "CLOSE": 1030.0, "VOLUME": 25000.0, "DELIV_QTY": 12500.0},
    ])
    adj = apply_split_bonus_adjustments(df)
    # Historical rows multiplied by 0.5, split day multiplier = 1.0
    assert adj.loc[0, "CLOSE"] == pytest.approx(990.0)
    assert adj.loc[1, "CLOSE"] == pytest.approx(1000.0)
    assert adj.loc[1, "VOLUME"] == pytest.approx(24000.0)
    assert adj.loc[2, "CLOSE"] == pytest.approx(1030.0)
    # Rupee turnover invariant preserved
    assert (adj.loc[1, "CLOSE"] * adj.loc[1, "VOLUME"]) == pytest.approx(2000.0 * 12000.0)

    # Extreme special dividend / 1:80 corporate action (Majesco-style ratio 0.012)
    df_ext = pd.DataFrame([
        {"DATE": "2020-12-22", "SYMBOL": "DIVCO", "PREV_CLOSE": 980.0, "OPEN": 980.0, "HIGH": 990.0, "LOW": 970.0, "CLOSE": 985.0, "VOLUME": 1000.0, "DELIV_QTY": 500.0},
        {"DATE": "2020-12-23", "SYMBOL": "DIVCO", "PREV_CLOSE": 12.0, "OPEN": 12.1, "HIGH": 12.5, "LOW": 11.8, "CLOSE": 12.2, "VOLUME": 10000.0, "DELIV_QTY": 5000.0},
    ])
    adj_ext = apply_split_bonus_adjustments(df_ext)
    assert adj_ext.loc[0, "CLOSE"] == pytest.approx(12.0)

    # Unadjusted PREV_CLOSE ex-bonus cliff (HDFCBANK / BEL / ANANDRATHI quirk)
    df_cliff = pd.DataFrame([
        {"DATE": "2025-08-25", "SYMBOL": "HDFCBANK", "PREV_CLOSE": 1964.6, "OPEN": 1960.2, "HIGH": 1970.0, "LOW": 1955.0, "CLOSE": 1964.1, "VOLUME": 8759022.0, "DELIV_QTY": 5000000.0},
        {"DATE": "2025-08-26", "SYMBOL": "HDFCBANK", "PREV_CLOSE": 1964.1, "OPEN": 979.5, "HIGH": 985.0, "LOW": 970.0, "CLOSE": 973.4, "VOLUME": 16917731.0, "DELIV_QTY": 9000000.0},
    ])
    adj_cliff = apply_split_bonus_adjustments(df_cliff)
    assert adj_cliff.loc[0, "CLOSE"] == pytest.approx(979.5, abs=0.1)
    assert adj_cliff.loc[1, "CLOSE"] == pytest.approx(973.4, abs=0.1)

    # ETF exclusion helper
    from scripts.v20.data_feeds import filter_non_etf_equities, is_etf_symbol
    assert is_etf_symbol("NIFTYBEES") is True
    assert is_etf_symbol("MON100") is True
    assert is_etf_symbol("GOLDBEES") is True
    assert is_etf_symbol("LIQUIDBEES") is True
    assert is_etf_symbol("HDFCBANK") is False
    assert is_etf_symbol("BEL") is False
    mix = pd.DataFrame([{"SYMBOL": "NIFTYBEES"}, {"SYMBOL": "TCS"}, {"SYMBOL": "MON100"}, {"SYMBOL": "BEL"}])
    assert filter_non_etf_equities(mix)["SYMBOL"].tolist() == ["TCS", "BEL"]


    # Authoritative INE* ISIN + EQUITY_L.csv filter (catches SBISILVER/AXISILVER/SILVER/etc.)
    from scripts.v20.data_feeds import filter_non_etf_equities, is_pure_equity_isin, parse_equity_l_csv
    eq_l_raw = (
        "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\n"
        "TCS,Tata Consultancy Services Ltd,EQ,25-AUG-2004,1,1,INE467B01029,1\n"
        "BEL,Bharat Electronics Ltd,EQ,19-JUL-2000,1,1,INE263A01024,1\n"
        "SBISILVER,SBI Silver ETF,EQ,01-JAN-2024,1,1,INF200KA1T99,1\n"
        "AXISILVER,Axis Silver ETF,EQ,01-JAN-2024,1,1,INF846K011K8,1\n"
        "BECO,Some BE Stock,BE,01-JAN-2024,1,1,INE000X01011,1\n"
    ).encode("utf-8")
    eq_map = parse_equity_l_csv(eq_l_raw)
    assert set(eq_map.keys()) == {"TCS", "BEL"}
    assert is_pure_equity_isin("INE467B01029") is True
    assert is_pure_equity_isin("INF200KA1T99") is False

    # Rejects INF* ETFs both via ISIN column AND via EQUITY_L map when ISIN column is absent
    with_isin = pd.DataFrame([
        {"SYMBOL": "TCS", "ISIN": "INE467B01029"},
        {"SYMBOL": "SBISILVER", "ISIN": "INF200KA1T99"},
        {"SYMBOL": "AXISILVER", "ISIN": "INF846K011K8"},
        {"SYMBOL": "SILVER", "ISIN": "INF109KC1Y56"},
        {"SYMBOL": "BEL", "ISIN": ""},
    ])
    assert filter_non_etf_equities(with_isin, equity_isin_map=eq_map)["SYMBOL"].tolist() == ["TCS", "BEL"]

    no_isin = pd.DataFrame([
        {"SYMBOL": "TCS"},
        {"SYMBOL": "SBISILVER"},
        {"SYMBOL": "AXISILVER"},
        {"SYMBOL": "SBIGOLD"},
        {"SYMBOL": "HDFCGOLD"},
        {"SYMBOL": "DEFENCE"},
        {"SYMBOL": "BEL"},
    ])
    assert filter_non_etf_equities(no_isin, equity_isin_map=eq_map)["SYMBOL"].tolist() == ["TCS", "BEL"]


def test_fail_closed_universe_meta(tmp_path):
    meta_file = tmp_path / "nse_universe_meta.json"
    with open(meta_file, "w", encoding="utf-8") as f:
        json.dump({"whitelist": {"SAFECO": {"series": "EQ", "band": "20"}}, "holidays": []}, f)

    class BrokenClient:
        last_fallback_warning = None
        def get_bytes(self, url, extra_headers=None):
            raise RuntimeError("HTTP 403 Forbidden")

    meta, warn = refresh_universe_meta(str(meta_file), holidays=[], client=BrokenClient())
    assert "SAFECO" in meta["whitelist"]
    assert "BHAVCOPY_FALLBACK" in warn


def test_event_store_materialization_and_idempotency(tmp_path):
    ev_path = tmp_path / "events.jsonl"
    snap_path = tmp_path / "portfolio_state.json"
    store = EventStore(str(ev_path), str(snap_path))

    store.append_event({"event_type": "PHASE_COMPLETED", "date": "2026-12-11", "phase": "PRE_MOC"})
    assert store.has_phase_completed("2026-12-11", "PRE_MOC") is True
    assert store.has_phase_completed("2026-12-11", "MOC_EXECUTE") is False

    store.append_event({
        "event_type": "TRADE_OPEN", "date": "2026-12-10", "trade_id": "T1", "symbol": "RUBICON",
        "segment": "CNC_CASH (1x)", "entry_price": 1000.0, "qty": 30, "stop_loss": 950.0, "target1": 1092.5,
    })
    state = store.materialize(starting_capital=100000.0, mark_prices={"RUBICON": 1050.0})
    assert state["open_mtm"] == 1500.0
    assert state["realized_equity"] == 100000.0
    assert state["current_net_equity"] == 101500.0
    assert state["sizing_equity"] == 100000.0  # min(realized, net)
    assert state["open_heat_rs"] == 1500.0  # 30 * (1000 - 950)
    assert state["available_cash"] == 70000.0

    # Capital reset clears active sleeves & realized PnL while retaining closed trade memory
    store.append_event({
        "event_type": "FULL_EXIT", "date": "2026-12-11", "trade_id": "T1", "symbol": "RUBICON",
        "reason": "CLOSED_SL", "exit_price": 950.0, "qty": 30, "friction": 100.0, "net_pnl": -1600.0,
    })
    store.append_event({
        "event_type": "CAPITAL_RESET", "date": "2026-12-17", "new_starting_capital": 100000.0,
        "cleared_open_positions": [], "note": "Fresh 1L reset",
    })
    reset_state = store.materialize(starting_capital=100000.0)
    assert reset_state["starting_capital"] == 100000.0
    assert reset_state["realized_pnl"] == 0.0
    assert reset_state["total_friction"] == 0.0
    assert reset_state["current_net_equity"] == 100000.0
    assert reset_state["available_cash"] == 100000.0
    assert reset_state["used_cash"] == 0.0
    assert reset_state["open_positions"] == []
    assert reset_state["closed_trades_count"] == 0
    assert len(reset_state["archived_closed_trades"]) == 1


def test_resolve_rolling_eod_cache_prefers_max_date_over_mtime(tmp_path):
    """Even when git checkout gives parquet a newer mtime, max DATE wins!"""
    import time
    from scripts.v20.data_feeds import resolve_rolling_eod_cache_path

    gz_path = tmp_path / "nse_eod_cache_rolling_1y.csv.gz"
    pq_path = tmp_path / "nse_eod_rolling.parquet"

    pd.DataFrame([{"DATE": "2026-12-21", "SYMBOL": "TCS", "CLOSE": 4000.0}]).to_csv(gz_path, index=False, compression="gzip")
    pd.DataFrame([{"DATE": "2026-12-11", "SYMBOL": "TCS", "CLOSE": 3900.0}]).to_parquet(pq_path, index=False)

    now = time.time()
    os.utime(gz_path, (now - 3600, now - 3600))
    os.utime(pq_path, (now, now))

    chosen = resolve_rolling_eod_cache_path(str(tmp_path))
    assert os.path.basename(chosen) == "nse_eod_cache_rolling_1y.csv.gz"
