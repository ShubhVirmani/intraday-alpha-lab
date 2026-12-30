"""Separate ₹50,000 Indian F&O (Option Buying CE/PE) scanner, monitor, and replay auditor.

Uses pure-Python Black-Scholes-Merton pricing (math.erf) driven by real Yahoo Finance
1m/5m underlying candles and live ^INDIAVIX with realistic intraday Theta decay and
statutory Indian options transaction costs. Explicitly labeled BS_MODEL_LIVE_SPOT_VIX.
"""

from __future__ import annotations

import calendar
import csv
import datetime as dt
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from engine.market_data import YahooClient, is_market_holiday_or_weekend, market_now
from engine.smc_technicals import atr, compute_htf_bias, ema, rsi, session_vwap_series

ROOT = Path(__file__).resolve().parent.parent

FNO_CSV_FIELDS = [
    "pick_id", "date", "contract", "underlying", "option_type", "strike", "expiry",
    "lot_size", "lots", "qty_units", "setup_type", "regime", "pricing_model", "status",
    "entry_time", "entry_fill", "stop_loss", "target_1", "target_2", "t1_hit",
    "exit_time", "exit_fill", "exit_reason", "gross_pnl_inr", "charges_inr",
    "slippage_inr", "net_pnl_inr", "risk_inr", "r_multiple_net", "notes",
]


def _load_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_option_price(
    spot: float,
    strike: float,
    t_years: float,
    r: float,
    sigma: float,
    opt_type: str,
) -> float:
    """European Black-Scholes-Merton price for CE (Call) or PE (Put)."""
    if spot <= 0 or strike <= 0:
        return 0.05
    intrinsic = max(0.0, spot - strike) if opt_type == "CE" else max(0.0, strike - spot)
    if t_years <= 1e-7 or sigma <= 1e-4:
        return round(max(0.05, intrinsic), 2)
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma * sigma) * t_years) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    if opt_type == "CE":
        val = spot * _norm_cdf(d1) - strike * math.exp(-r * t_years) * _norm_cdf(d2)
    else:
        val = strike * math.exp(-r * t_years) * _norm_cdf(-d2) - spot * _norm_cdf(-d1)
    return round(max(0.05, max(intrinsic, val)), 2)


def _last_thursday(year: int, month: int) -> dt.date:
    last_day = calendar.monthrange(year, month)[1]
    d = dt.date(year, month, last_day)
    while d.weekday() != 3:  # 3 = Thursday
        d -= dt.timedelta(days=1)
    return d


def next_expiry_date(from_date_str: str, hhmm: str, expiry_type: str) -> str:
    """Compute next Thursday (weekly) or last Thursday of month (monthly), rolling 0DTE after 12:00."""
    d = dt.date.fromisoformat(from_date_str)
    is_afternoon = hhmm >= "12:00"
    if expiry_type == "weekly":
        days_ahead = (3 - d.weekday()) % 7
        if days_ahead == 0 and is_afternoon:
            days_ahead = 7
        return (d + dt.timedelta(days=days_ahead)).isoformat()

    exp = _last_thursday(d.year, d.month)
    if exp < d or (exp == d and is_afternoon):
        ny, nm = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
        exp = _last_thursday(ny, nm)
    return exp.isoformat()


def _years_to_expiry(date_str: str, hhmm: str, expiry_str: str) -> float:
    """Exact time to 15:30 IST on expiry day expressed in years."""
    h, m = [int(x) for x in hhmm.split(":")]
    cur_dt = dt.datetime.fromisoformat(f"{date_str}T{h:02d}:{m:02d}:00")
    exp_dt = dt.datetime.fromisoformat(f"{expiry_str}T15:30:00")
    secs = max(60.0, (exp_dt - cur_dt).total_seconds())
    return secs / (365.0 * 24.0 * 3600.0)


def calculate_fno_charges(
    entry_prem: float,
    exit_prem: float,
    qty_units: int,
    fno_rules: Dict[str, Any],
) -> Dict[str, float]:
    """Exact Indian options charges (flat ₹20/order, STT, exchange/SEBI, stamp, GST, spread slippage)."""
    if qty_units <= 0:
        return {"gross_pnl_inr": 0.0, "charges_inr": 0.0, "slippage_inr": 0.0, "net_pnl_inr": 0.0}
    ch = fno_rules["charges"]
    buy_val = entry_prem * qty_units
    sell_val = exit_prem * qty_units
    gross = sell_val - buy_val

    brok = float(ch.get("brokerage_flat_per_order_inr", 20.0)) * 2.0
    stt = sell_val * float(ch.get("stt_sell_pct", 0.001))
    exch_sebi = (buy_val + sell_val) * float(ch.get("exchange_sebi_pct", 0.0003513))
    stamp = buy_val * float(ch.get("stamp_buy_pct", 0.00003))
    gst = (brok + exch_sebi) * float(ch.get("gst_pct", 0.18))
    charges = brok + stt + exch_sebi + stamp + gst
    slippage = (buy_val + sell_val) * float(ch.get("slippage_per_side_pct", 0.004))
    net = gross - charges - slippage
    return {
        "gross_pnl_inr": round(gross, 2),
        "charges_inr": round(charges, 2),
        "slippage_inr": round(slippage, 2),
        "net_pnl_inr": round(net, 2),
    }


def _bar_option_ohlc(bar: Dict[str, Any], strike: float, r: float, sigma: float, opt_type: str, expiry_str: str) -> Dict[str, float]:
    """Convert an underlying OHLC candle into approximate BS option OHLC with minute Theta decay."""
    t_y = _years_to_expiry(bar["date"], bar["time"], expiry_str)
    o = bs_option_price(bar["open"], strike, t_y, r, sigma, opt_type)
    c = bs_option_price(bar["close"], strike, t_y, r, sigma, opt_type)
    if opt_type == "CE":
        h = bs_option_price(bar["high"], strike, t_y, r, sigma, "CE")
        l = bs_option_price(bar["low"], strike, t_y, r, sigma, "CE")
    else:
        h = bs_option_price(bar["low"], strike, t_y, r, sigma, "PE")
        l = bs_option_price(bar["high"], strike, t_y, r, sigma, "PE")
    return {"open": o, "high": max(o, h, c), "low": min(o, l, c), "close": c}


def _detect_all_fno_signals(
    daily_bars: List[Dict[str, Any]],
    intra_bars: List[Dict[str, Any]],
    target_date: str,
    setup_weights: Dict[str, float],
    ignore_quarantine: bool = False,
) -> List[Dict[str, Any]]:
    """Detect all 5 high-momentum option-buying signals (skipping dead low-ATR chop)."""
    prev_daily = [b for b in daily_bars if b["date"] < target_date]
    sess = [b for b in intra_bars if b["date"] == target_date]
    prev_intra = [b for b in intra_bars if b["date"] < target_date]
    if len(prev_daily) < 5 or not sess:
        return []

    last_bar = sess[-1]
    spot = last_bar["close"]
    pdh = prev_daily[-1]["high"]
    pdl = prev_daily[-1]["low"]

    or_slice = sess[: min(2, len(sess))]
    orh = max(b["high"] for b in or_slice)
    orl = min(b["low"] for b in or_slice)
    recent_5m = (prev_intra[-30:] + sess)[-35:]
    atr_5m = atr(recent_5m, 14)
    if atr_5m <= 0:
        return []
    # Theta protection: skip dead flat tape (< 0.10% 5m ATR)
    if (atr_5m / spot) < 0.0010 and not ignore_quarantine:
        return []

    vwap = session_vwap_series(sess)[-1]
    closes = [b["close"] for b in recent_5m]
    e20 = ema(closes, min(20, len(closes)))[-1]
    rsi_v = rsi(closes, 14)
    htf_bias, _ = compute_htf_bias(prev_daily, prev_intra)

    low_sess = min(b["low"] for b in sess)
    high_sess = max(b["high"] for b in sess)

    cands: List[Dict[str, Any]] = []

    def _add(setup_type: str, opt_type: str, trigger_spot: float, base_score: float, reason: str) -> None:
        w = float(setup_weights.get(setup_type, 1.0))
        if not ignore_quarantine and w <= 0.05:
            return
        score = base_score
        reasons = [reason]
        if (opt_type == "CE" and htf_bias == "BULL") or (opt_type == "PE" and htf_bias == "BEAR"):
            score += 12
            reasons.append(f"HTF {htf_bias} aligned")
        elif htf_bias != "NEUTRAL":
            score -= 8
        cands.append({
            "setup_type": setup_type,
            "option_type": opt_type,
            "trigger_spot": round(trigger_spot, 2),
            "spot_now": round(spot, 2),
            "vwap": round(vwap, 2),
            "rsi_5m": round(rsi_v, 1),
            "score": round(score * w, 2),
            "reasons": reasons,
        })

    # 1. FNO_ORB_EXPANSION
    if spot >= orh * 0.999 and spot >= vwap and rsi_v >= 52:
        _add("FNO_ORB_EXPANSION", "CE", max(orh, spot), 62.0, f"Bullish ORB breakout above {orh:.1f}")
    if spot <= orl * 1.001 and spot <= vwap and rsi_v <= 48:
        _add("FNO_ORB_EXPANSION", "PE", min(orl, spot), 62.0, f"Bearish ORB breakdown below {orl:.1f}")

    # 2. FNO_SWEEP_DISPLACEMENT
    if low_sess < pdl and spot > pdl and last_bar["close"] > last_bar["open"]:
        _add("FNO_SWEEP_DISPLACEMENT", "CE", spot, 64.0, f"Bullish sweep of PDL {pdl:.1f} with reclaim")
    if high_sess > pdh and spot < pdh and last_bar["close"] < last_bar["open"]:
        _add("FNO_SWEEP_DISPLACEMENT", "PE", spot, 64.0, f"Bearish sweep of PDH {pdh:.1f} with rejection")

    # 3. FNO_VWAP_MOMENTUM
    if spot > vwap and spot > e20 and 50 <= rsi_v <= 72:
        _add("FNO_VWAP_MOMENTUM", "CE", spot, 56.0, f"Bullish VWAP/EMA20 momentum (RSI {rsi_v:.1f})")
    if spot < vwap and spot < e20 and 28 <= rsi_v <= 50:
        _add("FNO_VWAP_MOMENTUM", "PE", spot, 56.0, f"Bearish VWAP/EMA20 momentum (RSI {rsi_v:.1f})")

    # 4. FNO_FAILED_BREAKOUT_TRAP
    br = last_bar["high"] - last_bar["low"]
    if br > 0:
        uwick = last_bar["high"] - max(last_bar["open"], last_bar["close"])
        lwick = min(last_bar["open"], last_bar["close"]) - last_bar["low"]
        if last_bar["high"] > pdh and last_bar["close"] < pdh and uwick >= 0.35 * br:
            _add("FNO_FAILED_BREAKOUT_TRAP", "PE", spot, 63.0, f"Failed breakout above PDH {pdh:.1f}")
        if last_bar["low"] < pdl and last_bar["close"] > pdl and lwick >= 0.35 * br:
            _add("FNO_FAILED_BREAKOUT_TRAP", "CE", spot, 63.0, f"Failed breakdown below PDL {pdl:.1f}")

    # 5. FNO_INSIDE_BAR_EXPANSION
    if len(recent_5m) >= 3:
        ib, mb = recent_5m[-1], recent_5m[-2]
        if ib["high"] <= mb["high"] and ib["low"] >= mb["low"] and (mb["high"] - mb["low"]) <= 1.8 * atr_5m:
            if spot >= vwap:
                _add("FNO_INSIDE_BAR_EXPANSION", "CE", mb["high"], 59.0, f"Inside-bar upside coil break above {mb['high']:.1f}")
            else:
                _add("FNO_INSIDE_BAR_EXPANSION", "PE", mb["low"], 59.0, f"Inside-bar downside coil break below {mb['low']:.1f}")

    cands.sort(key=lambda x: x["score"], reverse=True)
    return cands


def _detect_fno_signal(
    daily_bars: List[Dict[str, Any]],
    intra_bars: List[Dict[str, Any]],
    target_date: str,
    setup_weights: Dict[str, float],
) -> Optional[Dict[str, Any]]:
    cands = _detect_all_fno_signals(daily_bars, intra_bars, target_date, setup_weights, ignore_quarantine=False)
    return cands[0] if cands else None


def _render_fno_picks_md(payload: Dict[str, Any]) -> str:
    tag = "PREVIEW WATCHLIST (Non-Ledger)" if payload.get("is_preview") else "LIVE DAILY F&O PICKS"
    lines = [
        f"# Indian F&O Option Picks — {payload['date']} ({tag})",
        "",
        f"- **Separate F&O Capital Base:** ₹{payload['equity_base_inr']:,.2f}",
        f"- **India VIX:** {payload['india_vix']:.2f} | **Pricing Model:** `{payload['pricing_model']}`",
        f"- **Risk Rule:** ~₹{payload['target_risk_inr']:,.0f} SL per trade, strictly **1:2+ R:R**",
        f"- **Scan Time:** {payload['scan_time']} IST | **Cutoff:** {payload['entry_cutoff']} | **Square-off:** {payload['square_off']}",
        "",
    ]
    picks = payload.get("picks", [])
    if not picks:
        lines.append("> No F&O option setups fit premium budget and momentum rules today.")
        return "\n".join(lines) + "\n"
    lines += [
        "| # | Contract | Side | Setup | Lots (Qty) | Entry Prem | SL Prem | T1 (2R) | T2 (3R) | Premium (₹) | Risk (₹) | Score |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for i, p in enumerate(picks, 1):
        lines.append(
            f"| {i} | `{p['contract']}` | **BUY {p['option_type']}** | `{p['setup_type']}` "
            f"| {p['lots']} ({p['qty_units']}) | ₹{p['entry_price']:.2f} | ₹{p['stop_loss']:.2f} "
            f"| ₹{p['target_1']:.2f} | ₹{p['target_2']:.2f} | ₹{p['premium_deployed_inr']:,.0f} "
            f"| ₹{p['risk_inr']:,.0f} | {p['score']:.1f} |"
        )
    return "\n".join(lines) + "\n"


def scan_fno(
    target_date: Optional[str] = None,
    preview: bool = False,
    slice_to_scan_time: bool = True,
    client: Optional[YahooClient] = None,
    save_files: bool = True,
    force_overwrite: bool = False,
) -> Dict[str, Any]:
    """Scan liquid NSE F&O underlyings and construct CE/PE option buying setups on separate ₹50k book."""
    rules = _load_json(ROOT / "config" / "rules.json")
    fno_rules = rules["fno"]
    holidays = _load_json(ROOT / "config" / "holidays.json")
    ledger_fno = _load_json(ROOT / "data" / "ledger_fno.json")
    lessons_fno = _load_json(ROOT / "playbook" / "lessons_fno.json")
    uni_fno = _load_json(ROOT / "config" / "universe_fno.json")

    now_dt = market_now("NSE")
    check_date = target_date or now_dt.strftime("%Y-%m-%d")

    if not preview and save_files and not force_overwrite:
        existing_path = ROOT / "data" / "picks" / f"{check_date}_FNO.json"
        if existing_path.exists():
            ex = _load_json(existing_path)
            ex["already_exists"] = True
            return ex

    if not preview and not target_date:
        closed, reason = is_market_holiday_or_weekend(check_date, "NSE", holidays)
        if closed:
            return {"market": "FNO", "date": check_date, "skipped": True, "reason": reason, "picks": []}

    client = client or YahooClient(min_delay=0.06)
    vix_bars, _ = client.fetch_chart("^INDIAVIX", interval="1d", range_str="1mo", market="NSE")
    india_vix = 14.0
    if vix_bars:
        dated_vix = [b for b in vix_bars if b["date"] <= check_date]
        if dated_vix:
            india_vix = float(dated_vix[-1]["close"])

    daily_map: Dict[str, List[Dict[str, Any]]] = {}
    intra_map: Dict[str, List[Dict[str, Any]]] = {}
    for item in uni_fno["underlyings"]:
        sym = item["symbol"]
        d_bars, _ = client.fetch_chart(sym, interval="1d", range_str="3mo", market="NSE")
        i_bars, _ = client.fetch_chart(sym, interval="5m", range_str="5d", market="NSE")
        if d_bars:
            daily_map[sym] = d_bars
        if i_bars:
            intra_map[sym] = i_bars

    if target_date:
        eff_date = target_date
    elif preview:
        dates = []
        for bars in intra_map.values():
            for b in bars:
                if b["date"] <= check_date:
                    dates.append(b["date"])
        eff_date = max(dates) if dates else check_date
    else:
        eff_date = check_date

    active = [sym for sym, bars in intra_map.items() if any(b["date"] == eff_date for b in bars)]
    if not active:
        return {"market": "FNO", "date": eff_date, "skipped": True, "reason": f"No F&O underlying bars for {eff_date}", "picks": []}

    scan_time = fno_rules.get("scan_time", "09:25")
    now_hhmm = now_dt.strftime("%H:%M")
    fill_start_time = max(scan_time, now_hhmm) if (not preview and target_date is None) else scan_time

    equity_inr = float(ledger_fno["current_equity_inr"])
    target_risk = float(fno_rules.get("target_risk_per_trade_inr", 1000.0))
    if equity_inr < 50000.0:
        target_risk = max(500.0, round(equity_inr * (float(fno_rules.get("base_risk_per_trade_pct", 2.0)) / 100.0), 0))
    max_single_prem = float(fno_rules.get("max_single_trade_premium_inr", 35000.0))
    remaining_prem = equity_inr * (float(fno_rules.get("max_concurrent_premium_pct", 90.0)) / 100.0)
    r_rate = float(fno_rules.get("risk_free_rate", 0.065))
    t1_r = float(fno_rules.get("t1_r_multiple", 2.0))
    t2_r = float(fno_rules.get("t2_r_multiple", 3.0))

    raw_picks: List[Dict[str, Any]] = []
    for item in uni_fno["underlyings"]:
        sym = item["symbol"]
        if sym not in active:
            continue
        ibars = intra_map[sym]
        sliced = [b for b in ibars if (b["date"] < eff_date) or (b["date"] == eff_date and b["time"] <= scan_time)] if slice_to_scan_time else [b for b in ibars if b["date"] <= eff_date]
        sig = _detect_fno_signal(daily_map.get(sym, []), sliced, eff_date, lessons_fno["setup_weights"])
        if not sig:
            continue

        step = float(item["strike_step"])
        strike = round(sig["trigger_spot"] / step) * step
        expiry = next_expiry_date(eff_date, scan_time, item["expiry_type"])
        sigma = max(0.08, (india_vix / 100.0) * float(item["iv_mult"]))
        t_y = _years_to_expiry(eff_date, scan_time, expiry)
        entry_prem = bs_option_price(sig["trigger_spot"], strike, t_y, r_rate, sigma, sig["option_type"])
        lot_size = int(item["lot_size"])
        one_lot_prem = entry_prem * lot_size
        if entry_prem < 15.0 or one_lot_prem > max_single_prem:
            continue

        # Size lots so SL targets ~₹1,000 * setup risk_multiplier while staying within premium budget
        r_mult_cfg = float((lessons_fno.get("setup_risk_multipliers") or {}).get(sig["setup_type"], 1.0))
        r_mult_cfg = max(0.5, min(1.35, r_mult_cfg))
        eff_target_risk = target_risk * r_mult_cfg
        lots = 1
        qty_units = lots * lot_size
        raw_sl_pts = eff_target_risk / qty_units
        # Keep stop realistic (14% to 35% of option premium)
        sl_pts = max(entry_prem * 0.14, min(entry_prem * 0.35, raw_sl_pts))
        if (entry_prem * 0.35 * qty_units) < eff_target_risk * 0.60 and (one_lot_prem * 2) <= max_single_prem:
            lots = 2
            qty_units = lots * lot_size
            sl_pts = max(entry_prem * 0.14, min(entry_prem * 0.35, eff_target_risk / qty_units))

        sl_prem = round(max(0.5, entry_prem - sl_pts), 2)
        actual_sl_pts = entry_prem - sl_prem
        if actual_sl_pts <= 0:
            continue
        t1_prem = round(entry_prem + actual_sl_pts * t1_r, 2)
        t2_prem = round(entry_prem + actual_sl_pts * t2_r, 2)
        prem_deployed = round(entry_prem * qty_units, 2)
        risk_inr = round(actual_sl_pts * qty_units, 2)
        exp_short = dt.date.fromisoformat(expiry).strftime("%d%b").upper()
        strike_str = str(int(strike)) if strike == int(strike) else f"{strike:.1f}"
        contract = f"{item['display']} {exp_short} {strike_str} {sig['option_type']}"

        raw_picks.append({
            "underlying": sym,
            "display": item["display"],
            "contract": contract,
            "option_type": sig["option_type"],
            "strike": strike,
            "expiry": expiry,
            "expiry_type": item["expiry_type"],
            "lot_size": lot_size,
            "lots": lots,
            "qty_units": qty_units,
            "sigma": round(sigma, 4),
            "trigger_spot": sig["trigger_spot"],
            "spot_now": sig["spot_now"],
            "setup_type": sig["setup_type"],
            "entry_price": entry_prem,
            "stop_loss": sl_prem,
            "target_1": t1_prem,
            "target_2": t2_prem,
            "rr_ratio": round((t2_prem - entry_prem) / actual_sl_pts, 2),
            "premium_deployed_inr": prem_deployed,
            "risk_inr": risk_inr,
            "score": sig["score"],
            "reasons": sig["reasons"],
            "pricing_model": "BS_MODEL_LIVE_SPOT_VIX",
            "is_index": bool(item["is_index"]),
        })

    # Prefer indices first when scores are close, respect max_picks & premium cap
    raw_picks.sort(key=lambda x: (x["score"] + (4.0 if x["is_index"] else 0.0)), reverse=True)
    max_picks = int(fno_rules.get("max_picks_per_day", 3))
    if lessons_fno.get("defensive_mode"):
        max_picks = min(max_picks, int(lessons_fno.get("max_picks_override", 2)))
    selected: List[Dict[str, Any]] = []
    for p in raw_picks:
        if len(selected) >= max_picks:
            break
        if p["premium_deployed_inr"] > remaining_prem:
            continue
        remaining_prem -= p["premium_deployed_inr"]
        pick = dict(p)
        pick["pick_id"] = f"{eff_date}_FNO_{p['display']}_{len(selected)+1}"
        pick["date"] = eff_date
        pick["market"] = "FNO"
        pick["fill_start_time"] = fill_start_time
        selected.append(pick)

    payload = {
        "market": "FNO",
        "date": eff_date,
        "is_preview": preview,
        "skipped": False,
        "generated_at": now_dt.isoformat(timespec="seconds"),
        "scan_time": scan_time,
        "fill_start_time": fill_start_time,
        "entry_cutoff": fno_rules.get("entry_cutoff", "14:00"),
        "square_off": fno_rules.get("square_off", "15:15"),
        "equity_base_inr": round(equity_inr, 2),
        "target_risk_inr": round(target_risk, 2),
        "india_vix": round(india_vix, 2),
        "pricing_model": "BS_MODEL_LIVE_SPOT_VIX",
        "picks": selected,
    }

    if save_files:
        if preview:
            _save_json(ROOT / "data" / "picks" / "preview_FNO.json", payload)
            (ROOT / "reports" / "preview_FNO_picks.md").write_text(_render_fno_picks_md(payload), encoding="utf-8")
        else:
            _save_json(ROOT / "data" / "picks" / f"{eff_date}_FNO.json", payload)
            (ROOT / "reports" / f"{eff_date}_FNO_picks.md").write_text(_render_fno_picks_md(payload), encoding="utf-8")

    return payload


def _replay_fno_day(
    payload: Dict[str, Any],
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    fno_rules: Dict[str, Any],
    finalize_eod: bool = True,
) -> List[Dict[str, Any]]:
    """Chronological 1m/5m replay of BS-modeled F&O option candles."""
    r_rate = float(fno_rules.get("risk_free_rate", 0.065))
    entry_cutoff = payload["entry_cutoff"]
    square_off = payload["square_off"]
    be_trigger_r = float(fno_rules.get("single_lot_be_trigger_r", 1.5))
    single_target_r = float(fno_rules.get("single_lot_target_r", 2.5))
    daily_max_loss = float(payload["equity_base_inr"]) * (float(fno_rules.get("daily_max_loss_pct", 5.0)) / 100.0)

    states: Dict[str, Dict[str, Any]] = {}
    timeline: List[Tuple[int, str, str, Dict[str, Any]]] = []
    for p in payload["picks"]:
        sym = p["underlying"]
        pid = p["pick_id"]
        fill_start = p.get("fill_start_time") or payload["fill_start_time"]
        states[pid] = {
            "pick": p,
            "state": "PENDING",
            "entry_fill": None,
            "entry_time": "",
            "qty_open": int(p["qty_units"]),
            "active_sl": float(p["stop_loss"]),
            "t1_hit": False,
            "exit_fill": None,
            "exit_time": "",
            "exit_reason": "",
            "gross": 0.0,
            "charges": 0.0,
            "slippage": 0.0,
            "net": 0.0,
            "current_prem": float(p["entry_price"]),
            "pending_be_next": False,
        }
        for b in bars_by_sym.get(sym, []):
            if b["date"] == payload["date"] and b["time"] > fill_start:
                timeline.append((b["ts"], b["time"], pid, b))

    timeline.sort(key=lambda x: (x[0], x[2]))
    realized_net = 0.0
    cb_hit = False

    def _close(st: Dict[str, Any], exit_px: float, qty_close: int, b_time: str, reason: str, final: bool) -> None:
        nonlocal realized_net, cb_hit
        res = calculate_fno_charges(st["entry_fill"], exit_px, qty_close, fno_rules)
        st["gross"] += res["gross_pnl_inr"]
        st["charges"] += res["charges_inr"]
        st["slippage"] += res["slippage_inr"]
        st["net"] += res["net_pnl_inr"]
        st["qty_open"] = max(0, st["qty_open"] - qty_close)
        realized_net += res["net_pnl_inr"]
        if realized_net <= -daily_max_loss:
            cb_hit = True
        if final or st["qty_open"] <= 0:
            st["state"] = "CLOSED"
            st["exit_fill"] = round(exit_px, 2)
            st["exit_time"] = b_time
            st["exit_reason"] = reason

    for _ts, b_time, pid, bar in timeline:
        st = states[pid]
        p = st["pick"]
        opt = _bar_option_ohlc(bar, float(p["strike"]), r_rate, float(p["sigma"]), p["option_type"], p["expiry"])
        st["current_prem"] = opt["close"]

        if st["state"] == "PENDING":
            if b_time > entry_cutoff:
                continue
            if cb_hit:
                st["state"] = "CLOSED"
                st["exit_reason"] = "CIRCUIT_BREAKER_SKIP"
                continue
            # Trigger option buy when underlying touches/crosses trigger_spot
            trig = float(p["trigger_spot"])
            triggered = (bar["high"] >= trig) if p["option_type"] == "CE" else (bar["low"] <= trig)
            if triggered:
                t_y = _years_to_expiry(bar["date"], bar["time"], p["expiry"])
                fill_prem = bs_option_price(trig, float(p["strike"]), t_y, r_rate, float(p["sigma"]), p["option_type"])
                # Re-anchor option SL/T1/T2 proportionally to exact actual fill premium if drifted slightly
                sl_pts = float(p["entry_price"]) - float(p["stop_loss"])
                st["entry_fill"] = round(fill_prem, 2)
                st["entry_time"] = b_time
                st["active_sl"] = round(max(0.5, fill_prem - sl_pts), 2)
                st["t1_px"] = round(fill_prem + sl_pts * float(fno_rules.get("t1_r_multiple", 2.0)), 2)
                st["t2_px"] = round(fill_prem + sl_pts * float(fno_rules.get("t2_r_multiple", 3.0)), 2)
                st["be_trig_px"] = round(fill_prem + sl_pts * be_trigger_r, 2)
                st["single_t_px"] = round(fill_prem + sl_pts * single_target_r, 2)
                st["state"] = "OPEN"
            continue

        if st["state"] == "CLOSED":
            continue

        if st["pending_be_next"]:
            st["active_sl"] = st["entry_fill"]
            st["pending_be_next"] = False

        if finalize_eod and b_time >= square_off:
            _close(st, opt["close"], st["qty_open"], b_time, "SQUARE_OFF", final=True)
            continue

        sl_hit = opt["low"] <= st["active_sl"]
        if sl_hit and not st["t1_hit"]:
            _close(st, st["active_sl"], st["qty_open"], b_time, "SL_HIT", final=True)
            continue

        lots = int(p["lots"])
        if lots >= 2:
            if st["t1_hit"]:
                if sl_hit:
                    _close(st, st["active_sl"], st["qty_open"], b_time, "BE_STOP_AFTER_T1", final=True)
                elif opt["high"] >= st["t2_px"]:
                    _close(st, st["t2_px"], st["qty_open"], b_time, "T1_AND_T2_HIT", final=True)
            elif opt["high"] >= st["t1_px"]:
                st["t1_hit"] = True
                half_qty = int(p["lot_size"]) * (lots // 2)
                _close(st, st["t1_px"], half_qty, b_time, "T1_PARTIAL", final=(st["qty_open"] - half_qty <= 0))
                if st["state"] == "OPEN":
                    st["pending_be_next"] = True
        else:
            # 1-lot position: move SL to BE at 1.5R (from next bar) and exit full at 2.5R
            if sl_hit:
                _close(st, st["active_sl"], st["qty_open"], b_time, "BE_STOP_AFTER_T1" if st["t1_hit"] else "SL_HIT", final=True)
            elif opt["high"] >= st["single_t_px"]:
                _close(st, st["single_t_px"], st["qty_open"], b_time, "T2_HIT_SINGLE", final=True)
            elif not st["t1_hit"] and opt["high"] >= st["be_trig_px"]:
                st["t1_hit"] = True
                st["pending_be_next"] = True

    out: List[Dict[str, Any]] = []
    for p in payload["picks"]:
        st = states[p["pick_id"]]
        if finalize_eod and st["state"] == "OPEN":
            _close(st, st["current_prem"], st["qty_open"], square_off, "EOD_CLOSE", final=True)

        if st["entry_fill"] is None:
            status = "CIRCUIT_BREAKER_SKIP" if st["exit_reason"] == "CIRCUIT_BREAKER_SKIP" else "NO_FILL"
            out.append({
                "pick_id": p["pick_id"],
                "date": p["date"],
                "contract": p["contract"],
                "underlying": p["underlying"],
                "option_type": p["option_type"],
                "strike": p["strike"],
                "expiry": p["expiry"],
                "lot_size": p["lot_size"],
                "lots": p["lots"],
                "qty_units": p["qty_units"],
                "setup_type": p["setup_type"],
                "regime": payload.get("regime", "LIVE"),
                "pricing_model": "BS_MODEL_LIVE_SPOT_VIX",
                "status": status,
                "live_status": "PENDING" if not finalize_eod and status == "NO_FILL" else status,
                "current_price": st["current_prem"],
                "entry_time": "",
                "entry_fill": None,
                "stop_loss": p["stop_loss"],
                "target_1": p["target_1"],
                "target_2": p["target_2"],
                "t1_hit": False,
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
                "notes": "Underlying trigger never touched before cutoff",
            })
            continue

        unrealized = 0.0
        if not finalize_eod and st["state"] == "OPEN" and st["qty_open"] > 0:
            unrealized = round((st["current_prem"] - st["entry_fill"]) * st["qty_open"], 2)

        net_total = round(st["net"] + unrealized, 2)
        risk = float(p["risk_inr"])
        r_mult = round(st["net"] / risk, 2) if (finalize_eod and risk > 0) else 0.0
        if finalize_eod:
            status = "WIN" if st["net"] > 1.0 else ("LOSS" if st["net"] < -1.0 else "BREAKEVEN")
            live_status = status
        else:
            status = "OPEN" if st["state"] == "OPEN" else ("WIN" if st["net"] > 1.0 else "LOSS")
            live_status = ("T1_HIT_RUNNING" if st["t1_hit"] else "OPEN") if st["state"] == "OPEN" else (
                "CLOSED_T2" if "T2" in st["exit_reason"] else ("CLOSED_BE" if "BE_" in st["exit_reason"] else "CLOSED_SL")
            )

        out.append({
            "pick_id": p["pick_id"],
            "date": p["date"],
            "contract": p["contract"],
            "underlying": p["underlying"],
            "option_type": p["option_type"],
            "strike": p["strike"],
            "expiry": p["expiry"],
            "lot_size": p["lot_size"],
            "lots": p["lots"],
            "qty_units": p["qty_units"],
            "setup_type": p["setup_type"],
            "regime": payload.get("regime", "LIVE"),
            "pricing_model": "BS_MODEL_LIVE_SPOT_VIX",
            "status": status,
            "live_status": live_status,
            "current_price": st["current_prem"],
            "entry_time": st["entry_time"],
            "entry_fill": st["entry_fill"],
            "stop_loss": st["active_sl"],
            "target_1": p["target_1"],
            "target_2": p["target_2"],
            "t1_hit": st["t1_hit"],
            "exit_time": st["exit_time"],
            "exit_fill": st["exit_fill"],
            "exit_reason": st["exit_reason"],
            "gross_pnl_inr": round(st["gross"], 2),
            "charges_inr": round(st["charges"], 2),
            "slippage_inr": round(st["slippage"], 2),
            "net_pnl_inr": round(st["net"], 2) if finalize_eod else net_total,
            "unrealized_pnl_inr": unrealized,
            "risk_inr": risk,
            "r_multiple_net": r_mult,
            "notes": f"BS-Merton replay ({st['exit_reason'] or 'OPEN'})",
        })
    return out


def _recompute_fno_stats(ledger: Dict[str, Any]) -> None:
    start_eq = float(ledger["starting_capital_inr"])
    trades = ledger["trades"]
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


def _write_fno_csv(ledger: Dict[str, Any]) -> None:
    path = ROOT / "data" / "trades_fno.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FNO_CSV_FIELDS)
        w.writeheader()
        for t in ledger["trades"]:
            w.writerow({k: t.get(k, "") for k in FNO_CSV_FIELDS})


def monitor_fno(client: Optional[YahooClient] = None) -> Dict[str, Any]:
    """Update live F&O BS-modeled prices and floating P&L during NSE market hours."""
    rules = _load_json(ROOT / "config" / "rules.json")
    fno_rules = rules["fno"]
    now_dt = market_now("NSE")
    today_str = now_dt.strftime("%Y-%m-%d")
    now_hhmm = now_dt.strftime("%H:%M")
    picks_path = ROOT / "data" / "picks" / f"{today_str}_FNO.json"
    if not picks_path.exists():
        return {"market": "FNO", "date": today_str, "skipped": True, "reason": "No FNO picks for today"}
    payload = _load_json(picks_path)
    if payload.get("skipped") or not payload.get("picks"):
        return {"market": "FNO", "date": today_str, "skipped": True, "reason": "No active FNO picks"}

    client = client or YahooClient(min_delay=0.06)
    bars_by_sym: Dict[str, List[Dict[str, Any]]] = {}
    for p in payload["picks"]:
        sym = p["underlying"]
        if sym in bars_by_sym:
            continue
        b1m, _ = client.fetch_chart(sym, interval="1m", range_str="1d", market="NSE")
        d1m = [b for b in b1m if b["date"] == today_str]
        if len(d1m) >= 5:
            bars_by_sym[sym] = d1m
        else:
            b5m, _ = client.fetch_chart(sym, interval="5m", range_str="5d", market="NSE")
            bars_by_sym[sym] = [b for b in b5m if b["date"] == today_str]

    live_rows = _replay_fno_day(payload, bars_by_sym, fno_rules, finalize_eod=False)
    snap = {
        "market": "FNO",
        "date": today_str,
        "updated_at": now_dt.isoformat(timespec="seconds"),
        "updated_hhmm": now_hhmm,
        "pricing_model": "BS_MODEL_LIVE_SPOT_VIX",
        "total_pnl_inr": round(sum(float(x["net_pnl_inr"]) for x in live_rows), 2),
        "picks": live_rows,
    }
    _save_json(ROOT / "data" / "live_status_FNO.json", snap)
    return snap


def audit_fno(
    target_date: Optional[str] = None,
    dry_run: bool = False,
    picks_override: Optional[Dict[str, Any]] = None,
    client: Optional[YahooClient] = None,
) -> Dict[str, Any]:
    """Replay F&O option picks on 1m/5m underlying candles and update separate ₹50k F&O ledger."""
    rules = _load_json(ROOT / "config" / "rules.json")
    fno_rules = rules["fno"]
    ledger = _load_json(ROOT / "data" / "ledger_fno.json")

    if picks_override is not None:
        payload = picks_override
        eff_date = payload["date"]
    else:
        eff_date = target_date or market_now("NSE").strftime("%Y-%m-%d")
        picks_path = ROOT / "data" / "picks" / f"{eff_date}_FNO.json"
        if not picks_path.exists():
            return {"market": "FNO", "date": eff_date, "skipped": True, "reason": "No FNO picks file"}
        payload = _load_json(picks_path)

    if payload.get("skipped") or not payload.get("picks"):
        return {"market": "FNO", "date": eff_date, "skipped": True, "reason": "No active FNO picks"}

    client = client or YahooClient(min_delay=0.06)
    interval_used = "5m"
    bars_by_sym: Dict[str, List[Dict[str, Any]]] = {}
    for p in payload["picks"]:
        sym = p["underlying"]
        if sym in bars_by_sym:
            continue
        b1m, _ = client.fetch_chart(sym, interval="1m", range_str="5d", market="NSE")
        d1m = [b for b in b1m if b["date"] == eff_date]
        if len(d1m) >= 30:
            bars_by_sym[sym] = d1m
            interval_used = "1m"
        else:
            b5m, _ = client.fetch_chart(sym, interval="5m", range_str="1mo", market="NSE")
            bars_by_sym[sym] = [b for b in b5m if b["date"] == eff_date]

    results = _replay_fno_day(payload, bars_by_sym, fno_rules, finalize_eod=True)
    filled = [r for r in results if r["status"] in ("WIN", "LOSS", "BREAKEVEN")]
    gross = round(sum(float(r["gross_pnl_inr"]) for r in filled), 2)
    net = round(sum(float(r["net_pnl_inr"]) for r in filled), 2)
    charges = round(gross - net, 2)

    eq_after = float(ledger["current_equity_inr"])
    if not dry_run:
        existing = set(ledger.get("audited_pick_ids", []))
        for r in results:
            if r["pick_id"] in existing:
                continue
            ledger["trades"].append(r)
            existing.add(r["pick_id"])
        ledger["audited_pick_ids"] = sorted(existing)
        ledger["last_updated"] = market_now("NSE").isoformat(timespec="seconds")
        _recompute_fno_stats(ledger)
        eq_after = float(ledger["current_equity_inr"])
        _save_json(ROOT / "data" / "ledger_fno.json", ledger)
        _write_fno_csv(ledger)
        from engine.strategist import evaluate_and_evolve
        evaluate_and_evolve("FNO")

    audit_payload = {
        "market": "FNO",
        "date": eff_date,
        "dry_run": dry_run,
        "skipped": False,
        "candle_interval": interval_used,
        "pricing_model": "BS_MODEL_LIVE_SPOT_VIX",
        "session_gross_pnl_inr": gross,
        "session_charges_inr": charges,
        "session_net_pnl_inr": net,
        "filled_count": len(filled),
        "no_fill_count": len(results) - len(filled),
        "wins": sum(1 for r in filled if r["status"] == "WIN"),
        "losses": sum(1 for r in filled if r["status"] == "LOSS"),
        "breakeven": sum(1 for r in filled if r["status"] == "BREAKEVEN"),
        "equity_after_inr": round(eq_after + (net if dry_run else 0.0), 2),
        "results": results,
    }
    if not dry_run:
        _save_json(ROOT / "data" / "audits" / f"{eff_date}_FNO.json", audit_payload)
        md_lines = [
            f"# Indian F&O Post-Market Audit — {eff_date}",
            "",
            f"- **Candle Resolution:** `{interval_used}` | **Model:** `BS_MODEL_LIVE_SPOT_VIX`",
            f"- **Gross P&L:** ₹{gross:+,.2f} | **Charges + Slippage:** ₹{charges:,.2f} | **Net P&L:** ₹{net:+,.2f}",
            f"- **Separate F&O Equity:** ₹{eq_after:,.2f}",
            "",
            "| Contract | Setup | Status | Entry | Exit | Reason | Net (₹) | R |",
            "|---|---|---|---:|---:|---|---:|---:|",
        ]
        for r in results:
            ef = f"₹{r['entry_fill']:.2f}" if r["entry_fill"] is not None else "—"
            xf = f"₹{r['exit_fill']:.2f}" if r["exit_fill"] is not None else "—"
            md_lines.append(
                f"| `{r['contract']}` | `{r['setup_type']}` | **{r['status']}** | {ef} | {xf} | `{r['exit_reason']}` | ₹{r['net_pnl_inr']:+.2f} | {r['r_multiple_net']:+.2f}R |"
            )
        (ROOT / "reports" / f"{eff_date}_FNO_audit.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    return audit_payload
