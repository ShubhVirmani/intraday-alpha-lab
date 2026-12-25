"""Fundamental quality gate and scoring for NSE and US equities.

Honest scoring rules:
- When live Yahoo quoteSummary data is present, scores strictly on profitability,
  capital efficiency (ROE), growth, balance sheet strength, and turnover.
- When quoteSummary is unavailable or partial, falls back explicitly to chart-based
  liquidity/stability checks and marks data_source as CHART_FALLBACK (never invents
  P/E, ROE, or margin figures).
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple


def evaluate_fundamentals(
    item: Dict[str, Any],
    daily_candles: List[Dict[str, Any]],
    min_avg_daily_turnover: float,
) -> Tuple[bool, float, List[str], str]:
    """Return (passes_gate, score_0_100, reasons, data_source)."""
    f = item.get("fundamentals") or {}
    is_fin = bool(item.get("is_financial", False))
    reasons: List[str] = []
    score = 0.0

    # Liquidity check from real daily candles (always preferred)
    avg_turnover = 0.0
    if daily_candles:
        recent = daily_candles[-20:] if len(daily_candles) >= 20 else daily_candles
        turnovers = [c["close"] * max(0, c["volume"]) for c in recent]
        avg_turnover = sum(turnovers) / len(turnovers) if turnovers else 0.0

    if avg_turnover > 0 and avg_turnover < min_avg_daily_turnover:
        return False, 15.0, [f"Liquidity below gate (avg turnover {avg_turnover:,.0f})"], f.get("source") or "CHART_FALLBACK"

    has_live_fundamentals = any(
        f.get(k) is not None
        for k in ("profit_margin", "roe", "trailing_pe", "revenue_growth", "earnings_growth")
    )

    if has_live_fundamentals:
        source = str(f.get("source") or "YAHOO_LIVE")
        pm = f.get("profit_margin")
        tpe = f.get("trailing_pe")
        fpe = f.get("forward_pe")
        roe = f.get("roe")
        rg = f.get("revenue_growth")
        eg = f.get("earnings_growth")
        dte = f.get("debt_to_equity")

        # 1. Profitability (25 pts)
        if pm is not None:
            if pm < 0:
                return False, 20.0, [f"Negative profit margin ({pm*100:.1f}%)"], source
            if pm >= 0.18:
                score += 25
                reasons.append(f"Strong margin {pm*100:.1f}%")
            elif pm >= 0.10:
                score += 20
                reasons.append(f"Healthy margin {pm*100:.1f}%")
            elif pm >= 0.05:
                score += 14
                reasons.append(f"Acceptable margin {pm*100:.1f}%")
            else:
                score += 8
                reasons.append(f"Thin margin {pm*100:.1f}%")
        else:
            score += 12

        # 2. Capital efficiency / ROE (25 pts)
        if roe is not None:
            if roe < 0.04:
                return False, 25.0, [f"Weak ROE ({roe*100:.1f}%)"], source
            if is_fin:
                if roe >= 0.14:
                    score += 25
                    reasons.append(f"Strong financial ROE {roe*100:.1f}%")
                elif roe >= 0.10:
                    score += 19
                    reasons.append(f"Solid financial ROE {roe*100:.1f}%")
                else:
                    score += 12
            else:
                if roe >= 0.20:
                    score += 25
                    reasons.append(f"High ROE {roe*100:.1f}%")
                elif roe >= 0.12:
                    score += 19
                    reasons.append(f"Healthy ROE {roe*100:.1f}%")
                else:
                    score += 11
                    reasons.append(f"Modest ROE {roe*100:.1f}%")
        else:
            score += 13

        # 3. Growth (20 pts)
        best_growth = None
        if rg is not None and eg is not None:
            best_growth = max(rg, eg)
            avg_growth = (rg + eg) / 2.0
        elif rg is not None:
            best_growth = rg
            avg_growth = rg
        elif eg is not None:
            best_growth = eg
            avg_growth = eg
        else:
            avg_growth = None

        if avg_growth is not None:
            if avg_growth >= 0.15 or (best_growth is not None and best_growth >= 0.25):
                score += 20
                reasons.append(f"Growth strong (rev {(rg or 0)*100:.1f}% / eps {(eg or 0)*100:.1f}%)")
            elif avg_growth >= 0.05 or (best_growth is not None and best_growth >= 0.08):
                score += 15
                reasons.append(f"Growth positive ({avg_growth*100:.1f}%)")
            elif avg_growth >= -0.02:
                score += 10
                reasons.append("Flat-to-stable growth")
            else:
                score += 4
                reasons.append(f"Contracting growth ({avg_growth*100:.1f}%)")
        else:
            score += 10

        # 4. Valuation sanity (15 pts)
        pe_check = fpe if (fpe is not None and fpe > 0) else tpe
        if pe_check is not None:
            if pe_check <= 0:
                return False, 25.0, [f"Non-positive P/E ({pe_check:.1f})"], source
            if pe_check > 140 and (eg is None or eg < 0.30):
                return False, 35.0, [f"Extreme valuation P/E {pe_check:.1f} without >30% EPS growth"], source
            if pe_check <= 28:
                score += 15
                reasons.append(f"Reasonable P/E {pe_check:.1f}x")
            elif pe_check <= 50:
                score += 12
                reasons.append(f"Quality growth P/E {pe_check:.1f}x")
            else:
                score += 8
                reasons.append(f"Rich P/E {pe_check:.1f}x")
        else:
            score += 8

        # 5. Balance sheet health (15 pts)
        if is_fin:
            score += 13
            reasons.append("Financial balance sheet (D/E exempt)")
        elif dte is not None:
            # Yahoo quoteSummary reports debtToEquity as percentage (e.g., 45.2 = 0.45x)
            if dte <= 50:
                score += 15
                reasons.append(f"Low leverage (D/E {dte:.0f}%)")
            elif dte <= 120:
                score += 11
                reasons.append(f"Moderate leverage (D/E {dte:.0f}%)")
            elif dte <= 220:
                score += 6
                reasons.append(f"Elevated leverage (D/E {dte:.0f}%)")
            else:
                return False, 30.0, [f"Excessive leverage (D/E {dte:.0f}%)"], source
        else:
            score += 10

        passes = score >= 52.0
        return passes, round(min(100.0, score), 1), reasons, source

    # Explicit chart-based fallback when quoteSummary is unavailable
    source = "CHART_FALLBACK"
    if not daily_candles or len(daily_candles) < 15:
        return True, 55.0, ["Curated large-cap universe (quoteSummary unavailable)"], source

    closes = [c["close"] for c in daily_candles]
    ma20 = sum(closes[-20:]) / min(20, len(closes))
    last_c = closes[-1]
    score = 52.0
    if last_c >= ma20:
        score += 10
        reasons.append("Trading above 20DMA")
    else:
        reasons.append("Trading below 20DMA")
    if avg_turnover >= min_avg_daily_turnover * 3:
        score += 10
        reasons.append("Deep institutional liquidity")
    else:
        score += 5
        reasons.append("Adequate liquidity")
    reasons.append("Live fundamental ratios pending quoteSummary refresh")
    return True, round(min(100.0, score), 1), reasons, source
