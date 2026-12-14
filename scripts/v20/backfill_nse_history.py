"""
Builds compressed historical NSE EOD dataset (2020-01-01 to 2026-12-11) directly from
official NSE `sec_bhavdata_full_{DDMMYYYY}.csv` archives (+ Yahoo Finance indices)
with strict DATE1 holiday duplicate guards and zero survivorship bias.
"""

import argparse
import concurrent.futures
import json
import os
import sys
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import pandas as pd
import requests

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from scripts.v20.config_loader import REPO_ROOT, load_engine_params
from scripts.v20.data_feeds import (
    USER_AGENT,
    parse_sec_bhavdata_full_bytes,
    refresh_universe_meta,
    save_eod_cache,
)


def fetch_yahoo_daily_history(symbol: str, start_date: str = "2019-06-01", end_date: str = "2026-12-12") -> pd.DataFrame:
    p1 = int(datetime.strptime(start_date, "%Y-%m-%d").timestamp())
    p2 = int(datetime.strptime(end_date, "%Y-%m-%d").timestamp()) + 86400
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(symbol)}?period1={p1}&period2={p2}&interval=1d"
    r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    ts = res["timestamp"]
    q = res["indicators"]["quote"][0]
    rows = []
    for i, t in enumerate(ts):
        c = q["close"][i]
        if c is None:
            continue
        dt_str = datetime.utcfromtimestamp(t + 19800).strftime("%Y-%m-%d")
        rows.append({
            "DATE": dt_str,
            "SYMBOL": symbol,
            "OPEN": float(q["open"][i] or c),
            "HIGH": float(q["high"][i] or c),
            "LOW": float(q["low"][i] or c),
            "CLOSE": float(c),
        })
    df = pd.DataFrame(rows).drop_duplicates(subset=["DATE"], keep="last").sort_values("DATE").reset_index(drop=True)
    return df


def _fetch_one_nse_day(date_iso: str) -> Optional[pd.DataFrame]:
    dt = datetime.strptime(date_iso, "%Y-%m-%d")
    url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{dt.strftime('%d%m%Y')}.csv"
    sess = requests.Session()
    sess.headers.update({"User-Agent": USER_AGENT, "Accept": "*/*"})
    for attempt in range(3):
        try:
            resp = sess.get(url, timeout=12)
            if resp.status_code == 404:
                return None
            if resp.status_code == 200:
                df = parse_sec_bhavdata_full_bytes(resp.content, date_iso)
                # Keep all EQ rows needed for cross-sectional breadth, scoring, and history
                return df[[
                    "DATE", "SYMBOL", "PREV_CLOSE", "OPEN", "HIGH", "LOW",
                    "CLOSE", "VOLUME", "TURNOVER_RS", "DELIV_QTY", "DELIV_PER", "DELIV_VALUE_RS",
                ]]
        except ValueError:
            # DATE1 mismatch (NSE holiday returning prior day file) -> skip cleanly
            return None
        except Exception:
            if attempt < 2:
                time.sleep(0.6 * (attempt + 1))
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", default="2020-01-01")
    parser.add_argument("--end", default="2026-12-11")
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--limit-days", type=int, default=0)
    args = parser.parse_args()

    cfg = load_engine_params()
    data_dir = os.path.join(REPO_ROOT, "data")
    os.makedirs(data_dir, exist_ok=True)

    print("[1/3] Refreshing fail-closed universe metadata...")
    meta_path = os.path.join(data_dir, "nse_universe_meta.json")
    meta, warn = refresh_universe_meta(meta_path, cfg.get("nse_holidays", []))
    print(f"  Whitelist EQ={len(meta['whitelist'])}, Nifty500={len(meta.get('nifty500', {}))}, warn={warn}")

    print("[2/3] Fetching Yahoo Finance 2019-2026 daily indices (^NSEI, ^NSEMDCP50, ^INDIAVIX)...")
    idx_frames = []
    for sym in ("^NSEI", "^NSEMDCP50", "MID150BEES.NS", "^INDIAVIX"):
        try:
            idf = fetch_yahoo_daily_history(sym, start_date="2019-06-01", end_date=args.end)
            print(f"  {sym}: {len(idf)} bars ({idf['DATE'].min()} to {idf['DATE'].max()})")
            idx_frames.append(idf)
        except Exception as e:
            print(f"  ERR {sym}: {e}")
    if idx_frames:
        all_idx = pd.concat(idx_frames, ignore_index=True)
        save_eod_cache(all_idx, os.path.join(data_dir, "nse_indices_2019_2026.csv.gz"))

    # Use Nifty trading calendar directly from ^NSEI dates between start and end (zero wasted holiday hits!)
    nsei = [f for f in idx_frames if not f.empty and f["SYMBOL"].iloc[0] == "^NSEI"][0]
    dates = sorted([d for d in nsei["DATE"].tolist() if args.start <= d <= args.end])
    if args.limit_days > 0:
        dates = dates[-args.limit_days:]
    print(f"[3/3] Downloading {len(dates)} NSE trading days ({dates[0]} to {dates[-1]}) with {args.workers} workers...")

    t0 = time.time()
    frames: List[pd.DataFrame] = []
    ok_days, miss_days = 0, 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(_fetch_one_nse_day, d): d for d in dates}
        done_cnt = 0
        for fut in concurrent.futures.as_completed(futs):
            done_cnt += 1
            res = fut.result()
            if res is not None and not res.empty:
                frames.append(res)
                ok_days += 1
            else:
                miss_days += 1
            if done_cnt % 150 == 0 or done_cnt == len(dates):
                elapsed = time.time() - t0
                print(f"  Progress: {done_cnt}/{len(dates)} dates (ok={ok_days}, skipped={miss_days}) in {elapsed:.1f}s")

    if frames:
        full_df = pd.concat(frames, ignore_index=True).sort_values(["DATE", "SYMBOL"]).reset_index(drop=True)
        out_path = os.path.join(data_dir, "nse_eod_cache_2020_2026.csv.gz")
        save_eod_cache(full_df, out_path)
        mb = os.path.getsize(out_path) / (1024 * 1024)
        print(f"Saved {len(full_df):,} rows across {ok_days} days to {out_path} ({mb:.2f} MB)")


if __name__ == "__main__":
    main()
