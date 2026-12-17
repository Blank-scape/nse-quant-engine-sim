import json
import os
import pytest

from scripts.v20.sheet_bridge import build_sheet_render_payload, export_v19_sheet, save_and_push_sheet_payload
from scripts.v20.migrate_v19_to_v20 import run_migration


def _sample_state_and_events():
    state = {
        "starting_capital": 100000.0,
        "current_net_equity": 103450.25,
        "realized_pnl": 1200.50,
        "open_mtm": 2249.75,
        "total_friction": 481.17,
        "equity_hwm": 104000.0,
        "open_heat_pct": 0.042,
        "used_cash": 61271.30,
        "available_cash": 39929.20,
        "sizing_equity": 101200.50,
        "regime": {"tier": "RISK_ON", "breadth_pct": 58.4, "nsei_close": 25889.45, "nsei_ema50": 25300.0},
        "warnings": ["BHAVCOPY_FALLBACK: NSE archive returned HTTP 403"],
        "open_positions": [
            {
                "trade_id": "20261126-MOC-3-86",
                "entry_date": "2026-11-26",
                "symbol": "RUBICON",
                "segment": "CNC_CASH (1x)",
                "entry_price": 1856.66,
                "last_cmp": 1997.50,
                "stop_loss": 1866.35,
                "initial_stop": 1760.35,
                "target1": 2073.35,
                "qty": 17,
                "high_wm": 2010.0,
                "trading_days_held": 12,
                "status": "ACTIVE_LIVE",
            },
            {
                "trade_id": "20261207-MOC-3-80",
                "entry_date": "2026-12-07",
                "symbol": "PRIVISCL",
                "segment": "CNC_CASH (1x)",
                "entry_price": 3895.17,
                "last_cmp": 3934.10,
                "stop_loss": 3757.35,
                "initial_stop": 3757.35,
                "target1": 4205.25,
                "qty": 8,
                "high_wm": 3950.0,
                "trading_days_held": 5,
                "status": "ACTIVE_LIVE",
            },
        ],
    }
    events = [
        {"event_type": "LIQUIDBEES_ACCRUAL", "date": "2026-12-14", "interest_rs": 7.12},
        {"event_type": "EXECUTION_DRIFT_AUDIT", "date": "2026-12-11", "symbol": "CEATLTD", "sim_entry_1525": 3713.51, "official_bhavcopy_close": 3712.40, "drift_bps": -2.99},
        {
            "event_type": "MIGRATED_CLOSED_TRADE",
            "trade_id": "20261125-MOC-2-80",
            "date_issued": "2026-11-25",
            "date": "2026-11-27",
            "symbol": "DABUR",
            "segment": "CNC_CASH (1x)",
            "qty": 78,
            "entry_price": 427.13,
            "exit_price": 411.50,
            "buy_turnover": 33316.14,
            "sell_turnover": 32097.00,
            "gross_pnl": -1219.14,
            "hold_days": 2,
            "brokerage_dp_pledge": 15.93,
            "stt_ctt": 65.41,
            "nse_stamp_sebi": 7.01,
            "gst_18pct": 0.36,
            "mtf_interest": 0.0,
            "slippage_cost": 32.71,
            "friction": 121.42,
            "net_pnl": -1340.56,
            "net_roi_pct": -4.02,
            "reason": "CLOSED_SL",
        },
    ]
    return state, events


def test_sheet_bridge_payload_googlefinance_and_unset_url_fallback(tmp_path, capsys):
    state, events = _sample_state_and_events()
    moc_q = {
        "date": "2026-12-14",
        "status": "APPROVED_SET",
        "regime": "RISK_ON",
        "model_used": "gemini-4-hydrogen",
        "approved": [
            {
                "symbol": "BEL", "company_name": "Bharat Electronics", "industry": "Aerospace & Defense",
                "macro_sector": "NIFTY_CAPITAL_GOODS", "swing_alpha_score": 88.2, "close": 312.50,
                "deliv_pct_5d": 54.0, "pct_from_52w_high": 1.8, "atr5_atr20_ratio": 0.72, "perf_6m": 0.28,
                "priorityRank": 1, "sizingMultiplier": 1.15,
            }
        ],
    }

    payload = build_sheet_render_payload(state, events, moc_queue=moc_q, as_of_ist="2026-12-14 15:30:00 IST")
    assert payload["banner_severity"] == "WARNING"
    tabs = payload["tabs"]
    assert set(tabs.keys()) == {
        "Portfolio_Dashboard",
        "Active_Trade_Tickets",
        "Audited_Ledger_and_Friction",
        "Opportunity_Rotation_Matrix",
        "AI_Veto_Audit_Log",
    }

    # Dashboard surfaces BHAVCOPY_FALLBACK + execution drift + LiquidBees yield + Equity Sparkline + vertical friction table
    dash_text = json.dumps(tabs["Portfolio_Dashboard"])
    assert "BHAVCOPY_FALLBACK" in dash_text and "CEATLTD" in dash_text and "7.12" in dash_text
    assert "=SPARKLINE(" in dash_text
    assert "Brokerage & CDSL DP Fees" in dash_text

    # Active_Trade_Tickets wraps C6/C7 in IFERROR(GOOGLEFINANCE(...)) & zero PENDING_OPEN
    tickets = tabs["Active_Trade_Tickets"]
    assert tickets[5][6] == '=IFERROR(GOOGLEFINANCE("NSE:"&C6, "price"), 1997.5)'
    assert tickets[6][6] == '=IFERROR(GOOGLEFINANCE("NSE:"&C7, "price"), 3934.1)'
    assert "PENDING_OPEN" not in json.dumps(tickets)

    # Graceful fallback when SHEET_BRIDGE_URL is unset: saves state/sheet_render_payload.json without raising
    cfg_src = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "config", "engine_params.json"))
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "engine_params.json").write_text(open(cfg_src, encoding="utf-8").read(), encoding="utf-8")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    (tmp_path / "state" / "portfolio_state.json").write_text(json.dumps(state), encoding="utf-8")
    (tmp_path / "state" / "moc_queue_20261214.json").write_text(json.dumps(moc_q), encoding="utf-8")

    out_unset = save_and_push_sheet_payload(base_dir=str(tmp_path), bridge_url="", bridge_secret="")
    assert out_unset["status"] == "SAVED_NO_BRIDGE_URL"
    assert os.path.exists(tmp_path / "state" / "sheet_render_payload.json")
    assert "WARNING: SHEET_BRIDGE_URL is unset" in capsys.readouterr().out


def test_dopost_body_schema_redirect_and_retry(tmp_path):
    state, events = _sample_state_and_events()
    cfg_src = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "config", "engine_params.json"))
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "engine_params.json").write_text(open(cfg_src, encoding="utf-8").read(), encoding="utf-8")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    (tmp_path / "state" / "portfolio_state.json").write_text(json.dumps(state), encoding="utf-8")

    calls = []

    class FakeResp:
        def __init__(self, code, data):
            self.status_code = code
            self._data = data
            self.text = json.dumps(data)
        def json(self):
            return self._data

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        # Assert Apps Script invariants: secret inside JSON body, NO headers/params, allow_redirects=True
        assert "headers" not in kwargs
        assert "params" not in kwargs
        assert "?" not in url
        assert kwargs["allow_redirects"] is True
        assert kwargs["json"]["secret"] == "top-secret-xyz"
        if len(calls) == 1:
            return FakeResp(503, {"status": "TRANSIENT"})
        return FakeResp(200, {"status": "OK", "action": kwargs["json"]["action"], "tabs_updated": {"Portfolio_Dashboard": 16}})

    res = save_and_push_sheet_payload(
        base_dir=str(tmp_path),
        bridge_url="https://script.google.com/macros/s/FAKE_ID/exec",
        bridge_secret="top-secret-xyz",
        post_fn=fake_post,
    )
    assert len(calls) == 2
    assert calls[0][1]["json"]["action"] == "render_v20"
    assert res["status"] == "RENDERED_VIA_BRIDGE"


def test_export_v19_to_migrator_reconciles_within_1_rupee(tmp_path):
    cfg_src = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "config", "engine_params.json"))
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "engine_params.json").write_text(open(cfg_src, encoding="utf-8").read(), encoding="utf-8")

    # Mock exact v19.0.12 export response from DoorbellAndRenderer.gs (`export_v19`)
    mock_export = {
        "status": "OK",
        "action": "export_v19",
        "script_properties": {
            "INIT_SL_20261126-MOC-3-86": "1760.35",
            "HIGH_WM_20261126-MOC-3-86": "2012.50",
        },
        "tabs": {
            "Portfolio_Dashboard": [
                ["NSE TITLE"], ["SUB"], [],
                ["Starting Capital", "Current Net Equity", "Realized Net P&L", "Unrealized Live MTM", "Market_Regime"],
                [100000.0, 100307.89, -2032.77, 2340.66, "RISK_ON"],
            ],
            "Audited_Ledger_and_Friction": [
                ["TITLE"], ["SUB"], [],
                ["Trade_ID", "Date_Issued", "Date_Exited", "Symbol", "Segment", "Direction", "Exit_Qty", "Entry_Price", "Exit_Price", "Buy_Turnover", "Sell_Turnover", "Gross_PnL", "Hold_Days", "Funded_Loan", "Brokerage_DP_Pledge", "STT_CTT", "NSE_Stamp_SEBI", "GST_18pct", "MTF_Interest", "Slippage_Penalty", "Total_Friction", "Net_Audited_PnL", "Net_ROI_Margin", "Audit_Resolution"],
                ["T1", "2026-11-25", "2026-11-27", "DABUR", "CNC_CASH (1x)", "LONG", 78, 427.13, 411.50, 33316.14, 32097.00, -1219.14, 2, 0.0, 15.93, 65.41, 7.01, 0.36, 0.0, 32.71, 121.42, -1340.56, -0.0402, "CLOSED_SL"],
                ["T2", "2026-11-23", "2026-12-04", "MILKYMIST", "CNC_CASH (1x)", "LONG", 92, 339.55, 346.75, 31238.60, 31901.00, 662.40, 11, 0.0, 15.93, 63.14, 6.62, 0.35, 0.0, 31.57, 117.61, 544.79, 0.0174, "CLOSED_SWING_STAGNATION_7D"],
                ["T3", "2026-11-30", "2026-12-07", "SOBHA", "CNC_CASH (1x)", "LONG", 24, 1356.81, 1297.20, 32563.44, 31132.80, -1430.64, 7, 0.0, 15.93, 63.70, 6.84, 0.35, 0.0, 31.85, 118.67, -1549.31, -0.0476, "CLOSED_SL"],
                ["T4", "2026-12-04", "2026-12-11", "RBLBANK", "CNC_CASH (1x)", "LONG", 81, 409.47, 414.85, 33167.07, 33602.85, 435.78, 7, 0.0, 15.93, 66.77, 7.02, 0.37, 0.0, 33.38, 123.48, 312.30, 0.0094, "CLOSED_SWING_STAGNATION_7D"],
            ],
            "Active_Trade_Tickets": [
                ["TITLE"], ["SUB"], [],
                ["Trade_ID", "Date_Issued", "Symbol", "Segment_Leverage", "Direction", "Ref_Close", "Entry_Trigger", "Live_CMP", "Stop_Loss", "Target_1", "Target_2", "Qty", "Total_Exposure_Rs", "Cash_Margin_Rs", "Funded_Loan_Rs", "Rationale", "Status", "Live_Net_MTM_Rs"],
                ["20261126-MOC-3-86", "2026-11-26", "RUBICON", "CNC_CASH (1x)", "LONG", 1856.10, 1856.66, 1997.50, 1866.35, 2104.19, 0.0, 17, 31563.22, 31563.22, 0.0, "", "ACTIVE_LIVE", 2272.96],
                ["20261207-MOC-3-80", "2026-12-07", "PRIVISCL", "CNC_CASH (1x)", "LONG", 3894.00, 3895.17, 3934.10, 3757.35, 4239.72, 0.0, 8, 31161.36, 31161.36, 0.0, "", "ACTIVE_LIVE", 194.62],
                ["20261211-MOC-3-80", "2026-12-11", "CEATLTD", "CNC_CASH (1x)", "LONG", 3712.40, 3713.51, 3711.60, 3583.35, 3941.29, 0.0, 8, 29708.08, 29708.08, 0.0, "", "ACTIVE_LIVE", -126.92],
                ["20261125-MOC-2-80", "2026-11-25", "DABUR", "CNC_CASH (1x)", "LONG", 427.00, 427.13, 411.50, 411.65, 465.83, 0.0, 78, 33316.14, 33316.14, 0.0, "", "CLOSED_SL", 0.0],
            ],
            "AI_Veto_Audit_Log": [
                ["Timestamp", "Date", "Symbol", "CMP_At_Veto", "Veto_Reason", "Outcome"],
                ["2026-11-23 14:41:51", "2026-11-23", "PRESTIGE", 1684.0, "Sector divergence", "VETOED_MOC_PURGE"],
            ],
        },
    }

    snap_file = tmp_path / "v19_export.json"
    snap_file.write_text(json.dumps(mock_export), encoding="utf-8")

    # Verify export_v19_sheet via mock HTTP POST (secret in body)
    class FakeExpResp:
        status_code = 200
        def json(self):
            return mock_export

    exp_res = export_v19_sheet(
        bridge_url="https://script.google.com/macros/s/FAKE/exec",
        bridge_secret="sec-1",
        post_fn=lambda url, **kw: FakeExpResp(),
    )
    assert exp_res["status"] == "OK"

    res = run_migration(
        base_dir=str(tmp_path),
        snapshot_path=str(snap_file),
        dry_run=False,
        as_of_date="2026-12-14",
    )
    assert res["status"] == "MIGRATED"
    assert res["open_positions_count"] == 3
    assert res["closed_trades_count"] == 4
    assert res["reconcile_diff_net_rs"] <= 1.00
    assert res["reconcile_diff_realized_rs"] <= 1.00

    # Verify INIT_SL and HIGH_WM from ScriptProperties transferred to RUBICON
    snap = json.loads((tmp_path / "state" / "portfolio_state.json").read_text(encoding="utf-8"))
    rubicon = next(p for p in snap["open_positions"] if p["symbol"] == "RUBICON")
    assert rubicon["initial_stop"] == 1760.35
    assert rubicon["high_wm"] == 2012.50

    # Verify Google Sheets serial-date unformatted values convert cleanly to YYYY-MM-DD
    from scripts.v20.migrate_v19_to_v20 import _to_iso_date
    assert _to_iso_date(46352) == "2026-11-26"
    assert _to_iso_date(46370) == "2026-12-14"


def test_fetch_nsei_close_and_ema50_parsing(monkeypatch):
    from scripts.v20.eod_bhavcopy_audit import fetch_nsei_close_and_ema50

    class FakeResp:
        status_code = 200
        def json(self):
            return {"chart": {"result": [{"indicators": {"quote": [{"close": [24000.0 + i * 20.0 for i in range(60)]}]}}]}}

    monkeypatch.setattr("scripts.v20.eod_bhavcopy_audit.requests.get", lambda *a, **kw: FakeResp())
    close_px, ema50 = fetch_nsei_close_and_ema50()
    assert close_px == 25180.0
    assert 24000.0 < ema50 < 25180.0
