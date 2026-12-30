"""60-day zero-lookahead walk-forward A/B benchmark for day-trader-skill.

Part 1: Benchmarks standalone day-trader-skill setups (2.0R bracket, full costs):
  - DTS_ORB_15M_ORMID (no TM vs with Soft TM gate)
  - DTS_ORB_15M_ORLOW
  - DTS_BREAKOUT_20D
  - DTS_BULL_FLAG
  - DTS_RECLAIM_MA20
  - DTS_OVERSOLD_BOUNCE

Part 2: Direct A/B test of trader-timemachine on our main v2.0.0 active strategies
  (OOS days only, NSE & US separately and combined):
  - Control: Main v2.0.0 without Time Machine
  - Treatment A (Soft TM Gate): drop "Strongly toward the stop" or tm_avg_r < -0.05
  - Treatment B (Strict TM Gate): require tm_avg_r >= 0.0

NEVER touches any live ledger (ledger.json, ledger_fno.json, ledger_dts.json).
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from engine.dts_engine import detect_dts_daily_setups, plan_dts_exit
from engine.market_data import YahooClient, compute_market_breadth, filter_complete_grid_bars
from engine.risk_manager import calculate_leg_pnl_and_charges
from engine.smc_technicals import atr, detect_all_setups
from engine.strategy_lab import NSE_LAB_SYMBOLS, US_LAB_SYMBOLS, _replay_equity_setup, _summarize_r
from engine.time_machine import run_time_machine

ROOT = Path(__file__).resolve().parent.parent


def _load_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _replay_bracket_2r(
    entry: float,
    stop: float,
    target: float,
    after_bars: List[Dict[str, Any]],
    market: str,
    rules: Dict[str, Any],
    flat_by: str,
) -> Optional[float]:
    """Replay a single-target long bracket with exact NSE/US charges & SL-first tie-break."""
    risk_ps = entry - stop
    if entry <= 0 or risk_ps <= 0 or not after_bars:
        return None
    fx = 85.0 if market == "US" else 1.0
    qty = (1000.0 / fx) / risk_ps
    if market == "NSE":
        qty = max(1, int(qty))
        max_q = int((50000.0 * 2.0) / entry)
        if max_q < 1:
            return None
        qty = min(qty, max_q)
    else:
        max_q = (50000.0 * 0.30 / fx) / entry
        qty = min(qty, max_q)
        if qty * entry * fx < 500.0:
            return None
    risk_inr = qty * risk_ps * fx
    if risk_inr <= 0:
        return None

    exit_px = None
    for b in after_bars:
        if b["time"] >= flat_by:
            exit_px = float(b["close"])
            break
        if float(b["low"]) <= stop:
            exit_px = stop
            break
        if float(b["high"]) >= target:
            exit_px = target
            break
    if exit_px is None:
        exit_px = float(after_bars[-1]["close"])
    res = calculate_leg_pnl_and_charges(market, "LONG", entry, exit_px, qty, rules)
    return (res["net_pnl_local"] * fx) / risk_inr


def _run_market_benchmark(
    market: str,
    symbols: List[str],
    rules: Dict[str, Any],
    lessons: Dict[str, Any],
    client: YahooClient,
) -> Dict[str, Any]:
    m_rules = rules["markets"][market]
    uni_data = _load_json(ROOT / "config" / f"universe_{market.lower()}.json")
    uni_by_sym = {x["symbol"]: x for x in uni_data["tickers"]}
    lab_items = [uni_by_sym[s] for s in symbols if s in uni_by_sym]
    idx_sym = "^NSEI" if market == "NSE" else "^GSPC"
    vix_sym = "^INDIAVIX" if market == "NSE" else "^VIX"

    idx_daily, _ = client.fetch_chart(idx_sym, interval="1d", range_str="6mo", market=market)
    idx_5m, _ = client.fetch_chart(idx_sym, interval="5m", range_str="60d", market=market)
    vix_daily, _ = client.fetch_chart(vix_sym, interval="1d", range_str="6mo", market=market)

    daily_map: Dict[str, List[Dict[str, Any]]] = {}
    intra_map: Dict[str, List[Dict[str, Any]]] = {}
    date_counts: Dict[str, int] = {}

    for item in lab_items:
        sym = item["symbol"]
        d_bars, _ = client.fetch_chart(sym, interval="1d", range_str="6mo", market=market)
        i_bars, _ = client.fetch_chart(sym, interval="5m", range_str="60d", market=market)
        i_bars = filter_complete_grid_bars(i_bars, interval_sec=300)
        if d_bars and i_bars:
            daily_map[sym] = d_bars
            intra_map[sym] = i_bars
            per_d: Dict[str, int] = {}
            for b in i_bars:
                per_d[b["date"]] = per_d.get(b["date"], 0) + 1
            for d, cnt in per_d.items():
                if cnt >= 25:
                    date_counts[d] = date_counts.get(d, 0) + 1

    valid_dates = sorted(d for d, c in date_counts.items() if c >= max(5, len(intra_map) // 2))
    if len(valid_dates) < 12:
        return {"market": market, "days_total": len(valid_dates), "error": "Insufficient 60d 5m days"}

    split_idx = max(8, int(len(valid_dates) * 0.65))
    is_dates = set(valid_dates[:split_idx])
    oos_dates = set(valid_dates[split_idx:])
    flat_by = "15:15" if market == "NSE" else "15:55"
    cutoff = "14:00" if market == "NSE" else "14:30"
    scan_time = m_rules["scan_time"]
    min_sl_pct = 0.0060 if market == "NSE" else 0.0035

    by_sd: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for sym, bars in intra_map.items():
        for b in bars:
            by_sd.setdefault((sym, b["date"]), []).append(b)
    idx_by_d: Dict[str, List[Dict[str, Any]]] = {}
    for b in idx_5m:
        idx_by_d.setdefault(b["date"], []).append(b)
    idx_prev_d = {b["date"]: b["close"] for b in idx_daily}
    idx_dates_sorted = sorted(idx_prev_d.keys())

    dts_is: Dict[str, List[float]] = {}
    dts_oos: Dict[str, List[float]] = {}
    ab_ctrl: List[float] = []
    ab_soft: List[float] = []
    ab_strict: List[float] = []
    tm_ok_count = 0

    for d in valid_dates:
        in_oos = d in oos_dates

        # --- Part 1: Standalone DTS Setups (IS + OOS) ---
        for item in lab_items:
            sym = item["symbol"]
            if sym not in intra_map:
                continue
            prev_daily = [b for b in daily_map[sym] if b["date"] < d]
            if len(prev_daily) < 22:
                continue
            sess = by_sd.get((sym, d), [])
            if len(sess) < 10:
                continue
            or_slice = sess[:3]
            or_h = max(float(b["high"]) for b in or_slice)
            or_l = min(float(b["low"]) for b in or_slice)
            if or_h <= or_l:
                continue
            prev_intra = [b for b in intra_map[sym] if b["date"] < d][-30:]
            atr_5m = atr(prev_intra + sess[:3], 14)

            # 1a. Pure 15m ORB (first completed 5m bar closing > ORH)
            orb_idx = None
            for i in range(3, len(sess)):
                if sess[i]["time"] > cutoff:
                    break
                if float(sess[i]["close"]) > or_h:
                    orb_idx = i
                    break
            if orb_idx is not None:
                entry = float(sess[orb_idx]["close"])
                after = sess[orb_idx + 1 :]
                if after and 0.0 < (entry - or_h) / or_h <= 0.025:
                    # or-mid
                    ep_mid = plan_dts_exit(entry, or_h, or_l, atr_5m, market, "DTS_ORB_15M", 2.0)
                    if ep_mid:
                        rv = _replay_bracket_2r(ep_mid["entry_price"], ep_mid["stop_loss"], ep_mid["target_1"], after, market, rules, flat_by)
                        if rv is not None:
                            (dts_oos if in_oos else dts_is).setdefault("DTS_ORB_15M_ORMID", []).append(rv)
                            if in_oos:
                                tm = run_time_machine(
                                    intra_map[sym], market, d, sess[orb_idx]["time"],
                                    ep_mid["entry_price"], ep_mid["stop_loss"], ep_mid["target_1"],
                                    side="LONG", or_minutes=15, stop_rule=ep_mid["stop_rule"],
                                    replays=600, seed=19, window=2, flat_by=flat_by, run_history_orb=False,
                                )
                                if tm.get("ok"):
                                    if (not tm["mc"]["verdict"].startswith("Strongly toward the stop")) and tm["mc"]["avg_r"] >= -0.05:
                                        dts_oos.setdefault("DTS_ORB_15M_ORMID_TM", []).append(rv)
                    # or-low specifically
                    sl_low = or_l
                    rp = (entry - sl_low) / entry
                    if min_sl_pct <= rp <= 0.025:
                        tp_low = round(entry + 2.0 * (entry - sl_low), 2)
                        rv_low = _replay_bracket_2r(entry, sl_low, tp_low, after, market, rules, flat_by)
                        if rv_low is not None:
                            (dts_oos if in_oos else dts_is).setdefault("DTS_ORB_15M_ORLOW", []).append(rv_low)

            # 1b. Daily pre-market setups confirmed by intraday close
            d_closes = [float(b["close"]) for b in prev_daily]
            prev_c = d_closes[-1]
            d_tags = detect_dts_daily_setups(d_closes)
            for tag in d_tags:
                level = max(prev_c, or_h) if tag in ("DTS_BREAKOUT_20D", "DTS_BULL_FLAG") else or_h
                trig_i = None
                for i in range(3, len(sess)):
                    if sess[i]["time"] > cutoff:
                        break
                    if float(sess[i]["close"]) > level:
                        trig_i = i
                        break
                if trig_i is None or trig_i + 1 >= len(sess):
                    continue
                entry = float(sess[trig_i]["close"])
                if not (0.0 < (entry - level) / level <= 0.03):
                    continue
                ep = plan_dts_exit(entry, or_h, or_l, atr_5m, market, tag, 2.0)
                if ep:
                    rv = _replay_bracket_2r(ep["entry_price"], ep["stop_loss"], ep["target_1"], sess[trig_i + 1 :], market, rules, flat_by)
                    if rv is not None:
                        (dts_oos if in_oos else dts_is).setdefault(tag, []).append(rv)

        # --- Part 2: A/B Test Time Machine on Main v2.0.0 Active Strategies (OOS only) ---
        if not in_oos:
            continue
        sliced_intra = {}
        for sym in intra_map:
            prev_b = [b for b in intra_map[sym] if b["date"] < d][-60:]
            day_pre = [b for b in by_sd.get((sym, d), []) if b["time"] <= scan_time]
            if day_pre:
                sliced_intra[sym] = prev_b + day_pre
        if len(sliced_intra) < 4:
            continue
        prev_idx_d = [x for x in idx_dates_sorted if x < d]
        prev_idx_c = idx_prev_d[prev_idx_d[-1]] if prev_idx_d else None
        idx_pre = [b for b in idx_by_d.get(d, []) if b["time"] <= scan_time]
        idx_slice = {}
        if prev_idx_c and idx_pre:
            idx_slice[idx_sym] = [{"date": prev_idx_d[-1], "open": prev_idx_c, "high": prev_idx_c, "low": prev_idx_c, "close": prev_idx_c, "volume": 0}] + idx_pre
        vix_pre = [b for b in vix_daily if b["date"] < d]
        if vix_pre:
            idx_slice[vix_sym] = vix_pre[-2:]

        breadth = compute_market_breadth(
            market=market,
            target_date=d,
            universe_items=lab_items,
            daily_map=daily_map,
            intraday_map=sliced_intra,
            index_map=idx_slice,
            rules_market=m_rules,
        )
        lead = set(breadth.get("leading_sectors", []))
        lag = set(breadth.get("lagging_sectors", []))
        idx_chg = float(breadth.get("primary_index_change_pct", 0.0))

        for item in lab_items:
            sym = item["symbol"]
            if sym not in sliced_intra:
                continue
            after = [b for b in by_sd.get((sym, d), []) if b["time"] > scan_time]
            if len(after) < 5:
                continue
            sec_status = "LEADER" if item["sector"] in lead else ("LAGGARD" if item["sector"] in lag else "NEUTRAL")
            cands = detect_all_setups(
                symbol=sym,
                market=market,
                daily_bars=daily_map[sym],
                intraday_bars=sliced_intra[sym],
                target_date=d,
                shorting_allowed=bool(m_rules["shorting_allowed"]),
                or_bars_count=int(m_rules.get("opening_range_bars_5m", 2)),
                adaptive_params=lessons.get("adaptive_params", {}),
                setup_weights=lessons.get("setup_weights", {}),
                exit_rule=rules["exit_rule"],
                min_rr=float(rules["min_risk_reward"]),
                breadth_regime=breadth["regime"],
                sector_status=sec_status,
                index_chg_pct=idx_chg,
                banned_setup_regimes=lessons.get("banned_setup_regimes", []),
                ignore_quarantine=False,
            )
            if not cands:
                continue
            best = cands[0]
            rv = _replay_equity_setup(best, after, market, rules)
            if rv is None:
                continue
            ab_ctrl.append(rv)
            tm = run_time_machine(
                intra_map[sym], market, d, scan_time,
                float(best["entry_price"]), float(best["stop_loss"]), float(best["target_1"]),
                side=best["direction"], or_minutes=15, stop_rule="pct",
                replays=500, seed=19, window=2, flat_by=flat_by, run_history_orb=False,
            )
            if tm.get("ok"):
                tm_ok_count += 1
                mc = tm["mc"]
                if (not mc["verdict"].startswith("Strongly toward the stop")) and mc["avg_r"] >= -0.05:
                    ab_soft.append(rv)
                if mc["avg_r"] >= 0.0:
                    ab_strict.append(rv)
            else:
                ab_soft.append(rv)
                ab_strict.append(rv)

    all_keys = sorted(set(dts_is.keys()) | set(dts_oos.keys()))
    dts_summary = {
        k: {
            "is": _summarize_r(dts_is.get(k, [])),
            "oos": _summarize_r(dts_oos.get(k, [])),
            "combined": _summarize_r(dts_is.get(k, []) + dts_oos.get(k, [])),
        }
        for k in all_keys
    }

    return {
        "market": market,
        "days_total": len(valid_dates),
        "is_days": len(is_dates),
        "oos_days": len(oos_dates),
        "date_range": f"{valid_dates[0]} to {valid_dates[-1]}",
        "dts_strategies": dts_summary,
        "tm_ab_main_v2_oos": {
            "tm_evaluated": tm_ok_count,
            "control": _summarize_r(ab_ctrl),
            "soft_tm_gate": _summarize_r(ab_soft),
            "strict_tm_gate": _summarize_r(ab_strict),
        },
        "_raw_ab": {"control": ab_ctrl, "soft": ab_soft, "strict": ab_strict},
    }


def _render_md(report: Dict[str, Any]) -> str:
    lines = [
        f"# Day-Trader Skill 60-Day Walk-Forward Benchmark — {report['date']}",
        "",
        f"- **Generated:** {report['generated_at']}",
        "",
    ]
    for label, key in (("India NSE (60d 5m)", "nse"), ("US Equities (60d 5m)", "us")):
        sec = report.get(key, {})
        lines.append(f"## {label} — {sec.get('date_range', 'N/A')} ({sec.get('is_days', 0)} IS / {sec.get('oos_days', 0)} OOS days)")
        lines.append("### Standalone Day-Trader Skill Setups (2.0R bracket, after charges)")
        lines.append("| Setup | IS n | IS Avg R | OOS n | OOS Avg R | OOS PF | OOS WR |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")
        for st, d in sorted((sec.get("dts_strategies") or {}).items(), key=lambda kv: kv[1]["oos"]["avg_r"], reverse=True):
            lines.append(
                f"| `{st}` | {d['is']['trades']} | {d['is']['avg_r']:+.3f}R | {d['oos']['trades']} "
                f"| {d['oos']['avg_r']:+.3f}R | {d['oos']['profit_factor']:.2f} | {d['oos']['win_rate_pct']:.1f}% |"
            )
        lines.append("")
        ab = sec.get("tm_ab_main_v2_oos") or {}
        lines.append("### Time Machine A/B on Main v2.0.0 Active Strategies (OOS)")
        lines.append("| Variant | Trades | Win Rate | Avg R | Total R | Profit Factor |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        for vlabel, vkey in (("Control (No TM Gate)", "control"), ("Soft TM Gate", "soft_tm_gate"), ("Strict TM Gate (>=0R)", "strict_tm_gate")):
            m = ab.get(vkey) or {}
            lines.append(
                f"| {vlabel} | {m.get('trades', 0)} | {m.get('win_rate_pct', 0):.1f}% "
                f"| {m.get('avg_r', 0):+.3f}R | {m.get('total_r', 0):+.2f}R | {m.get('profit_factor', 0):.2f} |"
            )
        lines.append("")

    comb = report.get("combined_tm_ab_oos") or {}
    lines.append("## Combined (NSE + US) Time Machine A/B on Main v2.0.0 (OOS)")
    lines.append("| Variant | Trades | Win Rate | Avg R | Total R | Profit Factor |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for vlabel, vkey in (("Control (No TM Gate)", "control"), ("Soft TM Gate", "soft_tm_gate"), ("Strict TM Gate (>=0R)", "strict_tm_gate")):
        m = comb.get(vkey) or {}
        lines.append(
            f"| {vlabel} | {m.get('trades', 0)} | {m.get('win_rate_pct', 0):.1f}% "
            f"| {m.get('avg_r', 0):+.3f}R | {m.get('total_r', 0):+.2f}R | {m.get('profit_factor', 0):.2f} |"
        )
    lines.append("")
    lines.append("## Adoption Decisions")
    for dec in report.get("adoption_decisions", []):
        lines.append(f"- {dec}")
    return "\n".join(lines) + "\n"


def run_dts_benchmark() -> Dict[str, Any]:
    """Run full 60-day benchmark across NSE and US and record results."""
    rules = _load_json(ROOT / "config" / "rules.json")
    lessons = _load_json(ROOT / "playbook" / "lessons.json")
    client = YahooClient(min_delay=0.05)

    nse_res = _run_market_benchmark("NSE", NSE_LAB_SYMBOLS, rules, lessons, client)
    us_res = _run_market_benchmark("US", US_LAB_SYMBOLS, rules, lessons, client)

    raw_n = nse_res.pop("_raw_ab", {"control": [], "soft": [], "strict": []})
    raw_u = us_res.pop("_raw_ab", {"control": [], "soft": [], "strict": []})

    comb_ctrl = _summarize_r(raw_n["control"] + raw_u["control"])
    comb_soft = _summarize_r(raw_n["soft"] + raw_u["soft"])
    comb_strict = _summarize_r(raw_n["strict"] + raw_u["strict"])

    decisions: List[str] = []
    # Evaluate Time Machine gate objectively
    ctrl_n = comb_ctrl["trades"]
    soft_ok = (
        ctrl_n >= 10
        and comb_soft["trades"] >= max(5, int(ctrl_n * 0.30))
        and comb_soft["avg_r"] > comb_ctrl["avg_r"]
        and comb_soft["profit_factor"] >= comb_ctrl["profit_factor"]
    )
    strict_ok = (
        ctrl_n >= 10
        and comb_strict["trades"] >= max(5, int(ctrl_n * 0.30))
        and comb_strict["avg_r"] > comb_ctrl["avg_r"]
        and comb_strict["profit_factor"] >= comb_ctrl["profit_factor"]
    )
    if strict_ok and comb_strict["avg_r"] >= comb_soft["avg_r"]:
        decisions.append(
            f"ADOPT Strict Time Machine Gate: OOS {comb_ctrl['avg_r']:+.3f}R (PF {comb_ctrl['profit_factor']:.2f}) -> "
            f"{comb_strict['avg_r']:+.3f}R (PF {comb_strict['profit_factor']:.2f}), {comb_strict['trades']}/{ctrl_n} trades kept"
        )
    elif soft_ok:
        decisions.append(
            f"ADOPT Soft Time Machine Gate: OOS {comb_ctrl['avg_r']:+.3f}R (PF {comb_ctrl['profit_factor']:.2f}) -> "
            f"{comb_soft['avg_r']:+.3f}R (PF {comb_soft['profit_factor']:.2f}), {comb_soft['trades']}/{ctrl_n} trades kept"
        )
    else:
        decisions.append(
            f"KEEP Time Machine ADVISORY ONLY in main engine: control {comb_ctrl['avg_r']:+.3f}R (PF {comb_ctrl['profit_factor']:.2f}, n={ctrl_n}), "
            f"soft {comb_soft['avg_r']:+.3f}R (PF {comb_soft['profit_factor']:.2f}, n={comb_soft['trades']}), "
            f"strict {comb_strict['avg_r']:+.3f}R (PF {comb_strict['profit_factor']:.2f}, n={comb_strict['trades']})"
        )

    # Check standalone DTS setups for promotion criteria: OOS avg_r >= +0.05, PF >= 1.10, n >= 5
    candidates_for_main: List[str] = []
    for st in ("DTS_ORB_15M_ORMID", "DTS_ORB_15M_ORLOW", "DTS_BREAKOUT_20D", "DTS_BULL_FLAG", "DTS_RECLAIM_MA20", "DTS_OVERSOLD_BOUNCE"):
        passed_mkts = []
        for mlabel, sec in (("NSE", nse_res), ("US", us_res)):
            oos = ((sec.get("dts_strategies") or {}).get(st) or {}).get("oos") or {}
            if oos.get("trades", 0) >= 5 and oos.get("avg_r", -9) >= 0.05 and oos.get("profit_factor", 0) >= 1.10:
                passed_mkts.append(f"{mlabel} {oos['avg_r']:+.3f}R PF {oos['profit_factor']:.2f} n={oos['trades']}")
        if passed_mkts:
            candidates_for_main.append(st)
            decisions.append(f"PROMOTE {st} candidate: " + ", ".join(passed_mkts))
        else:
            decisions.append(f"KEEP {st} in separate DTS book only (did not meet OOS >= +0.05R & PF >= 1.10, n>=5)")

    report = {
        "date": dt.date.today().isoformat(),
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "nse": nse_res,
        "us": us_res,
        "combined_tm_ab_oos": {
            "control": comb_ctrl,
            "soft_tm_gate": comb_soft,
            "strict_tm_gate": comb_strict,
        },
        "promoted_setups": candidates_for_main,
        "tm_gate_winner": "STRICT" if (strict_ok and comb_strict["avg_r"] >= comb_soft["avg_r"]) else ("SOFT" if soft_ok else "ADVISORY_ONLY"),
        "adoption_decisions": decisions,
    }
    _save_json(ROOT / "data" / "dts_benchmark_report.json", report)
    (ROOT / "reports" / "dts_benchmark_latest.md").write_text(_render_md(report), encoding="utf-8")
    return report
