"""Honest chronological bar-by-bar trade replay auditor & self-improvement engine."""

from __future__ import annotations

import csv
import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from engine.market_data import YahooClient, market_now
from engine.risk_manager import calculate_leg_pnl_and_charges

ROOT = Path(__file__).resolve().parent.parent

CSV_FIELDS = [
    "pick_id", "date", "market", "symbol", "name", "sector", "direction",
    "setup_type", "entry_type", "regime", "fundamental_score", "confluence_score",
    "currency", "usdinr", "qty", "entry_target", "stop_loss", "target_1", "target_2",
    "rr_ratio", "status", "entry_fill", "entry_time", "t1_hit", "t1_fill", "t1_time",
    "exit_fill", "exit_time", "exit_reason", "gross_pnl_local", "charges_local",
    "slippage_local", "net_pnl_local", "gross_pnl_inr", "net_pnl_inr", "risk_inr",
    "r_multiple_net", "diagnostic_tag", "notes",
]


def _load_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _split_qty(qty: float, fractional: bool, single_share_full_t2: bool) -> Tuple[float, float]:
    """Return (t1_qty, remaining_qty)."""
    if fractional:
        q1 = round(qty * 0.5, 4)
        q2 = round(qty - q1, 4)
        return q1, q2
    q_int = int(qty)
    if q_int <= 1 and single_share_full_t2:
        return 0.0, float(q_int)
    q1 = max(1, q_int // 2)
    q2 = q_int - q1
    if q2 <= 0:
        return 0.0, float(q_int)
    return float(q1), float(q2)


def _check_entry_fill(pick: Dict[str, Any], bar: Dict[str, Any]) -> Optional[float]:
    """Check if a bar triggers the exact entry order. Return fill price or None."""
    direction = pick["direction"]
    etype = pick["entry_type"]
    target = float(pick["entry_price"])
    o, h, l = bar["open"], bar["high"], bar["low"]

    if etype == "LIMIT_PULLBACK":
        if direction == "LONG":
            if l <= target:
                return min(o, target)
        else:
            if h >= target:
                return max(o, target)
    else:  # STOP_BREAKOUT
        if direction == "LONG":
            if h >= target:
                return max(o, target)
        else:
            if l <= target:
                return min(o, target)
    return None


def _simulate_day_chronological(
    picks_payload: Dict[str, Any],
    bars_by_symbol: Dict[str, List[Dict[str, Any]]],
    rules: Dict[str, Any],
    index_day_chg_pct: float = 0.0,
) -> List[Dict[str, Any]]:
    """Replay all picks strictly bar-by-bar in chronological order with circuit breaker."""
    market = picks_payload["market"]
    m_rules = rules["markets"][market]
    payload_fill_start = picks_payload.get("fill_start_time") or picks_payload["scan_time"]
    entry_cutoff = picks_payload["entry_cutoff"]
    square_off = picks_payload["square_off"]
    fractional = bool(m_rules.get("fractional_shares", False))
    single_full = bool(rules["exit_rule"].get("single_share_full_t2", True))
    daily_max_loss_inr = float(picks_payload["equity_base_inr"]) * (float(rules["daily_max_loss_pct"]) / 100.0)
    fx = float(picks_payload["usdinr"]) if market == "US" else 1.0

    # Initialize state per pick
    states: Dict[str, Dict[str, Any]] = {}
    timeline: List[Tuple[int, str, str, Dict[str, Any]]] = []
    for p in picks_payload["picks"]:
        sym = p["symbol"]
        pick_fill_start = p.get("fill_start_time") or payload_fill_start
        states[sym] = {
            "pick": p,
            "state": "PENDING",  # PENDING, OPEN, CLOSED
            "fill_start": pick_fill_start,
            "cancelled_at": p.get("cancelled_at"),
            "cancel_reason": p.get("cancel_reason") or "",
            "entry_fill": None,
            "entry_time": "",
            "qty_open": float(p["qty"]),
            "active_sl": float(p["stop_loss"]),
            "t1_hit": False,
            "t1_fill": None,
            "t1_time": "",
            "exit_fill": None,
            "exit_time": "",
            "exit_reason": "",
            "gross_local": 0.0,
            "charges_local": 0.0,
            "slippage_local": 0.0,
            "net_local": 0.0,
            "hit_t1_later": False,
            "moved_to_t1_without_fill": False,
            "pending_be_next_bar": False,
        }
        day_bars = [b for b in bars_by_symbol.get(sym, []) if b["date"] == picks_payload["date"] and b["time"] > pick_fill_start]
        for b in day_bars:
            timeline.append((b["ts"], b["time"], sym, b))

    # Strict chronological sort
    timeline.sort(key=lambda item: (item[0], item[2]))

    realized_net_inr = 0.0
    circuit_breaker_hit = False

    def _close_leg(st: Dict[str, Any], exit_px: float, exit_qty: float, bar_time: str, reason: str, is_final: bool) -> None:
        nonlocal realized_net_inr, circuit_breaker_hit
        p = st["pick"]
        res = calculate_leg_pnl_and_charges(market, p["direction"], st["entry_fill"], exit_px, exit_qty, rules)
        st["gross_local"] += res["gross_pnl_local"]
        st["charges_local"] += res["charges_local"]
        st["slippage_local"] += res["slippage_local"]
        st["net_local"] += res["net_pnl_local"]
        st["qty_open"] = round(max(0.0, st["qty_open"] - exit_qty), 4)
        realized_net_inr += res["net_pnl_local"] * fx
        if realized_net_inr <= -daily_max_loss_inr:
            circuit_breaker_hit = True
        if is_final or st["qty_open"] <= 0:
            st["state"] = "CLOSED"
            st["exit_fill"] = round(exit_px, 4)
            st["exit_time"] = bar_time
            st["exit_reason"] = reason

    for _ts, b_time, sym, bar in timeline:
        st = states[sym]
        p = st["pick"]
        direction = p["direction"]
        t1 = float(p["target_1"])
        t2 = float(p["target_2"])

        if st["state"] == "PENDING":
            # Track missed-fill diagnostic even if never filled
            if (direction == "LONG" and bar["high"] >= t1) or (direction == "SHORT" and bar["low"] <= t1):
                st["moved_to_t1_without_fill"] = True
            if st["cancelled_at"] and b_time >= st["cancelled_at"]:
                st["state"] = "CLOSED"
                st["exit_reason"] = f"CANCELLED_{st['cancel_reason'] or 'MANUAL'}"
                continue
            if b_time > entry_cutoff:
                continue
            if circuit_breaker_hit:
                st["state"] = "CLOSED"
                st["exit_reason"] = "CIRCUIT_BREAKER_SKIP"
                continue
            fill = _check_entry_fill(p, bar)
            if fill is not None:
                st["state"] = "OPEN"
                st["entry_fill"] = round(fill, 4)
                st["entry_time"] = b_time
            continue

        if st["state"] == "CLOSED":
            # Post-stop diagnostic: did price reach T1 after stopping out?
            if st["exit_reason"] == "SL_HIT":
                if (direction == "LONG" and bar["high"] >= t1) or (direction == "SHORT" and bar["low"] <= t1):
                    st["hit_t1_later"] = True
            continue

        # State == OPEN
        if st["pending_be_next_bar"]:
            st["active_sl"] = st["entry_fill"]
            st["pending_be_next_bar"] = False

        h, l, c = bar["high"], bar["low"], bar["close"]
        sl_px = st["active_sl"]

        if b_time >= square_off:
            _close_leg(st, c, st["qty_open"], b_time, "SQUARE_OFF", is_final=True)
            continue

        sl_touched = (l <= sl_px) if direction == "LONG" else (h >= sl_px)
        t1_touched = (h >= t1) if direction == "LONG" else (l <= t1)
        t2_touched = (h >= t2) if direction == "LONG" else (l <= t2)

        # Conservative tie-break: if SL and target hit in the same candle before T1 was hit, assume SL first
        if sl_touched and (not st["t1_hit"]):
            _close_leg(st, sl_px, st["qty_open"], b_time, "SL_HIT", is_final=True)
            continue

        if st["t1_hit"]:
            if sl_touched:
                _close_leg(st, sl_px, st["qty_open"], b_time, "BE_STOP_AFTER_T1", is_final=True)
            elif t2_touched:
                _close_leg(st, t2, st["qty_open"], b_time, "T1_AND_T2_HIT", is_final=True)
            continue

        # Not yet hit T1 and SL not touched
        if t1_touched:
            q1, q2 = _split_qty(float(p["qty"]), fractional, single_full)
            if q1 > 0:
                st["t1_hit"] = True
                st["t1_fill"] = round(t1, 4)
                st["t1_time"] = b_time
                _close_leg(st, t1, q1, b_time, "T1_PARTIAL", is_final=(q2 <= 0))
                if st["state"] == "OPEN":
                    # Check if T2 also hit later? Only safe to allow BE next candle (no lookahead inside same bar)
                    st["pending_be_next_bar"] = True
            else:
                # Single share NSE position: hold for T2
                if t2_touched:
                    _close_leg(st, t2, st["qty_open"], b_time, "T2_HIT_SINGLE", is_final=True)

    # Finalize outputs
    results: List[Dict[str, Any]] = []
    for p in picks_payload["picks"]:
        sym = p["symbol"]
        st = states[sym]

        if st["state"] == "OPEN":
            # Fallback if dataset ended before square-off candle
            day_bars = [b for b in bars_by_symbol.get(sym, []) if b["date"] == picks_payload["date"]]
            last_c = day_bars[-1]["close"] if day_bars else st["entry_fill"]
            last_t = day_bars[-1]["time"] if day_bars else square_off
            _close_leg(st, last_c, st["qty_open"], last_t, "EOD_CLOSE", is_final=True)

        if st["entry_fill"] is None:
            if st["exit_reason"].startswith("CANCELLED_") or st["cancelled_at"]:
                status = "CANCELLED"
                reason_code = st["cancel_reason"] or "MANUAL"
                diag = f"{reason_code}_CANCEL"
                notes = f"Cancelled by mid-session monitor at {st['cancelled_at']} ({reason_code})"
            elif st["exit_reason"] == "CIRCUIT_BREAKER_SKIP":
                status = "CIRCUIT_BREAKER_SKIP"
                diag = "CIRCUIT_BREAKER_SKIP"
                notes = "Skipped after daily -3% circuit breaker"
            else:
                status = "NO_FILL"
                diag = "MISSED_FILL" if st["moved_to_t1_without_fill"] else "UNTRIGGERED"
                notes = "Price reached T1 without pulling back to entry" if diag == "MISSED_FILL" else "Entry trigger never touched before cutoff"
            results.append({
                "pick_id": p["pick_id"],
                "date": p["date"],
                "market": market,
                "symbol": sym,
                "name": p["name"],
                "sector": p["sector"],
                "direction": p["direction"],
                "setup_type": p["setup_type"],
                "entry_type": p["entry_type"],
                "regime": p["regime"],
                "fundamental_score": p["fundamental_score"],
                "confluence_score": p["confluence_score"],
                "currency": p["currency"],
                "usdinr": p["usdinr"],
                "qty": p["qty"],
                "entry_target": p["entry_price"],
                "stop_loss": p["stop_loss"],
                "target_1": p["target_1"],
                "target_2": p["target_2"],
                "rr_ratio": p["rr_ratio"],
                "status": status,
                "entry_fill": None,
                "entry_time": "",
                "t1_hit": False,
                "t1_fill": None,
                "t1_time": "",
                "exit_fill": None,
                "exit_time": "",
                "exit_reason": status,
                "gross_pnl_local": 0.0,
                "charges_local": 0.0,
                "slippage_local": 0.0,
                "net_pnl_local": 0.0,
                "gross_pnl_inr": 0.0,
                "net_pnl_inr": 0.0,
                "risk_inr": p["risk_inr"],
                "r_multiple_net": 0.0,
                "diagnostic_tag": diag,
                "notes": notes,
            })
            continue

        gross_inr = round(st["gross_local"] * fx, 2)
        net_inr = round(st["net_local"] * fx, 2)
        risk_inr = float(p["risk_inr"])
        r_mult = round(net_inr / risk_inr, 2) if risk_inr > 0 else 0.0
        status = "WIN" if net_inr > 1.0 else ("LOSS" if net_inr < -1.0 else "BREAKEVEN")

        # Diagnostic classification
        fought_day = (p["direction"] == "LONG" and index_day_chg_pct <= -0.5) or (p["direction"] == "SHORT" and index_day_chg_pct >= 0.5)
        if st["exit_reason"] == "SL_HIT" and st["hit_t1_later"]:
            diag = "WICK_STOP_HUNT"
            notes = "Stopped out, then price reached T1 later in the same session"
        elif status == "LOSS" and fought_day:
            diag = "BREADTH_MISMATCH"
            notes = f"Fought day index trend ({index_day_chg_pct:+.2f}%)"
        elif st["exit_reason"] == "BE_STOP_AFTER_T1":
            diag = "PARTIAL_BE_PROTECTED"
            notes = "T1 banked 50%; runner stopped safely at breakeven"
        elif st["exit_reason"] in ("SQUARE_OFF", "EOD_CLOSE"):
            diag = "EOD_SCRATCH"
            notes = f"Auto-closed at intraday square-off ({st['exit_time']})"
        else:
            diag = "CLEAN_EXECUTION"
            notes = f"Exited via {st['exit_reason']}"

        results.append({
            "pick_id": p["pick_id"],
            "date": p["date"],
            "market": market,
            "symbol": sym,
            "name": p["name"],
            "sector": p["sector"],
            "direction": p["direction"],
            "setup_type": p["setup_type"],
            "entry_type": p["entry_type"],
            "regime": p["regime"],
            "fundamental_score": p["fundamental_score"],
            "confluence_score": p["confluence_score"],
            "currency": p["currency"],
            "usdinr": p["usdinr"],
            "qty": p["qty"],
            "entry_target": p["entry_price"],
            "stop_loss": p["stop_loss"],
            "target_1": p["target_1"],
            "target_2": p["target_2"],
            "rr_ratio": p["rr_ratio"],
            "status": status,
            "entry_fill": st["entry_fill"],
            "entry_time": st["entry_time"],
            "t1_hit": st["t1_hit"],
            "t1_fill": st["t1_fill"],
            "t1_time": st["t1_time"],
            "exit_fill": st["exit_fill"],
            "exit_time": st["exit_time"],
            "exit_reason": st["exit_reason"],
            "gross_pnl_local": round(st["gross_local"], 4),
            "charges_local": round(st["charges_local"], 4),
            "slippage_local": round(st["slippage_local"], 4),
            "net_pnl_local": round(st["net_local"], 4),
            "gross_pnl_inr": gross_inr,
            "net_pnl_inr": net_inr,
            "risk_inr": risk_inr,
            "r_multiple_net": r_mult,
            "diagnostic_tag": diag,
            "notes": notes,
        })

    return results


def _recompute_stats(ledger: Dict[str, Any]) -> None:
    """Recompute independent ₹50k equity curves for NSE & US plus combined totals."""
    rules = _load_json(ROOT / "config" / "rules.json")
    trades = ledger["trades"]
    combined_start = 0.0
    combined_eq = 0.0
    combined_gross_eq = 0.0

    # Independent per-market ₹50,000 stats and equity curve
    for mkt in ("NSE", "US"):
        m_start = float(rules["markets"][mkt].get("starting_capital_inr", 50000.0))
        combined_start += m_start
        mt = [t for t in trades if t["market"] == mkt]
        filled = [t for t in mt if t["status"] in ("WIN", "LOSS", "BREAKEVEN")]
        no_fills = len(mt) - len(filled)
        wins = [t for t in filled if t["status"] == "WIN"]
        losses = [t for t in filled if t["status"] == "LOSS"]
        bes = [t for t in filled if t["status"] == "BREAKEVEN"]
        gross_sum = sum(float(t["gross_pnl_inr"]) for t in filled)
        net_sum = sum(float(t["net_pnl_inr"]) for t in filled)
        chg_sum = gross_sum - net_sum
        win_sum = sum(float(t["net_pnl_inr"]) for t in wins)
        loss_abs = abs(sum(float(t["net_pnl_inr"]) for t in losses))
        pf = round(win_sum / loss_abs, 2) if loss_abs > 0 else (9.99 if win_sum > 0 else 0.0)
        avg_r = round(sum(float(t["r_multiple_net"]) for t in filled) / len(filled), 2) if filled else 0.0
        wr = round(len(wins) / len(filled) * 100.0, 1) if filled else 0.0

        m_by_date: Dict[str, float] = {}
        for t in filled:
            m_by_date[t["date"]] = m_by_date.get(t["date"], 0.0) + float(t["net_pnl_inr"])
        m_eq = m_start
        m_peak = m_start
        m_max_dd = 0.0
        m_max_dd_pct = 0.0
        for d in sorted(m_by_date.keys()):
            m_eq += m_by_date[d]
            if m_eq > m_peak:
                m_peak = m_eq
            dd = m_peak - m_eq
            ddp = (dd / m_peak * 100.0) if m_peak > 0 else 0.0
            m_max_dd = max(m_max_dd, dd)
            m_max_dd_pct = max(m_max_dd_pct, ddp)
        m_gross_eq = m_start + gross_sum
        cur_dd_pct = ((m_peak - m_eq) / m_peak * 100.0) if m_peak > 0 else 0.0
        dd_trigger = float(rules.get("drawdown_throttle_trigger_pct", 8.0))
        dd_reset = float(rules.get("drawdown_throttle_reset_pct", 4.0))
        prev_thr = bool((ledger.get("market_stats") or {}).get(mkt, {}).get("drawdown_throttled", False))
        m_thr = True if cur_dd_pct >= dd_trigger else (False if cur_dd_pct < dd_reset else prev_thr)

        combined_eq += m_eq
        combined_gross_eq += m_gross_eq
        ledger["market_stats"][mkt] = {
            "starting_capital_inr": round(m_start, 2),
            "current_equity_inr": round(m_eq, 2),
            "current_gross_equity_inr": round(m_gross_eq, 2),
            "peak_equity_inr": round(m_peak, 2),
            "max_drawdown_inr": round(m_max_dd, 2),
            "max_drawdown_pct": round(m_max_dd_pct, 2),
            "drawdown_throttled": m_thr,
            "trades": len(filled),
            "no_fills": no_fills,
            "wins": len(wins),
            "losses": len(losses),
            "breakeven": len(bes),
            "win_rate_pct": wr,
            "gross_pnl_inr": round(gross_sum, 2),
            "net_pnl_inr": round(net_sum, 2),
            "charges_inr": round(chg_sum, 2),
            "avg_r": avg_r,
            "profit_factor": pf,
        }

    # Setup & regime stats
    def _group_stats(key: str) -> Dict[str, Any]:
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for t in trades:
            if t["status"] not in ("WIN", "LOSS", "BREAKEVEN"):
                continue
            groups.setdefault(t[key], []).append(t)
        out: Dict[str, Any] = {}
        for g, items in groups.items():
            wins = [x for x in items if x["status"] == "WIN"]
            losses = [x for x in items if x["status"] == "LOSS"]
            net_sum = sum(float(x["net_pnl_inr"]) for x in items)
            win_sum = sum(float(x["net_pnl_inr"]) for x in wins)
            loss_abs = abs(sum(float(x["net_pnl_inr"]) for x in losses))
            out[g] = {
                "trades": len(items),
                "wins": len(wins),
                "losses": len(losses),
                "win_rate_pct": round(len(wins) / len(items) * 100.0, 1),
                "avg_r": round(sum(float(x["r_multiple_net"]) for x in items) / len(items), 2),
                "net_pnl_inr": round(net_sum, 2),
                "profit_factor": round(win_sum / loss_abs, 2) if loss_abs > 0 else (9.99 if win_sum > 0 else 0.0),
            }
        return out

    ledger["setup_stats"] = _group_stats("setup_type")
    ledger["regime_stats"] = _group_stats("regime")

    # Combined NSE+US daily equity curve & drawdown (from ₹100,000 combined base)
    by_date: Dict[str, Dict[str, float]] = {}
    for t in trades:
        d = t["date"]
        by_date.setdefault(d, {"gross": 0.0, "net": 0.0, "count": 0})
        if t["status"] in ("WIN", "LOSS", "BREAKEVEN"):
            by_date[d]["gross"] += float(t["gross_pnl_inr"])
            by_date[d]["net"] += float(t["net_pnl_inr"])
            by_date[d]["count"] += 1

    eq = combined_start
    gross_eq = combined_start
    peak = combined_start
    max_dd_inr = 0.0
    max_dd_pct = 0.0
    curve: List[Dict[str, Any]] = []
    for d in sorted(by_date.keys()):
        gross_eq += by_date[d]["gross"]
        eq += by_date[d]["net"]
        if eq > peak:
            peak = eq
        dd_inr = peak - eq
        dd_pct = (dd_inr / peak * 100.0) if peak > 0 else 0.0
        if dd_inr > max_dd_inr:
            max_dd_inr = dd_inr
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct
        curve.append({
            "date": d,
            "daily_net_inr": round(by_date[d]["net"], 2),
            "daily_gross_inr": round(by_date[d]["gross"], 2),
            "equity_inr": round(eq, 2),
            "gross_equity_inr": round(gross_eq, 2),
            "trades": int(by_date[d]["count"]),
        })

    ledger["starting_capital_inr"] = round(combined_start, 2)
    ledger["current_equity_inr"] = round(combined_eq, 2)
    ledger["current_gross_equity_inr"] = round(combined_gross_eq, 2)
    ledger["peak_equity_inr"] = round(peak, 2)
    ledger["max_drawdown_inr"] = round(max_dd_inr, 2)
    ledger["max_drawdown_pct"] = round(max_dd_pct, 2)
    ledger["daily_equity"] = curve


def _update_self_improvement_rules(ledger: Dict[str, Any], lessons: Dict[str, Any], date_str: str) -> List[str]:
    """Adjust playbook weights/parameters only when statistical sample thresholds are met."""
    min_n = int(lessons.get("min_samples_for_rule_change", 5))
    changes: List[str] = []

    # 1. Setup weights based on realized expectancy (Avg R)
    for setup_type, st in ledger.get("setup_stats", {}).items():
        if st["trades"] < min_n:
            continue
        cur_w = float(lessons["setup_weights"].get(setup_type, 1.0))
        new_w = cur_w
        if st["avg_r"] >= 0.45 and st["win_rate_pct"] >= 45:
            new_w = min(1.4, round(cur_w + 0.05, 2))
        elif st["avg_r"] <= -0.30 or st["win_rate_pct"] < 28:
            new_w = max(0.55, round(cur_w - 0.08, 2))
        if new_w != cur_w:
            lessons["setup_weights"][setup_type] = new_w
            msg = f"Adjusted weight for `{setup_type}`: {cur_w:.2f} -> {new_w:.2f} (n={st['trades']}, avg R={st['avg_r']:+.2f}, WR={st['win_rate_pct']:.1f}%)"
            changes.append(msg)
            lessons["changelog"].append({"date": date_str, "rule": "setup_weights", "detail": msg})

    # 2. Wick stop-hunt buffer adaptation
    filled = [t for t in ledger["trades"] if t["status"] in ("WIN", "LOSS", "BREAKEVEN")]
    if len(filled) >= min_n:
        recent = filled[-20:]
        wicks = sum(1 for t in recent if t["diagnostic_tag"] == "WICK_STOP_HUNT")
        wick_rate = wicks / len(recent)
        cur_buf = float(lessons["adaptive_params"]["atr_sl_buffer"])
        if wick_rate >= 0.25 and cur_buf < 0.45:
            new_buf = round(min(0.45, cur_buf + 0.05), 2)
            lessons["adaptive_params"]["atr_sl_buffer"] = new_buf
            msg = f"Widened `atr_sl_buffer`: {cur_buf:.2f} -> {new_buf:.2f} (wick stop-hunt rate {wick_rate*100:.0f}% on last {len(recent)} filled trades)"
            changes.append(msg)
            lessons["changelog"].append({"date": date_str, "rule": "atr_sl_buffer", "detail": msg})

    # 3. Missed-fill pullback offset adaptation
    all_trades = ledger["trades"]
    if len(all_trades) >= min_n:
        recent_all = all_trades[-20:]
        missed = sum(1 for t in recent_all if t["diagnostic_tag"] == "MISSED_FILL")
        miss_rate = missed / len(recent_all)
        cur_off = float(lessons["adaptive_params"]["limit_entry_offset_atr"])
        if miss_rate >= 0.30 and cur_off > 0.05:
            new_off = round(max(0.05, cur_off - 0.03), 2)
            lessons["adaptive_params"]["limit_entry_offset_atr"] = new_off
            msg = f"Tightened `limit_entry_offset_atr`: {cur_off:.2f} -> {new_off:.2f} (missed-fill rate {miss_rate*100:.0f}% on last {len(recent_all)} picks)"
            changes.append(msg)
            lessons["changelog"].append({"date": date_str, "rule": "limit_entry_offset_atr", "detail": msg})

    if changes:
        v_parts = str(lessons.get("version", "1.0.0")).split(".")
        minor = int(v_parts[1]) + 1 if len(v_parts) >= 2 else 1
        lessons["version"] = f"{v_parts[0]}.{minor}.0"
        lessons["last_updated"] = dt.datetime.now().isoformat(timespec="seconds")
        _save_json(ROOT / "playbook" / "lessons.json", lessons)

        # Append to playbook.md
        pb_path = ROOT / "playbook" / "playbook.md"
        pb_text = pb_path.read_text(encoding="utf-8")
        entry_lines = [f"\n### {date_str} — Playbook `v{lessons['version']}`"]
        for ch in changes:
            entry_lines.append(f"- {ch}")
        pb_path.write_text(pb_text.rstrip() + "\n" + "\n".join(entry_lines) + "\n", encoding="utf-8")

    return changes


def _write_trades_csv(ledger: Dict[str, Any]) -> None:
    csv_path = ROOT / "data" / "trades.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for t in ledger["trades"]:
            writer.writerow({k: t.get(k, "") for k in CSV_FIELDS})


def _render_audit_markdown(audit_payload: Dict[str, Any]) -> str:
    m = audit_payload["market"]
    sym_curr = "₹" if m == "NSE" else "$"
    mode = "DRY-RUN REPLAY" if audit_payload.get("dry_run") else "LIVE AUDIT"
    lines = [
        f"# {m} Post-Market Audit — {audit_payload['date']} ({mode})",
        "",
        f"- **Data Resolution:** `{audit_payload['candle_interval']}` candles (Yahoo Finance)",
        f"- **Index Day Move:** {audit_payload['index_day_change_pct']:+.2f}%",
        f"- **Session Gross P&L:** ₹{audit_payload['session_gross_pnl_inr']:+,.2f}",
        f"- **Session Charges + Slippage:** ₹{audit_payload['session_charges_inr']:,.2f}",
        f"- **Session Net P&L:** ₹{audit_payload['session_net_pnl_inr']:+,.2f}",
        f"- **Filled:** {audit_payload['filled_count']} ({audit_payload['wins']}W / {audit_payload['losses']}L / {audit_payload['breakeven']}BE) | **No-Fill:** {audit_payload['no_fill_count']}",
        f"- **Account Equity After Audit:** ₹{audit_payload['equity_after_inr']:,.2f}",
        "",
        "| Symbol | Dir | Setup | Status | Entry Fill | T1 Hit | Exit Fill | Reason | Gross (₹) | Net (₹) | R (Net) | Diagnostic |",
        "|---|---|---|---|---:|---|---:|---|---:|---:|---:|---|",
    ]
    for t in audit_payload["results"]:
        ef = f"{sym_curr}{t['entry_fill']:.2f}" if t["entry_fill"] is not None else "—"
        xf = f"{sym_curr}{t['exit_fill']:.2f}" if t["exit_fill"] is not None else "—"
        t1_s = f"Yes ({t['t1_time']})" if t["t1_hit"] else "No"
        lines.append(
            f"| `{t['symbol']}` | {t['direction']} | `{t['setup_type']}` | **{t['status']}** "
            f"| {ef} | {t1_s} | {xf} | `{t['exit_reason']}` | ₹{t['gross_pnl_inr']:+.2f} "
            f"| ₹{t['net_pnl_inr']:+.2f} | {t['r_multiple_net']:+.2f}R | `{t['diagnostic_tag']}` |"
        )

    lines += ["", "## Post-Mortem Notes", ""]
    for t in audit_payload["results"]:
        lines.append(f"- **{t['symbol']}** (`{t['status']}` / `{t['diagnostic_tag']}`): {t['notes']}")

    if audit_payload.get("rule_changes"):
        lines += ["", "## Self-Improvement Updates Applied", ""]
        for ch in audit_payload["rule_changes"]:
            lines.append(f"- {ch}")
    else:
        lines += ["", "## Self-Improvement Updates", "- No rule threshold crossed on this audit (prevents single-day overfitting)."]

    return "\n".join(lines) + "\n"


def audit_market(
    market: str,
    target_date: Optional[str] = None,
    dry_run: bool = False,
    picks_payload_override: Optional[Dict[str, Any]] = None,
    client: Optional[YahooClient] = None,
    bars_override: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Replay picks against actual 1m (fallback 5m) candles and update ledger if not dry_run."""
    rules = _load_json(ROOT / "config" / "rules.json")
    ledger = _load_json(ROOT / "data" / "ledger.json")
    lessons = _load_json(ROOT / "playbook" / "lessons.json")

    if picks_payload_override is not None:
        picks_payload = picks_payload_override
        eff_date = picks_payload["date"]
    else:
        eff_date = target_date or market_now(market).strftime("%Y-%m-%d")
        picks_path = ROOT / "data" / "picks" / f"{eff_date}_{market}.json"
        if not picks_path.exists():
            return {"market": market, "date": eff_date, "skipped": True, "reason": f"No picks file found at {picks_path.name}"}
        picks_payload = _load_json(picks_path)

    if picks_payload.get("skipped") or not picks_payload.get("picks"):
        return {"market": market, "date": eff_date, "skipped": True, "reason": "No active picks for session"}

    client = client or YahooClient(min_delay=0.06)
    interval_used = "5m"
    bars_by_symbol: Dict[str, List[Dict[str, Any]]] = {}

    if bars_override is not None:
        bars_by_symbol = bars_override
        interval_used = "5m"
    else:
        # Try 1m first for same-day / recent <= 7 days, auto-fallback to 5m
        for p in picks_payload["picks"]:
            sym = p["symbol"]
            bars_1m, _ = client.fetch_chart(sym, interval="1m", range_str="5d", market=market)
            day_1m = [b for b in bars_1m if b["date"] == eff_date]
            if len(day_1m) >= 30:
                bars_by_symbol[sym] = day_1m
                interval_used = "1m"
            else:
                bars_5m, _ = client.fetch_chart(sym, interval="5m", range_str="1mo", market=market)
                bars_by_symbol[sym] = [b for b in bars_5m if b["date"] == eff_date]

    # Index day change for breadth-mismatch diagnostic
    idx_sym = "^NSEI" if market == "NSE" else "^GSPC"
    idx_bars, _ = client.fetch_chart(idx_sym, interval="1d", range_str="1mo", market=market)
    idx_day_chg = 0.0
    if idx_bars:
        up_to = [b for b in idx_bars if b["date"] <= eff_date]
        if len(up_to) >= 2 and up_to[-2]["close"]:
            idx_day_chg = (up_to[-1]["close"] - up_to[-2]["close"]) / up_to[-2]["close"] * 100.0

    results = _simulate_day_chronological(picks_payload, bars_by_symbol, rules, idx_day_chg)

    filled = [r for r in results if r["status"] in ("WIN", "LOSS", "BREAKEVEN")]
    gross_inr = round(sum(r["gross_pnl_inr"] for r in filled), 2)
    net_inr = round(sum(r["net_pnl_inr"] for r in filled), 2)
    charges_inr = round(gross_inr - net_inr, 2)
    wins = sum(1 for r in filled if r["status"] == "WIN")
    losses = sum(1 for r in filled if r["status"] == "LOSS")
    be = sum(1 for r in filled if r["status"] == "BREAKEVEN")
    no_fills = len(results) - len(filled)

    rule_changes: List[str] = []
    equity_after = float(ledger["current_equity_inr"])

    if not dry_run:
        existing_ids = set(ledger.get("audited_pick_ids", []))
        added = 0
        for r in results:
            if r["pick_id"] in existing_ids:
                continue
            ledger["trades"].append(r)
            existing_ids.add(r["pick_id"])
            added += 1
        ledger["audited_pick_ids"] = sorted(existing_ids)
        ledger["last_updated"] = market_now(market).isoformat(timespec="seconds")
        _recompute_stats(ledger)
        equity_after = float(ledger["current_equity_inr"])
        if added > 0:
            rule_changes = _update_self_improvement_rules(ledger, lessons, eff_date)
        _save_json(ROOT / "data" / "ledger.json", ledger)
        _write_trades_csv(ledger)
        if added > 0:
            from engine.strategist import evaluate_and_evolve
            rule_changes.extend(evaluate_and_evolve("EQUITY"))

    audit_payload = {
        "market": market,
        "date": eff_date,
        "dry_run": dry_run,
        "skipped": False,
        "candle_interval": interval_used,
        "index_day_change_pct": round(idx_day_chg, 2),
        "session_gross_pnl_inr": gross_inr,
        "session_charges_inr": charges_inr,
        "session_net_pnl_inr": net_inr,
        "filled_count": len(filled),
        "no_fill_count": no_fills,
        "wins": wins,
        "losses": losses,
        "breakeven": be,
        "equity_after_inr": round(equity_after + (net_inr if dry_run else 0.0), 2),
        "rule_changes": rule_changes,
        "results": results,
    }

    if not dry_run:
        _save_json(ROOT / "data" / "audits" / f"{eff_date}_{market}.json", audit_payload)
        md_path = ROOT / "reports" / f"{eff_date}_{market}_audit.md"
        md_path.write_text(_render_audit_markdown(audit_payload), encoding="utf-8")

    return audit_payload
