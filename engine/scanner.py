"""Zero-lookahead intraday stock scanner for NSE and US markets."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from engine.fundamentals import evaluate_fundamentals
from engine.market_data import (
    YahooClient,
    compute_market_breadth,
    is_market_holiday_or_weekend,
    market_now,
)
from engine.news_filter import analyze_headlines
from engine.risk_manager import calculate_position_size
from engine.smc_technicals import detect_best_setup
from engine.time_machine import run_time_machine

ROOT = Path(__file__).resolve().parent.parent


def load_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def refresh_fundamentals_for_market(market: str, client: Optional[YahooClient] = None) -> Dict[str, Any]:
    """Fetch live fundamental snapshot for every ticker in a market's universe."""
    client = client or YahooClient(min_delay=0.12)
    uni_path = ROOT / "config" / f"universe_{market.lower()}.json"
    uni = load_json(uni_path)
    ok = 0
    failed = 0
    for item in uni["tickers"]:
        sym = item["symbol"]
        snap = client.fetch_fundamentals(sym)
        if snap:
            item["fundamentals"] = snap
            ok += 1
        else:
            failed += 1
    uni["updated_at"] = market_now(market).isoformat(timespec="seconds")
    save_json(uni_path, uni)
    return {"market": market, "updated": ok, "failed": failed, "total": len(uni["tickers"])}


def _find_latest_common_date(intraday_map: Dict[str, List[Dict[str, Any]]], max_date: Optional[str] = None) -> Optional[str]:
    counts: Dict[str, int] = {}
    for bars in intraday_map.values():
        seen = set()
        for b in bars:
            d = b["date"]
            if max_date and d > max_date:
                continue
            seen.add(d)
        for d in seen:
            counts[d] = counts.get(d, 0) + 1
    if not counts:
        return None
    # Pick most recent date that has at least 5 active tickers
    valid = [d for d, c in counts.items() if c >= min(5, max(counts.values()))]
    return max(valid) if valid else max(counts.keys())


def _render_picks_markdown(payload: Dict[str, Any]) -> str:
    b = payload["breadth"]
    m = payload["market"]
    sym_curr = "₹" if m == "NSE" else "$"
    mode_label = "PREVIEW WATCHLIST (Non-Ledger)" if payload.get("is_preview") else "LIVE DAILY PICKS"
    lines = [
        f"# {m} Intraday Picks — {payload['date']} ({mode_label})",
        "",
        f"- **Scan time:** {payload['scan_time']} {payload['timezone']}",
        f"- **Market Regime:** `{b['regime']}` (Primary Index: {b['primary_index_change_pct']:+.2f}% | VIX: {b.get('vix', 'N/A')} | Advancers: {b['adv_pct']:.1f}% | Above VWAP: {b['above_vwap_pct']:.1f}%)",
        f"- **Leading Sectors:** {', '.join(b['leading_sectors']) or 'N/A'}",
        f"- **Lagging Sectors:** {', '.join(b['lagging_sectors']) or 'N/A'}",
        f"- **Account Equity Base:** ₹{payload['equity_base_inr']:,.2f} | FX USD/INR: {payload['usdinr']:.2f} ({'live' if payload['usdinr_live'] else 'fallback'})",
        f"- **Playbook Version:** `{payload['playbook_version']}`",
        f"- **Universe Checked:** {payload['stats']['tickers_with_data']} with data · {payload['stats']['passed_fundamentals']} passed fundamentals · {payload['stats']['valid_setups']} valid SMC setups (R:R ≥ 2.0)",
        "",
    ]

    picks = payload.get("picks", [])
    if not picks:
        lines.append("> No setups cleared the fundamental quality + SMC + R:R ≥ 2.0 gates today. Capital preserved.")
        return "\n".join(lines) + "\n"

    lines += [
        "| # | Symbol | Dir | Setup | Entry Type | Entry | Stop-Loss | T1 (1.5R) | T2 | R:R | Qty | Risk (₹) | Fund. | Score |",
        "|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for i, p in enumerate(picks, 1):
        lines.append(
            f"| {i} | `{p['symbol']}` | **{p['direction']}** | `{p['setup_type']}` | `{p['entry_type']}` "
            f"| {sym_curr}{p['entry_price']:.2f} | {sym_curr}{p['stop_loss']:.2f} "
            f"| {sym_curr}{p['target_1']:.2f} | {sym_curr}{p['target_2']:.2f} | {p['rr_ratio']:.2f} "
            f"| {p['qty']} | ₹{p['risk_inr']:.2f} | {p['fundamental_score']:.0f} | {p['confluence_score']:.1f} |"
        )

    lines += ["", "## Setup Rationale", ""]
    for i, p in enumerate(picks, 1):
        lines.append(f"### {i}. {p['symbol']} — {p['name']} ({p['sector']})")
        lines.append(f"- **Direction & Setup:** {p['direction']} via `{p['setup_type']}` (`{p['entry_type']}`)")
        lines.append(f"- **Execution Window:** Entry after `{payload['scan_time']}`, cancel unfilled at `{payload['entry_cutoff']}`, square-off at `{payload['square_off']}`")
        lines.append(f"- **Position Sizing:** Qty `{p['qty']}` · Notional ₹{p['notional_inr']:,.2f} ({p['leverage_used']:.2f}x equity) · Risk ₹{p['risk_inr']:.2f} ({p['risk_pct']:.2f}%)")
        lines.append(f"- **Fundamental Check ({p['fundamental_source']}):** Score {p['fundamental_score']:.0f}/100 — {'; '.join(p['fundamental_reasons'])}")
        lines.append(f"- **Technical & SMC Notes:** {'; '.join(p['reasons'])}")
        headlines = p.get("catalyst_headlines") or []
        if headlines:
            hl_str = " | ".join(
                f"{h['title']} ({h['publisher']})" if h.get("publisher") else h["title"]
                for h in headlines
            )
            lines.append(f"- **Recent Headlines ({p.get('news_hazard', 'CLEAR')}):** {hl_str}")
        if p.get("tm_verdict"):
            lines.append(f"- **Time Machine Odds:** Avg {p.get('tm_avg_r', 0):+.3f}R — {p['tm_verdict']}")
        lines.append("")

    return "\n".join(lines) + "\n"


def scan_market(
    market: str,
    target_date: Optional[str] = None,
    preview: bool = False,
    slice_to_scan_time: bool = True,
    client: Optional[YahooClient] = None,
    save_files: bool = True,
    use_cached_data: Optional[Dict[str, Any]] = None,
    force_overwrite: bool = False,
) -> Dict[str, Any]:
    """Run zero-lookahead scanner for a market and return full picks payload."""
    rules = load_json(ROOT / "config" / "rules.json")
    holidays = load_json(ROOT / "config" / "holidays.json")
    lessons = load_json(ROOT / "playbook" / "lessons.json")
    ledger = load_json(ROOT / "data" / "ledger.json")
    universe = load_json(ROOT / "config" / f"universe_{market.lower()}.json")
    m_rules = rules["markets"][market]

    now_dt = market_now(market)
    check_date = target_date or now_dt.strftime("%Y-%m-%d")

    if not preview and save_files and not force_overwrite:
        existing_path = ROOT / "data" / "picks" / f"{check_date}_{market}.json"
        if existing_path.exists():
            existing = load_json(existing_path)
            existing["already_exists"] = True
            return existing

    if not preview and not target_date:
        closed, reason = is_market_holiday_or_weekend(check_date, market, holidays)
        if closed:
            return {
                "market": market,
                "date": check_date,
                "skipped": True,
                "reason": reason,
                "picks": [],
            }

    client = client or YahooClient(min_delay=0.06)
    usdinr, usdinr_live = (
        (use_cached_data["usdinr"], use_cached_data["usdinr_live"])
        if use_cached_data and "usdinr" in use_cached_data
        else client.fetch_usdinr(float(rules.get("fallback_usdinr", 84.5)))
    )

    if use_cached_data:
        daily_map = use_cached_data["daily_map"]
        intraday_map = use_cached_data["intraday_map"]
        index_map = use_cached_data["index_map"]
        index_intra_map = use_cached_data.get("index_intra_map", {})
        sector_etf_map = use_cached_data.get("sector_etf_map", {})
    else:
        daily_map: Dict[str, List[Dict[str, Any]]] = {}
        intraday_map: Dict[str, List[Dict[str, Any]]] = {}
        index_map: Dict[str, List[Dict[str, Any]]] = {}
        index_intra_map: Dict[str, List[Dict[str, Any]]] = {}
        sector_etf_map: Dict[str, List[Dict[str, Any]]] = {}

        for idx_sym in m_rules.get("indices", []):
            bars, _ = client.fetch_chart(idx_sym, interval="1d", range_str="1mo", market=market)
            index_map[idx_sym] = bars
            if "VIX" not in idx_sym.upper():
                ibars, _ = client.fetch_chart(idx_sym, interval="5m", range_str="5d", market=market)
                if ibars:
                    index_intra_map[idx_sym] = ibars

        for etf in (m_rules.get("sector_etfs") or {}).values():
            bars, _ = client.fetch_chart(etf, interval="1d", range_str="1mo", market=market)
            sector_etf_map[etf] = bars

        for item in universe["tickers"]:
            sym = item["symbol"]
            d_bars, _ = client.fetch_chart(sym, interval="1d", range_str="3mo", market=market)
            i_bars, _ = client.fetch_chart(sym, interval="5m", range_str="5d", market=market)
            if d_bars:
                daily_map[sym] = d_bars
            if i_bars:
                intraday_map[sym] = i_bars

    # Determine effective session date
    if target_date:
        eff_date = target_date
    else:
        eff_date = _find_latest_common_date(intraday_map, max_date=check_date) if preview else check_date
        if not eff_date:
            return {"market": market, "date": check_date, "skipped": True, "reason": "No intraday candle data returned", "picks": []}

    # Verify live intraday data actually exists for eff_date
    active_today = [sym for sym, bars in intraday_map.items() if any(b["date"] == eff_date for b in bars)]
    if len(active_today) < 5:
        return {
            "market": market,
            "date": eff_date,
            "skipped": True,
            "reason": f"Market appears closed or data unavailable on {eff_date} ({len(active_today)} tickers active)",
            "picks": [],
        }

    scan_time = m_rules["scan_time"]
    # Zero-lookahead slice: strictly keep intraday bars <= scan_time on eff_date
    sliced_intraday: Dict[str, List[Dict[str, Any]]] = {}
    for sym, bars in intraday_map.items():
        if slice_to_scan_time:
            sliced_intraday[sym] = [
                b for b in bars if (b["date"] < eff_date) or (b["date"] == eff_date and b["time"] <= scan_time)
            ]
        else:
            sliced_intraday[sym] = [b for b in bars if b["date"] <= eff_date]

    # Build zero-lookahead index snapshot strictly <= scan_time when intraday index data exists
    sliced_index_map: Dict[str, List[Dict[str, Any]]] = {}
    for sym, bars in index_map.items():
        if slice_to_scan_time and sym in index_intra_map:
            ib = [b for b in index_intra_map[sym] if (b["date"] < eff_date) or (b["date"] == eff_date and b["time"] <= scan_time)]
            if ib:
                prev_d = [b for b in bars if b["date"] < eff_date]
                sliced_index_map[sym] = (prev_d[-1:] if prev_d else []) + ib
                continue
        sliced_index_map[sym] = bars

    # Zero-lookahead sector ETF snapshot (use strictly prior day close when slicing intraday)
    sliced_etf_map: Dict[str, List[Dict[str, Any]]] = {}
    for sym, bars in sector_etf_map.items():
        sliced_etf_map[sym] = [b for b in bars if b["date"] < eff_date] if slice_to_scan_time else bars

    breadth = compute_market_breadth(
        market=market,
        target_date=eff_date,
        universe_items=universe["tickers"],
        daily_map=daily_map,
        intraday_map=sliced_intraday,
        index_map=sliced_index_map,
        sector_etf_map=sliced_etf_map,
        rules_market=m_rules,
    )

    leading_set = set(breadth.get("leading_sectors", []))
    lagging_set = set(breadth.get("lagging_sectors", []))

    passed_fund = 0
    raw_setups: List[Dict[str, Any]] = []
    rejected_fund: List[Dict[str, Any]] = []
    min_confluence = float(lessons["adaptive_params"].get("min_confluence_score", 55))
    if lessons.get("defensive_mode"):
        min_confluence += 8.0
    banned_pairs = lessons.get("banned_setup_regimes", [])
    risk_mults = lessons.get("setup_risk_multipliers", {})

    for item in universe["tickers"]:
        sym = item["symbol"]
        if sym not in active_today:
            continue
        d_bars_prev = [b for b in daily_map.get(sym, []) if b["date"] < eff_date]
        passes, f_score, f_reasons, f_source = evaluate_fundamentals(
            item, d_bars_prev, float(m_rules["min_avg_daily_turnover"])
        )
        if not passes:
            rejected_fund.append({"symbol": sym, "reasons": f_reasons, "score": f_score})
            continue
        passed_fund += 1

        sec = item["sector"]
        sec_status = "LEADER" if sec in leading_set else ("LAGGARD" if sec in lagging_set else "NEUTRAL")

        setup = detect_best_setup(
            symbol=sym,
            market=market,
            daily_bars=daily_map.get(sym, []),
            intraday_bars=sliced_intraday.get(sym, []),
            target_date=eff_date,
            shorting_allowed=bool(m_rules["shorting_allowed"]),
            or_bars_count=int(m_rules.get("opening_range_bars_5m", 2)),
            adaptive_params=lessons["adaptive_params"],
            setup_weights=lessons["setup_weights"],
            exit_rule=rules["exit_rule"],
            min_rr=float(rules["min_risk_reward"]),
            breadth_regime=breadth["regime"],
            sector_status=sec_status,
            index_chg_pct=float(breadth.get("primary_index_change_pct", 0.0)),
            banned_setup_regimes=banned_pairs,
        )
        if not setup:
            continue

        # Blend a modest fundamental bonus into ranking score; strict A+ threshold (no -5 leniency)
        setup["fundamental_score"] = f_score
        setup["fundamental_reasons"] = f_reasons
        setup["fundamental_source"] = f_source
        setup["name"] = item["name"]
        setup["sector"] = sec
        setup["sector_status"] = sec_status
        setup["rank_score"] = round(setup["confluence_score"] + (f_score - 50.0) * 0.25, 2)
        if setup["confluence_score"] >= min_confluence:
            raw_setups.append(setup)

    raw_setups.sort(key=lambda x: x["rank_score"], reverse=True)

    # Select top 5 using THIS market's independent ₹50,000 account equity
    m_start = float(m_rules.get("starting_capital_inr", 50000.0))
    m_stats = (ledger.get("market_stats") or {}).get(market, {})
    equity_inr = float(m_stats.get("current_equity_inr", m_start))
    peak_inr = float(m_stats.get("peak_equity_inr", m_start))
    dd_throttled = bool(m_stats.get("drawdown_throttled", False))
    remaining_notional = equity_inr * float(m_rules["max_total_notional_multiplier"])
    max_picks = int(rules.get("picks_per_market", 5))
    if lessons.get("defensive_mode"):
        max_picks = min(max_picks, int(lessons.get("max_picks_override", 3)))
    max_per_sector = int(rules.get("max_same_sector_picks", 2))
    max_same_dir = int(rules.get("max_same_direction_nse", max_picks)) if market == "NSE" else max_picks

    selected: List[Dict[str, Any]] = []
    sector_counts: Dict[str, int] = {}
    dir_counts: Dict[str, int] = {}
    tm_gate_mode = str(lessons.get("time_machine_gate_mode", "ADVISORY_ONLY")).upper()
    use_tm_gate = bool(lessons.get("use_time_machine_gate", False)) and tm_gate_mode in ("SOFT", "STRICT")
    skipped_by_news = 0
    skipped_by_tm = 0

    for s in raw_setups:
        if len(selected) >= max_picks:
            break
        if sector_counts.get(s["sector"], 0) >= max_per_sector:
            continue
        if dir_counts.get(s["direction"], 0) >= max_same_dir:
            continue

        # Free headline hazard filter (live scans only; skip during offline backtest cache)
        headlines: List[Dict[str, str]] = []
        news_eval = {"tags": [], "hazard_level": "CLEAR", "hazard_reasons": []}
        if use_cached_data is None and save_files:
            headlines = client.fetch_news(s["symbol"], count=4)
            news_eval = analyze_headlines(headlines)
            if news_eval["hazard_level"] == "BLOCK":
                skipped_by_news += 1
                continue

        # Time Machine telemetry (and optional hard gate if proven OOS by 60d benchmark)
        tm_info: Dict[str, Any] = {}
        if use_cached_data is None and save_files:
            bars_60d, _ = client.fetch_chart(s["symbol"], interval="5m", range_str="60d", market=market)
            tm = run_time_machine(
                bars_5m=bars_60d,
                market=market,
                plan_date=eff_date,
                entry_hhmm=scan_time,
                entry=s["entry_price"],
                stop=s["stop_loss"],
                target=s["target_1"],
                side=s["direction"],
                or_minutes=15,
                stop_rule="pct",
                replays=1000,
                seed=19,
                window=2,
                flat_by=m_rules["square_off"],
                run_history_orb=False,
            )
            if tm.get("ok"):
                mc = tm["mc"]
                tm_info = {
                    "tm_avg_r": mc["avg_r"],
                    "tm_p_target": mc["p_target"],
                    "tm_p_stop": mc["p_stop"],
                    "tm_p_green": mc["p_green"],
                    "tm_verdict": mc["verdict"],
                    "tm_pool_sessions": tm["pool_sessions"],
                }
                if use_tm_gate:
                    if tm_gate_mode == "STRICT" and mc["avg_r"] < 0.0:
                        skipped_by_tm += 1
                        continue
                    if tm_gate_mode == "SOFT" and (mc["verdict"].startswith("Strongly toward the stop") or mc["avg_r"] < -0.05):
                        skipped_by_tm += 1
                        continue

        sizing = calculate_position_size(
            equity_inr=equity_inr,
            peak_equity_inr=peak_inr,
            drawdown_throttled=dd_throttled,
            market=market,
            direction=s["direction"],
            regime=breadth["regime"],
            entry=s["entry_price"],
            sl=s["stop_loss"],
            usdinr=usdinr,
            rules=rules,
            remaining_notional_inr=remaining_notional,
            risk_multiplier=float(risk_mults.get(s["setup_type"], 1.0)),
        )
        if sizing["qty"] <= 0:
            continue
        remaining_notional -= sizing["notional_inr"]
        sector_counts[s["sector"]] = sector_counts.get(s["sector"], 0) + 1
        dir_counts[s["direction"]] = dir_counts.get(s["direction"], 0) + 1
        pick_id = f"{eff_date}_{market}_{s['symbol'].replace('.NS', '')}_{len(selected)+1}"
        pick = dict(s)
        pick.update(sizing)
        pick.update(tm_info)
        pick["pick_id"] = pick_id
        pick["date"] = eff_date
        pick["market"] = market
        pick["currency"] = m_rules["currency"]
        pick["usdinr"] = round(usdinr, 4)
        pick["regime"] = breadth["regime"]
        pick["catalyst_notes"] = ""
        pick["catalyst_headlines"] = headlines
        pick["news_tags"] = news_eval["tags"]
        pick["news_hazard"] = news_eval["hazard_level"]
        pick["news_reasons"] = news_eval["hazard_reasons"]
        selected.append(pick)

    now_hhmm = now_dt.strftime("%H:%M")
    fill_start_time = max(scan_time, now_hhmm) if (not preview and target_date is None) else scan_time

    payload = {
        "market": market,
        "date": eff_date,
        "is_preview": preview,
        "skipped": False,
        "generated_at": now_dt.isoformat(timespec="seconds"),
        "timezone": m_rules["timezone"],
        "scan_time": scan_time,
        "fill_start_time": fill_start_time,
        "entry_cutoff": m_rules["entry_cutoff"],
        "square_off": m_rules["square_off"],
        "playbook_version": lessons.get("version", "1.0.0"),
        "equity_base_inr": round(equity_inr, 2),
        "usdinr": round(usdinr, 4),
        "usdinr_live": usdinr_live,
        "breadth": breadth,
        "stats": {
            "universe_size": len(universe["tickers"]),
            "tickers_with_data": len(active_today),
            "passed_fundamentals": passed_fund,
            "rejected_fundamentals": len(rejected_fund),
            "valid_setups": len(raw_setups),
            "selected": len(selected),
            "skipped_by_news": skipped_by_news,
            "skipped_by_tm": skipped_by_tm,
        },
        "rejected_fundamentals": rejected_fund[:10],
        "picks": selected,
    }

    if save_files:
        if preview:
            save_json(ROOT / "data" / "picks" / f"preview_{market}.json", payload)
            md_path = ROOT / "reports" / f"preview_{market}_picks.md"
        else:
            save_json(ROOT / "data" / "picks" / f"{eff_date}_{market}.json", payload)
            md_path = ROOT / "reports" / f"{eff_date}_{market}_picks.md"
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(_render_picks_markdown(payload), encoding="utf-8")

    return payload
