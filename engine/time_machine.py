"""Empirical time-of-day bootstrap Time Machine (ported from day-trader-skill).

Pure Python stdlib. Works for both India NSE (09:15-15:30 IST, 75 five-min bars)
and US Equities (09:30-16:00 ET, 78 five-min bars).

Before risking capital on a planned trade, rebuilds the rest of the session
from the stock's own recent full 5-minute sessions (same time-of-day +-window
bars), checking the stop BEFORE the target inside every bar (conservative).
Also replays the opening-range breakout rule on every past full session.
"""

from __future__ import annotations

import math
import random
import statistics
from typing import Any, Dict, List, Optional, Tuple

SESSION_SPECS = {
    "NSE": {
        "open_min": 9 * 60 + 15,
        "close_min": 15 * 60 + 30,
        "bars": 75,
        "min_bars": 68,
        "default_flat_by": "15:15",
    },
    "US": {
        "open_min": 9 * 60 + 30,
        "close_min": 16 * 60,
        "bars": 78,
        "min_bars": 70,
        "default_flat_by": "15:55",
    },
}

MIN_SESSIONS = 15
COIN_FLIP_GAP = 0.05
STRONG_GAP = 0.15


def _hhmm_to_min(hhmm: str) -> int:
    parts = str(hhmm).strip().split(":")
    return int(parts[0]) * 60 + int(parts[1])


def _min_to_hhmm(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return f"{h:02d}:{m:02d}"


def build_full_sessions(
    bars_5m: List[Dict[str, Any]],
    market: str,
    before_date: str,
) -> Tuple[List[Tuple[str, Dict[int, Dict[str, Any]]]], List[str]]:
    """Group complete 5m grid bars strictly before `before_date` by slot index.

    Returns (sessions, skipped_short_dates) where each session is
    (date_str, {slot_idx: bar}).
    """
    spec = SESSION_SPECS[market]
    open_min = spec["open_min"]
    n_slots = spec["bars"]
    min_bars = spec["min_bars"]

    days: Dict[str, Dict[int, Dict[str, Any]]] = {}
    for b in bars_5m:
        d = b.get("date", "")
        if not d or d >= before_date:
            continue
        ts = int(b.get("ts", -1))
        if ts >= 0 and (ts % 300) != 0:
            continue
        mins = _hhmm_to_min(b["time"]) - open_min
        if mins < 0 or mins >= n_slots * 5 or (mins % 5) != 0:
            continue
        slot = mins // 5
        days.setdefault(d, {})[slot] = b

    full: List[Tuple[str, Dict[int, Dict[str, Any]]]] = []
    short_dates: List[str] = []
    for d in sorted(days.keys()):
        s_map = days[d]
        if len(s_map) >= min_bars:
            full.append((d, s_map))
        else:
            short_dates.append(d)
    return full, short_dates


def _build_ratio_pool(
    sessions: List[Tuple[str, Dict[int, Dict[str, Any]]]],
    n_slots: int,
) -> List[List[Tuple[float, float, float, float]]]:
    """pool[i] = list of (o, h, l, c) / prev_close for slot i across prior sessions."""
    pool: List[List[Tuple[float, float, float, float]]] = [[] for _ in range(n_slots)]
    for _d, s_map in sessions:
        for i in range(1, n_slots):
            prev_b = s_map.get(i - 1)
            cur_b = s_map.get(i)
            if not prev_b or not cur_b:
                continue
            pc = float(prev_b["close"])
            if pc <= 0:
                continue
            pool[i].append((
                float(cur_b["open"]) / pc,
                float(cur_b["high"]) / pc,
                float(cur_b["low"]) / pc,
                float(cur_b["close"]) / pc,
            ))
    return pool


def _format_verdict(p_target: float, p_stop: float, r_target: float) -> Tuple[str, float]:
    """Exact day-trader-skill verdict thresholds (<5pp, 5-15pp, >=15pp vs break-even)."""
    if p_target + p_stop <= 0:
        return "No replay reached target or stop before flat-by time.", 0.0
    share = p_target / (p_target + p_stop)
    even = 1.0 / (1.0 + max(0.05, r_target))
    gap = share - even
    is_1r = abs(r_target - 1.0) < 0.01
    if abs(gap) < COIN_FLIP_GAP:
        head = "Close to a coin flip" if is_1r else "Close to break-even"
    elif abs(gap) < STRONG_GAP:
        head = "Leans toward the target" if gap > 0 else "Leans toward the stop"
    else:
        head = "Strongly toward the target" if gap > 0 else "Strongly toward the stop"
    odds = f"target first {p_target * 100:.1f}% vs stop first {p_stop * 100:.1f}%"
    if is_1r:
        return f"{head}: {odds}.", round(gap, 4)
    return (
        f"{head}: at {r_target:.1f}R needs {even * 100:.0f}% of hits; got {share * 100:.0f}% ({odds}).",
        round(gap, 4),
    )


def _cents_away(x: float, is_long: bool) -> float:
    c = round(x * 100.0, 4)
    return (math.floor(c) if is_long else math.ceil(c)) / 100.0


def _history_orb_replay(
    sessions: List[Tuple[str, Dict[int, Dict[str, Any]]]],
    or_bars: int,
    last_slot: int,
    stop_rule: str,
    target_r: float,
    stop_pct: float,
    is_long: bool,
) -> Dict[str, Any]:
    """Re-run the same ORB rule on every prior full session (stop checked before target)."""
    trades: List[Dict[str, Any]] = []
    for d, s_map in sessions:
        or_list = [s_map[i] for i in range(or_bars) if i in s_map]
        if len(or_list) < or_bars:
            continue
        oh = max(float(b["high"]) for b in or_list)
        ol = min(float(b["low"]) for b in or_list)
        entry_slot = None
        for i in range(or_bars, last_slot + 1):
            b = s_map.get(i)
            if not b:
                continue
            cl = float(b["close"])
            if (cl > oh) if is_long else (cl < ol):
                entry_slot = i
                break
        if entry_slot is None:
            continue
        e = round(float(s_map[entry_slot]["close"]), 2)
        if stop_rule == "or_mid":
            s = _cents_away((oh + ol) / 2.0, is_long)
        elif stop_rule in ("or_low", "or_high"):
            s = _cents_away(ol if is_long else oh, is_long)
        else:
            frac = max(0.001, stop_pct / 100.0)
            s = _cents_away(e * (1.0 - frac) if is_long else e * (1.0 + frac), is_long)
        risk = (e - s) if is_long else (s - e)
        if risk <= 0:
            continue
        t = round(e + target_r * risk, 2) if is_long else round(e - target_r * risk, 2)
        outcome = "close"
        last_close = e
        for j in range(entry_slot + 1, last_slot + 1):
            b = s_map.get(j)
            if not b:
                continue
            hi, lo, cl = float(b["high"]), float(b["low"]), float(b["close"])
            last_close = cl
            if (lo <= s) if is_long else (hi >= s):
                outcome = "stop"
                break
            if (hi >= t) if is_long else (lo <= t):
                outcome = "target"
                break
        r_val = target_r if outcome == "target" else (-1.0 if outcome == "stop" else (((last_close - e) if is_long else (e - last_close)) / risk))
        trades.append({"date": d, "outcome": outcome, "r": round(r_val, 3)})

    n = len(trades)
    return {
        "sessions": len(sessions),
        "triggered": n,
        "target": sum(1 for x in trades if x["outcome"] == "target"),
        "stop": sum(1 for x in trades if x["outcome"] == "stop"),
        "close": sum(1 for x in trades if x["outcome"] == "close"),
        "green": sum(1 for x in trades if x["r"] > 0),
        "avg_r": round(statistics.mean(x["r"] for x in trades), 3) if n else None,
    }


def run_time_machine(
    bars_5m: List[Dict[str, Any]],
    market: str,
    plan_date: str,
    entry_hhmm: str,
    entry: float,
    stop: float,
    target: float,
    side: str = "LONG",
    or_minutes: int = 15,
    stop_rule: str = "or_mid",
    replays: int = 2000,
    seed: int = 19,
    window: int = 2,
    flat_by: Optional[str] = None,
    run_history_orb: bool = True,
) -> Dict[str, Any]:
    """Run empirical bootstrap Monte Carlo + optional historical ORB replay.

    `entry_hhmm` is the time of the entry bar (either bar start or bar close;
    mapped onto the nearest completed 5-minute slot within the session).
    """
    spec = SESSION_SPECS[market]
    open_min = spec["open_min"]
    n_slots = spec["bars"]
    is_long = side.upper() in ("LONG", "BUY")

    risk = (entry - stop) if is_long else (stop - entry)
    if entry <= 0 or risk <= 0:
        return {"ok": False, "reason": "Invalid entry/stop geometry", "pool_sessions": 0}
    r_target = ((target - entry) if is_long else (entry - target)) / risk
    if r_target <= 0:
        return {"ok": False, "reason": "Invalid target geometry", "pool_sessions": 0}

    flat_str = flat_by or spec["default_flat_by"]
    last_slot = min(n_slots - 1, max(1, (_hhmm_to_min(flat_str) - open_min) // 5 - 1))
    raw_slot = (_hhmm_to_min(entry_hhmm) - open_min) // 5
    # If caller gave the bar close time (e.g. 09:45 for the 09:40 bar), use raw_slot - 1
    entry_slot = max(0, min(last_slot - 1, raw_slot - 1 if raw_slot > 0 else 0))
    if entry_slot >= last_slot:
        return {"ok": False, "reason": "No remaining bars before flat-by time", "pool_sessions": 0}

    sessions, _short = build_full_sessions(bars_5m, market, plan_date)
    if len(sessions) < MIN_SESSIONS:
        return {
            "ok": False,
            "reason": f"Only {len(sessions)} full sessions before {plan_date} (need {MIN_SESSIONS})",
            "pool_sessions": len(sessions),
        }

    pool = _build_ratio_pool(sessions, n_slots)
    non_empty_slots = [i for i in range(1, n_slots) if pool[i]]
    if not non_empty_slots:
        return {"ok": False, "reason": "Empty return pool", "pool_sessions": len(sessions)}

    rng = random.Random(seed)
    choice = rng.choice
    n_target = 0
    n_stop = 0
    n_neither = 0
    n_green = 0
    r_sum = 0.0

    for _ in range(replays):
        p = entry
        outcome: Optional[str] = None
        for i in range(entry_slot + 1, last_slot + 1):
            j = i if window == 0 else min(n_slots - 1, max(1, i + rng.randint(-window, window)))
            bucket = pool[j]
            if not bucket:
                # Fallback to nearest populated slot
                nearest = min(non_empty_slots, key=lambda idx: abs(idx - j))
                bucket = pool[nearest]
            _o, h, l, c = choice(bucket)
            hi = p * h
            lo = p * l
            cl = p * c
            if outcome is None:
                if is_long:
                    if lo <= stop:
                        outcome = "stop"
                    elif hi >= target:
                        outcome = "target"
                else:
                    if hi >= stop:
                        outcome = "stop"
                    elif lo <= target:
                        outcome = "target"
            p = cl
        if outcome == "target":
            n_target += 1
            n_green += 1
            r_sum += r_target
        elif outcome == "stop":
            n_stop += 1
            r_sum -= 1.0
        else:
            n_neither += 1
            if (p > entry) if is_long else (p < entry):
                n_green += 1
            r_sum += ((p - entry) if is_long else (entry - p)) / risk

    p_target = n_target / replays
    p_stop = n_stop / replays
    p_neither = n_neither / replays
    p_green = n_green / replays
    avg_r = r_sum / replays
    verdict, lean_gap = _format_verdict(p_target, p_stop, r_target)

    if run_history_orb:
        or_bars = max(1, or_minutes // 5)
        stop_pct = (risk / entry) * 100.0
        history = _history_orb_replay(sessions, or_bars, last_slot, stop_rule, round(r_target, 2), stop_pct, is_long)
    else:
        history = {"sessions": len(sessions), "triggered": 0, "target": 0, "stop": 0, "close": 0, "green": 0, "avg_r": None}

    return {
        "ok": True,
        "reason": "",
        "pool_sessions": len(sessions),
        "mc": {
            "replays": replays,
            "seed": seed,
            "bars_left": last_slot - entry_slot,
            "p_target": round(p_target, 4),
            "p_stop": round(p_stop, 4),
            "p_neither": round(p_neither, 4),
            "p_green": round(p_green, 4),
            "avg_r": round(avg_r, 3),
            "r_at_target": round(r_target, 2),
            "lean_gap": lean_gap,
            "verdict": verdict,
            "flat_by": _min_to_hhmm(open_min + 5 * (last_slot + 1)),
        },
        "history": history,
    }
