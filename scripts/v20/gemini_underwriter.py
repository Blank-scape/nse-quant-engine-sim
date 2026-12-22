"""
2-Step Gemini Event Underwriter & Counterfactual Veto Auditor (v20.0.2).
- Step 1: Search-grounded fact harvester (`gemini-3.8-flash` + `google_search`, plain Markdown — NEVER `responseMimeType` + `google_search`).
- Step 2: High-thinking event underwriter (`gemini-4-hydrogen` w/ `thinkingLevel: "high"`, OMITTED `temperature`, native `responseSchema`;
          failover -> `gemini-3.8-flash` -> `gemini-3.6-flash` -> `gemini-3.5-flash-lite`).
- Hard Guardrails: 0 LLM calls if `open_slots <= 0` or `CASH_SHIELD`; strips intraday microstructure fields;
                   overrides technical/unsupported vetoes back to `APPROVE`; writes explicit `VETOED_ALL` when all finalists vetoed.
"""

import json
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

ALLOWED_MODELS = (
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
)

FORBIDDEN_TECHNICAL_TERMS = (
    "vwap", "z_vwap", "z-score", "zscore", "rsi", "lower_highs", "lower highs",
    "ofi", "poc", "wickbp", "wick", "rs30m", "rs 30m", "candlestick", "overbought",
    "oversold", "intraday pullback", "intraday fade", "ema20", "10-ema", "20-ema",
    "extended from ema", "volume burst", "vdu",
)

INTRADAY_KEYS_TO_STRIP = {
    "vwap", "z_vwap", "ofi", "ofiRatio", "poc", "pocPrice", "wickbp",
    "buyingPressure", "rs30m", "avg3mClose", "atr5m", "vduRatio", "change", "rvol",
}

UNDERWRITER_RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "OBJECT",
    "required": ["regimeSummary", "rankedDecisions"],
    "properties": {
        "regimeSummary": {"type": "STRING"},
        "rankedDecisions": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "required": [
                    "priorityRank", "symbol", "verdict", "conviction",
                    "sizingMultiplier", "catalystCategory", "steelmanBullCase",
                    "verifiableRedFlags", "rationale",
                ],
                "properties": {
                    "priorityRank": {"type": "INTEGER"},
                    "symbol": {"type": "STRING"},
                    "verdict": {"type": "STRING", "enum": ["APPROVE", "VETO"]},
                    "conviction": {"type": "INTEGER"},
                    "sizingMultiplier": {"type": "NUMBER", "description": "Allowed values: 0.85, 1.0, or 1.15"},
                    "catalystCategory": {"type": "STRING"},
                    "steelmanBullCase": {"type": "STRING"},
                    "verifiableRedFlags": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "rationale": {"type": "STRING"},
                },
            },
        },
    },
}


def load_gemini_keys_from_env(env_path: Optional[str] = None) -> List[str]:
    raw = os.environ.get("GEMINI_API_KEYS", "") or os.environ.get("GEMINI_API_KEY", "")
    if not raw and env_path and os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if s.startswith("GEMINI_API_KEYS="):
                    raw = s.split("=", 1)[1].strip().strip('"').strip("'")
                    break
                if s.startswith("GEMINI_API_KEY=") and not raw:
                    raw = s.split("=", 1)[1].strip().strip('"').strip("'")
    return [k.strip() for k in raw.split(",") if k.strip()]


def fetch_google_news_rss(company_name: str, symbol: str, timeout: int = 8) -> List[str]:
    q = f'"{company_name}" {symbol} NSE when:7d' if company_name else f"{symbol} NSE stock when:7d"
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}&hl=en-IN&gl=IN&ceid=IN:en"
    try:
        r = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            return []
        root = ET.fromstring(r.text)
        titles = []
        for item in root.findall("./channel/item")[:6]:
            title = (item.findtext("title") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()
            if title:
                titles.append(f"[{pub[:16]}] {title}" if pub else title)
        return titles
    except Exception:
        return []


def build_daily_underwriter_context(
    open_holdings: List[Dict[str, Any]],
    open_slots_available: int,
    regime_state: str,
    finalists: List[Dict[str, Any]],
    veto_precision_summary: Dict[str, Any],
) -> Dict[str, Any]:
    clean_holdings = []
    for h in open_holdings:
        entry = float(h.get("entry_price", 0.0) or 0.0)
        cmp_px = float(h.get("last_cmp", entry) or entry)
        sl_init = float(h.get("initial_stop", h.get("stop_loss", entry * 0.94)) or entry * 0.94)
        init_r = max(0.5, entry - sl_init)
        hi = float(h.get("high_wm", cmp_px) or cmp_px)
        clean_holdings.append({
            "symbol": h.get("symbol", ""),
            "industry": h.get("industry", ""),
            "entry": round(entry, 2),
            "cmp": round(cmp_px, 2),
            "current_r": round((cmp_px - entry) / init_r, 2),
            "mfe_r": round((hi - entry) / init_r, 2),
            "trading_days_held": int(h.get("trading_days_held", 0)),
        })

    clean_finalists = []
    for c in finalists[:6]:
        entry_dict = {
            "symbol": str(c["symbol"]).upper(),
            "company_name": c.get("company_name") or c.get("description") or c["symbol"],
            "industry": c.get("industry", ""),
            "swing_alpha_score": float(c.get("swing_alpha_score", 0.0)),
            "perf_6m": round(float(c.get("perf_6m", 0.0)), 4),
            "pct_from_52w_high": round(float(c.get("pct_from_52w_high", 0.0)), 2),
            "atr5_atr20_ratio": round(float(c.get("atr5_atr20_ratio", 1.0)), 3),
            "deliv_pct_5d": round(float(c.get("deliv_pct_5d", c.get("deliv_per", 0.0))), 2),
            "next_earnings_date": c.get("next_earnings_date") or "",
            "max_corr_vs_portfolio": round(float(c.get("max_corr_vs_portfolio", 0.0)), 3),
        }
        # Belt-and-suspenders: ensure zero intraday keys slip through
        for bad_k in INTRADAY_KEYS_TO_STRIP:
            entry_dict.pop(bad_k, None)
        clean_finalists.append(entry_dict)

    return {
        "open_holdings": clean_holdings,
        "open_slots_available": int(open_slots_available),
        "regime_state": str(regime_state),
        "finalists": clean_finalists,
        "veto_precision_30d": veto_precision_summary,
    }


def _default_rest_transport(model: str, api_key: str, payload: Dict[str, Any], timeout: int = 35) -> Tuple[int, Dict[str, Any]]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    resp = requests.post(url, json=payload, timeout=timeout, headers={"Content-Type": "application/json"})
    try:
        body = resp.json()
    except Exception:
        body = {"raw_text": resp.text}
    return resp.status_code, body


def _extract_candidate_text(body: Dict[str, Any]) -> str:
    cands = body.get("candidates") or []
    if not cands:
        return ""
    parts = ((cands[0].get("content") or {}).get("parts")) or []
    return "\n".join(str(p.get("text", "")) for p in parts if p.get("text")).strip()


def _is_technical_or_unsupported_veto(red_flags: List[str], rationale: str) -> Tuple[bool, str]:
    cleaned_flags = [str(f).strip() for f in (red_flags or []) if str(f).strip()]
    if not cleaned_flags:
        return True, "EMPTY_RED_FLAGS"
    combined = (" ".join(cleaned_flags) + " " + str(rationale or "")).lower()
    for term in FORBIDDEN_TECHNICAL_TERMS:
        if term in combined:
            return True, f"TECHNICAL_TERM:{term}"
    return False, ""


def apply_veto_guardrails(
    parsed_json: Dict[str, Any],
    finalist_symbols: List[str],
) -> Dict[str, Any]:
    decisions = parsed_json.get("rankedDecisions") or []
    overrides: List[Dict[str, Any]] = []
    final_decisions: List[Dict[str, Any]] = []
    seen = set()

    for dec in decisions:
        sym = str(dec.get("symbol", "")).strip().upper()
        if not sym:
            continue
        seen.add(sym)
        verdict = str(dec.get("verdict", "APPROVE")).upper()
        red_flags = list(dec.get("verifiableRedFlags") or [])
        rationale = str(dec.get("rationale", ""))
        item = dict(dec)
        item["symbol"] = sym

        if verdict == "VETO":
            bad, why = _is_technical_or_unsupported_veto(red_flags, rationale)
            if bad:
                item["verdict"] = "APPROVE"
                item["sizingMultiplier"] = 1.0
                item["guardrailOverride"] = f"OVERRIDE_UNSUPPORTED_VETO ({why})"
                overrides.append({"symbol": sym, "reason": why, "original_rationale": rationale, "original_flags": red_flags})
        try:
            sm_val = float(item.get("sizingMultiplier", 1.0))
        except Exception:
            sm_val = 1.0
        item["sizingMultiplier"] = min((0.85, 1.0, 1.15), key=lambda x: abs(x - sm_val))
        final_decisions.append(item)

    # Ensure every finalist missing from model output is explicitly defaulted to APPROVE
    rank_next = len(final_decisions) + 1
    for s in finalist_symbols:
        su = s.upper()
        if su not in seen:
            final_decisions.append({
                "priorityRank": rank_next,
                "symbol": su,
                "verdict": "APPROVE",
                "conviction": 75,
                "sizingMultiplier": 1.0,
                "catalystCategory": "DEFAULT_APPROVE_FALLBACK",
                "steelmanBullCase": "Quant Stage-2 leader with no verifiable event red flag.",
                "verifiableRedFlags": [],
                "rationale": "Default APPROVE applied for unlisted finalist.",
            })
            rank_next += 1

    approved = [d["symbol"] for d in final_decisions if d["verdict"] == "APPROVE"]
    vetoed = [d for d in final_decisions if d["verdict"] == "VETO"]
    status_flag = "VETOED_ALL" if (len(final_decisions) > 0 and len(approved) == 0) else "APPROVED_SET"
    return {
        "regimeSummary": str(parsed_json.get("regimeSummary", "")),
        "rankedDecisions": sorted(final_decisions, key=lambda x: int(x.get("priorityRank", 99))),
        "approvedSymbols": approved,
        "vetoedEntries": vetoed,
        "overrides": overrides,
        "status": status_flag,
    }


def run_underwriter_pipeline(
    open_holdings: List[Dict[str, Any]],
    open_slots_available: int,
    regime_state: str,
    finalists: List[Dict[str, Any]],
    nse_bse_alerts: Dict[str, List[str]],
    veto_precision_summary: Dict[str, Any],
    api_keys: List[str],
    transport: Optional[Callable[[str, str, Dict[str, Any], int], Tuple[int, Dict[str, Any]]]] = None,
    news_fetcher: Optional[Callable[[str, str], List[str]]] = None,
    dry_run: bool = False,
    max_wall_clock_seconds: float = 120.0,
    clock: Optional[Callable[[], float]] = None,
) -> Dict[str, Any]:
    """
    Executes the 2-step Gemini Event Underwriter pipeline with strict quota, 120s wall-clock cap, & hallucination guardrails.
    """
    now_fn = clock or time.monotonic
    t_start = now_fn()
    deadline = t_start + float(max_wall_clock_seconds)

    if open_slots_available <= 0 or str(regime_state).upper() in ("CASH_SHIELD", "T4_CASH_SHIELD") or not finalists:
        return {
            "llm_calls_made": 0,
            "skipped_reason": f"ZERO_CALL_GUARD(slots={open_slots_available},regime={regime_state},cands={len(finalists)})",
            "status": "SKIPPED_NO_DEMAND",
            "approvedSymbols": [],
            "vetoedEntries": [],
            "overrides": [],
            "rankedDecisions": [],
        }

    if not api_keys:
        raise RuntimeError("No GEMINI_API_KEYS available for Gemini Underwriter")

    call_fn = transport or _default_rest_transport
    fetch_news = news_fetcher or fetch_google_news_rss
    ctx = build_daily_underwriter_context(open_holdings, open_slots_available, regime_state, finalists, veto_precision_summary)
    llm_calls = 0

    # Collect 7-day company-name news + NSE/BSE alerts per finalist
    news_bundle: Dict[str, Any] = {}
    for f in ctx["finalists"]:
        sym = f["symbol"]
        news_bundle[sym] = {
            "company_name": f["company_name"],
            "nse_bse_alerts": nse_bse_alerts.get(sym, []),
            "google_news_7d": fetch_news(f["company_name"], sym),
        }

    # STEP 1: Search-Grounded Fact Harvester (all 5 keys + model waterfall `3.8-flash -> 3.6-flash -> 3.5-flash-lite`,
    #         PLAIN MARKDOWN — NEVER responseMimeType with google_search)
    step1_models = ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"]
    step1_prompt = (
        "You are an institutional NSE corporate event researcher. For each candidate below, use Google Search "
        "and the supplied NSE/BSE alerts + news headlines to write a concise dated factual dossier in Markdown. "
        "Cover ONLY these 4 verifiable items per ticker (write 'None found' if absent; DO NOT give price/technical opinions):\n"
        "(a) Exact upcoming earnings / board meeting date\n"
        "(b) SEBI / tax / FDA / legal / regulatory action in last 30d\n"
        "(c) Promoter pledge spike / large block-deal overhang / QIP / OFS dilution\n"
        "(d) M&A open-offer cap or concrete corporate catalyst.\n\n"
        f"CANDIDATES & HEADLINES:\n{json.dumps(news_bundle, indent=2)}"
    )
    step1_payload = {
        "contents": [{"role": "user", "parts": [{"text": step1_prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 4096},
    }

    fact_dossier = ""
    step1_reserve_for_step2 = min(40.0, float(max_wall_clock_seconds) * 0.35)
    for mdl in step1_models:
        if mdl not in ALLOWED_MODELS:
            continue
        for key in api_keys:
            rem_s = deadline - now_fn()
            if rem_s <= step1_reserve_for_step2:
                break
            llm_calls += 1
            req_timeout = max(5, min(25, int(rem_s - step1_reserve_for_step2 + 5)))
            try:
                code, body = call_fn(mdl, key, step1_payload, req_timeout)
            except Exception as exc:
                code, body = 599, {"error": str(exc)}
            if code == 200:
                txt = _extract_candidate_text(body)
                if txt:
                    fact_dossier = txt
                    break
            if code in (400, 404):
                break  # Model-level rejection -> fail over immediately to next Step-1 model
            if code not in (429, 500, 503):
                break
        if fact_dossier or (deadline - now_fn()) <= step1_reserve_for_step2:
            break

    if not fact_dossier:
        fact_dossier = f"Search unavailable; rely solely on provided alerts & RSS:\n{json.dumps(news_bundle, indent=2)}"

    # STEP 2: High-Thinking Event Underwriter (`gemini-4-hydrogen`, thinkingLevel="high", OMIT temperature, native responseSchema)
    system_instruction = (
        "You are an Institutional Capital Allocator & Event Risk Underwriter for an NSE Swing portfolio. "
        "DEFAULT ACTION = APPROVE. You are STRICTLY FORBIDDEN from vetoing or downgrading a stock over technicals, "
        "intraday pullbacks, VWAP fades, RSI, candlesticks, or short-term extension (quant math already validated price structure). "
        "ONLY VETO when a concrete, dated fundamental red flag exists in the Step-1 Factual Dossier: upcoming earnings/board meeting "
        "within 3 trading days, SEBI/tax/FDA/regulatory order, promoter pledge/block-deal/QIP/OFS dilution overhang, M&A price cap, or severe corporate macro shock. "
        "Every decision MUST include `steelmanBullCase` and `verifiableRedFlags` (empty `[]` if APPROVE; must quote concrete dated event if VETO)."
    )
    step2_prompt = (
        f"PORTFOLIO & QUANT FINALISTS (DAILY/EVENT ONLY):\n{json.dumps(ctx, indent=2)}\n\n"
        f"STEP-1 VERIFIED FACTUAL DOSSIER:\n{fact_dossier}"
    )

    step2_models = ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"]
    parsed_json: Optional[Dict[str, Any]] = None
    model_used = ""
    raw_err = ""

    for mdl in step2_models:
        if mdl not in ALLOWED_MODELS:
            continue
        gen_cfg: Dict[str, Any] = {
            "maxOutputTokens": 4096,
            "responseMimeType": "application/json",
            "responseSchema": UNDERWRITER_RESPONSE_SCHEMA,
        }
        if "gemini-4" in mdl:
            # CRITICAL: OMIT temperature for gemini-4-hydrogen; set thinkingLevel="high"
            gen_cfg["thinkingConfig"] = {"thinkingLevel": "high"}
        elif "gemini-3" in mdl:
            gen_cfg["temperature"] = 0.1
            gen_cfg["thinkingConfig"] = {"thinkingLevel": "low" if "flash-lite" in mdl else "medium"}

        payload = {
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "contents": [{"role": "user", "parts": [{"text": step2_prompt}]}],
            "generationConfig": gen_cfg,
        }

        for key in api_keys:
            rem_s = deadline - now_fn()
            if rem_s <= 0.0:
                raw_err = f"WALL_CLOCK_CAP_{int(max_wall_clock_seconds)}S_EXCEEDED"
                break
            llm_calls += 1
            req_timeout = max(5, min(45, int(rem_s)))
            try:
                code, body = call_fn(mdl, key, payload, req_timeout)
            except Exception as exc:
                code, body = 599, {"error": str(exc)}
            if code == 200:
                txt = _extract_candidate_text(body)
                try:
                    parsed_json = json.loads(txt)
                    model_used = mdl
                    break
                except Exception as exc:
                    raw_err = f"JSON decode error on {mdl}: {exc}"
            else:
                raw_err = f"HTTP {code} on {mdl}: {str(body)[:200]}"
                if code in (400, 404):
                    break  # Model-level issue -> fail over to next model immediately
        if parsed_json is not None or (deadline - now_fn()) <= 0.0:
            break

    if parsed_json is None:
        raise RuntimeError(f"Step 2 Event Underwriter exhausted models/keys: {raw_err}")

    finalist_syms = [f["symbol"] for f in ctx["finalists"]]
    guarded = apply_veto_guardrails(parsed_json, finalist_syms)
    guarded["llm_calls_made"] = llm_calls
    guarded["model_used"] = model_used
    guarded["step1_dossier"] = fact_dossier
    guarded["dry_run"] = dry_run
    return guarded


def summarize_veto_precision_30d(events: List[Dict[str, Any]], as_of_date: str) -> Dict[str, Any]:
    cutoff = (datetime.strptime(as_of_date, "%Y-%m-%d") - timedelta(days=30)).strftime("%Y-%m-%d")
    scored = [e for e in events if e.get("event_type") == "VETO_COUNTERFACTUAL_SCORED" and str(e.get("veto_date", "")) >= cutoff]
    good = [e for e in scored if e.get("classification") == "GOOD_SAVE"]
    bad = [e for e in scored if e.get("classification") == "FALSE_VETO"]
    return {
        "scored_count_30d": len(scored),
        "good_saves_count": len(good),
        "false_vetoes_count": len(bad),
        "precision_pct": round((len(good) / max(len(good) + len(bad), 1)) * 100.0, 1) if (good or bad) else None,
        "recent_good_saves": [{"symbol": e["symbol"], "ret_pct": e["fwd_ret_pct"], "horizon": e["horizon"], "reason": e.get("veto_reason", "")} for e in good[-3:]],
        "recent_false_vetoes": [{"symbol": e["symbol"], "ret_pct": e["fwd_ret_pct"], "horizon": e["horizon"], "reason": e.get("veto_reason", "")} for e in bad[-3:]],
    }


def score_counterfactual_vetoes(
    events: List[Dict[str, Any]],
    eod_df_by_sym_date: Dict[Tuple[str, str], float],
    sorted_trading_dates: List[str],
) -> List[Dict[str, Any]]:
    """
    Inspects `VETO_RECORDED` events and scores any reaching T+5 or T+10 trading days:
    - GOOD_SAVE (<= -2.0%)
    - NEUTRAL (-2.0% < r < +4.0%)
    - FALSE_VETO (>= +4.0%)
    """
    already_scored = {
        (e.get("veto_id"), e.get("horizon"))
        for e in events
        if e.get("event_type") == "VETO_COUNTERFACTUAL_SCORED"
    }
    date_pos = {d: i for i, d in enumerate(sorted_trading_dates)}
    new_events: List[Dict[str, Any]] = []

    for ev in events:
        if ev.get("event_type") not in ("VETO_RECORDED", "MIGRATED_VETO"):
            continue
        vid = ev.get("veto_id") or f"{ev.get('date')}-{ev.get('symbol')}"
        raw_dt = str(ev.get("date") or ev.get("timestamp") or "").strip()
        vdate = raw_dt[:10]
        sym = str(ev.get("symbol", "")).upper()
        cmp_veto = float(ev.get("cmp_at_veto", 0.0) or 0.0)
        if vdate not in date_pos or cmp_veto <= 0:
            continue
        t0 = date_pos[vdate]
        for h_days in (5, 10):
            tag = f"T+{h_days}"
            if (vid, tag) in already_scored:
                continue
            t_target = t0 + h_days
            if t_target >= len(sorted_trading_dates):
                continue
            d_target = sorted_trading_dates[t_target]
            px_target = eod_df_by_sym_date.get((sym, d_target))
            if px_target is None or px_target <= 0:
                continue
            ret_pct = ((px_target / cmp_veto) - 1.0) * 100.0
            if ret_pct <= -2.0:
                cls_tag = "GOOD_SAVE"
            elif ret_pct >= 4.0:
                cls_tag = "FALSE_VETO"
            else:
                cls_tag = "NEUTRAL"
            new_events.append({
                "event_type": "VETO_COUNTERFACTUAL_SCORED",
                "veto_id": vid,
                "veto_date": vdate,
                "scored_date": d_target,
                "symbol": sym,
                "horizon": tag,
                "cmp_at_veto": round(cmp_veto, 2),
                "close_at_horizon": round(px_target, 2),
                "fwd_ret_pct": round(ret_pct, 2),
                "classification": cls_tag,
                "veto_reason": ev.get("rationale", ""),
            })
    return new_events
