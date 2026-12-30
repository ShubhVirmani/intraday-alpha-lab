"""Separate ₹50,000 experimental book testing jakeschincariol/day-trader-skill.

Faithfully implements day-trader-skill's free, pure-Python workflow across NSE & US:
  1. Daily pre-market setups (20d breakout, bull flag, MA20 reclaim, oversold bounce)
  2. Intraday 15-minute Opening Range Breakout requiring a COMPLETED 5m bar close
     above ORH (no wick fakeouts), using grid-aligned closed bars only
  3. Exit planner: or-mid stop (fallback or-low if below noise floor), strict 2.0R target
  4. Time Machine empirical bootstrap odds gate (seed 19, stop checked before target)
  5. News headline keyword hazard gate (blocks halts / bankruptcy / F&O bans)
  6. Budget & cumulative daily stop-risk firewall (<= 5% of DTS equity per market day)

Completely isolated in data/ledger_dts.json — never touches ledger.json or ledger_fno.json.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from engine.market_data import (
    YahooClient,
    filter_complete_grid_bars,
    is_market_holiday_or_weekend,
    market_now,
)
from engine.news_filter import analyze_headlines
from engine.risk_manager import calculate_leg_pnl_and_charges
from engine.smc_technicals import atr, rsi
from engine.time_machine import run_time_machine

ROOT = Path(__file__).resolve().parent.parent

DTS_CSV_FIELDS = [
    "pick_id", "date", "market", "symbol", "name", "direction", "setup_type",
    "status", "entry_time", "entry_fill", "stop_loss", "target_1", "target_2",
    "qty", "exit_time", "exit_fill", "exit_reason", "gross_pnl_inr", "charges_inr",
    "slippage_inr", "net_pnl_inr", "risk_inr", "r_multiple_net", "tm_avg_r",
    "tm_verdict", "news_hazard", "notes",
]

DTS_SETUPS = (
    "DTS_ORB_15M",
    "DTS_BREAKOUT_20D",
    "DTS_BULL_FLAG",
    "DTS_RECLAIM_MA20",
    "DTS_OVERSOLD_BOUNCE",
)


def _load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return {} if default is None else default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {} if default is None else default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _floor_cent(val: float) -> float:
    return math.floor(round(val * 100.0, 4)) / 100.0


def _hhmm_add_5m(hhmm: str) -> str:
    h, m = [int(x) for x in hhmm.split(":")]
    total = h * 60 + m + 5
    return f"{total // 60:02d}:{total % 60:02d}"


def _flat_by_time(market: str) -> str:
    return "15:15" if market == "NSE" else "15:55"


def _entry_cutoff_time(market: str) -> str:
    return "14:00" if market == "NSE" else "14:30"


def _or_bars_count(rules: Dict[str, Any]) -> int:
    return max(1, int((rules.get("dts") or {}).get("or_minutes", 15)) // 5)


def detect_dts_daily_setups(daily_closes: List[float]) -> List[str]:
    """Exact close-only daily setup rules from trader-scanner/scan.py."""
    if len(daily_closes) < 22:
        return []
    c = daily_closes
    last = c[-1]
    if last <= 0:
        return []
    tags: List[str] = []
    hi20 = max(c[-21:-1])
    if last > hi20:
        tags.append("DTS_BREAKOUT_20D")

    if len(c) >= 16 and c[-16] > 0:
        run = c[-6] / c[-16] - 1.0
        rng5 = (max(c[-5:]) - min(c[-5:])) / last
        if run > 0.10 and rng5 < 0.05:
            tags.append("DTS_BULL_FLAG")

    ma20 = sum(c[-20:]) / 20.0
    ma20_prev = sum(c[-21:-1]) / 20.0
    if c[-2] < ma20_prev and last > ma20:
        tags.append("DTS_RECLAIM_MA20")

    if len(c) >= 16:
        r_prev = rsi(c[:-1], 14)
        if r_prev < 30.0 and last > c[-2]:
            tags.append("DTS_OVERSOLD_BOUNCE")

    return tags


def plan_dts_exit(
    entry: float,
    or_high: float,
    or_low: float,
    atr_5m: float,
    market: str,
    setup_type: str,
    target_r: float = 2.0,
) -> Optional[Dict[str, Any]]:
    """Exit planner ported from trader-exit/exit.py (strictly long-only, 2.0R target)."""
    if entry <= 0:
        return None
    min_pct = 0.0060 if market == "NSE" else 0.0035
    max_pct = 0.025
    or_mid = _floor_cent((or_high + or_low) / 2.0)
    or_low_r = _floor_cent(or_low)

    stop_rule = "or_mid"
    stop = or_mid
    if setup_type == "DTS_ORB_15M":
        risk_pct = (entry - stop) / entry
        if risk_pct < min_pct:
            stop = or_low_r
            stop_rule = "or_low"
            risk_pct = (entry - stop) / entry
    else:
        atr_stop = _floor_cent(entry - 1.2 * max(atr_5m, entry * min_pct))
        stop = min(or_mid, atr_stop) if or_mid < entry else atr_stop
        stop_rule = "pct"
        risk_pct = (entry - stop) / entry
        if risk_pct < min_pct:
            stop = _floor_cent(entry * (1.0 - min_pct))
            risk_pct = (entry - stop) / entry

    if stop >= entry or risk_pct < min_pct or risk_pct > max_pct:
        return None

    risk = entry - stop
    target = round(entry + target_r * risk, 2)
    return {
        "entry_price": round(entry, 2),
        "stop_loss": round(stop, 2),
        "target_1": target,
        "target_2": target,
        "risk_per_share": round(risk, 4),
        "rr_ratio": round(target_r, 2),
        "stop_rule": stop_rule,
        "flat_by": _flat_by_time(market),
    }


def detect_dts_candidates(
    symbol: str,
    name: str,
    sector: str,
    market: str,
    daily_bars: List[Dict[str, Any]],
    intraday_bars: List[Dict[str, Any]],
    target_date: str,
    or_bars: int = 3,
    target_r: float = 2.0,
    slice_to_time: Optional[str] = None,
    now_ts_utc: Optional[float] = None,
    setup_weights: Optional[Dict[str, float]] = None,
) -> List[Dict[str, Any]]:
    """Find valid completed-bar DTS setups (long-only) on `target_date`."""
    prev_daily = [b for b in daily_bars if b["date"] < target_date]
    if len(prev_daily) < 22:
        return []
    daily_closes = [float(b["close"]) for b in prev_daily]
    daily_tags = detect_dts_daily_setups(daily_closes)
    prev_close = daily_closes[-1]

    clean_bars = filter_complete_grid_bars(intraday_bars, interval_sec=300, now_ts_utc=now_ts_utc)
    sess = [b for b in clean_bars if b["date"] == target_date]
    if slice_to_time:
        sess = [b for b in sess if b["time"] <= slice_to_time]
    if len(sess) <= or_bars:
        return []

    or_slice = sess[:or_bars]
    or_high = max(float(b["high"]) for b in or_slice)
    or_low = min(float(b["low"]) for b in or_slice)
    if or_high <= or_low:
        return []

    prev_intra = [b for b in clean_bars if b["date"] < target_date][-30:]
    atr_5m = atr(prev_intra + sess, 14)
    cutoff = _entry_cutoff_time(market)
    weights = setup_weights or {}
    cands: List[Dict[str, Any]] = []

    # 1. Pure 15m ORB: first completed 5m bar after opening range closing ABOVE or_high
    orb_bar = None
    for b in sess[or_bars:]:
        if b["time"] > cutoff:
            break
        if float(b["close"]) > or_high:
            orb_bar = b
            break

    if orb_bar is not None:
        entry = float(orb_bar["close"])
        pct_over = (entry - or_high) / or_high * 100.0
        # Avoid chasing ultra-extended breakouts > 2.5% past ORH
        if 0.0 < pct_over <= 2.5:
            exit_plan = plan_dts_exit(entry, or_high, or_low, atr_5m, market, "DTS_ORB_15M", target_r)
            if exit_plan and float(weights.get("DTS_ORB_15M", 1.0)) > 0.05:
                cands.append({
                    "symbol": symbol,
                    "name": name,
                    "sector": sector,
                    "direction": "LONG",
                    "setup_type": "DTS_ORB_15M",
                    "entry_type": "STOP_BREAKOUT",
                    "trigger_bar_time": orb_bar["time"],
                    "trigger_close_time": _hhmm_add_5m(orb_bar["time"]),
                    "or_high": round(or_high, 2),
                    "or_low": round(or_low, 2),
                    "pct_over_or": round(pct_over, 2),
                    "has_daily_setup": bool(daily_tags),
                    "daily_tags": daily_tags,
                    "weight": float(weights.get("DTS_ORB_15M", 1.0)),
                    "reasons": [
                        f"15m ORB closed above ORH {or_high:.2f} (+{pct_over:.2f}%) at {orb_bar['time']}",
                        f"Stop rule: {exit_plan['stop_rule']} ({exit_plan['stop_loss']:.2f}), 2.0R target",
                    ],
                    **exit_plan,
                })

    # 2. Daily setup triggered by intraday completed bar close
    for dtag in daily_tags:
        if float(weights.get(dtag, 1.0)) <= 0.05:
            continue
        level = max(prev_close, or_high) if dtag in ("DTS_BREAKOUT_20D", "DTS_BULL_FLAG") else or_high
        trig_bar = None
        for b in sess[or_bars:]:
            if b["time"] > cutoff:
                break
            if float(b["close"]) > level:
                trig_bar = b
                break
        if trig_bar is None:
            continue
        entry = float(trig_bar["close"])
        pct_over = (entry - level) / level * 100.0
        if pct_over <= 0.0 or pct_over > 3.0:
            continue
        exit_plan = plan_dts_exit(entry, or_high, or_low, atr_5m, market, dtag, target_r)
        if not exit_plan:
            continue
        cands.append({
            "symbol": symbol,
            "name": name,
            "sector": sector,
            "direction": "LONG",
            "setup_type": dtag,
            "entry_type": "STOP_BREAKOUT",
            "trigger_bar_time": trig_bar["time"],
            "trigger_close_time": _hhmm_add_5m(trig_bar["time"]),
            "or_high": round(or_high, 2),
            "or_low": round(or_low, 2),
            "pct_over_or": round(pct_over, 2),
            "has_daily_setup": True,
            "daily_tags": daily_tags,
            "weight": float(weights.get(dtag, 1.0)),
            "reasons": [
                f"Daily setup {dtag} confirmed by 5m close > {level:.2f} (+{pct_over:.2f}%)",
                f"Stop {exit_plan['stop_loss']:.2f}, 2.0R target {exit_plan['target_1']:.2f}",
            ],
            **exit_plan,
        })

    return cands


def _size_dts_position(
    equity_inr: float,
    market: str,
    entry: float,
    stop: float,
    usdinr: float,
    rules: Dict[str, Any],
    remaining_notional_inr: float,
    remaining_daily_risk_inr: float,
) -> Dict[str, Any]:
    """Size position using DTS ₹50k book + cumulative daily stop-risk cap."""
    dts_rules = rules["dts"]
    m_rules = rules["markets"][market]
    fx = usdinr if market == "US" else 1.0
    risk_ps_local = entry - stop
    if entry <= 0 or risk_ps_local <= 0 or fx <= 0 or remaining_daily_risk_inr < 150.0:
        return {"qty": 0, "risk_inr": 0.0, "notional_inr": 0.0}

    base_risk_inr = min(
        float(dts_rules.get("target_risk_per_trade_inr", 1000.0)),
        equity_inr * (float(dts_rules.get("base_risk_per_trade_pct", 2.0)) / 100.0),
        remaining_daily_risk_inr,
    )
    per_trade_cap_inr = equity_inr * (2.0 if market == "NSE" else 0.30)
    max_notional_inr = max(0.0, min(per_trade_cap_inr, remaining_notional_inr))

    q_risk = (base_risk_inr / fx) / risk_ps_local
    q_cap = (max_notional_inr / fx) / entry
    raw_q = min(q_risk, q_cap)

    if m_rules.get("fractional_shares", False):
        qty = round(raw_q, 4)
        if qty * entry * fx < 1000.0:
            qty = 0.0
    else:
        qty = int(math.floor(raw_q))
        if qty == 0 and entry * fx <= max_notional_inr and risk_ps_local * fx <= base_risk_inr * 1.15:
            qty = 1
        if qty * risk_ps_local * fx < 100.0:
            qty = 0

    notional_inr = round(qty * entry * fx, 2)
    risk_inr = round(qty * risk_ps_local * fx, 2)
    return {
        "qty": qty,
        "risk_inr": risk_inr,
        "notional_inr": notional_inr,
        "currency": m_rules["currency"],
    }


def _render_dts_picks_md(payload: Dict[str, Any]) -> str:
    m = payload["market"]
    curr = "₹" if m == "NSE" else "$"
    tag = "PREVIEW (Non-Ledger)" if payload.get("is_preview") else "LIVE DTS PICKS"
    lines = [
        f"# Day-Trader Skill ({m}) Picks — {payload['date']} ({tag})",
        "",
        f"- **Separate DTS Capital Base:** ₹{payload['equity_base_inr']:,.2f}",
        f"- **Time Machine Gate:** {'Enabled' if payload.get('tm_gate_enabled') else 'Advisory only'} (seed {payload.get('tm_seed', 19)}, {payload.get('tm_replays', 2000)} replays)",
        f"- **Skipped by Time Machine:** {payload.get('skipped_by_tm', 0)} | **Skipped by News Hazard:** {payload.get('skipped_by_news', 0)}",
        "",
    ]
    picks = payload.get("picks", [])
    if not picks:
        lines.append("> No Day-Trader Skill setups cleared the 15m close + Time Machine + News gates.")
        return "\n".join(lines) + "\n"
    lines += [
        "| # | Symbol | Setup | Entry | Stop | Target (2R) | Qty | Risk (₹) | TM Avg R | TM Verdict | News |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for i, p in enumerate(picks, 1):
        tm_r = f"{p['tm_avg_r']:+.3f}R" if p.get("tm_avg_r") is not None else "N/A"
        lines.append(
            f"| {i} | `{p['symbol']}` | `{p['setup_type']}` | {curr}{p['entry_price']:.2f} "
            f"| {curr}{p['stop_loss']:.2f} | {curr}{p['target_1']:.2f} | {p['qty']} "
            f"| ₹{p['risk_inr']:.0f} | {tm_r} | {p.get('tm_verdict', 'N/A')} | {p.get('news_hazard', 'CLEAR')} |"
        )
    return "\n".join(lines) + "\n"


def _existing_dts_risk_today(date_str: str, market: str) -> Tuple[float, set]:
    p = ROOT / "data" / "picks" / f"{date_str}_DTS_{market}.json"
    if not p.exists():
        return 0.0, set()
    d = _load_json(p, {})
    picks = d.get("picks", [])
    return sum(float(x.get("risk_inr", 0.0)) for x in picks), {x.get("symbol") for x in picks}


def scan_dts(
    market: str,
    target_date: Optional[str] = None,
    preview: bool = False,
    slice_to_time: Optional[str] = None,
    client: Optional[YahooClient] = None,
    save_files: bool = True,
    force_overwrite: bool = False,
) -> Dict[str, Any]:
    """Scan a market using the separate ₹50,000 Day-Trader Skill pipeline."""
    rules = _load_json(ROOT / "config" / "rules.json")
    dts_rules = rules["dts"]
    m_rules = rules["markets"][market]
    holidays = _load_json(ROOT / "config" / "holidays.json")
    ledger = _load_json(ROOT / "data" / "ledger_dts.json")
    lessons = _load_json(ROOT / "playbook" / "lessons_dts.json")
    universe = _load_json(ROOT / "config" / f"universe_{market.lower()}.json")

    now_dt = market_now(market)
    check_date = target_date or now_dt.strftime("%Y-%m-%d")

    if not preview and save_files and not force_overwrite:
        ex_path = ROOT / "data" / "picks" / f"{check_date}_DTS_{market}.json"
        if ex_path.exists():
            ex = _load_json(ex_path)
            ex["already_exists"] = True
            return ex

    if not preview and not target_date:
        closed, reason = is_market_holiday_or_weekend(check_date, market, holidays)
        if closed:
            return {"market": market, "date": check_date, "skipped": True, "reason": reason, "picks": []}

    client = client or YahooClient(min_delay=0.06)
    usdinr, _live = client.fetch_usdinr(float(rules.get("fallback_usdinr", 84.5)))
    or_bars = _or_bars_count(rules)
    target_r = float(dts_rules.get("target_r_multiple", 2.0))
    tm_replays = int(dts_rules.get("timemachine_replays", 2000))
    tm_seed = int(dts_rules.get("timemachine_seed", 19))
    use_tm_gate = bool(lessons.get("use_timemachine_gate", True))
    weights = lessons.get("setup_weights") or {}

    daily_map: Dict[str, List[Dict[str, Any]]] = {}
    intra_map: Dict[str, List[Dict[str, Any]]] = {}
    date_counts: Dict[str, int] = {}

    for item in universe["tickers"]:
        sym = item["symbol"]
        d_bars, _ = client.fetch_chart(sym, interval="1d", range_str="3mo", market=market)
        i_bars, _ = client.fetch_chart(sym, interval="5m", range_str="5d", market=market)
        if d_bars:
            daily_map[sym] = d_bars
        if i_bars:
            intra_map[sym] = i_bars
            for d in {b["date"] for b in i_bars}:
                date_counts[d] = date_counts.get(d, 0) + 1

    if target_date:
        eff_date = target_date
    elif preview:
        cands_d = [d for d, cnt in date_counts.items() if d <= check_date and cnt >= 5]
        eff_date = max(cands_d) if cands_d else check_date
    else:
        eff_date = check_date

    active = [s for s, bars in intra_map.items() if any(b["date"] == eff_date for b in bars)]
    if len(active) < 5:
        return {"market": market, "date": eff_date, "skipped": True, "reason": f"Insufficient intraday data on {eff_date}", "picks": []}

    raw_candidates: List[Dict[str, Any]] = []
    now_ts = dt.datetime.now(dt.timezone.utc).timestamp() if (not preview and target_date is None) else None
    for item in universe["tickers"]:
        sym = item["symbol"]
        if sym not in active:
            continue
        found = detect_dts_candidates(
            symbol=sym,
            name=item["name"],
            sector=item["sector"],
            market=market,
            daily_bars=daily_map.get(sym, []),
            intraday_bars=intra_map.get(sym, []),
            target_date=eff_date,
            or_bars=or_bars,
            target_r=target_r,
            slice_to_time=slice_to_time,
            now_ts_utc=now_ts,
            setup_weights=weights,
        )
        if found:
            # Prefer highest-priority candidate per symbol (daily+ORB combo first)
            found.sort(key=lambda c: (1 if c["has_daily_setup"] else 0, c["setup_type"] != "DTS_ORB_15M", -c["pct_over_or"]), reverse=True)
            raw_candidates.append(found[0])

    # Pre-rank before fetching expensive 60d 5m charts (top 8 only, polite to Yahoo)
    raw_candidates.sort(key=lambda c: (1 if c["has_daily_setup"] else 0, -abs(c["pct_over_or"] - 0.5)), reverse=True)
    shortlist = raw_candidates[:8]

    skipped_tm = 0
    skipped_news = 0
    verified: List[Dict[str, Any]] = []

    for cand in shortlist:
        sym = cand["symbol"]
        # Fetch 60d 5m for Time Machine odds verification
        bars_60d, _ = client.fetch_chart(sym, interval="5m", range_str="60d", market=market)
        tm = run_time_machine(
            bars_5m=bars_60d,
            market=market,
            plan_date=eff_date,
            entry_hhmm=cand["trigger_close_time"],
            entry=cand["entry_price"],
            stop=cand["stop_loss"],
            target=cand["target_1"],
            side="LONG",
            or_minutes=int(dts_rules.get("or_minutes", 15)),
            stop_rule=cand["stop_rule"],
            replays=tm_replays,
            seed=tm_seed,
            window=2,
            flat_by=cand["flat_by"],
            run_history_orb=(cand["setup_type"] == "DTS_ORB_15M"),
        )
        if tm.get("ok"):
            mc = tm["mc"]
            hist = tm["history"]
            cand["tm_avg_r"] = mc["avg_r"]
            cand["tm_p_target"] = mc["p_target"]
            cand["tm_p_stop"] = mc["p_stop"]
            cand["tm_p_green"] = mc["p_green"]
            cand["tm_verdict"] = mc["verdict"]
            cand["tm_hist_avg_r"] = hist.get("avg_r")
            cand["tm_pool_sessions"] = tm["pool_sessions"]
            if use_tm_gate:
                strongly_bad = mc["verdict"].startswith("Strongly toward the stop")
                both_neg = mc["avg_r"] < -0.05 and (hist.get("avg_r") is not None and hist["avg_r"] < -0.10)
                if strongly_bad or both_neg:
                    skipped_tm += 1
                    continue
        else:
            cand["tm_avg_r"] = None
            cand["tm_verdict"] = tm.get("reason", "Insufficient 60d history")

        # Free Yahoo headline hazard check
        headlines = client.fetch_news(sym, count=4)
        news_eval = analyze_headlines(headlines)
        cand["catalyst_headlines"] = headlines
        cand["news_tags"] = news_eval["tags"]
        cand["news_hazard"] = news_eval["hazard_level"]
        cand["news_reasons"] = news_eval["hazard_reasons"]
        if news_eval["hazard_level"] == "BLOCK":
            skipped_news += 1
            continue

        tm_boost = (cand["tm_avg_r"] * 100.0) if cand.get("tm_avg_r") is not None else 0.0
        daily_boost = 10.0 if cand["has_daily_setup"] else 0.0
        cand["rank_score"] = round((tm_boost + cand["pct_over_or"] + daily_boost) * cand["weight"], 2)
        verified.append(cand)

    verified.sort(key=lambda c: c["rank_score"], reverse=True)

    equity_inr = float(ledger.get("current_equity_inr", dts_rules.get("starting_capital_inr", 50000.0)))
    daily_risk_cap = equity_inr * (float(dts_rules.get("daily_max_loss_pct", 5.0)) / 100.0)
    max_picks = int(dts_rules.get("max_picks_per_market", 3))
    remaining_notional = equity_inr * (4.5 if market == "NSE" else 0.90)
    used_risk_today = 0.0
    used_syms: set = set()
    if not preview:
        used_risk_today, used_syms = _existing_dts_risk_today(eff_date, market)
    remaining_risk = max(0.0, daily_risk_cap - used_risk_today)

    now_hhmm = now_dt.strftime("%H:%M")
    selected: List[Dict[str, Any]] = []
    for c in verified:
        if len(selected) >= max_picks:
            break
        if c["symbol"] in used_syms:
            continue
        sizing = _size_dts_position(
            equity_inr=equity_inr,
            market=market,
            entry=c["entry_price"],
            stop=c["stop_loss"],
            usdinr=usdinr,
            rules=rules,
            remaining_notional_inr=remaining_notional,
            remaining_daily_risk_inr=remaining_risk,
        )
        if sizing["qty"] <= 0:
            continue
        remaining_notional -= sizing["notional_inr"]
        remaining_risk -= sizing["risk_inr"]
        used_syms.add(c["symbol"])

        fill_start = max(c["trigger_close_time"], now_hhmm) if (not preview and target_date is None) else c["trigger_close_time"]
        pick = dict(c)
        pick.update(sizing)
        pick["pick_id"] = f"{eff_date}_DTS_{market}_{c['symbol'].replace('.NS', '')}_{len(selected) + 1}"
        pick["date"] = eff_date
        pick["market"] = market
        pick["book"] = "DTS"
        pick["usdinr"] = round(usdinr, 4)
        pick["fill_start_time"] = fill_start
        selected.append(pick)

    payload = {
        "book": "DTS",
        "market": market,
        "date": eff_date,
        "is_preview": preview,
        "skipped": False,
        "generated_at": now_dt.isoformat(timespec="seconds"),
        "timezone": m_rules["timezone"],
        "entry_cutoff": _entry_cutoff_time(market),
        "square_off": _flat_by_time(market),
        "equity_base_inr": round(equity_inr, 2),
        "usdinr": round(usdinr, 4),
        "tm_gate_enabled": use_tm_gate,
        "tm_replays": tm_replays,
        "tm_seed": tm_seed,
        "candidates_found": len(raw_candidates),
        "skipped_by_tm": skipped_tm,
        "skipped_by_news": skipped_news,
        "picks": selected,
    }

    if save_files:
        if preview:
            _save_json(ROOT / "data" / "picks" / f"preview_DTS_{market}.json", payload)
            (ROOT / "reports" / f"preview_DTS_{market}_picks.md").write_text(_render_dts_picks_md(payload), encoding="utf-8")
        else:
            _save_json(ROOT / "data" / "picks" / f"{eff_date}_DTS_{market}.json", payload)
            (ROOT / "reports" / f"{eff_date}_DTS_{market}_picks.md").write_text(_render_dts_picks_md(payload), encoding="utf-8")

    return payload


def _replay_dts_picks(
    payload: Dict[str, Any],
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    rules: Dict[str, Any],
    finalize_eod: bool = True,
) -> List[Dict[str, Any]]:
    """Chronological 1m/5m replay of DTS single-target 2.0R bracket orders."""
    market = payload["market"]
    fx = float(payload.get("usdinr") or rules.get("fallback_usdinr", 84.5)) if market == "US" else 1.0
    cutoff = payload["entry_cutoff"]
    sq_off = payload["square_off"]
    daily_max_loss = float(payload["equity_base_inr"]) * (float(rules["dts"].get("daily_max_loss_pct", 5.0)) / 100.0)

    states: Dict[str, Dict[str, Any]] = {}
    timeline: List[Tuple[int, str, str, Dict[str, Any]]] = []
    for p in payload.get("picks", []):
        sym = p["symbol"]
        pid = p["pick_id"]
        fill_start = p.get("fill_start_time") or p.get("trigger_close_time") or "09:30"
        states[pid] = {
            "pick": p,
            "state": "PENDING",
            "entry_fill": None,
            "entry_time": "",
            "exit_fill": None,
            "exit_time": "",
            "exit_reason": "",
            "gross_local": 0.0,
            "charges_local": 0.0,
            "slippage_local": 0.0,
            "net_local": 0.0,
            "current_price": float(p["entry_price"]),
        }
        for b in bars_by_sym.get(sym, []):
            if b["date"] == payload["date"] and b["time"] >= fill_start:
                timeline.append((b["ts"], b["time"], pid, b))

    timeline.sort(key=lambda x: (x[0], x[2]))
    realized_net_inr = 0.0
    cb_hit = False

    def _close(st: Dict[str, Any], exit_px: float, b_time: str, reason: str) -> None:
        nonlocal realized_net_inr, cb_hit
        p = st["pick"]
        res = calculate_leg_pnl_and_charges(market, "LONG", st["entry_fill"], exit_px, float(p["qty"]), rules)
        st["gross_local"] = res["gross_pnl_local"]
        st["charges_local"] = res["charges_local"]
        st["slippage_local"] = res["slippage_local"]
        st["net_local"] = res["net_pnl_local"]
        st["state"] = "CLOSED"
        st["exit_fill"] = round(exit_px, 4)
        st["exit_time"] = b_time
        st["exit_reason"] = reason
        realized_net_inr += res["net_pnl_local"] * fx
        if realized_net_inr <= -daily_max_loss:
            cb_hit = True

    for _ts, b_time, pid, bar in timeline:
        st = states[pid]
        p = st["pick"]
        st["current_price"] = float(bar["close"])
        if st["state"] == "CLOSED":
            continue
        if st["state"] == "PENDING":
            if b_time > cutoff:
                continue
            if cb_hit:
                st["state"] = "CLOSED"
                st["exit_reason"] = "CIRCUIT_BREAKER_SKIP"
                continue
            # Stop/market trigger at planned entry price (next bar after completed trigger bar)
            target_e = float(p["entry_price"])
            if float(bar["high"]) >= target_e:
                st["entry_fill"] = round(max(float(bar["open"]), target_e), 4)
                st["entry_time"] = b_time
                st["state"] = "OPEN"
            continue

        if finalize_eod and b_time >= sq_off:
            _close(st, float(bar["close"]), b_time, "SQUARE_OFF")
            continue

        sl = float(p["stop_loss"])
        tp = float(p["target_1"])
        # Conservative tie-break: stop checked BEFORE target
        if float(bar["low"]) <= sl:
            _close(st, sl, b_time, "SL_HIT")
        elif float(bar["high"]) >= tp:
            _close(st, tp, b_time, "T2_HIT_SINGLE")

    out: List[Dict[str, Any]] = []
    for p in payload.get("picks", []):
        st = states[p["pick_id"]]
        if finalize_eod and st["state"] == "OPEN":
            _close(st, st["current_price"], sq_off, "EOD_CLOSE")

        if st["entry_fill"] is None:
            status = "CIRCUIT_BREAKER_SKIP" if st["exit_reason"] == "CIRCUIT_BREAKER_SKIP" else "NO_FILL"
            out.append({
                "pick_id": p["pick_id"],
                "date": p["date"],
                "market": market,
                "symbol": p["symbol"],
                "name": p["name"],
                "direction": "LONG",
                "setup_type": p["setup_type"],
                "currency": p["currency"],
                "qty": p["qty"],
                "status": status,
                "live_status": "PENDING" if (not finalize_eod and status == "NO_FILL") else status,
                "current_price": round(st["current_price"], 2),
                "entry_time": "",
                "entry_fill": None,
                "stop_loss": p["stop_loss"],
                "target_1": p["target_1"],
                "target_2": p["target_2"],
                "exit_time": "",
                "exit_fill": None,
                "exit_reason": status,
                "gross_pnl_inr": 0.0,
                "charges_inr": 0.0,
                "slippage_inr": 0.0,
                "net_pnl_inr": 0.0,
                "unrealized_pnl_inr": 0.0,
                "risk_inr": p["risk_inr"],
                "r_multiple_net": 0.0,
                "tm_avg_r": p.get("tm_avg_r"),
                "tm_verdict": p.get("tm_verdict", ""),
                "news_hazard": p.get("news_hazard", "CLEAR"),
                "notes": "Entry trigger not hit before cutoff",
            })
            continue

        gross_inr = round(st["gross_local"] * fx, 2)
        charges_inr = round(st["charges_local"] * fx, 2)
        slip_inr = round(st["slippage_local"] * fx, 2)
        net_inr = round(st["net_local"] * fx, 2)
        unreal = 0.0
        if not finalize_eod and st["state"] == "OPEN":
            unreal = round((st["current_price"] - st["entry_fill"]) * float(p["qty"]) * fx, 2)
        risk = float(p["risk_inr"])
        r_mult = round(net_inr / risk, 2) if (finalize_eod and risk > 0) else 0.0

        if finalize_eod:
            status = "WIN" if net_inr > 1.0 else ("LOSS" if net_inr < -1.0 else "BREAKEVEN")
            live_status = status
        else:
            status = "OPEN" if st["state"] == "OPEN" else ("WIN" if net_inr > 1.0 else "LOSS")
            live_status = "OPEN" if st["state"] == "OPEN" else ("CLOSED_T2" if "T2" in st["exit_reason"] else "CLOSED_SL")

        out.append({
            "pick_id": p["pick_id"],
            "date": p["date"],
            "market": market,
            "symbol": p["symbol"],
            "name": p["name"],
            "direction": "LONG",
            "setup_type": p["setup_type"],
            "currency": p["currency"],
            "qty": p["qty"],
            "status": status,
            "live_status": live_status,
            "current_price": round(st["current_price"], 2),
            "entry_time": st["entry_time"],
            "entry_fill": st["entry_fill"],
            "stop_loss": p["stop_loss"],
            "target_1": p["target_1"],
            "target_2": p["target_2"],
            "exit_time": st["exit_time"],
            "exit_fill": st["exit_fill"],
            "exit_reason": st["exit_reason"],
            "gross_pnl_inr": gross_inr,
            "charges_inr": charges_inr,
            "slippage_inr": slip_inr,
            "net_pnl_inr": net_inr if finalize_eod else round(net_inr + unreal, 2),
            "unrealized_pnl_inr": unreal,
            "risk_inr": risk,
            "r_multiple_net": r_mult,
            "tm_avg_r": p.get("tm_avg_r"),
            "tm_verdict": p.get("tm_verdict", ""),
            "news_hazard": p.get("news_hazard", "CLEAR"),
            "notes": f"DTS 2R bracket ({st['exit_reason'] or 'OPEN'})",
        })
    return out


def _recompute_dts_stats(ledger: Dict[str, Any]) -> None:
    start_eq = float(ledger.get("starting_capital_inr", 50000.0))
    trades = ledger.get("trades", [])
    filled = [t for t in trades if t["status"] in ("WIN", "LOSS", "BREAKEVEN")]
    wins = [t for t in filled if t["status"] == "WIN"]
    losses = [t for t in filled if t["status"] == "LOSS"]
    bes = [t for t in filled if t["status"] == "BREAKEVEN"]
    gross = sum(float(t["gross_pnl_inr"]) for t in filled)
    net = sum(float(t["net_pnl_inr"]) for t in filled)
    win_sum = sum(float(t["net_pnl_inr"]) for t in wins)
    loss_abs = abs(sum(float(t["net_pnl_inr"]) for t in losses))
    ledger["stats"] = {
        "trades": len(filled),
        "no_fills": len(trades) - len(filled),
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": len(bes),
        "win_rate_pct": round(len(wins) / len(filled) * 100.0, 1) if filled else 0.0,
        "gross_pnl_inr": round(gross, 2),
        "net_pnl_inr": round(net, 2),
        "charges_inr": round(gross - net, 2),
        "avg_r": round(sum(float(t["r_multiple_net"]) for t in filled) / len(filled), 2) if filled else 0.0,
        "profit_factor": round(win_sum / loss_abs, 2) if loss_abs > 0 else (9.99 if win_sum > 0 else 0.0),
    }

    m_stats: Dict[str, Any] = {}
    for mkt in ("NSE", "US"):
        mt = [t for t in trades if t.get("market") == mkt]
        mf = [t for t in mt if t["status"] in ("WIN", "LOSS", "BREAKEVEN")]
        mw = [t for t in mf if t["status"] == "WIN"]
        ml = [t for t in mf if t["status"] == "LOSS"]
        mbe = [t for t in mf if t["status"] == "BREAKEVEN"]
        mg = sum(float(t["gross_pnl_inr"]) for t in mf)
        mn = sum(float(t["net_pnl_inr"]) for t in mf)
        mws = sum(float(t["net_pnl_inr"]) for t in mw)
        mla = abs(sum(float(t["net_pnl_inr"]) for t in ml))
        m_stats[mkt] = {
            "trades": len(mf),
            "no_fills": len(mt) - len(mf),
            "wins": len(mw),
            "losses": len(ml),
            "breakeven": len(mbe),
            "win_rate_pct": round(len(mw) / len(mf) * 100.0, 1) if mf else 0.0,
            "gross_pnl_inr": round(mg, 2),
            "net_pnl_inr": round(mn, 2),
            "charges_inr": round(mg - mn, 2),
            "avg_r": round(sum(float(t["r_multiple_net"]) for t in mf) / len(mf), 2) if mf else 0.0,
            "profit_factor": round(mws / mla, 2) if mla > 0 else (9.99 if mws > 0 else 0.0),
        }
    ledger["market_stats"] = m_stats

    by_setup: Dict[str, List[Dict[str, Any]]] = {}
    for t in filled:
        by_setup.setdefault(t["setup_type"], []).append(t)
    s_stats = {}
    for k, items in by_setup.items():
        w = [x for x in items if x["status"] == "WIN"]
        s_stats[k] = {
            "trades": len(items),
            "win_rate_pct": round(len(w) / len(items) * 100.0, 1),
            "net_pnl_inr": round(sum(float(x["net_pnl_inr"]) for x in items), 2),
            "avg_r": round(sum(float(x["r_multiple_net"]) for x in items) / len(items), 2),
        }
    ledger["setup_stats"] = s_stats

    by_date: Dict[str, Dict[str, float]] = {}
    for t in filled:
        d = t["date"]
        by_date.setdefault(d, {"gross": 0.0, "net": 0.0, "count": 0})
        by_date[d]["gross"] += float(t["gross_pnl_inr"])
        by_date[d]["net"] += float(t["net_pnl_inr"])
        by_date[d]["count"] += 1

    eq = start_eq
    geq = start_eq
    peak = start_eq
    max_dd = 0.0
    max_dd_pct = 0.0
    curve = []
    for d in sorted(by_date.keys()):
        eq += by_date[d]["net"]
        geq += by_date[d]["gross"]
        peak = max(peak, eq)
        dd = peak - eq
        ddp = (dd / peak * 100.0) if peak > 0 else 0.0
        max_dd = max(max_dd, dd)
        max_dd_pct = max(max_dd_pct, ddp)
        curve.append({
            "date": d,
            "daily_net_inr": round(by_date[d]["net"], 2),
            "daily_gross_inr": round(by_date[d]["gross"], 2),
            "equity_inr": round(eq, 2),
            "gross_equity_inr": round(geq, 2),
            "trades": int(by_date[d]["count"]),
        })
    ledger["current_equity_inr"] = round(eq, 2)
    ledger["current_gross_equity_inr"] = round(geq, 2)
    ledger["peak_equity_inr"] = round(peak, 2)
    ledger["max_drawdown_inr"] = round(max_dd, 2)
    ledger["max_drawdown_pct"] = round(max_dd_pct, 2)
    ledger["daily_equity"] = curve


def monitor_dts(market: str, client: Optional[YahooClient] = None) -> Dict[str, Any]:
    """Monitor today's DTS picks and run/replenish completed-bar 15m ORB scans."""
    rules = _load_json(ROOT / "config" / "rules.json")
    holidays = _load_json(ROOT / "config" / "holidays.json")
    now_dt = market_now(market)
    today_str = now_dt.strftime("%Y-%m-%d")
    now_hhmm = now_dt.strftime("%H:%M")
    now_hm = (now_dt.hour, now_dt.minute)

    closed, reason = is_market_holiday_or_weekend(today_str, market, holidays)
    if closed:
        return {"market": market, "date": today_str, "skipped": True, "reason": reason}

    if market == "NSE":
        in_hours = (9, 35) <= now_hm <= (15, 25)
        can_scan = now_hm < (13, 30)
    else:
        in_hours = (9, 50) <= now_hm <= (15, 55)
        can_scan = now_hm < (14, 0)

    if not in_hours:
        return {"market": market, "date": today_str, "skipped": True, "reason": f"Outside DTS window ({now_hhmm})"}

    client = client or YahooClient(min_delay=0.06)
    picks_path = ROOT / "data" / "picks" / f"{today_str}_DTS_{market}.json"

    if not picks_path.exists():
        if can_scan:
            s_res = scan_dts(market, preview=False, slice_to_time=None, client=client, save_files=True)
            if s_res.get("skipped"):
                return {"market": market, "date": today_str, "skipped": True, "reason": s_res.get("reason")}
        else:
            return {"market": market, "date": today_str, "skipped": True, "reason": "No DTS picks file and past scan window"}

    payload = _load_json(picks_path)
    if payload.get("skipped"):
        return {"market": market, "date": today_str, "skipped": True, "reason": payload.get("reason", "Skipped")}

    bars_by_sym: Dict[str, List[Dict[str, Any]]] = {}
    for p in payload.get("picks", []):
        sym = p["symbol"]
        b1m, _ = client.fetch_chart(sym, interval="1m", range_str="1d", market=market)
        d1m = [b for b in b1m if b["date"] == today_str]
        if len(d1m) >= 5:
            bars_by_sym[sym] = d1m
        else:
            b5m, _ = client.fetch_chart(sym, interval="5m", range_str="5d", market=market)
            bars_by_sym[sym] = [b for b in b5m if b["date"] == today_str]

    live_picks = _replay_dts_picks(payload, bars_by_sym, rules, finalize_eod=False)
    total_pnl = round(sum(float(x.get("net_pnl_inr", 0.0)) for x in live_picks), 2)
    snapshot = {
        "book": "DTS",
        "market": market,
        "date": today_str,
        "updated_at": now_dt.isoformat(timespec="seconds"),
        "updated_hhmm": now_hhmm,
        "total_pnl_inr": total_pnl,
        "picks": live_picks,
    }
    _save_json(ROOT / "data" / f"live_status_DTS_{market}.json", snapshot)
    return snapshot


def audit_dts(
    market: str,
    target_date: Optional[str] = None,
    dry_run: bool = False,
    picks_override: Optional[Dict[str, Any]] = None,
    client: Optional[YahooClient] = None,
) -> Dict[str, Any]:
    """Chronological 1m/5m replay audit for the separate ₹50,000 DTS book."""
    rules = _load_json(ROOT / "config" / "rules.json")
    ledger = _load_json(ROOT / "data" / "ledger_dts.json")

    if picks_override is not None:
        payload = picks_override
        eff_date = payload["date"]
    else:
        eff_date = target_date or market_now(market).strftime("%Y-%m-%d")
        picks_path = ROOT / "data" / "picks" / f"{eff_date}_DTS_{market}.json"
        if not picks_path.exists():
            return {"market": market, "date": eff_date, "skipped": True, "reason": f"No DTS picks for {eff_date}"}
        payload = _load_json(picks_path)

    if payload.get("skipped") or not payload.get("picks"):
        return {"market": market, "date": eff_date, "skipped": True, "reason": "No active DTS picks"}

    client = client or YahooClient(min_delay=0.06)
    interval_used = "5m"
    bars_by_sym: Dict[str, List[Dict[str, Any]]] = {}
    for p in payload["picks"]:
        sym = p["symbol"]
        b1m, _ = client.fetch_chart(sym, interval="1m", range_str="5d", market=market)
        d1m = [b for b in b1m if b["date"] == eff_date]
        if len(d1m) >= 30:
            bars_by_sym[sym] = d1m
            interval_used = "1m"
        else:
            b5m, _ = client.fetch_chart(sym, interval="5m", range_str="1mo", market=market)
            bars_by_sym[sym] = [b for b in b5m if b["date"] == eff_date]

    results = _replay_dts_picks(payload, bars_by_sym, rules, finalize_eod=True)
    filled = [r for r in results if r["status"] in ("WIN", "LOSS", "BREAKEVEN")]
    gross = round(sum(float(r["gross_pnl_inr"]) for r in filled), 2)
    net = round(sum(float(r["net_pnl_inr"]) for r in filled), 2)
    wins = sum(1 for r in filled if r["status"] == "WIN")
    losses = sum(1 for r in filled if r["status"] == "LOSS")
    eq_after = float(ledger.get("current_equity_inr", 50000.0))

    if not dry_run:
        seen = set(ledger.get("audited_pick_ids", []))
        for r in results:
            if r["pick_id"] in seen:
                continue
            ledger["trades"].append(r)
            seen.add(r["pick_id"])
        ledger["audited_pick_ids"] = sorted(seen)
        ledger["last_updated"] = market_now(market).isoformat(timespec="seconds")
        _recompute_dts_stats(ledger)
        eq_after = float(ledger["current_equity_inr"])
        _save_json(ROOT / "data" / "ledger_dts.json", ledger)
        with (ROOT / "data" / "trades_dts.csv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=DTS_CSV_FIELDS)
            w.writeheader()
            for t in ledger["trades"]:
                w.writerow({k: t.get(k, "") for k in DTS_CSV_FIELDS})

    audit_payload = {
        "book": "DTS",
        "market": market,
        "date": eff_date,
        "dry_run": dry_run,
        "skipped": False,
        "candle_interval": interval_used,
        "filled_count": len(filled),
        "no_fill_count": len(results) - len(filled),
        "wins": wins,
        "losses": losses,
        "session_gross_pnl_inr": gross,
        "session_charges_inr": round(gross - net, 2),
        "session_net_pnl_inr": net,
        "equity_after_inr": round(eq_after + (net if dry_run else 0.0), 2),
        "results": results,
    }
    if not dry_run:
        _save_json(ROOT / "data" / "audits" / f"{eff_date}_DTS_{market}.json", audit_payload)
        lines = [
            f"# Day-Trader Skill ({market}) Audit — {eff_date}",
            "",
            f"- **Interval:** `{interval_used}` | **Filled:** {len(filled)} ({wins}W/{losses}L) | **Net P&L:** ₹{net:+,.2f} | **Equity:** ₹{eq_after:,.2f}",
            "",
            "| Symbol | Setup | Status | Entry | Exit | Net (₹) | R | TM Verdict |",
            "|---|---|---|---:|---:|---:|---:|---|",
        ]
        curr = "₹" if market == "NSE" else "$"
        for r in results:
            ef = f"{curr}{r['entry_fill']:.2f}" if r["entry_fill"] is not None else "N/A"
            xf = f"{curr}{r['exit_fill']:.2f}" if r["exit_fill"] is not None else "N/A"
            lines.append(
                f"| `{r['symbol']}` | `{r['setup_type']}` | **{r['status']}** | {ef} | {xf} "
                f"| ₹{r['net_pnl_inr']:+.2f} | {r['r_multiple_net']:+.2f}R | {r.get('tm_verdict', '')} |"
            )
        (ROOT / "reports" / f"{eff_date}_DTS_{market}_audit.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    return audit_payload
