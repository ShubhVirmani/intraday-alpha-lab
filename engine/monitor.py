"""Mid-session 30-minute market-hours monitor and adaptive replenishment engine.

Evaluates live open/pending/closed states on today's picks, cancels stale or
regime-fighting unfilled orders, optionally replenishes open slots aligned
with current breadth (zero retroactive fills via fill_start_time = now), and
saves data/live_status_<MARKET>.json for the dashboard.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from engine.auditor import _check_entry_fill, _split_qty
from engine.fundamentals import evaluate_fundamentals
from engine.market_data import (
    YahooClient,
    compute_market_breadth,
    is_market_holiday_or_weekend,
    market_now,
)
from engine.news_filter import analyze_headlines
from engine.risk_manager import calculate_leg_pnl_and_charges, calculate_position_size
from engine.scanner import _render_picks_markdown, load_json, save_json, scan_market
from engine.smc_technicals import detect_best_setup

ROOT = Path(__file__).resolve().parent.parent


def _evaluate_pick_live(
    pick: Dict[str, Any],
    day_bars: List[Dict[str, Any]],
    payload_fill_start: str,
    rules: Dict[str, Any],
    market: str,
    fx: float,
) -> Dict[str, Any]:
    """Replay a single pick up to the latest candle without EOD square-off."""
    m_rules = rules["markets"][market]
    fractional = bool(m_rules.get("fractional_shares", False))
    single_full = bool(rules["exit_rule"].get("single_share_full_t2", True))
    entry_cutoff = m_rules["entry_cutoff"]
    fill_start = pick.get("fill_start_time") or payload_fill_start
    cancelled_at = pick.get("cancelled_at")

    qty_open = float(pick["qty"])
    active_sl = float(pick["stop_loss"])
    t1 = float(pick["target_1"])
    t2 = float(pick["target_2"])
    direction = pick["direction"]

    entry_fill: Optional[float] = None
    entry_time = ""
    t1_hit = False
    t1_time = ""
    exit_fill: Optional[float] = None
    exit_time = ""
    exit_reason = ""
    realized_local = 0.0
    pending_be_next_bar = False
    moved_to_t1_without_fill = False
    state = "PENDING"

    current_price = day_bars[-1]["close"] if day_bars else float(pick["entry_price"])

    for bar in day_bars:
        b_time = bar["time"]
        if b_time <= fill_start:
            continue

        if state == "PENDING":
            if (direction == "LONG" and bar["high"] >= t1) or (direction == "SHORT" and bar["low"] <= t1):
                moved_to_t1_without_fill = True
            if cancelled_at and b_time >= cancelled_at:
                state = "CANCELLED"
                exit_reason = f"CANCELLED_{pick.get('cancel_reason') or 'MANUAL'}"
                break
            if b_time > entry_cutoff:
                state = "EXPIRED"
                exit_reason = "PAST_ENTRY_CUTOFF"
                break
            fill = _check_entry_fill(pick, bar)
            if fill is not None:
                state = "OPEN"
                entry_fill = round(fill, 4)
                entry_time = b_time
            continue

        if state == "CLOSED":
            break

        if pending_be_next_bar:
            active_sl = entry_fill
            pending_be_next_bar = False

        h, l = bar["high"], bar["low"]
        sl_touched = (l <= active_sl) if direction == "LONG" else (h >= active_sl)
        t1_touched = (h >= t1) if direction == "LONG" else (l <= t1)
        t2_touched = (h >= t2) if direction == "LONG" else (l <= t2)

        if sl_touched and not t1_hit:
            res = calculate_leg_pnl_and_charges(market, direction, entry_fill, active_sl, qty_open, rules)
            realized_local += res["net_pnl_local"]
            qty_open = 0.0
            state = "CLOSED"
            exit_fill = round(active_sl, 4)
            exit_time = b_time
            exit_reason = "SL_HIT"
            continue

        if t1_hit:
            if sl_touched:
                res = calculate_leg_pnl_and_charges(market, direction, entry_fill, active_sl, qty_open, rules)
                realized_local += res["net_pnl_local"]
                qty_open = 0.0
                state = "CLOSED"
                exit_fill = round(active_sl, 4)
                exit_time = b_time
                exit_reason = "BE_STOP_AFTER_T1"
            elif t2_touched:
                res = calculate_leg_pnl_and_charges(market, direction, entry_fill, t2, qty_open, rules)
                realized_local += res["net_pnl_local"]
                qty_open = 0.0
                state = "CLOSED"
                exit_fill = round(t2, 4)
                exit_time = b_time
                exit_reason = "T1_AND_T2_HIT"
            continue

        if t1_touched:
            q1, q2 = _split_qty(float(pick["qty"]), fractional, single_full)
            if q1 > 0:
                t1_hit = True
                t1_time = b_time
                res = calculate_leg_pnl_and_charges(market, direction, entry_fill, t1, q1, rules)
                realized_local += res["net_pnl_local"]
                qty_open = round(max(0.0, qty_open - q1), 4)
                if q2 <= 0 or qty_open <= 0:
                    state = "CLOSED"
                    exit_fill = round(t1, 4)
                    exit_time = b_time
                    exit_reason = "T1_FULL"
                else:
                    pending_be_next_bar = True
            elif t2_touched:
                res = calculate_leg_pnl_and_charges(market, direction, entry_fill, t2, qty_open, rules)
                realized_local += res["net_pnl_local"]
                qty_open = 0.0
                state = "CLOSED"
                exit_fill = round(t2, 4)
                exit_time = b_time
                exit_reason = "T2_HIT_SINGLE"

    if state == "PENDING" and cancelled_at:
        state = "CANCELLED"
        exit_reason = f"CANCELLED_{pick.get('cancel_reason') or 'MANUAL'}"

    unrealized_local = 0.0
    if state == "OPEN" and entry_fill is not None and qty_open > 0:
        if direction == "LONG":
            unrealized_local = (current_price - entry_fill) * qty_open
        else:
            unrealized_local = (entry_fill - current_price) * qty_open

    if state == "OPEN" and t1_hit:
        live_status = "T1_HIT_RUNNING"
    elif state == "CLOSED":
        if exit_reason in ("T1_AND_T2_HIT", "T2_HIT_SINGLE", "T1_FULL"):
            live_status = "CLOSED_T2"
        elif exit_reason == "BE_STOP_AFTER_T1":
            live_status = "CLOSED_BE"
        else:
            live_status = "CLOSED_SL"
    elif state == "CANCELLED":
        live_status = f"CANCELLED_{pick.get('cancel_reason') or 'STALE'}"
    else:
        live_status = state

    return {
        "pick_id": pick["pick_id"],
        "symbol": pick["symbol"],
        "direction": direction,
        "setup_type": pick["setup_type"],
        "currency": pick["currency"],
        "current_price": round(float(current_price), 2),
        "entry_price": pick["entry_price"],
        "stop_loss": pick["stop_loss"],
        "active_sl": round(float(active_sl), 2),
        "target_1": pick["target_1"],
        "target_2": pick["target_2"],
        "qty": pick["qty"],
        "qty_open": round(qty_open, 4),
        "live_status": live_status,
        "entry_fill": entry_fill,
        "entry_time": entry_time,
        "t1_hit": t1_hit,
        "t1_time": t1_time,
        "exit_fill": exit_fill,
        "exit_time": exit_time,
        "exit_reason": exit_reason,
        "moved_to_t1_without_fill": moved_to_t1_without_fill,
        "realized_pnl_inr": round(realized_local * fx, 2),
        "unrealized_pnl_inr": round(unrealized_local * fx, 2),
        "total_pnl_inr": round((realized_local + unrealized_local) * fx, 2),
        "fill_start_time": fill_start,
        "cancelled_at": cancelled_at,
    }


def monitor_market(market: str, client: Optional[YahooClient] = None) -> Dict[str, Any]:
    """Run mid-session 30-minute monitor, cancel stale/regime-fighting orders, and replenish slots."""
    rules = load_json(ROOT / "config" / "rules.json")
    holidays = load_json(ROOT / "config" / "holidays.json")
    lessons = load_json(ROOT / "playbook" / "lessons.json")
    ledger = load_json(ROOT / "data" / "ledger.json")
    universe = load_json(ROOT / "config" / f"universe_{market.lower()}.json")
    m_rules = rules["markets"][market]

    now_dt = market_now(market)
    today_str = now_dt.strftime("%Y-%m-%d")
    now_hhmm = now_dt.strftime("%H:%M")
    now_hm = (now_dt.hour, now_dt.minute)

    closed, reason = is_market_holiday_or_weekend(today_str, market, holidays)
    if closed:
        return {"market": market, "date": today_str, "skipped": True, "reason": reason}

    if market == "NSE":
        in_hours = (9, 20) <= now_hm <= (15, 25)
        replenish_open = now_hm < (13, 30)
    else:
        in_hours = (9, 35) <= now_hm <= (15, 55)
        replenish_open = now_hm < (14, 0)

    if not in_hours:
        return {"market": market, "date": today_str, "skipped": True, "reason": f"Outside market hours ({now_hhmm})"}

    client = client or YahooClient(min_delay=0.06)
    picks_path = ROOT / "data" / "picks" / f"{today_str}_{market}.json"

    # Self-heal if morning scan was missed
    if not picks_path.exists():
        if replenish_open:
            scan_res = scan_market(market, preview=False, slice_to_scan_time=False, client=client, save_files=True)
            if scan_res.get("skipped"):
                return {"market": market, "date": today_str, "skipped": True, "reason": scan_res.get("reason")}
        else:
            return {"market": market, "date": today_str, "skipped": True, "reason": "No morning picks file and past replenishment window"}

    picks_payload = load_json(picks_path)
    if picks_payload.get("skipped"):
        return {"market": market, "date": today_str, "skipped": True, "reason": picks_payload.get("reason", "Skipped")}

    fx = float(picks_payload.get("usdinr") or rules.get("fallback_usdinr", 84.5)) if market == "US" else 1.0
    payload_fill_start = picks_payload.get("fill_start_time") or picks_payload["scan_time"]

    # Fetch 1m (fallback 5m) candles for current picks
    bars_by_sym: Dict[str, List[Dict[str, Any]]] = {}
    for p in picks_payload.get("picks", []):
        sym = p["symbol"]
        b1m, _ = client.fetch_chart(sym, interval="1m", range_str="1d", market=market)
        d1m = [b for b in b1m if b["date"] == today_str]
        if len(d1m) >= 5:
            bars_by_sym[sym] = d1m
        else:
            b5m, _ = client.fetch_chart(sym, interval="5m", range_str="5d", market=market)
            bars_by_sym[sym] = [b for b in b5m if b["date"] == today_str]

    live_picks: List[Dict[str, Any]] = []
    for p in picks_payload.get("picks", []):
        lp = _evaluate_pick_live(p, bars_by_sym.get(p["symbol"], []), payload_fill_start, rules, market, fx)
        live_picks.append(lp)

    total_realized = round(sum(x["realized_pnl_inr"] for x in live_picks), 2)
    total_unrealized = round(sum(x["unrealized_pnl_inr"] for x in live_picks), 2)
    current_regime = picks_payload["breadth"]["regime"]
    current_breadth = picks_payload["breadth"]
    picks_modified = False
    cancelled_count = 0
    added_count = 0

    # Adaptive mid-day breadth check & replenishment while before cutoff buffer
    if replenish_open:
        daily_map: Dict[str, List[Dict[str, Any]]] = {}
        intraday_map: Dict[str, List[Dict[str, Any]]] = {}
        index_map: Dict[str, List[Dict[str, Any]]] = {}
        sector_etf_map: Dict[str, List[Dict[str, Any]]] = {}

        for idx_sym in m_rules.get("indices", []):
            ib, _ = client.fetch_chart(idx_sym, interval="1d", range_str="1mo", market=market)
            if "VIX" not in idx_sym.upper():
                i5, _ = client.fetch_chart(idx_sym, interval="5m", range_str="5d", market=market)
                if i5:
                    prev_d = [b for b in ib if b["date"] < today_str]
                    ib = (prev_d[-1:] if prev_d else []) + [b for b in i5 if b["date"] <= today_str]
            index_map[idx_sym] = ib

        for etf in (m_rules.get("sector_etfs") or {}).values():
            eb, _ = client.fetch_chart(etf, interval="1d", range_str="1mo", market=market)
            sector_etf_map[etf] = eb

        for item in universe["tickers"]:
            sym = item["symbol"]
            d_bars, _ = client.fetch_chart(sym, interval="1d", range_str="3mo", market=market)
            i_bars, _ = client.fetch_chart(sym, interval="5m", range_str="5d", market=market)
            if d_bars:
                daily_map[sym] = d_bars
            if i_bars:
                intraday_map[sym] = [b for b in i_bars if b["date"] <= today_str]

        current_breadth = compute_market_breadth(
            market=market,
            target_date=today_str,
            universe_items=universe["tickers"],
            daily_map=daily_map,
            intraday_map=intraday_map,
            index_map=index_map,
            sector_etf_map=sector_etf_map,
            rules_market=m_rules,
        )
        current_regime = current_breadth["regime"]

        # Cancel pending picks that fight a flipped strong regime or already missed T1
        for p, lp in zip(picks_payload["picks"], live_picks):
            if lp["live_status"] != "PENDING" or p.get("cancelled_at"):
                continue
            fights_regime = (p["direction"] == "LONG" and current_regime == "STRONG_BEAR") or (
                p["direction"] == "SHORT" and current_regime == "STRONG_BULL"
            )
            if fights_regime:
                p["cancelled_at"] = now_hhmm
                p["cancel_reason"] = "REGIME_FLIP"
                lp["live_status"] = "CANCELLED_REGIME_FLIP"
                lp["cancelled_at"] = now_hhmm
                picks_modified = True
                cancelled_count += 1
            elif lp["moved_to_t1_without_fill"]:
                p["cancelled_at"] = now_hhmm
                p["cancel_reason"] = "STALE_MISSED"
                lp["live_status"] = "CANCELLED_STALE_MISSED"
                lp["cancelled_at"] = now_hhmm
                picks_modified = True
                cancelled_count += 1

        # Replenish slots if active/filled < picks_per_market and daily stop not hit
        daily_max_loss = float(picks_payload["equity_base_inr"]) * (float(rules["daily_max_loss_pct"]) / 100.0)
        non_cancelled = [p for p in picks_payload["picks"] if not p.get("cancelled_at")]
        open_slots = int(rules.get("picks_per_market", 5)) - len(non_cancelled)

        if open_slots > 0 and total_realized > -daily_max_loss:
            used_symbols = {p["symbol"] for p in picks_payload["picks"]}
            sector_counts: Dict[str, int] = {}
            used_notional = 0.0
            for p in non_cancelled:
                sector_counts[p["sector"]] = sector_counts.get(p["sector"], 0) + 1
                used_notional += float(p.get("notional_inr", 0.0))

            m_start = float(m_rules.get("starting_capital_inr", 50000.0))
            m_stats = (ledger.get("market_stats") or {}).get(market, {})
            equity_inr = float(m_stats.get("current_equity_inr", m_start))
            peak_inr = float(m_stats.get("peak_equity_inr", m_start))
            dd_throttled = bool(m_stats.get("drawdown_throttled", False))
            remaining_notional = max(0.0, equity_inr * float(m_rules["max_total_notional_multiplier"]) - used_notional)
            leading_set = set(current_breadth.get("leading_sectors", []))
            lagging_set = set(current_breadth.get("lagging_sectors", []))
            min_conf = float(lessons["adaptive_params"].get("min_confluence_score", 55))
            max_per_sector = int(rules.get("max_same_sector_picks", 2))

            candidates: List[Dict[str, Any]] = []
            for item in universe["tickers"]:
                sym = item["symbol"]
                if sym in used_symbols or sym not in intraday_map:
                    continue
                if not any(b["date"] == today_str for b in intraday_map[sym]):
                    continue
                d_prev = [b for b in daily_map.get(sym, []) if b["date"] < today_str]
                passes, f_score, f_reasons, f_source = evaluate_fundamentals(
                    item, d_prev, float(m_rules["min_avg_daily_turnover"])
                )
                if not passes:
                    continue
                sec = item["sector"]
                sec_status = "LEADER" if sec in leading_set else ("LAGGARD" if sec in lagging_set else "NEUTRAL")
                setup = detect_best_setup(
                    symbol=sym,
                    market=market,
                    daily_bars=daily_map.get(sym, []),
                    intraday_bars=intraday_map[sym],
                    target_date=today_str,
                    shorting_allowed=bool(m_rules["shorting_allowed"]),
                    or_bars_count=int(m_rules.get("opening_range_bars_5m", 2)),
                    adaptive_params=lessons["adaptive_params"],
                    setup_weights=lessons["setup_weights"],
                    exit_rule=rules["exit_rule"],
                    min_rr=float(rules["min_risk_reward"]),
                    breadth_regime=current_regime,
                    sector_status=sec_status,
                )
                if not setup or setup["confluence_score"] < min_conf - 5:
                    continue
                setup["fundamental_score"] = f_score
                setup["fundamental_reasons"] = f_reasons
                setup["fundamental_source"] = f_source
                setup["name"] = item["name"]
                setup["sector"] = sec
                setup["sector_status"] = sec_status
                setup["rank_score"] = round(setup["confluence_score"] + (f_score - 50.0) * 0.25, 2)
                candidates.append(setup)

            candidates.sort(key=lambda x: x["rank_score"], reverse=True)
            next_idx = len(picks_payload["picks"]) + 1
            for s in candidates:
                if open_slots <= 0:
                    break
                if sector_counts.get(s["sector"], 0) >= max_per_sector:
                    continue
                headlines = client.fetch_news(s["symbol"], count=4)
                news_eval = analyze_headlines(headlines)
                if news_eval["hazard_level"] == "BLOCK":
                    continue
                sizing = calculate_position_size(
                    equity_inr=equity_inr,
                    peak_equity_inr=peak_inr,
                    drawdown_throttled=dd_throttled,
                    market=market,
                    direction=s["direction"],
                    regime=current_regime,
                    entry=s["entry_price"],
                    sl=s["stop_loss"],
                    usdinr=fx if market == "US" else float(picks_payload.get("usdinr", 84.5)),
                    rules=rules,
                    remaining_notional_inr=remaining_notional,
                )
                if sizing["qty"] <= 0:
                    continue
                remaining_notional -= sizing["notional_inr"]
                sector_counts[s["sector"]] = sector_counts.get(s["sector"], 0) + 1
                pick_id = f"{today_str}_{market}_{s['symbol'].replace('.NS', '')}_{next_idx}"
                next_idx += 1
                new_pick = dict(s)
                new_pick.update(sizing)
                new_pick["pick_id"] = pick_id
                new_pick["date"] = today_str
                new_pick["market"] = market
                new_pick["currency"] = m_rules["currency"]
                new_pick["usdinr"] = round(float(picks_payload.get("usdinr", 84.5)), 4)
                new_pick["regime"] = current_regime
                new_pick["fill_start_time"] = now_hhmm
                new_pick["added_by_monitor"] = True
                new_pick["catalyst_notes"] = f"Added during mid-session monitor at {now_hhmm}"
                new_pick["catalyst_headlines"] = headlines
                new_pick["news_tags"] = news_eval["tags"]
                new_pick["news_hazard"] = news_eval["hazard_level"]
                new_pick["news_reasons"] = news_eval["hazard_reasons"]
                picks_payload["picks"].append(new_pick)
                live_picks.append({
                    "pick_id": pick_id,
                    "symbol": new_pick["symbol"],
                    "direction": new_pick["direction"],
                    "setup_type": new_pick["setup_type"],
                    "currency": new_pick["currency"],
                    "current_price": new_pick["entry_price"],
                    "entry_price": new_pick["entry_price"],
                    "stop_loss": new_pick["stop_loss"],
                    "active_sl": new_pick["stop_loss"],
                    "target_1": new_pick["target_1"],
                    "target_2": new_pick["target_2"],
                    "qty": new_pick["qty"],
                    "qty_open": float(new_pick["qty"]),
                    "live_status": "PENDING",
                    "entry_fill": None,
                    "entry_time": "",
                    "t1_hit": False,
                    "t1_time": "",
                    "exit_fill": None,
                    "exit_time": "",
                    "exit_reason": "",
                    "moved_to_t1_without_fill": False,
                    "realized_pnl_inr": 0.0,
                    "unrealized_pnl_inr": 0.0,
                    "total_pnl_inr": 0.0,
                    "fill_start_time": now_hhmm,
                    "cancelled_at": None,
                })
                picks_modified = True
                added_count += 1
                open_slots -= 1

    if picks_modified:
        save_json(picks_path, picks_payload)
        md_path = ROOT / "reports" / f"{today_str}_{market}_picks.md"
        md_path.write_text(_render_picks_markdown(picks_payload), encoding="utf-8")

    snapshot = {
        "market": market,
        "date": today_str,
        "updated_at": now_dt.isoformat(timespec="seconds"),
        "updated_hhmm": now_hhmm,
        "timezone": m_rules["timezone"],
        "regime": current_regime,
        "breadth": current_breadth,
        "cancelled_this_run": cancelled_count,
        "added_this_run": added_count,
        "total_realized_inr": total_realized,
        "total_unrealized_inr": total_unrealized,
        "total_pnl_inr": round(total_realized + total_unrealized, 2),
        "picks": live_picks,
    }
    save_json(ROOT / "data" / f"live_status_{market}.json", snapshot)
    return snapshot
