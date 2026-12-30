"""Pure-Python SMC (Smart Money Concepts) and intraday technical setup detector.

Implements:
- EMA, RSI, ATR, session VWAP, relative volume (RVOL), opening range (ORH/ORL)
- Higher-timeframe bias (daily EMA20/50 + 15m swing structure)
- 5 setups:
  1. LIQUIDITY_SWEEP_REVERSAL
  2. SMC_OB_RETEST
  3. FVG_MITIGATION
  4. ORB_BREAKOUT
  5. VWAP_TREND_PULLBACK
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
) -> Optional[Dict[str, Any]]:
    """Evaluate all 5 SMC/technical setups and return the highest-scoring valid trade plan."""
    prev_daily = [b for b in daily_bars if b["date"] < target_date]
    if len(prev_daily) < 5:
        return None

    session_bars = [b for b in intraday_bars if b["date"] == target_date]
    prev_intra = [b for b in intraday_bars if b["date"] < target_date]
    if not session_bars:
        return None

    last_bar = session_bars[-1]
    price = last_bar["close"]
    pdh = prev_daily[-1]["high"]
    pdl = prev_daily[-1]["low"]

    # Calculate intraday 5m ATR using previous + current session bars for stability
    recent_5m = (prev_intra[-30:] + session_bars)[-35:]
    atr_5m = atr(recent_5m, 14)
    if atr_5m <= 0:
        atr_5m = atr(prev_daily[-15:], 14) / 6.0
    if atr_5m <= 0:
        return None

    # Opening range (first N 5m bars of session)
    or_slice = session_bars[: min(or_bars_count, len(session_bars))]
    orh = max(b["high"] for b in or_slice)
    orl = min(b["low"] for b in or_slice)

    # VWAP, EMA20, RSI, RVOL
    vwap_list = session_vwap_series(session_bars)
    vwap = vwap_list[-1]
    closes_5m = [b["close"] for b in recent_5m]
    ema20_5m = ema(closes_5m, min(20, len(closes_5m)))[-1]
    rsi_5m = rsi(closes_5m, 14)

    # Relative volume vs average 5m volume from prior sessions
    prev_vols = [b["volume"] for b in prev_intra[-120:] if b["volume"] > 0]
    avg_bar_vol = (sum(prev_vols) / len(prev_vols)) if prev_vols else 0.0
    recent_vol = sum(b["volume"] for b in session_bars[-min(2, len(session_bars)):]) / min(2, len(session_bars))
    rvol = (recent_vol / avg_bar_vol) if avg_bar_vol > 0 else 1.2

    htf_bias, htf_strength = compute_htf_bias(prev_daily, prev_intra)
    atr_sl_buffer = float(adaptive_params.get("atr_sl_buffer", 0.25))
    limit_offset_atr = float(adaptive_params.get("limit_entry_offset_atr", 0.15))
    min_rvol = float(adaptive_params.get("min_rvol", 1.2))
    t1_r = float(exit_rule.get("t1_r_multiple", 1.5))
    t2_r = float(exit_rule.get("t2_r_multiple", 2.5))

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

        # HTF alignment
        if (direction == "LONG" and htf_bias == "BULL") or (direction == "SHORT" and htf_bias == "BEAR"):
            score += 12 + min(4, htf_strength)
            reasons.append(f"HTF bias aligned ({htf_bias})")
        elif htf_bias != "NEUTRAL":
            score -= 8
            reasons.append(f"Counter HTF bias ({htf_bias})")

        # Breadth regime alignment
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
            if setup_type == "LIQUIDITY_SWEEP_REVERSAL":
                score += 8
                reasons.append("Sweep favored in HIGH_VOL_CHOP")
            elif setup_type == "ORB_BREAKOUT":
                score -= 10
                reasons.append("Breakout penalized in HIGH_VOL_CHOP")

        # Sector leadership alignment
        if sector_status == "LEADER" and direction == "LONG":
            score += 7
            reasons.append("Leading sector")
        elif sector_status == "LAGGARD" and direction == "SHORT":
            score += 7
            reasons.append("Lagging sector")

        # RVOL bonus
        if rvol >= 1.8:
            score += 6
            reasons.append(f"Strong RVOL {rvol:.2f}x")
        elif rvol >= min_rvol:
            score += 3
            reasons.append(f"Above-avg RVOL {rvol:.2f}x")

        weight = float(setup_weights.get(setup_type, 1.0))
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
            "reasons": reasons,
        })

    # 1. LIQUIDITY_SWEEP_REVERSAL (sweep PDL/ORL or PDH/ORH and reclaim inside)
    low_sess = min(b["low"] for b in session_bars)
    high_sess = max(b["high"] for b in session_bars)
    if (low_sess < pdl and price > pdl) or (len(session_bars) >= 3 and low_sess < orl and price > orl and last_bar["close"] > last_bar["open"]):
        swept = "PDL" if (low_sess < pdl and price > pdl) else "ORL"
        entry = price - limit_offset_atr * atr_5m
        sl = low_sess - atr_sl_buffer * atr_5m
        _add_candidate(
            "LIQUIDITY_SWEEP_REVERSAL",
            "LONG",
            "LIMIT_PULLBACK",
            entry,
            sl,
            pdh if pdh > price else orh,
            60.0,
            [f"Bullish liquidity sweep of {swept} ({low_sess:.2f}) with reclaim"],
        )
    if (high_sess > pdh and price < pdh) or (len(session_bars) >= 3 and high_sess > orh and price < orh and last_bar["close"] < last_bar["open"]):
        swept = "PDH" if (high_sess > pdh and price < pdh) else "ORH"
        entry = price + limit_offset_atr * atr_5m
        sl = high_sess + atr_sl_buffer * atr_5m
        _add_candidate(
            "LIQUIDITY_SWEEP_REVERSAL",
            "SHORT",
            "LIMIT_PULLBACK",
            entry,
            sl,
            pdl if pdl < price else orl,
            60.0,
            [f"Bearish liquidity sweep of {swept} ({high_sess:.2f}) with rejection"],
        )

    # 2. SMC_OB_RETEST (opposing candle before displacement > 1.35x ATR)
    scan_seq = recent_5m[-16:]
    for i in range(len(scan_seq) - 2, 1, -1):
        disp = scan_seq[i]
        body = abs(disp["close"] - disp["open"])
        if body < 1.35 * atr_5m:
            continue
        ob = scan_seq[i - 1]
        if disp["close"] > disp["open"] and ob["close"] < ob["open"]:
            # Bullish OB zone
            ob_top = max(ob["open"], ob["close"])
            ob_low = ob["low"]
            if ob_low <= price <= ob_top + 0.9 * atr_5m and price >= vwap * 0.996:
                entry = max(ob_top, price - limit_offset_atr * atr_5m)
                sl = ob_low - atr_sl_buffer * atr_5m
                _add_candidate(
                    "SMC_OB_RETEST",
                    "LONG",
                    "LIMIT_PULLBACK",
                    entry,
                    sl,
                    max(pdh, high_sess),
                    58.0,
                    [f"Bullish Order Block retest ({ob_low:.2f}-{ob_top:.2f}) after displacement"],
                )
                break
        elif disp["close"] < disp["open"] and ob["close"] > ob["open"]:
            ob_bot = min(ob["open"], ob["close"])
            ob_high = ob["high"]
            if ob_bot - 0.9 * atr_5m <= price <= ob_high and price <= vwap * 1.004:
                entry = min(ob_bot, price + limit_offset_atr * atr_5m)
                sl = ob_high + atr_sl_buffer * atr_5m
                _add_candidate(
                    "SMC_OB_RETEST",
                    "SHORT",
                    "LIMIT_PULLBACK",
                    entry,
                    sl,
                    min(pdl, low_sess),
                    58.0,
                    [f"Bearish Order Block retest ({ob_bot:.2f}-{ob_high:.2f}) after displacement"],
                )
                break

    # 3. FVG_MITIGATION (3-candle imbalance aligned with VWAP)
    for i in range(len(scan_seq) - 1, 1, -1):
        c1, c2, c3 = scan_seq[i - 2], scan_seq[i - 1], scan_seq[i]
        # Bullish FVG: c1 high < c3 low
        if c3["low"] > c1["high"] and (c3["low"] - c1["high"]) >= 0.25 * atr_5m and c2["close"] > c2["open"]:
            fvg_low, fvg_high = c1["high"], c3["low"]
            if fvg_low <= price <= fvg_high + 1.0 * atr_5m and price >= vwap * 0.997:
                entry = (fvg_high + fvg_low) / 2.0
                if entry > price:
                    entry = price - limit_offset_atr * atr_5m
                sl = min(c2["low"], fvg_low) - atr_sl_buffer * atr_5m
                _add_candidate(
                    "FVG_MITIGATION",
                    "LONG",
                    "LIMIT_PULLBACK",
                    entry,
                    sl,
                    max(pdh, high_sess),
                    56.0,
                    [f"Bullish FVG mitigation zone ({fvg_low:.2f}-{fvg_high:.2f})"],
                )
                break
        # Bearish FVG: c1 low > c3 high
        if c1["low"] > c3["high"] and (c1["low"] - c3["high"]) >= 0.25 * atr_5m and c2["close"] < c2["open"]:
            fvg_low, fvg_high = c3["high"], c1["low"]
            if fvg_low - 1.0 * atr_5m <= price <= fvg_high and price <= vwap * 1.003:
                entry = (fvg_high + fvg_low) / 2.0
                if entry < price:
                    entry = price + limit_offset_atr * atr_5m
                sl = max(c2["high"], fvg_high) + atr_sl_buffer * atr_5m
                _add_candidate(
                    "FVG_MITIGATION",
                    "SHORT",
                    "LIMIT_PULLBACK",
                    entry,
                    sl,
                    min(pdl, low_sess),
                    56.0,
                    [f"Bearish FVG mitigation zone ({fvg_low:.2f}-{fvg_high:.2f})"],
                )
                break

    # 4. ORB_BREAKOUT (10-min opening range breakout with VWAP & RVOL)
    or_range = orh - orl
    if or_range > 0 and rvol >= max(1.0, min_rvol * 0.9):
        if price >= orh * 0.996 and price >= vwap and rsi_5m >= 50:
            entry = max(orh + 0.05 * atr_5m, price + 0.02 * atr_5m)
            sl = max(orl, orh - 1.15 * atr_5m) - atr_sl_buffer * atr_5m
            _add_candidate(
                "ORB_BREAKOUT",
                "LONG",
                "STOP_BREAKOUT",
                entry,
                sl,
                pdh if pdh > entry else None,
                54.0,
                [f"Bullish 10m ORB breakout trigger above {orh:.2f} (VWAP {vwap:.2f})"],
            )
        if price <= orl * 1.004 and price <= vwap and rsi_5m <= 50:
            entry = min(orl - 0.05 * atr_5m, price - 0.02 * atr_5m)
            sl = min(orh, orl + 1.15 * atr_5m) + atr_sl_buffer * atr_5m
            _add_candidate(
                "ORB_BREAKOUT",
                "SHORT",
                "STOP_BREAKOUT",
                entry,
                sl,
                pdl if pdl < entry else None,
                54.0,
                [f"Bearish 10m ORB breakdown trigger below {orl:.2f} (VWAP {vwap:.2f})"],
            )

    # 5. VWAP_TREND_PULLBACK (institutional trend pullback to VWAP/EMA20)
    dist_vwap_atr = abs(price - vwap) / atr_5m
    sw_high, sw_low = _find_recent_swing(recent_5m, 10)
    if dist_vwap_atr <= 1.25:
        if price >= vwap * 0.998 and 45.0 <= rsi_5m <= 68.0 and (htf_bias == "BULL" or price >= ema20_5m):
            entry = min(price - limit_offset_atr * 0.5 * atr_5m, max(vwap, price - 0.35 * atr_5m))
            if entry <= 0:
                entry = price
            sl = min(vwap, sw_low or vwap) - (0.35 + atr_sl_buffer) * atr_5m
            _add_candidate(
                "VWAP_TREND_PULLBACK",
                "LONG",
                "LIMIT_PULLBACK",
                entry,
                sl,
                pdh if pdh > entry else None,
                53.0,
                [f"Institutional pullback near VWAP {vwap:.2f} / EMA20 {ema20_5m:.2f} (RSI {rsi_5m:.1f})"],
            )
        if price <= vwap * 1.002 and 32.0 <= rsi_5m <= 55.0 and (htf_bias == "BEAR" or price <= ema20_5m):
            entry = max(price + limit_offset_atr * 0.5 * atr_5m, min(vwap, price + 0.35 * atr_5m))
            sl = max(vwap, sw_high or vwap) + (0.35 + atr_sl_buffer) * atr_5m
            _add_candidate(
                "VWAP_TREND_PULLBACK",
                "SHORT",
                "LIMIT_PULLBACK",
                entry,
                sl,
                pdl if pdl < entry else None,
                53.0,
                [f"Institutional pullback near VWAP {vwap:.2f} / EMA20 {ema20_5m:.2f} (RSI {rsi_5m:.1f})"],
            )

    if not candidates:
        return None

    candidates.sort(key=lambda c: c["confluence_score"], reverse=True)
    return candidates[0]
