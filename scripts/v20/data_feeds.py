"""
Official NSE EOD Archives, Split/Bonus Auto-Adjustment, Fail-Closed Universe Meta,
Completed-Bar Technicals & Delayed TradingView/Yahoo Feed Loader (v20.0.1).
"""

import csv
import io
import json
import math
import os
import random
import time
import zipfile
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

REQ_NUMERIC_COLS = (
    "PREV_CLOSE",
    "OPEN_PRICE",
    "HIGH_PRICE",
    "LOW_PRICE",
    "CLOSE_PRICE",
    "TTL_TRD_QNTY",
)


def _strip_clean(val: Any) -> str:
    return str(val).strip() if val is not None else ""


def _safe_float(val: Any, default: float = np.nan) -> float:
    s = _strip_clean(val)
    if not s or s in {"-", "NA", "nan", "None", "NULL"}:
        return default
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return default


def _parse_nse_date1(date_str: str) -> Optional[str]:
    s = _strip_clean(date_str)
    if not s:
        return None
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


class HttpClientWithBackoff:
    def __init__(self, timeout: int = 12, max_retries: int = 3, min_delay: float = 0.0):
        self.timeout = timeout
        self.max_retries = max_retries
        self.min_delay = min_delay
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "*/*"})
        self.last_fallback_warning: Optional[str] = None

    def get_bytes(self, url: str, extra_headers: Optional[Dict[str, str]] = None) -> bytes:
        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries):
            if self.min_delay > 0:
                time.sleep(self.min_delay + random.uniform(0.05, 0.25))
            try:
                resp = self.session.get(url, headers=extra_headers or {}, timeout=self.timeout)
                if resp.status_code == 200:
                    return resp.content
                if resp.status_code in (403, 429, 503):
                    self.last_fallback_warning = f"BHAVCOPY_FALLBACK: HTTP {resp.status_code} on {url}"
                last_err = RuntimeError(f"HTTP {resp.status_code} for {url}")
            except Exception as exc:
                last_err = exc
            if attempt < self.max_retries - 1:
                time.sleep((0.7 * (2 ** attempt)) + random.uniform(0.1, 0.5))
        raise RuntimeError(f"Failed GET {url}: {last_err}")

    def post_json(self, url: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries):
            try:
                resp = self.session.post(
                    url,
                    json=payload,
                    headers={"Content-Type": "application/json"},
                    timeout=self.timeout,
                )
                if resp.status_code == 200:
                    return resp.json()
                last_err = RuntimeError(f"HTTP {resp.status_code} for POST {url}")
            except Exception as exc:
                last_err = exc
            if attempt < self.max_retries - 1:
                time.sleep(0.5 * (attempt + 1))
        raise RuntimeError(f"Failed POST {url}: {last_err}")


def parse_sec_bhavdata_full_bytes(raw_bytes: bytes, requested_date_iso: str) -> pd.DataFrame:
    """
    Parses NSE `sec_bhavdata_full_{DDMMYYYY}.csv` with strict v20.0.1 guards:
    - Reads all fields as str, strips headers and cell values before casting.
    - Checks DATE1 == requested_date_iso (raises ValueError on holiday duplicate).
    - Filters SERIES == 'EQ'.
    - Asserts no required numeric column is all-NULL (catches schema drift).
    """
    text = raw_bytes.decode("utf-8", errors="replace")
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if len(rows) < 2:
        raise ValueError("Empty sec_bhavdata_full CSV")

    headers = [_strip_clean(h).upper() for h in rows[0]]
    if "SYMBOL" not in headers or "SERIES" not in headers or "DATE1" not in headers:
        raise ValueError(f"Schema drift in sec_bhavdata_full headers: {headers}")

    records: List[Dict[str, Any]] = []
    seen_dates = set()
    for raw_r in rows[1:]:
        if not raw_r or len(raw_r) < len(headers):
            continue
        rec = {headers[i]: _strip_clean(raw_r[i]) for i in range(len(headers))}
        d1 = _parse_nse_date1(rec.get("DATE1", ""))
        if d1:
            seen_dates.add(d1)
        if rec.get("SERIES", "").upper() != "EQ":
            continue
        sym = rec.get("SYMBOL", "").upper()
        if not sym:
            continue
        turnover_lacs = _safe_float(rec.get("TURNOVER_LACS"), np.nan)
        deliv_qty = _safe_float(rec.get("DELIV_QTY"), 0.0)
        deliv_per = _safe_float(rec.get("DELIV_PER"), 0.0)
        close_px = _safe_float(rec.get("CLOSE_PRICE"))
        records.append(
            {
                "DATE": d1 or "",
                "SYMBOL": sym,
                "SERIES": "EQ",
                "PREV_CLOSE": _safe_float(rec.get("PREV_CLOSE")),
                "OPEN": _safe_float(rec.get("OPEN_PRICE")),
                "HIGH": _safe_float(rec.get("HIGH_PRICE")),
                "LOW": _safe_float(rec.get("LOW_PRICE")),
                "LAST": _safe_float(rec.get("LAST_PRICE")),
                "CLOSE": close_px,
                "AVG_PRICE": _safe_float(rec.get("AVG_PRICE")),
                "VOLUME": _safe_float(rec.get("TTL_TRD_QNTY")),
                "TURNOVER_RS": (turnover_lacs * 100000.0) if not math.isnan(turnover_lacs) else np.nan,
                "NO_OF_TRADES": _safe_float(rec.get("NO_OF_TRADES")),
                "DELIV_QTY": 0.0 if math.isnan(deliv_qty) else deliv_qty,
                "DELIV_PER": 0.0 if math.isnan(deliv_per) else deliv_per,
                "DELIV_VALUE_RS": (0.0 if math.isnan(deliv_qty) or math.isnan(close_px) else deliv_qty * close_px),
            }
        )

    if requested_date_iso not in seen_dates:
        raise ValueError(
            f"Holiday/Stale DATE1 guard triggered: requested {requested_date_iso}, file had {sorted(seen_dates)}"
        )

    df = pd.DataFrame(records)
    df = df[df["DATE"] == requested_date_iso].copy()
    if df.empty:
        raise ValueError(f"No EQ rows matching requested date {requested_date_iso}")

    for col in ("PREV_CLOSE", "OPEN", "HIGH", "LOW", "CLOSE", "VOLUME"):
        if df[col].isna().all():
            raise ValueError(f"Schema drift guard: column {col} is all-NULL")

    return df.reset_index(drop=True)


def parse_isin_map_from_bhav_zip(zip_bytes: bytes) -> Dict[Tuple[str, str], str]:
    """
    Extracts `(SYMBOL, SERIES) -> ISIN` mapping from either:
    - UDiFF zip (`BhavCopy_NSE_CM_0_0_0_{YYYYMMDD}_F_0000.csv.zip`: TckrSymb, SctySrs, ISIN)
    - Legacy zip (`cm{DD}{MON}{YYYY}bhav.csv.zip`: SYMBOL, SERIES, ISIN)
    """
    isin_map: Dict[Tuple[str, str], str] = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        if not csv_names:
            raise ValueError("No CSV inside Bhavcopy zip")
        raw = zf.read(csv_names[0]).decode("utf-8", errors="replace")
    reader = csv.reader(io.StringIO(raw))
    rows = list(reader)
    if len(rows) < 2:
        return isin_map

    headers = [_strip_clean(h).upper() for h in rows[0]]
    sym_idx = headers.index("TCKRSYMB") if "TCKRSYMB" in headers else (headers.index("SYMBOL") if "SYMBOL" in headers else -1)
    ser_idx = headers.index("SCTYSRS") if "SCTYSRS" in headers else (headers.index("SERIES") if "SERIES" in headers else -1)
    isin_idx = headers.index("ISIN") if "ISIN" in headers else -1
    if sym_idx < 0 or ser_idx < 0 or isin_idx < 0:
        raise ValueError(f"Unknown ISIN Bhavcopy schema headers: {headers}")

    for r in rows[1:]:
        if len(r) <= max(sym_idx, ser_idx, isin_idx):
            continue
        sym = _strip_clean(r[sym_idx]).upper()
        ser = _strip_clean(r[ser_idx]).upper()
        isin = _strip_clean(r[isin_idx]).upper()
        if sym and ser and isin:
            isin_map[(sym, ser)] = isin
    return isin_map


def parse_mto_delivery_dat(raw_bytes: bytes) -> Dict[str, Tuple[float, float]]:
    """
    Fallback parser for NSE `MTO_{DDMMYYYY}.DAT` when `sec_bhavdata_full` is absent on isolated dates.
    Format: `20,<sr>,<SYMBOL>,<SERIES>,<TRADED_QTY>,<DELIV_QTY>,<DELIV_PCT>`
    Returns `SYMBOL -> (deliv_qty, deliv_per)` for EQ series.
    """
    out: Dict[str, Tuple[float, float]] = {}
    for line in raw_bytes.decode("utf-8", errors="replace").splitlines():
        parts = [_strip_clean(p) for p in line.split(",")]
        if len(parts) >= 7 and parts[0] == "20" and parts[3].upper() == "EQ":
            sym = parts[2].upper()
            dq = _safe_float(parts[5], 0.0)
            dp = _safe_float(parts[6], 0.0)
            if sym and not math.isnan(dq):
                out[sym] = (dq, 0.0 if math.isnan(dp) else dp)
    return out


def parse_sec_list_whitelist(raw_bytes: bytes) -> Dict[str, Dict[str, str]]:
    """
    Parses NSE `sec_list.csv`.
    Accepts SERIES == 'EQ' with Band in {'20', 'NO BAND'} and zero ASM/GSM/ESM remarks.
    Returns `SYMBOL -> {"series": "EQ", "band": ..., "remarks": ...}`.
    """
    text = raw_bytes.decode("utf-8", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 2:
        raise ValueError("Empty sec_list.csv")
    headers = [_strip_clean(h).upper() for h in rows[0]]
    sym_idx = headers.index("SYMBOL") if "SYMBOL" in headers else 0
    ser_idx = headers.index("SERIES") if "SERIES" in headers else 1
    band_idx = headers.index("BAND") if "BAND" in headers else 3
    rem_idx = next((i for i, h in enumerate(headers) if "REMARK" in h), -1)

    allowed: Dict[str, Dict[str, str]] = {}
    for r in rows[1:]:
        if len(r) <= max(sym_idx, ser_idx, band_idx):
            continue
        sym = _strip_clean(r[sym_idx]).upper()
        ser = _strip_clean(r[ser_idx]).upper()
        band = _strip_clean(r[band_idx]).upper()
        remarks = _strip_clean(r[rem_idx]).upper() if rem_idx >= 0 and len(r) > rem_idx else ""
        if not sym or ser != "EQ":
            continue
        if band not in {"20", "20%", "NO BAND"}:
            continue
        if any(tag in remarks for tag in ("ASM", "GSM", "ESM")):
            continue
        allowed[sym] = {"series": ser, "band": band, "remarks": remarks}
    return allowed


def parse_nifty500_list(raw_bytes: bytes) -> Dict[str, Dict[str, str]]:
    text = raw_bytes.decode("utf-8", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 2:
        raise ValueError("Empty ind_nifty500list.csv")
    headers = [_strip_clean(h).upper() for h in rows[0]]
    sym_i = headers.index("SYMBOL")
    ind_i = headers.index("INDUSTRY") if "INDUSTRY" in headers else -1
    name_i = headers.index("COMPANY NAME") if "COMPANY NAME" in headers else -1
    isin_i = headers.index("ISIN CODE") if "ISIN CODE" in headers else -1

    meta: Dict[str, Dict[str, str]] = {}
    for r in rows[1:]:
        if len(r) <= sym_i:
            continue
        sym = _strip_clean(r[sym_i]).upper()
        if not sym:
            continue
        meta[sym] = {
            "industry": _strip_clean(r[ind_i]) if ind_i >= 0 and len(r) > ind_i else "",
            "company_name": _strip_clean(r[name_i]) if name_i >= 0 and len(r) > name_i else sym,
            "isin": _strip_clean(r[isin_i]).upper() if isin_i >= 0 and len(r) > isin_i else "",
        }
    return meta


def download_nse_eod_day(
    date_iso: str,
    client: Optional[HttpClientWithBackoff] = None,
    join_isin: bool = True,
) -> Optional[pd.DataFrame]:
    """
    Downloads one day's NSE `sec_bhavdata_full` (+ ISIN zip join) safely.
    Returns None cleanly if NSE archive returns 404 (holiday/weekend) or DATE1 mismatches.
    """
    cli = client or HttpClientWithBackoff(timeout=12, max_retries=3)
    dt = datetime.strptime(date_iso, "%Y-%m-%d")
    ddmmyyyy = dt.strftime("%d%m%Y")
    yyyymmdd = dt.strftime("%Y%m%d")
    mon = dt.strftime("%b").upper()
    yyyy = dt.strftime("%Y")

    full_url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{ddmmyyyy}.csv"
    try:
        raw_full = cli.get_bytes(full_url)
        df = parse_sec_bhavdata_full_bytes(raw_full, date_iso)
    except Exception:
        return None

    if join_isin:
        isin_url = (
            f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip"
            if dt >= datetime(2024, 7, 8)
            else f"https://nsearchives.nseindia.com/content/historical/EQUITIES/{yyyy}/{mon}/cm{dt.strftime('%d')}{mon}{yyyy}bhav.csv.zip"
        )
        try:
            zbytes = cli.get_bytes(isin_url)
            imap = parse_isin_map_from_bhav_zip(zbytes)
            df["ISIN"] = [imap.get((s, "EQ"), "") for s in df["SYMBOL"]]
        except Exception:
            df["ISIN"] = ""
    else:
        df["ISIN"] = ""

    return df


ETF_EXCLUDE_TOKENS = ("BEES", "ETF", "NIFTY", "SENSEX", "MON100", "LIQUID", "GILT", "BHARAT22", "CPSEETF", "ICICIB22")


def parse_equity_l_csv(raw_bytes: bytes) -> Dict[str, str]:
    """
    Parses official NSE `EQUITY_L.csv` into `{SYMBOL: ISIN}` keeping ONLY
    `SERIES == 'EQ'` securities whose ISIN starts with `INE` (corporate equities;
    excludes all `INF*` ETFs, liquid funds, gold/silver ETFs, and mutual funds).
    """
    text = raw_bytes.decode("utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    out: Dict[str, str] = {}
    for row in reader:
        clean = {_strip_clean(k).upper(): _strip_clean(v) for k, v in row.items() if k is not None}
        sym = clean.get("SYMBOL", "").upper()
        ser = clean.get("SERIES", "EQ").upper()
        isin = clean.get("ISIN NUMBER", clean.get("ISIN", "")).upper()
        if sym and ser == "EQ" and isin.startswith("INE"):
            out[sym] = isin
    if not out:
        raise ValueError("No valid INE EQ symbols parsed from EQUITY_L.csv")
    return out


def is_pure_equity_isin(isin: str) -> bool:
    """Authoritative NSE check: corporate equities use `INE*`; ETFs/MFs use `INF*`."""
    return _strip_clean(isin).upper().startswith("INE")


def is_etf_symbol(sym: str) -> bool:
    """Fallback heuristic ONLY when neither `ISIN` nor `EQUITY_L.csv` map is available."""
    su = str(sym or "").strip().upper()
    if any(tok in su for tok in ETF_EXCLUDE_TOKENS):
        return True
    return su.endswith("IETF") or su.endswith("ADD")


def filter_non_etf_equities(
    df: pd.DataFrame,
    equity_isin_map: Optional[Dict[str, str]] = None,
) -> pd.DataFrame:
    """
    Authoritative pure-equity filter:
    1. If `df` has an `ISIN` column, keeps rows with `ISIN` starting with `INE` (when present)
       and falls back to `equity_isin_map` for any blank-ISIN rows.
    2. Otherwise, if `equity_isin_map` (from `EQUITY_L.csv` / UDiFF `INE*` registry) is provided,
       keeps only symbols mapped to an `INE*` ISIN (rejects all `INF*` ETFs like SBISILVER/AXISILVER).
    3. Only falls back to `is_etf_symbol()` if neither `ISIN` nor `equity_isin_map` is available.
    """
    if df.empty or "SYMBOL" not in df.columns:
        return df.copy()
    syms = df["SYMBOL"].astype(str).str.strip().str.upper()
    eq_map = {str(k).strip().upper(): str(v).strip().upper() for k, v in (equity_isin_map or {}).items()}
    has_isin_col = "ISIN" in df.columns
    if has_isin_col:
        isins = df["ISIN"].fillna("").astype(str).str.strip().str.upper()
        any_isin = bool((isins != "").any())
    else:
        isins = None
        any_isin = False

    if any_isin and isins is not None:
        keep = []
        for s, isn in zip(syms, isins):
            if isn:
                keep.append(isn.startswith("INE"))
            elif eq_map:
                keep.append(eq_map.get(s, "").startswith("INE"))
            else:
                keep.append(not is_etf_symbol(s))
        return df.loc[pd.Series(keep, index=df.index)].copy()

    if eq_map:
        mask = syms.map(lambda s: eq_map.get(s, "").startswith("INE"))
        return df.loc[mask].copy()

    mask = ~syms.apply(is_etf_symbol)
    return df.loc[mask].copy()


def apply_split_bonus_adjustments(df: pd.DataFrame, ratio_tol: float = 0.005) -> pd.DataFrame:
    """
    Backward-adjusts historical OHLCV for splits, bonuses, and demergers directly from NSE Bhavcopy
    using `ratio_t = PREV_CLOSE[t] / CLOSE[t-1]` whenever `abs(ratio_t - 1.0) > ratio_tol`, PLUS an
    `open_cliff_fallback` (`OPEN[t] / CLOSE[t-1]` <= 0.68 or >= 2.20) for ex-split/ex-bonus days
    where NSE `sec_bhavdata_full` leaves `PREV_CLOSE` unadjusted (e.g., BEL, HDFCBANK, ANANDRATHI).
    Works per-symbol assuming sorted by DATE ascending; preserves rupee turnover (`CLOSE * VOLUME`).
    """
    if df.empty:
        return df.copy()

    out = df.sort_values(["SYMBOL", "DATE"]).reset_index(drop=True).copy()
    adj_open = out["OPEN"].to_numpy(dtype=np.float64).copy()
    adj_high = out["HIGH"].to_numpy(dtype=np.float64).copy()
    adj_low = out["LOW"].to_numpy(dtype=np.float64).copy()
    adj_close = out["CLOSE"].to_numpy(dtype=np.float64).copy()
    adj_prev = out["PREV_CLOSE"].to_numpy(dtype=np.float64).copy()
    adj_vol = out["VOLUME"].to_numpy(dtype=np.float64).copy()
    adj_deliv = out["DELIV_QTY"].to_numpy(dtype=np.float64).copy() if "DELIV_QTY" in out.columns else None

    syms = out["SYMBOL"].to_numpy()
    raw_close = out["CLOSE"].to_numpy(dtype=np.float64)
    raw_prev = out["PREV_CLOSE"].to_numpy(dtype=np.float64)
    raw_open = out["OPEN"].to_numpy(dtype=np.float64)

    adj_factors = np.ones(len(out), dtype=np.float64)
    n = len(out)
    # Process contiguous symbol blocks backwards to compute cumulative multiplier
    i = 0
    while i < n:
        j = i + 1
        while j < n and syms[j] == syms[i]:
            j += 1
        cum = 1.0
        adj_factors[j - 1] = 1.0
        for k in range(j - 1, i, -1):
            prev_day_close = raw_close[k - 1]
            cur_prev_close = raw_prev[k]
            cur_open = raw_open[k]
            ratio_k = 1.0
            if prev_day_close > 0 and cur_prev_close > 0:
                rk = cur_prev_close / prev_day_close
                if abs(rk - 1.0) > ratio_tol and 0.005 <= rk <= 100.0:
                    ratio_k = rk
            if ratio_k == 1.0 and prev_day_close > 0 and cur_open > 0:
                ok = cur_open / prev_day_close
                if (0.02 <= ok <= 0.68) or (2.20 <= ok <= 25.0):
                    ratio_k = ok
            if ratio_k != 1.0:
                cum *= ratio_k
            adj_factors[k - 1] = cum
        i = j

    out["ADJ_FACTOR"] = adj_factors
    out["RAW_CLOSE"] = out["CLOSE"]
    out["OPEN"] = np.round(adj_open * adj_factors, 4)
    out["HIGH"] = np.round(adj_high * adj_factors, 4)
    out["LOW"] = np.round(adj_low * adj_factors, 4)
    out["CLOSE"] = np.round(adj_close * adj_factors, 4)
    out["PREV_CLOSE"] = np.round(adj_prev * adj_factors, 4)
    safe_factors = np.where(adj_factors > 0, adj_factors, 1.0)
    out["VOLUME"] = np.round(adj_vol / safe_factors, 2)
    if adj_deliv is not None:
        out["DELIV_QTY"] = np.round(adj_deliv / safe_factors, 2)
    return out


def compute_wilder_atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(close)
    atr = np.full(n, np.nan, dtype=np.float64)
    if n < 2:
        return atr
    tr = np.empty(n, dtype=np.float64)
    tr[0] = high[0] - low[0]
    for i in range(1, n):
        tr[i] = max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1]))
    if n < period:
        atr[-1] = float(np.mean(tr))
        return atr
    first = float(np.mean(tr[:period]))
    atr[period - 1] = first
    for i in range(period, n):
        atr[i] = ((atr[i - 1] * (period - 1)) + tr[i]) / period
    return atr


def _ema_series(vals: np.ndarray, period: int) -> np.ndarray:
    n = len(vals)
    out = np.empty(n, dtype=np.float64)
    if n == 0:
        return out
    k = 2.0 / (period + 1.0)
    out[0] = vals[0]
    for i in range(1, n):
        out[i] = (vals[i] * k) + (out[i - 1] * (1.0 - k))
    return out


def compute_completed_bar_snapshot(sym_df: pd.DataFrame) -> Optional[Dict[str, Any]]:
    """
    Computes indicators strictly from COMPLETED daily bars (`sym_df` sorted by DATE asc).
    """
    if len(sym_df) < 25:
        return None
    h = sym_df["HIGH"].to_numpy(dtype=np.float64)
    l = sym_df["LOW"].to_numpy(dtype=np.float64)
    c = sym_df["CLOSE"].to_numpy(dtype=np.float64)
    o = sym_df["OPEN"].to_numpy(dtype=np.float64)
    v = sym_df["VOLUME"].to_numpy(dtype=np.float64)
    dv = (
        sym_df["DELIV_VALUE_RS"].to_numpy(dtype=np.float64)
        if "DELIV_VALUE_RS" in sym_df.columns
        else np.zeros_like(c)
    )
    dp = (
        sym_df["DELIV_PER"].to_numpy(dtype=np.float64)
        if "DELIV_PER" in sym_df.columns
        else np.zeros_like(c)
    )
    tv = sym_df["TURNOVER_RS"].to_numpy(dtype=np.float64) if "TURNOVER_RS" in sym_df.columns else (c * v)

    ema10 = _ema_series(c, 10)
    ema20 = _ema_series(c, 20)
    ema50 = _ema_series(c, 50)
    sma50 = pd.Series(c).rolling(50, min_periods=20).mean().to_numpy()
    sma200 = pd.Series(c).rolling(200, min_periods=100).mean().to_numpy()
    atr14 = compute_wilder_atr(h, l, c, 14)
    atr5 = compute_wilder_atr(h, l, c, 5)
    atr20 = compute_wilder_atr(h, l, c, 20)

    n = len(c)
    c_now = float(c[-1])
    high_52w = float(np.nanmax(h[-min(n, 252):]))
    low_5d = float(np.nanmin(l[-min(n, 5):]))
    hi_15d = float(np.nanmax(h[-min(n, 15):]))
    lo_15d = float(np.nanmin(l[-min(n, 15):]))
    range_15d_pct = ((hi_15d - lo_15d) / lo_15d) if lo_15d > 0 else 1.0

    adv30_cr = float(np.nanmean(tv[-min(n, 30):])) / 1e7
    rets = np.diff(c[-min(n, 21):]) / np.maximum(c[-min(n, 21):-1], 1e-6)
    vol_20d = float(np.std(rets)) * math.sqrt(252.0) if len(rets) >= 5 else 0.35

    def _perf(lookback: int) -> float:
        idx = max(0, n - 1 - lookback)
        base = c[idx]
        return float((c_now / base) - 1.0) if base > 0 else 0.0

    # Delivery Value Z-Score (3-day mean vs 20-day median/std)
    dv_z = 0.0
    if n >= 10 and np.nanmax(dv[-20:]) > 0:
        d_recent3 = float(np.nanmean(dv[-3:]))
        d_base20 = dv[-min(n, 20):]
        med20 = float(np.nanmedian(d_base20))
        std20 = float(np.nanstd(d_base20))
        dv_z = (d_recent3 - med20) / max(std20, med20 * 0.15, 1.0)

    # Trailing 5 completed days' delivery % (strictly <= T-1 at intraday 15:10 IST)
    deliv_pct_5d = float(np.nanmean(dp[-min(n, 5):])) if n >= 1 and np.nanmax(dp[-5:]) > 0 else 0.0

    # 10-day Up/Down Volume Ratio & Max Down-Day Volume (Pocket Pivot)
    up_v, dn_v, max_dn_v = 0.0, 0.0, 0.0
    for k in range(max(1, n - 10), n):
        if c[k] >= c[k - 1]:
            up_v += v[k]
        else:
            dn_v += v[k]
            max_dn_v = max(max_dn_v, v[k])
    ud_vol_10d = up_v / max(dn_v, 1.0)

    return {
        "last_date": str(sym_df["DATE"].iloc[-1]),
        "close": c_now,
        "prev_close": float(c[-2]) if n >= 2 else c_now,
        "ema10": float(ema10[-1]),
        "ema20": float(ema20[-1]),
        "ema50": float(ema50[-1]),
        "sma50": float(sma50[-1]) if not np.isnan(sma50[-1]) else float(ema50[-1]),
        "sma200": float(sma200[-1]) if not np.isnan(sma200[-1]) else float(ema50[-1]),
        "sma200_20d_ago": float(sma200[-21]) if n >= 21 and not np.isnan(sma200[-21]) else (float(sma200[0]) if not np.isnan(sma200[0]) else 0.0),
        "atr14": float(atr14[-1]) if not np.isnan(atr14[-1]) else c_now * 0.03,
        "atr5_atr20_ratio": (float(atr5[-1]) / float(atr20[-1])) if (not np.isnan(atr5[-1]) and not np.isnan(atr20[-1]) and atr20[-1] > 0) else 1.0,
        "high_52w": high_52w,
        "lowest_low_5d": low_5d,
        "range_15d_pct": range_15d_pct,
        "adv30_cr": adv30_cr,
        "vol_20d": max(0.05, vol_20d),
        "perf_w": _perf(5),
        "perf_1m": _perf(21),
        "perf_3m": _perf(63),
        "perf_6m": _perf(126),
        "deliv_val_zscore": float(dv_z),
        "deliv_pct_5d": deliv_pct_5d,
        "ud_vol_10d": float(ud_vol_10d),
        "max_dn_vol_10d": float(max_dn_v),
        "returns_20d": rets,
        "bars_count": n,
    }


def project_live_indicators(completed_ind: Dict[str, Any], live_cmp: float) -> Dict[str, Any]:
    """Dynamically projects live EMAs from current CMP without mutating cached daily bar."""
    proj = dict(completed_ind)
    for period, key in ((10, "ema10"), (20, "ema20"), (50, "ema50")):
        prev = float(completed_ind.get(key, live_cmp))
        k = 2.0 / (period + 1.0)
        proj[key] = (live_cmp * k) + (prev * (1.0 - k))
    proj["live_cmp"] = float(live_cmp)
    return proj


def _cache_max_date(path: str) -> str:
    """Returns the max ISO `DATE` string stored inside a parquet or csv.gz EOD cache."""
    if not os.path.exists(path):
        return ""
    try:
        if path.endswith(".parquet"):
            import pyarrow.parquet as pq
            tbl = pq.read_table(path, columns=["DATE"])
            vals = tbl.column("DATE").to_pylist()
            return str(max(v for v in vals if v)) if vals else ""
        df_d = pd.read_csv(path, usecols=["DATE"], dtype=str)
        vals = df_d["DATE"].dropna()
        return str(vals.max()) if not vals.empty else ""
    except Exception:
        return ""


def resolve_rolling_eod_cache_path(data_dir: str) -> str:
    """
    Picks the freshest available EOD cache path by ACTUAL MAX `DATE` inside each file
    (never `os.path.getmtime`, which `git checkout` resets on committed parquet files!),
    preferring `nse_eod_cache_rolling_1y.csv.gz` on ties.
    """
    rolling_gz = os.path.join(data_dir, "nse_eod_cache_rolling_1y.csv.gz")
    rolling_pq = os.path.join(data_dir, "nse_eod_rolling.parquet")
    full_gz = os.path.join(data_dir, "nse_eod_cache_2020_2026.csv.gz")
    candidates = [p for p in (rolling_gz, rolling_pq) if os.path.exists(p)]
    if candidates:
        scored = [(_cache_max_date(p), 1 if p == rolling_gz else 0, p) for p in candidates]
        scored.sort(reverse=True)
        return scored[0][2]
    if os.path.exists(full_gz):
        return full_gz
    return rolling_gz


def load_or_build_eod_cache(cache_path: str) -> pd.DataFrame:
    if not os.path.exists(cache_path):
        return pd.DataFrame()
    if cache_path.endswith(".parquet"):
        return pd.read_parquet(cache_path)
    return pd.read_csv(cache_path, dtype={"DATE": str, "SYMBOL": str, "SERIES": str, "ISIN": str})


def save_eod_cache(df: pd.DataFrame, cache_path: str) -> None:
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    if cache_path.endswith(".parquet"):
        try:
            df.to_parquet(cache_path, index=False)
            return
        except ImportError:
            pass
    df.to_csv(cache_path, index=False, compression="gzip" if cache_path.endswith(".gz") else None)


def fetch_dual_bucket_tradingview(client: Optional[HttpClientWithBackoff] = None) -> List[Dict[str, Any]]:
    """
    Runs the 2 TradingView India scans defined in v20.0.1 Section 1.2:
    Bucket 1: Stage-2 RS Leaders (top 60 by Perf.3M desc)
    Bucket 2: Day-1 Episodic Pivots (top 40 by relative_volume_10d_calc desc)
    """
    cli = client or HttpClientWithBackoff(timeout=12, max_retries=2)
    url = "https://scanner.tradingview.com/india/scan"
    cols = [
        "name", "description", "close", "open", "high", "low", "change", "volume",
        "average_volume_30d_calc", "relative_volume_10d_calc", "RSI", "ATR", "EMA10",
        "EMA20", "EMA50", "SMA200", "Perf.W", "Perf.1M", "Perf.3M", "Perf.6M",
        "price_52_week_high", "High.1M", "sector", "industry", "market_cap_basic",
        "earnings_release_next_date",
    ]
    buckets = [
        (
            "STAGE2_RS",
            [
                {"left": "exchange", "operation": "equal", "right": "NSE"},
                {"left": "market_cap_basic", "operation": "greater", "right": 20000000000},
                {"left": "close", "operation": "in_range", "right": [150, 5000]},
                {"left": "close", "operation": "greater", "right": "EMA20"},
                {"left": "EMA20", "operation": "greater", "right": "EMA50"},
                {"left": "EMA50", "operation": "greater", "right": "SMA200"},
                {"left": "RSI", "operation": "in_range", "right": [52, 76]},
                {"left": "change", "operation": "in_range", "right": [-0.5, 6.5]},
            ],
            {"sortBy": "Perf.3M", "sortOrder": "desc"},
            [0, 60],
        ),
        (
            "EP_PIVOT",
            [
                {"left": "exchange", "operation": "equal", "right": "NSE"},
                {"left": "market_cap_basic", "operation": "greater", "right": 20000000000},
                {"left": "close", "operation": "in_range", "right": [150, 5000]},
                {"left": "close", "operation": "greater", "right": "EMA50"},
                {"left": "close", "operation": "greater", "right": "SMA200"},
                {"left": "change", "operation": "in_range", "right": [3.0, 14.0]},
                {"left": "relative_volume_10d_calc", "operation": "greater", "right": 2.2},
            ],
            {"sortBy": "relative_volume_10d_calc", "sortOrder": "desc"},
            [0, 40],
        ),
    ]
    merged: Dict[str, Dict[str, Any]] = {}
    for bucket_tag, flt, sort_spec, rng in buckets:
        payload = {
            "filter": flt,
            "options": {"lang": "en"},
            "markets": ["india"],
            "symbols": {"query": {"types": ["stock"]}, "tickers": []},
            "columns": cols,
            "sort": sort_spec,
            "range": rng,
        }
        res = cli.post_json(url, payload)
        for row in res.get("data", []):
            d = row.get("d", [])
            if len(d) < len(cols):
                continue
            item = dict(zip(cols, d))
            sym = str(item["name"] or "").strip().upper()
            if not sym:
                continue
            adv30_cr = ((item.get("average_volume_30d_calc") or 0) * (item.get("close") or 0)) / 1e7
            if bucket_tag == "EP_PIVOT" and adv30_cr < 20.0:
                continue
            if adv30_cr < 15.0:
                continue
            item["symbol"] = sym
            item["bucket"] = bucket_tag
            item["adv30_cr"] = adv30_cr
            item["mcap_cr"] = (item.get("market_cap_basic") or 0) / 1e7
            if sym not in merged or bucket_tag == "EP_PIVOT":
                merged[sym] = item
    return list(merged.values())


def fetch_upcoming_earnings_blackout(
    client: Optional[HttpClientWithBackoff] = None,
    lookahead_days: int = 7,
) -> Dict[str, str]:
    """
    Primary: NSE `corporate-board-meetings` (Financial Results in next N calendar days).
    Returns `SYMBOL -> meeting_date_iso`. Falls back gracefully on network/block without crashing.
    """
    cli = client or HttpClientWithBackoff(timeout=10, max_retries=2)
    out: Dict[str, str] = {}
    today = datetime.now().date()
    cutoff = today + timedelta(days=lookahead_days)
    try:
        raw = cli.get_bytes(
            "https://www.nseindia.com/api/corporate-board-meetings?index=equities",
            extra_headers={"Referer": "https://www.nseindia.com/"},
        )
        rows = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(rows, list):
            for r in rows:
                sym = _strip_clean(r.get("bm_symbol") or r.get("symbol")).upper()
                purpose = _strip_clean(r.get("bm_purpose") or r.get("purpose")).lower()
                dt_iso = _parse_nse_date1(r.get("bm_date") or r.get("date") or "")
                if sym and dt_iso and ("result" in purpose or "financial" in purpose):
                    d_obj = datetime.strptime(dt_iso, "%Y-%m-%d").date()
                    if today <= d_obj <= cutoff:
                        out[sym] = dt_iso
    except Exception:
        pass
    return out


def refresh_universe_meta(
    meta_path: str,
    holidays: List[str],
    client: Optional[HttpClientWithBackoff] = None,
) -> Tuple[Dict[str, Any], Optional[str]]:
    """
    Fail-CLOSED updater for `data/nse_universe_meta.json`:
    If `sec_list.csv` fails to download, preserves last known valid file and emits a warning.
    """
    cli = client or HttpClientWithBackoff(timeout=12, max_retries=2)
    prev_meta: Dict[str, Any] = {}
    if os.path.exists(meta_path):
        with open(meta_path, "r", encoding="utf-8") as f:
            prev_meta = json.load(f)

    warning: Optional[str] = None
    try:
        sec_bytes = cli.get_bytes("https://nsearchives.nseindia.com/content/equities/sec_list.csv")
        whitelist = parse_sec_list_whitelist(sec_bytes)
    except Exception as exc:
        warning = f"BHAVCOPY_FALLBACK: sec_list.csv failed ({exc}); using cached fail-closed whitelist"
        if not prev_meta:
            raise RuntimeError("No cached universe meta available and live sec_list.csv failed") from exc
        prev_meta["last_warning"] = warning
        return prev_meta, warning

    try:
        n500_bytes = cli.get_bytes("https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv")
        nifty500 = parse_nifty500_list(n500_bytes)
    except Exception:
        nifty500 = prev_meta.get("nifty500", {})

    try:
        eql_bytes = cli.get_bytes("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv")
        equity_l_isin = parse_equity_l_csv(eql_bytes)
    except Exception:
        equity_l_isin = prev_meta.get("equity_l_isin", {})

    earnings = fetch_upcoming_earnings_blackout(cli) or prev_meta.get("earnings_blackout", {})

    meta = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "whitelist": whitelist,
        "equity_l_isin": equity_l_isin,
        "nifty500": nifty500,
        "earnings_blackout": earnings,
        "holidays": holidays,
        "last_warning": cli.last_fallback_warning or "",
    }
    os.makedirs(os.path.dirname(meta_path), exist_ok=True)
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    return meta, (cli.last_fallback_warning or None)


def fetch_yahoo_intraday_5m(
    symbol_ns: str,
    client: Optional[HttpClientWithBackoff] = None,
) -> Optional[Dict[str, Any]]:
    """
    Fetches 1-day 5m chronological Yahoo Finance bars + meta.regularMarketPrice / chartPreviousClose.
    """
    cli = client or HttpClientWithBackoff(timeout=10, max_retries=2)
    sym_q = symbol_ns if symbol_ns.startswith("^") or "." in symbol_ns else f"{symbol_ns}.NS"
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(sym_q)}?range=1d&interval=5m"
    try:
        raw = cli.get_bytes(url)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        res = (data.get("chart", {}).get("result") or [None])[0]
        if not res:
            return None
        meta = res.get("meta", {})
        q = (res.get("indicators", {}).get("quote") or [{}])[0]
        opens, highs, lows, closes, vols = q.get("open", []), q.get("high", []), q.get("low", []), q.get("close", []), q.get("volume", [])
        bars = []
        tot_pv, tot_v = 0.0, 0.0
        for i in range(len(closes)):
            c = closes[i]
            if c is None:
                continue
            h = float(highs[i] if i < len(highs) and highs[i] is not None else c)
            l = float(lows[i] if i < len(lows) and lows[i] is not None else c)
            o = float(opens[i] if i < len(opens) and opens[i] is not None else c)
            v = float(vols[i] if i < len(vols) and vols[i] is not None else 0.0)
            bars.append({"open": o, "high": h, "low": l, "close": float(c), "volume": v})
            tot_pv += ((h + l + float(c)) / 3.0) * v
            tot_v += v
        if not bars:
            return None
        cmp_px = float(meta.get("regularMarketPrice") or bars[-1]["close"])
        prev_c = float(meta.get("chartPreviousClose") or meta.get("previousClose") or bars[0]["open"])
        day_high = max([b["high"] for b in bars] + [cmp_px])
        day_low = min([b["low"] for b in bars] + [cmp_px])
        vwap = (tot_pv / tot_v) if tot_v > 0 else ((day_high + day_low + cmp_px) / 3.0)
        return {
            "symbol": symbol_ns,
            "cmp": cmp_px,
            "prev_close": prev_c,
            "open": bars[0]["open"],
            "high": day_high,
            "low": day_low,
            "close": cmp_px,
            "vwap": round(vwap, 2),
            "bars": bars,
        }
    except Exception:
        return None


def fetch_nse_board_and_deals_alerts(
    symbols: List[str],
    client: Optional[HttpClientWithBackoff] = None,
) -> Dict[str, List[str]]:
    """
    Collects NSE board-meeting & bulk/block deal alerts per finalist symbol cleanly.
    """
    cli = client or HttpClientWithBackoff(timeout=10, max_retries=1)
    wanted = {s.upper() for s in symbols if s}
    alerts: Dict[str, List[str]] = {s: [] for s in wanted}
    try:
        raw_bm = cli.get_bytes(
            "https://www.nseindia.com/api/corporate-board-meetings?index=equities",
            extra_headers={"Referer": "https://www.nseindia.com/"},
        )
        rows = json.loads(raw_bm.decode("utf-8", errors="replace"))
        if isinstance(rows, list):
            for r in rows:
                sym = _strip_clean(r.get("bm_symbol") or r.get("symbol")).upper()
                if sym in wanted:
                    dt_s = _strip_clean(r.get("bm_date") or r.get("date"))
                    purp = _strip_clean(r.get("bm_purpose") or r.get("purpose"))
                    alerts[sym].append(f"NSE Board Meeting {dt_s}: {purp}")
    except Exception:
        pass
    try:
        today_ddmmyyyy = datetime.now().strftime("%d%m%Y")
        raw_bulk = cli.get_bytes(f"https://nsearchives.nseindia.com/content/equities/bulk.csv")
        for line in raw_bulk.decode("utf-8", errors="replace").splitlines()[1:]:
            parts = [_strip_clean(p) for p in line.split(",")]
            if len(parts) >= 6 and parts[1].upper() in wanted:
                alerts[parts[1].upper()].append(f"NSE Bulk Deal ({parts[0]}): {parts[3]} {parts[4]} qty={parts[5]}")
    except Exception:
        pass
    return alerts
