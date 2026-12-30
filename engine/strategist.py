"""Autonomous post-audit accountability & evolution strategist.

Evaluates real closed trades by strategy, regime, direction, and drawdown:
- Doubles down on proven positive-expectancy strategies (weight up, risk up to 1.25x)
- Trims underperforming strategies (weight down, risk down to 0.65x)
- Quarantines persistently negative strategies (weight = 0.0) and losing (setup, regime) pairs
- Activates defensive mode (fewer picks, higher score threshold) during losing streaks / drawdowns
- Logs every decision honestly to data/accountability_log.json and playbook/playbook.md
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def append_accountability_entry(book: str, summary: str, actions: List[str], date_str: str | None = None) -> None:
    log_path = ROOT / "data" / "accountability_log.json"
    entries = _load_json(log_path, [])
    if not isinstance(entries, list):
        entries = []
    d = date_str or dt.date.today().isoformat()
    entries.append({
        "date": d,
        "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
        "book": book,
        "summary": summary,
        "actions": actions,
    })
    # Keep latest 100 entries
    _save_json(log_path, entries[-100:])


def _consecutive_red_days(trades: List[Dict[str, Any]]) -> int:
    by_date: Dict[str, float] = {}
    for t in trades:
        if t.get("status") in ("WIN", "LOSS", "BREAKEVEN"):
            by_date[t["date"]] = by_date.get(t["date"], 0.0) + float(t.get("net_pnl_inr", 0.0))
    streak = 0
    for d in sorted(by_date.keys(), reverse=True):
        if by_date[d] < 0:
            streak += 1
        else:
            break
    return streak


def _consecutive_green_days(trades: List[Dict[str, Any]]) -> int:
    by_date: Dict[str, float] = {}
    for t in trades:
        if t.get("status") in ("WIN", "LOSS", "BREAKEVEN"):
            by_date[t["date"]] = by_date.get(t["date"], 0.0) + float(t.get("net_pnl_inr", 0.0))
    streak = 0
    for d in sorted(by_date.keys(), reverse=True):
        if by_date[d] > 0:
            streak += 1
        else:
            break
    return streak


def evaluate_and_evolve(book: str = "EQUITY") -> List[str]:
    """Run accountability audit on closed live trades and mutate lessons rules autonomously."""
    is_fno = book == "FNO"
    ledger_path = ROOT / "data" / ("ledger_fno.json" if is_fno else "ledger.json")
    lessons_path = ROOT / "playbook" / ("lessons_fno.json" if is_fno else "lessons.json")
    ledger = _load_json(ledger_path, {})
    lessons = _load_json(lessons_path, {})
    if not ledger or not lessons:
        return []

    trades = ledger.get("trades", [])
    filled = [t for t in trades if t.get("status") in ("WIN", "LOSS", "BREAKEVEN")]
    if not filled:
        return []

    weights = lessons.setdefault("setup_weights", {})
    risk_mults = lessons.setdefault("setup_risk_multipliers", {})
    banned = lessons.setdefault("banned_setup_regimes", [])
    banned_set = {(str(a), str(b)) for a, b in banned if a and b}
    actions: List[str] = []
    today = dt.date.today().isoformat()

    # 1. Per-setup live performance evaluation
    by_setup: Dict[str, List[Dict[str, Any]]] = {}
    by_sr: Dict[tuple, List[Dict[str, Any]]] = {}
    for t in filled:
        st = t.get("setup_type", "")
        rg = t.get("regime", "")
        if st:
            by_setup.setdefault(st, []).append(t)
        if st and rg:
            by_sr.setdefault((st, rg), []).append(t)

    for st, items in by_setup.items():
        n = len(items)
        wins = [x for x in items if x["status"] == "WIN"]
        losses = [x for x in items if x["status"] == "LOSS"]
        avg_r = sum(float(x.get("r_multiple_net", 0.0)) for x in items) / n
        win_sum = sum(float(x.get("net_pnl_inr", 0.0)) for x in wins)
        loss_abs = abs(sum(float(x.get("net_pnl_inr", 0.0)) for x in losses))
        pf = (win_sum / loss_abs) if loss_abs > 0 else (9.99 if win_sum > 0 else 0.0)

        cur_w = float(weights.get(st, 1.0))
        cur_m = float(risk_mults.get(st, 1.0))

        if n >= 5 and avg_r >= 0.35 and pf >= 1.4:
            new_w = min(1.80, round(max(cur_w, 1.0) + 0.15, 2))
            new_m = min(1.25, max(cur_m, 1.25))
            if new_w != cur_w or new_m != cur_m:
                weights[st] = new_w
                risk_mults[st] = new_m
                actions.append(f"DOUBLED DOWN on {st}: weight {cur_w:.2f} -> {new_w:.2f}, risk {new_m:.2f}x (n={n}, avg R={avg_r:+.2f}, PF={pf:.2f})")
        elif (n >= 5 and avg_r <= -0.45) or (n >= 4 and len(wins) == 0):
            if cur_w > 0.0:
                weights[st] = 0.0
                risk_mults[st] = 0.5
                actions.append(f"QUARANTINED {st} (weight -> 0.0): losing live edge (n={n}, {len(wins)}W/{len(losses)}L, avg R={avg_r:+.2f})")
        elif n >= 5 and avg_r <= -0.20:
            new_w = max(0.40, round(cur_w - 0.15, 2))
            new_m = min(cur_m, 0.65)
            if new_w != cur_w or new_m != cur_m:
                weights[st] = new_w
                risk_mults[st] = new_m
                actions.append(f"TRIMMED {st}: weight {cur_w:.2f} -> {new_w:.2f}, risk {new_m:.2f}x (n={n}, avg R={avg_r:+.2f})")

    # 2. Hard ban losing (setup, regime) pairs
    for (st, rg), items in by_sr.items():
        if len(items) < 4 or (st, rg) in banned_set:
            continue
        avg_r = sum(float(x.get("r_multiple_net", 0.0)) for x in items) / len(items)
        if avg_r <= -0.45:
            banned.append([st, rg])
            banned_set.add((st, rg))
            actions.append(f"BANNED {st} in {rg} regime (n={len(items)}, avg R={avg_r:+.2f})")

    # 3. Drawdown defense mode (2+ red days OR >= 4% drawdown)
    red_streak = _consecutive_red_days(filled)
    green_streak = _consecutive_green_days(filled)
    dd_pct = float(ledger.get("max_drawdown_pct", 0.0))
    if is_fno:
        cur_eq = float(ledger.get("current_equity_inr", 50000.0))
        peak = float(ledger.get("peak_equity_inr", 50000.0))
        dd_pct = ((peak - cur_eq) / peak * 100.0) if peak > 0 else 0.0
    else:
        nse_dd = float((ledger.get("market_stats") or {}).get("NSE", {}).get("max_drawdown_pct", 0.0))
        us_dd = float((ledger.get("market_stats") or {}).get("US", {}).get("max_drawdown_pct", 0.0))
        dd_pct = max(nse_dd, us_dd)

    was_def = bool(lessons.get("defensive_mode", False))
    if (red_streak >= 2 or dd_pct >= 4.0) and not was_def:
        lessons["defensive_mode"] = True
        lessons["max_picks_override"] = 2 if is_fno else 3
        actions.append(f"ACTIVATED DEFENSIVE MODE ({book}): red_streak={red_streak}, dd={dd_pct:.2f}% -> max picks {lessons['max_picks_override']}, +8 min score")
    elif was_def and dd_pct < 2.0 and green_streak >= 2:
        lessons["defensive_mode"] = False
        actions.append(f"EXITED DEFENSIVE MODE ({book}): recovered (dd={dd_pct:.2f}%, {green_streak} green days)")

    if actions:
        lessons["last_updated"] = dt.datetime.now().isoformat(timespec="seconds")
        cl = lessons.setdefault("changelog", [])
        for a in actions:
            cl.append({"date": today, "rule": "accountability_strategist", "detail": a})
        lessons["changelog"] = cl[-60:]
        _save_json(lessons_path, lessons)
        append_accountability_entry(book, f"Post-audit accountability review ({len(filled)} live fills)", actions, today)

        pb_path = ROOT / "playbook" / "playbook.md"
        if pb_path.exists():
            txt = pb_path.read_text(encoding="utf-8").rstrip()
            block = [f"\n### {today} — {book} Accountability Review"] + [f"- {a}" for a in actions]
            pb_path.write_text(txt + "\n" + "\n".join(block) + "\n", encoding="utf-8")

    return actions
