"""Walk-forward autonomous strategy lab (60-day 5m In-Sample vs Out-of-Sample).

Benchmarks all 9 stock strategies (NSE & US separately) and all 5 Indian F&O
option-buying strategies independently with exact 2.0R/3.0R exits, SL-first
tie-breaking, minute-by-minute Theta decay (F&O), and full realistic costs.

Promotes OOS winners (doubles down), keeps neutral setups active, quarantines
consistently negative strategies (weight = 0.0) and losing (setup, regime) pairs.
NEVER touches data/ledger.json or data/ledger_fno.json.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from engine.fno_engine import (
    _bar_option_ohlc,
    _detect_all_fno_signals,
    _years_to_expiry,
    bs_option_price,
    calculate_fno_charges,
    next_expiry_date,
)
from engine.market_data import YahooClient, compute_market_breadth
from engine.risk_manager import calculate_leg_pnl_and_charges
from engine.smc_technicals import detect_all_setups
from engine.strategist import append_accountability_entry

ROOT = Path(__file__).resolve().parent.parent

NSE_LAB_SYMBOLS = [
    "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS",
    "SBIN.NS", "LT.NS", "ITC.NS", "AXISBANK.NS", "KOTAKBANK.NS",
    "MARUTI.NS", "SUNPHARMA.NS", "HCLTECH.NS", "M&M.NS", "TATASTEEL.NS",
    "ADANIPORTS.NS", "TRENT.NS", "CIPLA.NS", "DLF.NS", "SIEMENS.NS",
]

US_LAB_SYMBOLS = [
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL",
    "META", "AVGO", "LLY", "JPM", "V",
    "MA", "COST", "NFLX", "AMD", "ORCL",
    "CRM", "PANW", "CAT", "WMT", "PLTR",
]

FNO_LAB_SYMBOLS = ["^NSEI", "^NSEBANK", "RELIANCE.NS", "HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS", "INFY.NS", "LT.NS"]


def _load_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _summarize_r(r_vals: List[float]) -> Dict[str, Any]:
    if not r_vals:
        return {"trades": 0, "wins": 0, "losses": 0, "win_rate_pct": 0.0, "avg_r": 0.0, "total_r": 0.0, "profit_factor": 0.0}
    wins = [x for x in r_vals if x > 0.02]
    losses = [x for x in r_vals if x < -0.02]
    w_sum = sum(wins)
    l_abs = abs(sum(losses))
    pf = round(w_sum / l_abs, 2) if l_abs > 0 else (9.99 if w_sum > 0 else 0.0)
    return {
        "trades": len(r_vals),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(r_vals) * 100.0, 1),
        "avg_r": round(sum(r_vals) / len(r_vals), 3),
        "total_r": round(sum(r_vals), 2),
        "profit_factor": pf,
    }


def _replay_equity_setup(
    setup: Dict[str, Any],
    after_bars: List[Dict[str, Any]],
    market: str,
    rules: Dict[str, Any],
    equity_base: float = 50000.0,
) -> Optional[float]:
    """Simulate a single setup forward on remaining bars; return net R-multiple or None if NO_FILL."""
    m_rules = rules["markets"][market]
    cutoff = m_rules["entry_cutoff"]
    sq_off = m_rules["square_off"]
    direction = setup["direction"]
    etype = setup["entry_type"]
    target = float(setup["entry_price"])
    sl = float(setup["stop_loss"])
    t1 = float(setup["target_1"])
    t2 = float(setup["target_2"])
    risk_ps = abs(target - sl)
    if risk_ps <= 0:
        return None
    # Normalized ~₹1,000 risk position (USD converted with 85.0 nominal for relative R)
    fx = 85.0 if market == "US" else 1.0
    qty = (1000.0 / fx) / risk_ps
    if market == "NSE":
        qty = max(1, int(qty))
        # Realistic NSE cap
        max_q = int((equity_base * 1.1) / target)
        if max_q < 1:
            return None
        qty = min(qty, max_q)
    else:
        max_q = (equity_base * 0.25 / fx) / target
        qty = min(qty, max_q)
        if qty * target * fx < 500.0:
            return None
    actual_risk_inr = qty * risk_ps * fx
    if actual_risk_inr <= 0:
        return None

    entry_fill: Optional[float] = None
    active_sl = sl
    t1_hit = False
    pending_be = False
    qty_open = float(qty)
    net_local = 0.0

    for bar in after_bars:
        bt = bar["time"]
        if entry_fill is None:
            if bt > cutoff:
                return None
            if etype == "LIMIT_PULLBACK":
                if (direction == "LONG" and bar["low"] <= target) or (direction == "SHORT" and bar["high"] >= target):
                    entry_fill = min(bar["open"], target) if direction == "LONG" else max(bar["open"], target)
            else:
                if (direction == "LONG" and bar["high"] >= target) or (direction == "SHORT" and bar["low"] <= target):
                    entry_fill = max(bar["open"], target) if direction == "LONG" else min(bar["open"], target)
            continue

        if pending_be:
            active_sl = entry_fill
            pending_be = False

        if bt >= sq_off:
            res = calculate_leg_pnl_and_charges(market, direction, entry_fill, bar["close"], qty_open, rules)
            net_local += res["net_pnl_local"]
            qty_open = 0.0
            break

        sl_touch = (bar["low"] <= active_sl) if direction == "LONG" else (bar["high"] >= active_sl)
        t1_touch = (bar["high"] >= t1) if direction == "LONG" else (bar["low"] <= t1)
        t2_touch = (bar["high"] >= t2) if direction == "LONG" else (bar["low"] <= t2)

        if sl_touch and not t1_hit:
            res = calculate_leg_pnl_and_charges(market, direction, entry_fill, active_sl, qty_open, rules)
            net_local += res["net_pnl_local"]
            qty_open = 0.0
            break
        if t1_hit:
            if sl_touch:
                res = calculate_leg_pnl_and_charges(market, direction, entry_fill, active_sl, qty_open, rules)
                net_local += res["net_pnl_local"]
                qty_open = 0.0
                break
            if t2_touch:
                res = calculate_leg_pnl_and_charges(market, direction, entry_fill, t2, qty_open, rules)
                net_local += res["net_pnl_local"]
                qty_open = 0.0
                break
        elif t1_touch:
            if market == "NSE" and int(qty) <= 1:
                if t2_touch:
                    res = calculate_leg_pnl_and_charges(market, direction, entry_fill, t2, qty_open, rules)
                    net_local += res["net_pnl_local"]
                    qty_open = 0.0
                    break
            else:
                half = round(qty_open * 0.5, 4) if market == "US" else max(1, int(qty_open) // 2)
                res = calculate_leg_pnl_and_charges(market, direction, entry_fill, t1, half, rules)
                net_local += res["net_pnl_local"]
                qty_open -= half
                t1_hit = True
                if qty_open <= 0:
                    break
                pending_be = True

    if entry_fill is None:
        return None
    if qty_open > 0 and after_bars:
        res = calculate_leg_pnl_and_charges(market, direction, entry_fill, after_bars[-1]["close"], qty_open, rules)
        net_local += res["net_pnl_local"]
    return (net_local * fx) / actual_risk_inr


def _run_equity_lab(market: str, symbols: List[str], rules: Dict[str, Any], client: YahooClient) -> Dict[str, Any]:
    m_rules = rules["markets"][market]
    uni_data = _load_json(ROOT / "config" / f"universe_{market.lower()}.json")
    uni_by_sym = {x["symbol"]: x for x in uni_data["tickers"]}
    lab_items = [uni_by_sym[s] for s in symbols if s in uni_by_sym]
    idx_sym = "^NSEI" if market == "NSE" else "^GSPC"
    vix_sym = "^INDIAVIX" if market == "NSE" else "^VIX"

    idx_daily, _ = client.fetch_chart(idx_sym, interval="1d", range_str="6mo", market=market)
    idx_5m, _ = client.fetch_chart(idx_sym, interval="5m", range_str="60d", market=market)
    vix_daily, _ = client.fetch_chart(vix_sym, interval="1d", range_str="6mo", market=market)
    if len(idx_5m) < 200:
        idx_5m, _ = client.fetch_chart(idx_sym, interval="5m", range_str="1mo", market=market)

    daily_map: Dict[str, List[Dict[str, Any]]] = {}
    intra_map: Dict[str, List[Dict[str, Any]]] = {}
    date_counts: Dict[str, int] = {}

    for item in lab_items:
        sym = item["symbol"]
        d_bars, _ = client.fetch_chart(sym, interval="1d", range_str="6mo", market=market)
        i_bars, _ = client.fetch_chart(sym, interval="5m", range_str="60d", market=market)
        if not i_bars:
            i_bars, _ = client.fetch_chart(sym, interval="5m", range_str="1mo", market=market)
        if d_bars and i_bars:
            daily_map[sym] = d_bars
            intra_map[sym] = i_bars
            per_d: Dict[str, int] = {}
            for b in i_bars:
                per_d[b["date"]] = per_d.get(b["date"], 0) + 1
            for d, cnt in per_d.items():
                if cnt >= 20:
                    date_counts[d] = date_counts.get(d, 0) + 1

    valid_dates = sorted(d for d, c in date_counts.items() if c >= max(5, len(intra_map) // 2))
    if len(valid_dates) < 6:
        return {"market": market, "days": len(valid_dates), "error": "Insufficient intraday days"}

    split_idx = max(3, int(len(valid_dates) * 0.65))
    is_dates = set(valid_dates[:split_idx])
    oos_dates = set(valid_dates[split_idx:])
    scan_time = m_rules["scan_time"]

    is_r: Dict[str, List[float]] = {}
    oos_r: Dict[str, List[float]] = {}
    sr_r: Dict[Tuple[str, str], List[float]] = {}

    # Pre-index intraday bars by (sym, date)
    by_sd: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for sym, bars in intra_map.items():
        for b in bars:
            by_sd.setdefault((sym, b["date"]), []).append(b)
    idx_by_d: Dict[str, List[Dict[str, Any]]] = {}
    for b in idx_5m:
        idx_by_d.setdefault(b["date"], []).append(b)
    idx_prev_d = {b["date"]: b["close"] for b in idx_daily}
    idx_dates_sorted = sorted(idx_prev_d.keys())

    for d in valid_dates:
        # Zero-lookahead slice up to scan_time
        sliced_intra = {}
        for sym in intra_map:
            prev_bars = [b for b in intra_map[sym] if b["date"] < d][-60:]
            day_pre = [b for b in by_sd.get((sym, d), []) if b["time"] <= scan_time]
            if day_pre:
                sliced_intra[sym] = prev_bars + day_pre
        if len(sliced_intra) < 4:
            continue

        prev_idx_dates = [x for x in idx_dates_sorted if x < d]
        prev_idx_c = idx_prev_d[prev_idx_dates[-1]] if prev_idx_dates else None
        idx_pre = [b for b in idx_by_d.get(d, []) if b["time"] <= scan_time]
        idx_map_slice = {}
        if prev_idx_c and idx_pre:
            idx_map_slice[idx_sym] = [{"date": prev_idx_dates[-1], "open": prev_idx_c, "high": prev_idx_c, "low": prev_idx_c, "close": prev_idx_c, "volume": 0}] + idx_pre
        vix_pre = [b for b in vix_daily if b["date"] < d]
        if vix_pre:
            idx_map_slice[vix_sym] = vix_pre[-2:]

        breadth = compute_market_breadth(
            market=market,
            target_date=d,
            universe_items=lab_items,
            daily_map=daily_map,
            intraday_map=sliced_intra,
            index_map=idx_map_slice,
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
                adaptive_params={"atr_sl_buffer": 0.25, "limit_entry_offset_atr": 0.30, "min_rvol": 1.15},
                setup_weights={},
                exit_rule=rules["exit_rule"],
                min_rr=float(rules["min_risk_reward"]),
                breadth_regime=breadth["regime"],
                sector_status=sec_status,
                index_chg_pct=idx_chg,
                ignore_quarantine=True,
            )
            for c in cands:
                r_val = _replay_equity_setup(c, after, market, rules)
                if r_val is None:
                    continue
                st = c["setup_type"]
                if d in is_dates:
                    is_r.setdefault(st, []).append(r_val)
                else:
                    oos_r.setdefault(st, []).append(r_val)
                sr_r.setdefault((st, breadth["regime"]), []).append(r_val)

    all_setups = sorted(set(is_r.keys()) | set(oos_r.keys()))
    summary = {}
    for st in all_setups:
        s_is = _summarize_r(is_r.get(st, []))
        s_oos = _summarize_r(oos_r.get(st, []))
        comb = _summarize_r(is_r.get(st, []) + oos_r.get(st, []))
        summary[st] = {"is": s_is, "oos": s_oos, "combined": comb}

    bad_sr = []
    for (st, rg), vals in sr_r.items():
        if len(vals) >= 6:
            avg_r = sum(vals) / len(vals)
            if avg_r <= -0.35:
                bad_sr.append({"setup": st, "regime": rg, "trades": len(vals), "avg_r": round(avg_r, 3)})

    return {
        "market": market,
        "days_total": len(valid_dates),
        "is_days": len(is_dates),
        "oos_days": len(oos_dates),
        "date_range": f"{valid_dates[0]} to {valid_dates[-1]}",
        "strategies": summary,
        "weak_setup_regimes": bad_sr,
    }


def _run_fno_lab(rules: Dict[str, Any], client: YahooClient) -> Dict[str, Any]:
    fno_rules = rules["fno"]
    uni = _load_json(ROOT / "config" / "universe_fno.json")
    items = [x for x in uni["underlyings"] if x["symbol"] in FNO_LAB_SYMBOLS]
    vix_daily, _ = client.fetch_chart("^INDIAVIX", interval="1d", range_str="6mo", market="NSE")
    vix_by_d = {b["date"]: b["close"] for b in vix_daily}
    vix_dates = sorted(vix_by_d.keys())

    daily_map: Dict[str, List[Dict[str, Any]]] = {}
    intra_map: Dict[str, List[Dict[str, Any]]] = {}
    date_counts: Dict[str, int] = {}

    for item in items:
        sym = item["symbol"]
        d_bars, _ = client.fetch_chart(sym, interval="1d", range_str="6mo", market="NSE")
        i_bars, _ = client.fetch_chart(sym, interval="5m", range_str="60d", market="NSE")
        if not i_bars:
            i_bars, _ = client.fetch_chart(sym, interval="5m", range_str="1mo", market="NSE")
        if d_bars and i_bars:
            daily_map[sym] = d_bars
            intra_map[sym] = i_bars
            per_d: Dict[str, int] = {}
            for b in i_bars:
                per_d[b["date"]] = per_d.get(b["date"], 0) + 1
            for d, cnt in per_d.items():
                if cnt >= 20:
                    date_counts[d] = date_counts.get(d, 0) + 1

    valid_dates = sorted(d for d, c in date_counts.items() if c >= 3)
    if len(valid_dates) < 6:
        return {"market": "FNO", "days_total": len(valid_dates), "error": "Insufficient intraday days"}

    split_idx = max(3, int(len(valid_dates) * 0.65))
    is_dates = set(valid_dates[:split_idx])
    oos_dates = set(valid_dates[split_idx:])
    scan_time = fno_rules.get("scan_time", "09:25")
    cutoff = fno_rules.get("entry_cutoff", "14:00")
    sq_off = fno_rules.get("square_off", "15:15")
    r_rate = float(fno_rules.get("risk_free_rate", 0.065))

    by_sd: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for sym, bars in intra_map.items():
        for b in bars:
            by_sd.setdefault((sym, b["date"]), []).append(b)

    is_r: Dict[str, List[float]] = {}
    oos_r: Dict[str, List[float]] = {}

    for d in valid_dates:
        pv = [x for x in vix_dates if x < d]
        vix_val = float(vix_by_d[pv[-1]]) if pv else 14.0
        for item in items:
            sym = item["symbol"]
            if sym not in intra_map:
                continue
            prev_bars = [b for b in intra_map[sym] if b["date"] < d][-60:]
            day_pre = [b for b in by_sd.get((sym, d), []) if b["time"] <= scan_time]
            after = [b for b in by_sd.get((sym, d), []) if b["time"] > scan_time]
            if not day_pre or len(after) < 5:
                continue
            cands = _detect_all_fno_signals(daily_map[sym], prev_bars + day_pre, d, {}, ignore_quarantine=True)
            step = float(item["strike_step"])
            lot_size = int(item["lot_size"])
            sigma = max(0.08, (vix_val / 100.0) * float(item["iv_mult"]))
            expiry = next_expiry_date(d, scan_time, item["expiry_type"])
            t_y0 = _years_to_expiry(d, scan_time, expiry)

            for sig in cands:
                strike = round(sig["trigger_spot"] / step) * step
                ep = bs_option_price(sig["trigger_spot"], strike, t_y0, r_rate, sigma, sig["option_type"])
                if ep < 15.0 or (ep * lot_size) > 35000.0:
                    continue
                sl_pts = max(ep * 0.14, min(ep * 0.35, 1000.0 / lot_size))
                risk_inr = sl_pts * lot_size
                if risk_inr <= 0:
                    continue

                entry_fill: Optional[float] = None
                active_sl = ep - sl_pts
                t1_hit = False
                pending_be = False
                be_trig = ep + sl_pts * 1.5
                t_px = ep + sl_pts * 2.5
                exit_px: Optional[float] = None

                for bar in after:
                    opt = _bar_option_ohlc(bar, strike, r_rate, sigma, sig["option_type"], expiry)
                    if entry_fill is None:
                        if bar["time"] > cutoff:
                            break
                        trig = sig["trigger_spot"]
                        if (sig["option_type"] == "CE" and bar["high"] >= trig) or (sig["option_type"] == "PE" and bar["low"] <= trig):
                            ty = _years_to_expiry(bar["date"], bar["time"], expiry)
                            entry_fill = bs_option_price(trig, strike, ty, r_rate, sigma, sig["option_type"])
                            active_sl = max(0.5, entry_fill - sl_pts)
                            be_trig = entry_fill + sl_pts * 1.5
                            t_px = entry_fill + sl_pts * 2.5
                        continue
                    if pending_be:
                        active_sl = entry_fill
                        pending_be = False
                    if bar["time"] >= sq_off:
                        exit_px = opt["close"]
                        break
                    if opt["low"] <= active_sl:
                        exit_px = active_sl
                        break
                    if opt["high"] >= t_px:
                        exit_px = t_px
                        break
                    if not t1_hit and opt["high"] >= be_trig:
                        t1_hit = True
                        pending_be = True

                if entry_fill is None:
                    continue
                if exit_px is None:
                    exit_px = _bar_option_ohlc(after[-1], strike, r_rate, sigma, sig["option_type"], expiry)["close"]
                res = calculate_fno_charges(entry_fill, exit_px, lot_size, fno_rules)
                rv = res["net_pnl_inr"] / risk_inr
                st = sig["setup_type"]
                if d in is_dates:
                    is_r.setdefault(st, []).append(rv)
                else:
                    oos_r.setdefault(st, []).append(rv)

    summary = {}
    for st in sorted(set(is_r.keys()) | set(oos_r.keys())):
        summary[st] = {
            "is": _summarize_r(is_r.get(st, [])),
            "oos": _summarize_r(oos_r.get(st, [])),
            "combined": _summarize_r(is_r.get(st, []) + oos_r.get(st, [])),
        }

    return {
        "market": "FNO",
        "days_total": len(valid_dates),
        "is_days": len(is_dates),
        "oos_days": len(oos_dates),
        "date_range": f"{valid_dates[0]} to {valid_dates[-1]}",
        "strategies": summary,
    }


def _classify_and_apply_equity(nse_res: Dict[str, Any], us_res: Dict[str, Any], apply_updates: bool) -> Tuple[Dict[str, str], List[str]]:
    lessons_path = ROOT / "playbook" / "lessons.json"
    lessons = _load_json(lessons_path)
    weights = lessons.setdefault("setup_weights", {})
    risk_mults = lessons.setdefault("setup_risk_multipliers", {})
    banned = lessons.setdefault("banned_setup_regimes", [])
    banned_set = {(str(a), str(b)) for a, b in banned if a and b}

    # Combine NSE + US OOS/IS metrics per setup
    all_keys = sorted(set((nse_res.get("strategies") or {}).keys()) | set((us_res.get("strategies") or {}).keys()))
    statuses: Dict[str, str] = {}
    actions: List[str] = []
    scored: List[Tuple[str, float, float, int]] = []

    for st in all_keys:
        ns = (nse_res.get("strategies") or {}).get(st, {"is": _summarize_r([]), "oos": _summarize_r([]), "combined": _summarize_r([])})
        us = (us_res.get("strategies") or {}).get(st, {"is": _summarize_r([]), "oos": _summarize_r([]), "combined": _summarize_r([])})
        n_oos = ns["oos"]["trades"] + us["oos"]["trades"]
        n_comb = ns["combined"]["trades"] + us["combined"]["trades"]
        avg_oos = ((ns["oos"]["total_r"] + us["oos"]["total_r"]) / n_oos) if n_oos > 0 else 0.0
        avg_is = ((ns["is"]["total_r"] + us["is"]["total_r"]) / max(1, ns["is"]["trades"] + us["is"]["trades"]))
        avg_comb = ((ns["combined"]["total_r"] + us["combined"]["total_r"]) / n_comb) if n_comb > 0 else 0.0
        scored.append((st, avg_oos, avg_is, n_comb))

        if n_oos >= 4 and avg_oos >= 0.12 and avg_comb >= 0.0:
            statuses[st] = "DOUBLED_DOWN"
            weights[st] = 1.45
            risk_mults[st] = 1.20
            actions.append(f"DOUBLED DOWN {st}: OOS {avg_oos:+.2f}R (n={n_oos}), comb {avg_comb:+.2f}R (n={n_comb})")
        elif n_comb >= 5 and avg_is <= -0.15 and avg_oos <= -0.15:
            statuses[st] = "QUARANTINED"
            weights[st] = 0.0
            risk_mults[st] = 0.50
            actions.append(f"QUARANTINED {st}: IS {avg_is:+.2f}R & OOS {avg_oos:+.2f}R (n={n_comb})")
        else:
            statuses[st] = "ACTIVE"
            weights[st] = 1.0 if avg_comb >= -0.10 else 0.80
            risk_mults[st] = 1.0 if avg_comb >= -0.10 else 0.80

    # Safety floor: never quarantine 100% of strategies
    if all_keys and all(statuses.get(k) == "QUARANTINED" for k in all_keys):
        scored.sort(key=lambda x: x[1], reverse=True)
        for st, avg_oos, _ais, _nc in scored[:2]:
            statuses[st] = "ACTIVE"
            weights[st] = 0.75
            risk_mults[st] = 0.60
            actions.append(f"SAFETY KEEP {st}: all strategies OOS negative, keeping top 2 at 0.60x risk (OOS {avg_oos:+.2f}R)")

    # Weak (setup, regime) pairs
    for res in (nse_res, us_res):
        for item in res.get("weak_setup_regimes", []):
            key = (item["setup"], item["regime"])
            if key not in banned_set:
                banned.append([item["setup"], item["regime"]])
                banned_set.add(key)
                actions.append(f"BANNED {item['setup']} in {item['regime']} ({res['market']} lab avg {item['avg_r']:+.2f}R, n={item['trades']})")

    if apply_updates:
        lessons["strategy_statuses"] = statuses
        old_v = str(lessons.get("version", "1.1.0")).split(".")
        new_v = "2.0.0" if int(old_v[0]) < 2 else f"{old_v[0]}.{int(old_v[1])+1}.0"
        lessons["version"] = new_v
        lessons["last_updated"] = dt.datetime.now().isoformat(timespec="seconds")
        cl = lessons.setdefault("changelog", [])
        today = dt.date.today().isoformat()
        cl.append({"date": today, "rule": "walk_forward_evolution", "detail": f"v{new_v} 60d lab calibrated: {sum(1 for v in statuses.values() if v=='DOUBLED_DOWN')} doubled down, {sum(1 for v in statuses.values() if v=='QUARANTINED')} quarantined, {len(banned)} regime bans"})
        lessons["changelog"] = cl[-60:]
        _save_json(lessons_path, lessons)

    return statuses, actions


def _classify_and_apply_fno(fno_res: Dict[str, Any], apply_updates: bool) -> Tuple[Dict[str, str], List[str]]:
    lessons_path = ROOT / "playbook" / "lessons_fno.json"
    lessons = _load_json(lessons_path)
    weights = lessons.setdefault("setup_weights", {})
    risk_mults = lessons.setdefault("setup_risk_multipliers", {})
    statuses: Dict[str, str] = {}
    actions: List[str] = []
    scored: List[Tuple[str, float, int]] = []

    strats = fno_res.get("strategies") or {}
    for st, d in sorted(strats.items()):
        n_oos = d["oos"]["trades"]
        n_comb = d["combined"]["trades"]
        avg_oos = d["oos"]["avg_r"]
        avg_is = d["is"]["avg_r"]
        avg_comb = d["combined"]["avg_r"]
        scored.append((st, avg_oos, n_comb))

        if n_oos >= 3 and avg_oos >= 0.12 and avg_comb >= 0.0:
            statuses[st] = "DOUBLED_DOWN"
            weights[st] = 1.45
            risk_mults[st] = 1.20
            actions.append(f"F&O DOUBLED DOWN {st}: OOS {avg_oos:+.2f}R (n={n_oos}), comb {avg_comb:+.2f}R")
        elif n_comb >= 5 and avg_is <= -0.15 and avg_oos <= -0.15:
            statuses[st] = "QUARANTINED"
            weights[st] = 0.0
            risk_mults[st] = 0.50
            actions.append(f"F&O QUARANTINED {st}: IS {avg_is:+.2f}R & OOS {avg_oos:+.2f}R (n={n_comb})")
        else:
            statuses[st] = "ACTIVE"
            weights[st] = 1.0 if avg_comb >= -0.10 else 0.80
            risk_mults[st] = 1.0 if avg_comb >= -0.10 else 0.80

    if strats and all(statuses.get(k) == "QUARANTINED" for k in strats):
        scored.sort(key=lambda x: x[1], reverse=True)
        for st, avg_oos, _nc in scored[:2]:
            statuses[st] = "ACTIVE"
            weights[st] = 0.75
            risk_mults[st] = 0.60
            actions.append(f"F&O SAFETY KEEP {st}: keeping top 2 at 0.60x risk (OOS {avg_oos:+.2f}R)")

    if apply_updates:
        lessons["strategy_statuses"] = statuses
        old_v = str(lessons.get("version", "1.0.0")).split(".")
        new_v = "2.0.0" if int(old_v[0]) < 2 else f"{old_v[0]}.{int(old_v[1])+1}.0"
        lessons["version"] = new_v
        lessons["last_updated"] = dt.datetime.now().isoformat(timespec="seconds")
        cl = lessons.setdefault("changelog", [])
        today = dt.date.today().isoformat()
        cl.append({"date": today, "rule": "walk_forward_evolution", "detail": f"v{new_v} 60d F&O lab calibrated: {sum(1 for v in statuses.values() if v=='DOUBLED_DOWN')} doubled down, {sum(1 for v in statuses.values() if v=='QUARANTINED')} quarantined"})
        lessons["changelog"] = cl[-60:]
        _save_json(lessons_path, lessons)

    return statuses, actions


def _render_lab_md(report: Dict[str, Any]) -> str:
    lines = [
        f"# Autonomous Walk-Forward Strategy Lab — {report['date']}",
        "",
        f"- **Generated:** {report['generated_at']}",
        f"- **Equity Statuses:** {sum(1 for v in report['equity_statuses'].values() if v=='DOUBLED_DOWN')} doubled down · {sum(1 for v in report['equity_statuses'].values() if v=='ACTIVE')} active · {sum(1 for v in report['equity_statuses'].values() if v=='QUARANTINED')} quarantined",
        f"- **F&O Statuses:** {sum(1 for v in report['fno_statuses'].values() if v=='DOUBLED_DOWN')} doubled down · {sum(1 for v in report['fno_statuses'].values() if v=='ACTIVE')} active · {sum(1 for v in report['fno_statuses'].values() if v=='QUARANTINED')} quarantined",
        "",
    ]
    for label, section in (("India NSE (60d 5m)", report["nse"]), ("US Equities (60d 5m)", report["us"]), ("Indian F&O Options (60d 5m)", report["fno"])):
        lines.append(f"## {label} — {section.get('date_range', 'N/A')} ({section.get('days_total', 0)} days: {section.get('is_days', 0)} IS / {section.get('oos_days', 0)} OOS)")
        lines.append("| Strategy | IS n | IS Avg R | OOS n | OOS Avg R | OOS PF | Comb Avg R |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")
        for st, d in sorted((section.get("strategies") or {}).items(), key=lambda kv: kv[1]["oos"]["avg_r"], reverse=True):
            lines.append(
                f"| `{st}` | {d['is']['trades']} | {d['is']['avg_r']:+.2f}R | {d['oos']['trades']} | {d['oos']['avg_r']:+.2f}R | {d['oos']['profit_factor']:.2f} | {d['combined']['avg_r']:+.2f}R |"
            )
        lines.append("")
    if report["actions"]:
        lines.append("## Autonomous Decisions Applied")
        for a in report["actions"]:
            lines.append(f"- {a}")
    return "\n".join(lines) + "\n"


def run_walk_forward_evolution(apply_updates: bool = True) -> Dict[str, Any]:
    """Run full 60-day IS/OOS walk-forward lab across NSE, US, and Indian F&O."""
    rules = _load_json(ROOT / "config" / "rules.json")
    client = YahooClient(min_delay=0.06)

    nse_res = _run_equity_lab("NSE", NSE_LAB_SYMBOLS, rules, client)
    us_res = _run_equity_lab("US", US_LAB_SYMBOLS, rules, client)
    fno_res = _run_fno_lab(rules, client)

    eq_statuses, eq_actions = _classify_and_apply_equity(nse_res, us_res, apply_updates)
    fno_statuses, fno_actions = _classify_and_apply_fno(fno_res, apply_updates)
    all_actions = eq_actions + fno_actions

    today = dt.date.today().isoformat()
    report = {
        "date": today,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "nse": nse_res,
        "us": us_res,
        "fno": fno_res,
        "equity_statuses": eq_statuses,
        "fno_statuses": fno_statuses,
        "actions": all_actions,
    }
    _save_json(ROOT / "data" / "strategy_lab_report.json", report)
    (ROOT / "reports" / "strategy_lab_latest.md").write_text(_render_lab_md(report), encoding="utf-8")

    if apply_updates:
        append_accountability_entry(
            "ALL",
            f"60-day walk-forward lab: NSE {nse_res.get('days_total',0)}d, US {us_res.get('days_total',0)}d, F&O {fno_res.get('days_total',0)}d",
            all_actions or ["No strategy threshold crossed; existing weights maintained."],
            today,
        )
        pb_path = ROOT / "playbook" / "playbook.md"
        if pb_path.exists():
            txt = pb_path.read_text(encoding="utf-8").rstrip()
            block = [f"\n### {today} — Autonomous 60d Walk-Forward Evolution (`v2.x`)"] + [f"- {a}" for a in (all_actions or ["No changes"])]
            pb_path.write_text(txt + "\n" + "\n".join(block) + "\n", encoding="utf-8")

    return report
