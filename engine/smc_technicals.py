"""Pure-Python SMC (Smart Money Concepts) and institutional intraday setup library (9 setups).

Setups:
  1. LIQUIDITY_SWEEP_REVERSAL
  2. SMC_OB_RETEST
  3. FVG_MITIGATION
  4. ORB_BREAKOUT
  5. VWAP_TREND_PULLBACK
  6. RS_LEADER_BREAKOUT
  7. INSIDE_BAR_EXPANSION
  8. GAP_AND_GO_RETEST
  9. FAILED_BREAKOUT_TRAP
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple


def ema(values: List[float], period: int) -> List[float]:
    if not values:
        return []
    k = 2.0 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def rsi(values: List[float], period: int = 14) -> float:
    if len(values) < period + 1:
        return 50.0
    gains: List[float] = []
    losses: List[float] = []
    for i in range(1, len(values)):
        diff = values[i] - values[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def atr(candles: List[Dict[str, Any]], period: int = 14) -> float:
    if len(candles) < 2:
        if candles:
            return max(candles[-1]["high"] - candles[-1]["low"], candles[-1]["close"] * 0.005)
        return 0.0
    trs: List[float] = []
    for i in range(1, len(candles)):
        h = candles[i]["high"]
        l = candles[i]["low"]
        pc = candles[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if not trs:
        return 0.0
    window = trs[-period:] if len(trs) >= period else trs
    return sum(window) / len(window)


def session_vwap_series(session_bars: List[Dict[str, Any]]) -> List[float]:
    pv = 0.0
    vol = 0.0
    out: List[float] = []
    for c in session_bars:
        tp = (c["high"] + c["low"] + c["close"]) / 3.0
        v = float(c["volume"]) if c["volume"] > 0 else 1.0
        pv += tp * v
        vol += v
        out.append(pv / vol)
    return out


def compute_htf_bias(daily_bars: List[Dict[str, Any]], prev_intra_bars: List[Dict[str, Any]]) -> Tuple[str, float]:
    """Return ('BULL' | 'BEAR' | 'NEUTRAL', strength_score)."""
    if len(daily_bars) < 20:
        return "NEUTRAL", 0.0
    closes = [b["close"] for b in daily_bars]
    e20 = ema(closes, 20)[-1]
    e50 = ema(closes, min(50, len(closes)))[-1]
    last_c = closes[-1]
    d_rsi = rsi(closes, 14)
    score = 0.0
    if last_c > e20:
        score += 1.0
    else:
        score -= 1.0
    if e20 > e50:
        score += 1.0
    else:
        score -= 1.0
    if d_rsi >= 54:
        score += 0.5
    elif d_rsi <= 46:
        score -= 0.5
    if len(prev_intra_bars) >= 12:
        ic = [b["close"] for b in prev_intra_bars[-30:]]
        if ic[-1] > ema(ic, 12)[-1]:
            score += 0.5
        else:
            score -= 0.5
    if score >= 1.5:
        return "BULL", score
    if score <= -1.5:
        return "BEAR", abs(score)
    return "NEUTRAL", abs(score)


def _round_price(price: float, market: str) -> float:
    return round(price, 2)


def _validate_levels(
    direction: str,
    entry: float,
    raw_sl: float,
    atr_val: float,
    min_rr: float,
    t1_r: float,
    t2_r: float,
    liquidity_target: Optional[float],
    market: str,
) -> Optional[Dict[str, float]]:
    """Validate stop-distance bounds and build mechanical T1/T2 targets."""
    if atr_val <= 0 or entry <= 0:
        return None
    risk = (entry - raw_sl) if direction == "LONG" else (raw_sl - entry)
    if risk <= 0:
        return None
    min_risk = max(0.35 * atr_val, entry * (0.0060 if market == "NSE" else 0.0035))
    max_risk = max(2.5 * atr_val, entry * 0.025)
    if risk < min_risk or risk > max_risk:
        return None

    if direction == "LONG":
        t1 = entry + risk * t1_r
        t2_default = entry + risk * t2_r
        if liquidity_target and liquidity_target >= entry + risk * min_rr:
            t2 = min(t2_default * 1.15, max(liquidity_target, entry + risk * min_rr))
        else:
            t2 = t2_default
        rr = (t2 - entry) / risk
    else:
        t1 = entry - risk * t1_r
        t2_default = entry - risk * t2_r
        if liquidity_target and liquidity_target <= entry - risk * min_rr:
            t2 = max(t2_default * 1.15, min(liquidity_target, entry - risk * min_rr))
        else:
            t2 = t2_default
        rr = (entry - t2) / risk

    if rr < min_rr:
        return None

    return {
        "entry": _round_price(entry, market),
        "stop_loss": _round_price(raw_sl, market),
        "target_1": _round_price(t1, market),
        "target_2": _round_price(t2, market),
        "risk_per_share": round(risk, 4),
        "rr_ratio": round(rr, 2),
    }


def _find_recent_swing(bars: List[Dict[str, Any]], lookback: int = 20) -> Tuple[Optional[float], Optional[float]]:
    if not bars:
        return None, None
    window = bars[-lookback:] if len(bars) >= lookback else bars
    return max(b["high"] for b in window), min(b["low"] for b in window)


def detect_all_setups(
    symbol: str,
    market: str,
    daily_bars: List[Dict[str, Any]],
    intraday_bars: List[Dict[str, Any]],
    target_date: str,
    shorting_allowed: bool,
    or_bars_count: int,
    adaptive_params: Dict[str, Any],
    setup_weights: Dict[str, float],
    exit_rule: Dict[str, Any],
    min_rr: float,
    breadth_regime: str,
    sector_status: str,
    index_chg_pct: float = 0.0,
    banned_setup_regimes: Optional[List[List[str]]] = None,
    ignore_quarantine: bool = False,
) -> List[Dict[str, Any]]:
    """Evaluate all 9 SMC & institutional setups and return all valid candidates."""
    prev_daily = [b for b in daily_bars if b["date"] < target_date]
    if len(prev_daily) < 5:
        return []

    session_bars = [b for b in intraday_bars if b["date"] == target_date]
    prev_intra = [b for b in intraday_bars if b["date"] < target_date]
    if not session_bars:
        return []

    last_bar = session_bars[-1]
    price = last_bar["close"]
    prev_close = prev_daily[-1]["close"]
    pdh = prev_daily[-1]["high"]
    pdl = prev_daily[-1]["low"]
    stock_chg_pct = ((price - prev_close) / prev_close * 100.0) if prev_close else 0.0
    gap_pct = ((session_bars[0]["open"] - prev_close) / prev_close * 100.0) if prev_close else 0.0
    rs_diff = stock_chg_pct - index_chg_pct

    recent_5m = (prev_intra[-30:] + session_bars)[-35:]
    atr_5m = atr(recent_5m, 14)
    if atr_5m <= 0:
        atr_5m = atr(prev_daily[-15:], 14) / 6.0
    if atr_5m <= 0:
        return []

    or_slice = session_bars[: min(or_bars_count, len(session_bars))]
    orh = max(b["high"] for b in or_slice)
    orl = min(b["low"] for b in or_slice)

    vwap_list = session_vwap_series(session_bars)
    vwap = vwap_list[-1]
    closes_5m = [b["close"] for b in recent_5m]
    ema20_5m = ema(closes_5m, min(20, len(closes_5m)))[-1]
    rsi_5m = rsi(closes_5m, 14)

    prev_vols = [b["volume"] for b in prev_intra[-120:] if b["volume"] > 0]
    avg_bar_vol = (sum(prev_vols) / len(prev_vols)) if prev_vols else 0.0
    recent_vol = sum(b["volume"] for b in session_bars[-min(2, len(session_bars)):]) / min(2, len(session_bars))
    rvol = (recent_vol / avg_bar_vol) if avg_bar_vol > 0 else 1.2

    htf_bias, htf_strength = compute_htf_bias(prev_daily, prev_intra)
    atr_sl_buffer = float(adaptive_params.get("atr_sl_buffer", 0.25))
    limit_offset_atr = float(adaptive_params.get("limit_entry_offset_atr", 0.30))
    min_rvol = float(adaptive_params.get("min_rvol", 1.2))
    t1_r = float(exit_rule.get("t1_r_multiple", 2.0))
    t2_r = float(exit_rule.get("t2_r_multiple", 3.0))

    banned_pairs = {(str(a), str(b)) for a, b in (banned_setup_regimes or []) if a and b}
    candidates: List[Dict[str, Any]] = []

    def _add_candidate(
        setup_type: str,
        direction: str,
        entry_type: str,
        entry_price: float,
        stop_loss: float,
        liquidity_target: Optional[float],
        base_score: float,
        setup_reasons: List[str],
    ) -> None:
        if direction == "SHORT" and not shorting_allowed:
            return
        weight = float(setup_weights.get(setup_type, 1.0))
        if not ignore_quarantine:
            if weight <= 0.05:
                return
            if (setup_type, breadth_regime) in banned_pairs:
                return

        levels = _validate_levels(
            direction=direction,
            entry=entry_price,
            raw_sl=stop_loss,
            atr_val=atr_5m,
            min_rr=min_rr,
            t1_r=t1_r,
            t2_r=t2_r,
            liquidity_target=liquidity_target,
            market=market,
        )
        if not levels:
            return

        score = base_score
        reasons = list(setup_reasons)

        if (direction == "LONG" and htf_bias == "BULL") or (direction == "SHORT" and htf_bias == "BEAR"):
            score += 12 + min(4, htf_strength)
            reasons.append(f"HTF bias aligned ({htf_bias})")
        elif htf_bias != "NEUTRAL":
            score -= 8
            reasons.append(f"Counter HTF bias ({htf_bias})")

        if breadth_regime == "STRONG_BULL":
            if direction == "LONG":
                score += 10
                reasons.append("Tail-wind: STRONG_BULL breadth")
            else:
                score -= 18
                reasons.append("Headwind: shorting into STRONG_BULL")
        elif breadth_regime == "STRONG_BEAR":
            if direction == "SHORT":
                score += 10
                reasons.append("Tail-wind: STRONG_BEAR breadth")
            else:
                score -= 10
                reasons.append("Headwind: buying into STRONG_BEAR")
        elif breadth_regime == "HIGH_VOL_CHOP":
            if setup_type in ("LIQUIDITY_SWEEP_REVERSAL", "FAILED_BREAKOUT_TRAP"):
                score += 8
                reasons.append("Trap/sweep favored in HIGH_VOL_CHOP")
            elif setup_type == "ORB_BREAKOUT":
                score -= 10
                reasons.append("Breakout penalized in HIGH_VOL_CHOP")

        if sector_status == "LEADER" and direction == "LONG":
            score += 7
            reasons.append("Leading sector")
        elif sector_status == "LAGGARD" and direction == "SHORT":
            score += 7
            reasons.append("Lagging sector")

        if rvol >= 1.8:
            score += 6
            reasons.append(f"Strong RVOL {rvol:.2f}x")
        elif rvol >= min_rvol:
            score += 3
            reasons.append(f"Above-avg RVOL {rvol:.2f}x")

        weighted_score = round(score * weight, 2)
        candidates.append({
            "symbol": symbol,
            "direction": direction,
            "setup_type": setup_type,
            "entry_type": entry_type,
            "entry_price": levels["entry"],
            "stop_loss": levels["stop_loss"],
            "target_1": levels["target_1"],
            "target_2": levels["target_2"],
            "risk_per_share": levels["risk_per_share"],
            "rr_ratio": levels["rr_ratio"],
            "confluence_score": weighted_score,
            "raw_score": round(score, 2),
            "setup_weight": weight,
            "atr_5m": round(atr_5m, 4),
            "vwap": round(vwap, 2),
            "ema20_5m": round(ema20_5m, 2),
            "rsi_5m": round(rsi_5m, 1),
            "rvol": round(rvol, 2),
            "pdh": round(pdh, 2),
            "pdl": round(pdl, 2),
            "orh": round(orh, 2),
            "orl": round(orl, 2),
            "htf_bias": htf_bias,
            "rs_diff": round(rs_diff, 2),
            "gap_pct": round(gap_pct, 2),
            "reasons": reasons,
        })

    low_sess = min(b["low"] for b in session_bars)
    high_sess = max(b["high"] for b in session_bars)
    scan_seq = recent_5m[-16:]
    sw_high, sw_low = _find_recent_swing(recent_5m, 10)

    # 1. LIQUIDITY_SWEEP_REVERSAL
    if (low_sess < pdl and price > pdl) or (len(session_bars) >= 2 and low_sess < orl and price > orl and last_bar["close"] > last_bar["open"]):
        swept = "PDL" if (low_sess < pdl and price > pdl) else "ORL"
        _add_candidate(
            "LIQUIDITY_SWEEP_REVERSAL", "LONG", "LIMIT_PULLBACK",
            price - limit_offset_atr * atr_5m, low_sess - atr_sl_buffer * atr_5m,
            pdh if pdh > price else orh, 60.0,
            [f"Bullish liquidity sweep of {swept} ({low_sess:.2f}) with reclaim"],
        )
    if (high_sess > pdh and price < pdh) or (len(session_bars) >= 2 and high_sess > orh and price < orh and last_bar["close"] < last_bar["open"]):
        swept = "PDH" if (high_sess > pdh and price < pdh) else "ORH"
        _add_candidate(
            "LIQUIDITY_SWEEP_REVERSAL", "SHORT", "LIMIT_PULLBACK",
            price + limit_offset_atr * atr_5m, high_sess + atr_sl_buffer * atr_5m,
            pdl if pdl < price else orl, 60.0,
            [f"Bearish liquidity sweep of {swept} ({high_sess:.2f}) with rejection"],
        )

    # 2. SMC_OB_RETEST
    for i in range(len(scan_seq) - 2, 1, -1):
        disp = scan_seq[i]
        if abs(disp["close"] - disp["open"]) < 1.35 * atr_5m:
            continue
        ob = scan_seq[i - 1]
        if disp["close"] > disp["open"] and ob["close"] < ob["open"]:
            ob_top = max(ob["open"], ob["close"])
            if ob["low"] <= price <= ob_top + 0.9 * atr_5m and price >= vwap * 0.996:
                _add_candidate(
                    "SMC_OB_RETEST", "LONG", "LIMIT_PULLBACK",
                    max(ob_top, price - limit_offset_atr * atr_5m), ob["low"] - atr_sl_buffer * atr_5m,
                    max(pdh, high_sess), 58.0,
                    [f"Bullish Order Block retest ({ob['low']:.2f}-{ob_top:.2f})"],
                )
                break
        elif disp["close"] < disp["open"] and ob["close"] > ob["open"]:
            ob_bot = min(ob["open"], ob["close"])
            if ob_bot - 0.9 * atr_5m <= price <= ob["high"] and price <= vwap * 1.004:
                _add_candidate(
                    "SMC_OB_RETEST", "SHORT", "LIMIT_PULLBACK",
                    min(ob_bot, price + limit_offset_atr * atr_5m), ob["high"] + atr_sl_buffer * atr_5m,
                    min(pdl, low_sess), 58.0,
                    [f"Bearish Order Block retest ({ob_bot:.2f}-{ob['high']:.2f})"],
                )
                break

    # 3. FVG_MITIGATION
    for i in range(len(scan_seq) - 1, 1, -1):
        c1, c2, c3 = scan_seq[i - 2], scan_seq[i - 1], scan_seq[i]
        if c3["low"] > c1["high"] and (c3["low"] - c1["high"]) >= 0.25 * atr_5m and c2["close"] > c2["open"]:
            fvg_low, fvg_high = c1["high"], c3["low"]
            if fvg_low <= price <= fvg_high + 1.0 * atr_5m and price >= vwap * 0.997:
                entry = min((fvg_high + fvg_low) / 2.0, price - limit_offset_atr * atr_5m)
                _add_candidate(
                    "FVG_MITIGATION", "LONG", "LIMIT_PULLBACK",
                    entry, min(c2["low"], fvg_low) - atr_sl_buffer * atr_5m,
                    max(pdh, high_sess), 56.0,
                    [f"Bullish FVG mitigation zone ({fvg_low:.2f}-{fvg_high:.2f})"],
                )
                break
        if c1["low"] > c3["high"] and (c1["low"] - c3["high"]) >= 0.25 * atr_5m and c2["close"] < c2["open"]:
            fvg_low, fvg_high = c3["high"], c1["low"]
            if fvg_low - 1.0 * atr_5m <= price <= fvg_high and price <= vwap * 1.003:
                entry = max((fvg_high + fvg_low) / 2.0, price + limit_offset_atr * atr_5m)
                _add_candidate(
                    "FVG_MITIGATION", "SHORT", "LIMIT_PULLBACK",
                    entry, max(c2["high"], fvg_high) + atr_sl_buffer * atr_5m,
                    min(pdl, low_sess), 56.0,
                    [f"Bearish FVG mitigation zone ({fvg_low:.2f}-{fvg_high:.2f})"],
                )
                break

    # 4. ORB_BREAKOUT
    if (orh - orl) > 0 and rvol >= max(1.0, min_rvol * 0.9):
        if price >= orh * 0.996 and price >= vwap and rsi_5m >= 50:
            entry = max(orh + 0.05 * atr_5m, price + 0.02 * atr_5m)
            _add_candidate(
                "ORB_BREAKOUT", "LONG", "STOP_BREAKOUT",
                entry, max(orl, orh - 1.15 * atr_5m) - atr_sl_buffer * atr_5m,
                pdh if pdh > entry else None, 54.0,
                [f"Bullish 10m ORB breakout trigger above {orh:.2f}"],
            )
        if price <= orl * 1.004 and price <= vwap and rsi_5m <= 50:
            entry = min(orl - 0.05 * atr_5m, price - 0.02 * atr_5m)
            _add_candidate(
                "ORB_BREAKOUT", "SHORT", "STOP_BREAKOUT",
                entry, min(orh, orl + 1.15 * atr_5m) + atr_sl_buffer * atr_5m,
                pdl if pdl < entry else None, 54.0,
                [f"Bearish 10m ORB breakdown trigger below {orl:.2f}"],
            )

    # 5. VWAP_TREND_PULLBACK
    if abs(price - vwap) / atr_5m <= 1.25:
        if price >= vwap * 0.998 and 45.0 <= rsi_5m <= 68.0 and (htf_bias == "BULL" or price >= ema20_5m):
            entry = min(price - limit_offset_atr * 0.5 * atr_5m, max(vwap, price - 0.35 * atr_5m))
            _add_candidate(
                "VWAP_TREND_PULLBACK", "LONG", "LIMIT_PULLBACK",
                entry, min(vwap, sw_low or vwap) - (0.35 + atr_sl_buffer) * atr_5m,
                pdh if pdh > entry else None, 53.0,
                [f"Institutional pullback near VWAP {vwap:.2f} (RSI {rsi_5m:.1f})"],
            )
        if price <= vwap * 1.002 and 32.0 <= rsi_5m <= 55.0 and (htf_bias == "BEAR" or price <= ema20_5m):
            entry = max(price + limit_offset_atr * 0.5 * atr_5m, min(vwap, price + 0.35 * atr_5m))
            _add_candidate(
                "VWAP_TREND_PULLBACK", "SHORT", "LIMIT_PULLBACK",
                entry, max(vwap, sw_high or vwap) + (0.35 + atr_sl_buffer) * atr_5m,
                pdl if pdl < entry else None, 53.0,
                [f"Institutional pullback near VWAP {vwap:.2f} (RSI {rsi_5m:.1f})"],
            )

    # 6. RS_LEADER_BREAKOUT (Relative strength vs index >= 1.0% + volume)
    if rvol >= max(1.1, min_rvol):
        if rs_diff >= 0.85 and price >= vwap and price >= high_sess * 0.996 and rsi_5m >= 52:
            entry = max(high_sess + 0.03 * atr_5m, price)
            _add_candidate(
                "RS_LEADER_BREAKOUT", "LONG", "STOP_BREAKOUT",
                entry, max(vwap, entry - 1.2 * atr_5m) - atr_sl_buffer * atr_5m,
                None, 61.0,
                [f"Relative strength leader ({rs_diff:+.2f}% vs index) pressing session high"],
            )
        if rs_diff <= -0.85 and price <= vwap and price <= low_sess * 1.004 and rsi_5m <= 48:
            entry = min(low_sess - 0.03 * atr_5m, price)
            _add_candidate(
                "RS_LEADER_BREAKOUT", "SHORT", "STOP_BREAKOUT",
                entry, min(vwap, entry + 1.2 * atr_5m) + atr_sl_buffer * atr_5m,
                None, 61.0,
                [f"Relative weakness laggard ({rs_diff:+.2f}% vs index) pressing session low"],
            )

    # 7. INSIDE_BAR_EXPANSION (tight volatility coil near VWAP)
    if len(recent_5m) >= 3:
        ib = recent_5m[-1]
        mb = recent_5m[-2]
        if ib["high"] <= mb["high"] and ib["low"] >= mb["low"] and (mb["high"] - mb["low"]) <= 1.8 * atr_5m:
            if price >= vwap and price >= ema20_5m:
                _add_candidate(
                    "INSIDE_BAR_EXPANSION", "LONG", "STOP_BREAKOUT",
                    mb["high"] + 0.05 * atr_5m, mb["low"] - atr_sl_buffer * atr_5m,
                    pdh if pdh > mb["high"] else None, 57.0,
                    [f"Inside-bar coil inside mother bar {mb['low']:.2f}-{mb['high']:.2f} above VWAP"],
                )
            if price <= vwap and price <= ema20_5m:
                _add_candidate(
                    "INSIDE_BAR_EXPANSION", "SHORT", "STOP_BREAKOUT",
                    mb["low"] - 0.05 * atr_5m, mb["high"] + atr_sl_buffer * atr_5m,
                    pdl if pdl < mb["low"] else None, 57.0,
                    [f"Inside-bar coil inside mother bar {mb['low']:.2f}-{mb['high']:.2f} below VWAP"],
                )

    # 8. GAP_AND_GO_RETEST (1.0% - 4.5% clean gap holding VWAP)
    if 0.8 <= gap_pct <= 4.5 and price >= vwap and price >= session_bars[0]["open"] * 0.995:
        _add_candidate(
            "GAP_AND_GO_RETEST", "LONG", "LIMIT_PULLBACK",
            max(vwap, price - 0.35 * atr_5m), min(vwap, low_sess) - atr_sl_buffer * atr_5m,
            None, 59.0,
            [f"Bullish gap-and-go (+{gap_pct:.2f}%) holding VWAP on retest"],
        )
    if -4.5 <= gap_pct <= -0.8 and price <= vwap and price <= session_bars[0]["open"] * 1.005:
        _add_candidate(
            "GAP_AND_GO_RETEST", "SHORT", "LIMIT_PULLBACK",
            min(vwap, price + 0.35 * atr_5m), max(vwap, high_sess) + atr_sl_buffer * atr_5m,
            None, 59.0,
            [f"Bearish gap-and-go ({gap_pct:.2f}%) rejected below VWAP on retest"],
        )

    # 9. FAILED_BREAKOUT_TRAP (retail stop-run trap rejecting strongly back across PDH/PDL)
    if len(session_bars) >= 2:
        bar_range = last_bar["high"] - last_bar["low"]
        if bar_range > 0:
            upper_wick = last_bar["high"] - max(last_bar["open"], last_bar["close"])
            lower_wick = min(last_bar["open"], last_bar["close"]) - last_bar["low"]
            if last_bar["high"] > pdh and last_bar["close"] < pdh and upper_wick >= 0.35 * bar_range:
                _add_candidate(
                    "FAILED_BREAKOUT_TRAP", "SHORT", "LIMIT_PULLBACK",
                    last_bar["close"] + 0.15 * atr_5m, last_bar["high"] + atr_sl_buffer * atr_5m,
                    pdl, 63.0,
                    [f"Failed breakout trap above PDH {pdh:.2f} with upper wick rejection"],
                )
            if last_bar["low"] < pdl and last_bar["close"] > pdl and lower_wick >= 0.35 * bar_range:
                _add_candidate(
                    "FAILED_BREAKOUT_TRAP", "LONG", "LIMIT_PULLBACK",
                    last_bar["close"] - 0.15 * atr_5m, last_bar["low"] - atr_sl_buffer * atr_5m,
                    pdh, 63.0,
                    [f"Failed breakdown trap below PDL {pdl:.2f} with lower wick reclaim"],
                )

    # 10. DTS_RECLAIM_MA20 (promoted from day-trader-skill 60d benchmark: US OOS +0.600R PF 3.87)
    d_closes = [float(b["close"]) for b in prev_daily]
    if len(d_closes) >= 21 and len(session_bars) >= 3:
        ma20 = sum(d_closes[-20:]) / 20.0
        ma20_prev = sum(d_closes[-21:-1]) / 20.0
        if d_closes[-2] < ma20_prev and d_closes[-1] > ma20 and price > orh:
            or3 = session_bars[: min(3, len(session_bars))]
            or3_mid = (max(b["high"] for b in or3) + min(b["low"] for b in or3)) / 2.0
            stop_px = min(or3_mid, price - 1.2 * atr_5m)
            _add_candidate(
                "DTS_RECLAIM_MA20", "LONG", "STOP_BREAKOUT",
                price, stop_px, pdh if pdh > price else None, 62.0,
                [f"Promoted DTS setup: daily MA20 reclaim ({ma20:.2f}) holding above ORH {orh:.2f}"],
            )

    # 11. DTS_BREAKOUT_20D (promoted for NSE only: NSE OOS +0.147R PF 1.32; US OOS -0.324R excluded)
    if market == "NSE" and len(d_closes) >= 21 and len(session_bars) >= 3:
        hi20 = max(d_closes[-21:-1])
        if d_closes[-1] > hi20 and price > max(prev_close, orh):
            or3 = session_bars[: min(3, len(session_bars))]
            or3_mid = (max(b["high"] for b in or3) + min(b["low"] for b in or3)) / 2.0
            stop_px = min(or3_mid, price - 1.2 * atr_5m)
            _add_candidate(
                "DTS_BREAKOUT_20D", "LONG", "STOP_BREAKOUT",
                price, stop_px, None, 60.0,
                [f"Promoted DTS setup: 20-day closing breakout ({hi20:.2f}) above ORH {orh:.2f}"],
            )

    candidates.sort(key=lambda c: c["confluence_score"], reverse=True)
    return candidates


def detect_best_setup(
    symbol: str,
    market: str,
    daily_bars: List[Dict[str, Any]],
    intraday_bars: List[Dict[str, Any]],
    target_date: str,
    shorting_allowed: bool,
    or_bars_count: int,
    adaptive_params: Dict[str, Any],
    setup_weights: Dict[str, float],
    exit_rule: Dict[str, Any],
    min_rr: float,
    breadth_regime: str,
    sector_status: str,
    index_chg_pct: float = 0.0,
    banned_setup_regimes: Optional[List[List[str]]] = None,
) -> Optional[Dict[str, Any]]:
    """Return the highest-scoring non-quarantined setup candidate."""
    all_cands = detect_all_setups(
        symbol=symbol,
        market=market,
        daily_bars=daily_bars,
        intraday_bars=intraday_bars,
        target_date=target_date,
        shorting_allowed=shorting_allowed,
        or_bars_count=or_bars_count,
        adaptive_params=adaptive_params,
        setup_weights=setup_weights,
        exit_rule=exit_rule,
        min_rr=min_rr,
        breadth_regime=breadth_regime,
        sector_status=sector_status,
        index_chg_pct=index_chg_pct,
        banned_setup_regimes=banned_setup_regimes,
        ignore_quarantine=False,
    )
    return all_cands[0] if all_cands else None
