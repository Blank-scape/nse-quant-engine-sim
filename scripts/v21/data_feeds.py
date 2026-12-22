"""
Data feeds for v21.0 APEX-CORE (`scripts/v21/data_feeds.py`).
Reuses authoritative Bhavcopy/ISIN/EQUITY_L.csv/split-adjust utilities from `scripts/v20/data_feeds.py`
and adds broad full-universe live TradingView scanning (`range: [0, 450]`, ADV >= Rs 12 Cr)
plus Yahoo fallback for held positions missing from TradingView.
"""

import json
import os
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from scripts.v20.data_feeds import (  # noqa: F401
    HttpClientWithBackoff,
    apply_split_bonus_adjustments,
    download_nse_eod_day,
    filter_non_etf_equities,
    is_pure_equity_isin,
    load_or_build_eod_cache,
    parse_equity_l_csv,
    refresh_universe_meta,
    resolve_rolling_eod_cache_path,
    save_eod_cache,
)

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEFAULT_V21_PARAMS_PATH = os.path.join(REPO_ROOT, "config", "v21_params.json")


def load_v21_params(path: Optional[str] = None) -> Dict[str, Any]:
    target = path or DEFAULT_V21_PARAMS_PATH
    with open(target, "r", encoding="utf-8") as f:
        return json.load(f)


def fetch_live_eligible_prices_tv(
    min_adv_cr: float = 12.0,
    limit: int = 1800,
    client: Optional[HttpClientWithBackoff] = None,
    min_price: float = 100.0,
    max_price: float = 6000.0,
    page_size: int = 900,
) -> Dict[str, Dict[str, Any]]:
    """
    Broad paginated TradingView `/india/scan` (`[0, 900]`, `[900, 1800]`, ...) pulling live
    prices for ~100% of all eligible >= Rs 15 Cr NSE equities (eliminates the old 450-row blind spot).
    """
    cli = client or HttpClientWithBackoff(timeout=15, max_retries=2)
    min_adv_rs = float(min_adv_cr) * 1e7
    out: Dict[str, Dict[str, Any]] = {}
    start = 0
    step = max(100, min(int(page_size), int(limit)))
    max_rows = int(limit)

    while start < max_rows:
        end = min(start + step, max_rows)
        payload = {
            "filter": [
                {"left": "exchange", "operation": "equal", "right": "NSE"},
                {"left": "Value.Traded", "operation": "greater", "right": 0},
                {"left": "close", "operation": "in_range", "right": [float(min_price), float(max_price)]},
            ],
            "options": {"lang": "en"},
            "markets": ["india"],
            "symbols": {"query": {"types": ["stock"]}, "tickers": []},
            "columns": [
                "name", "description", "close", "open", "high", "low",
                "volume", "average_volume_30d_calc", "sector", "industry",
            ],
            "sort": {"sortBy": "Value.Traded", "sortOrder": "desc"},
            "range": [start, end],
        }
        data = cli.post_json("https://scanner.tradingview.com/india/scan", payload)
        rows = data.get("data", []) or []
        total_cnt = int(data.get("totalCount") or 0)
        if not rows:
            break
        for item in rows:
            d = item.get("d", [])
            if len(d) < 10 or not d[0]:
                continue
            sym = str(d[0]).strip().upper()
            close_px = float(d[2]) if d[2] is not None else 0.0
            if close_px <= 0:
                continue
            avg_vol30 = float(d[7]) if d[7] is not None else 0.0
            adv_rs = avg_vol30 * close_px
            if adv_rs < min_adv_rs:
                continue
            out[sym] = {
                "symbol": sym,
                "company_name": str(d[1] or sym).strip(),
                "close": close_px,
                "open": float(d[3]) if d[3] is not None else close_px,
                "high": float(d[4]) if d[4] is not None else close_px,
                "low": float(d[5]) if d[5] is not None else close_px,
                "volume": float(d[6]) if d[6] is not None else 0.0,
                "adv30_est_cr": adv_rs / 1e7,
                "sector": str(d[8] or "").strip(),
                "industry": str(d[9] or "").strip(),
            }
        start = end
        if total_cnt > 0 and start >= total_cnt:
            break
        if len(rows) < (end - (start - step)):
            break
    return out


def load_indices_cache(cache_path: str) -> Dict[str, Dict[str, float]]:
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_indices_cache(cache_path: str, data: Dict[str, pd.Series]) -> None:
    existing = load_indices_cache(cache_path)
    for sym, ser in data.items():
        if ser is not None and not ser.empty:
            merged = dict(existing.get(sym, {}))
            for k, v in ser.items():
                if np.isfinite(float(v)):
                    merged[str(k)] = round(float(v), 4)
            # Keep last 600 trading days
            keys = sorted(merged.keys())[-600:]
            existing[sym] = {k: merged[k] for k in keys}
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(existing, f, indent=2, sort_keys=True)


def fetch_index_series_with_cache(
    symbol: str,
    cache_path: str,
    range_str: str = "2y",
    client: Optional[HttpClientWithBackoff] = None,
) -> pd.Series:
    """Fetches `^NSEI` / `^NSEMDCP50` live from Yahoo and falls back to `data/indices_cache.json` on failure."""
    try:
        ser = fetch_index_series_yahoo(symbol, range_str=range_str, client=client)
        if not ser.empty:
            save_indices_cache(cache_path, {symbol: ser})
            return ser
    except Exception:
        pass
    cached = load_indices_cache(cache_path).get(symbol, {})
    return pd.Series(cached, dtype=np.float64).sort_index() if cached else pd.Series(dtype=np.float64)


def check_ist_window(
    now_ist_hhmm: int,
    start_hhmm: int,
    end_hhmm: int,
) -> bool:
    """Returns True iff `start_hhmm <= now_ist_hhmm <= end_hhmm` (e.g. 1455..1522 IST)."""
    return int(start_hhmm) <= int(now_ist_hhmm) <= int(end_hhmm)


def fetch_yahoo_quote_fallback(
    symbols: List[str],
    client: Optional[HttpClientWithBackoff] = None,
) -> Dict[str, Dict[str, float]]:
    """Lightweight Yahoo 1d chart fallback for any held symbol missing from TradingView."""
    cli = client or HttpClientWithBackoff(timeout=10, max_retries=2)
    out: Dict[str, Dict[str, float]] = {}
    for sym in symbols:
        su = str(sym).strip().upper()
        if not su:
            continue
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{su}.NS?interval=1d&range=5d"
        try:
            raw = cli.get_bytes(url)
            body = json.loads(raw.decode("utf-8", errors="replace"))
            res = (body.get("chart", {}).get("result") or [None])[0]
            if not res:
                continue
            meta = res.get("meta", {})
            px = float(meta.get("regularMarketPrice") or 0.0)
            q = ((res.get("indicators", {}).get("quote") or [{}])[0])
            opens = [v for v in (q.get("open") or []) if v is not None]
            highs = [v for v in (q.get("high") or []) if v is not None]
            lows = [v for v in (q.get("low") or []) if v is not None]
            closes = [v for v in (q.get("close") or []) if v is not None]
            if px <= 0 and closes:
                px = float(closes[-1])
            if px > 0:
                out[su] = {
                    "close": px,
                    "open": float(opens[-1]) if opens else px,
                    "high": float(highs[-1]) if highs else px,
                    "low": float(lows[-1]) if lows else px,
                }
        except Exception:
            continue
    return out


def fetch_index_series_yahoo(
    symbol: str,
    range_str: str = "2y",
    client: Optional[HttpClientWithBackoff] = None,
) -> pd.Series:
    """Fetches daily closing series for `^NSEI` or `^NSEMDCP50` keyed by ISO date string."""
    import urllib.parse
    cli = client or HttpClientWithBackoff(timeout=12, max_retries=2)
    enc = urllib.parse.quote(symbol, safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{enc}?interval=1d&range={range_str}"
    raw = cli.get_bytes(url)
    body = json.loads(raw.decode("utf-8", errors="replace"))
    res = (body.get("chart", {}).get("result") or [None])[0]
    if not res:
        return pd.Series(dtype=np.float64)
    ts = res.get("timestamp", [])
    cs = (res.get("indicators", {}).get("quote") or [{}])[0].get("close", [])
    rows: Dict[str, float] = {}
    for t_val, c_val in zip(ts, cs):
        if c_val is not None:
            dt_s = pd.to_datetime(t_val, unit="s", utc=True).tz_convert("Asia/Kolkata").strftime("%Y-%m-%d")
            rows[dt_s] = float(c_val)
    return pd.Series(rows, dtype=np.float64).sort_index()


def build_panel_from_eod_df(
    eod_df: pd.DataFrame,
    nsei_series: pd.Series,
    mid50_series: pd.Series,
    equity_isin_map: Optional[Dict[str, str]] = None,
    live_prices: Optional[Dict[str, Dict[str, Any]]] = None,
    live_date_iso: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Converts rolling EOD DataFrame (+ optional live 15:10/15:24 price overlay for `live_date_iso`)
    into the exact dense matrix panel format consumed by `apex_engine.py`.
    Delivery/Turnover columns on `live_date_iso` remain NaN (shifted strictly to <= T-1!).
    """
    df = eod_df.drop_duplicates(subset=["DATE", "SYMBOL"], keep="last").copy()
    if equity_isin_map:
        df = filter_non_etf_equities(df, equity_isin_map=equity_isin_map)
    if df.empty:
        raise ValueError("No pure equity rows available after filtering")

    dates = sorted(df["DATE"].astype(str).unique().tolist())
    syms = sorted(df["SYMBOL"].astype(str).str.upper().unique().tolist())

    # Optionally overlay today's live price bar WITHOUT inventing delivery/turnover (strictly NaN!)
    if live_prices and live_date_iso and live_date_iso not in dates:
        last_close_map = df.sort_values("DATE").groupby("SYMBOL")["CLOSE"].last().to_dict()
        extra_rows = []
        for sym in syms:
            if sym in live_prices and float(live_prices[sym].get("close", 0.0)) > 0:
                lp = live_prices[sym]
                c_px = float(lp["close"])
                extra_rows.append({
                    "DATE": live_date_iso,
                    "SYMBOL": sym,
                    "OPEN": float(lp.get("open", c_px)),
                    "HIGH": float(lp.get("high", c_px)),
                    "LOW": float(lp.get("low", c_px)),
                    "CLOSE": c_px,
                    "VOLUME": float(lp.get("volume", 0.0)),
                    "TURNOVER_RS": np.nan,
                    "DELIV_PER": np.nan,
                    "DELIV_VALUE_RS": np.nan,
                    "PREV_CLOSE": float(last_close_map.get(sym, c_px)),
                })
        if extra_rows:
            df = pd.concat([df, pd.DataFrame(extra_rows)], ignore_index=True)
            dates.append(live_date_iso)

    def piv(col: str) -> np.ndarray:
        if col not in df.columns:
            return np.full((len(dates), len(syms)), np.nan, dtype=np.float64)
        return df.pivot(index="DATE", columns="SYMBOL", values=col).reindex(index=dates, columns=syms).to_numpy(dtype=np.float64)

    nsei = nsei_series.reindex(dates).ffill().bfill().to_numpy(dtype=np.float64) if not nsei_series.empty else np.full(len(dates), np.nan)
    mid50 = mid50_series.reindex(dates).ffill().bfill().to_numpy(dtype=np.float64) if not mid50_series.empty else np.full(len(dates), np.nan)

    return {
        "dates": dates,
        "syms": syms,
        "O": piv("OPEN"),
        "H": piv("HIGH"),
        "L": piv("LOW"),
        "C": piv("CLOSE"),
        "V": piv("VOLUME"),
        "TV": piv("TURNOVER_RS"),
        "DP": piv("DELIV_PER"),
        "DV": piv("DELIV_VALUE_RS"),
        "nsei": nsei,
        "mid50": mid50,
    }


def calc_apex_cnc_friction(
    buy_turnover: float,
    sell_turnover: float,
    adv_buy_cr: float,
    adv_sell_cr: float,
    params: Dict[str, Any],
    slip_mult: float = 1.0,
) -> Tuple[float, float, Dict[str, float]]:
    """
    Exact Zerodha 2026 CNC statutory friction + ADV-tiered slippage matching `apex_core.calc_trade_friction`.
    Returns `(total_friction, slippage_rs, breakdown_dict)`.
    """
    fc = params["friction_zerodha_2026"]
    tiers = fc["slippage_adv_tiers_bps"]

    def _slip_bps(adv_cr: float) -> float:
        if adv_cr >= 50.0:
            return float(tiers["ge_50cr"]) * slip_mult
        if adv_cr >= 15.0:
            return float(tiers["ge_15cr"]) * slip_mult
        if adv_cr >= 5.0:
            return float(tiers["ge_5cr"]) * slip_mult
        return float(tiers["lt_5cr"]) * slip_mult

    tot_turn = buy_turnover + sell_turnover
    stt = float(round(tot_turn * float(fc["stt_cnc_round_trip_per_leg"])))
    exch = tot_turn * (float(fc["exchange_txn_nse_pct"]) + float(fc["ipft_pct"]))
    sebi = tot_turn * float(fc["sebi_pct"])
    stamp = buy_turnover * float(fc["stamp_duty_buy_pct"])
    gst = float(fc["gst_pct"]) * (exch + sebi)
    dp = float(fc["cdsl_dp_sell_charge_rs"]) if sell_turnover > 0 else 0.0
    slip = (buy_turnover * _slip_bps(adv_buy_cr) + sell_turnover * _slip_bps(adv_sell_cr)) / 10000.0
    total = round(stt + exch + sebi + stamp + gst + dp + slip, 2)
    return total, round(slip, 2), {
        "brokerage": 0.0,
        "stt": round(stt, 2),
        "exch_stamp_sebi": round(exch + sebi + stamp, 2),
        "gst": round(gst, 2),
        "dp_charges": round(dp, 2),
        "slippage": round(slip, 2),
        "mtf_interest": 0.0,
    }
