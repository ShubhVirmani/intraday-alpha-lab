"""Dynamic risk management, position sizing, and realistic transaction costs."""

from __future__ import annotations

import math
from typing import Any, Dict, Tuple


def compute_active_risk_pct(
    equity_inr: float,
    peak_equity_inr: float,
    drawdown_throttled: bool,
    market: str,
    direction: str,
    regime: str,
    rules: Dict[str, Any],
) -> Tuple[float, bool]:
    """Return (active_risk_pct, new_drawdown_throttled_flag)."""
    dd_pct = ((peak_equity_inr - equity_inr) / peak_equity_inr * 100.0) if peak_equity_inr > 0 else 0.0
    trigger = float(rules.get("drawdown_throttle_trigger_pct", 5.0))
    reset = float(rules.get("drawdown_throttle_reset_pct", 2.5))

    throttled = drawdown_throttled
    if dd_pct >= trigger:
        throttled = True
    elif dd_pct < reset:
        throttled = False

    risk_pct = float(rules.get("base_risk_per_trade_pct", 1.0))
    if throttled:
        risk_pct = min(risk_pct, float(rules.get("drawdown_throttled_risk_pct", 0.5)))
    elif regime == "HIGH_VOL_CHOP":
        risk_pct = min(risk_pct, float(rules.get("choppy_regime_risk_pct", 0.75)))
    elif market == "US" and direction == "LONG" and regime == "STRONG_BEAR":
        risk_pct = min(risk_pct, float(rules.get("counter_trend_us_risk_pct", 0.5)))

    return risk_pct, throttled


def calculate_position_size(
    equity_inr: float,
    peak_equity_inr: float,
    drawdown_throttled: bool,
    market: str,
    direction: str,
    regime: str,
    entry: float,
    sl: float,
    usdinr: float,
    rules: Dict[str, Any],
    remaining_notional_inr: float,
    risk_multiplier: float = 1.0,
) -> Dict[str, Any]:
    """Calculate exact position quantity, INR risk, notional value, and leverage used."""
    m_rules = rules["markets"][market]
    risk_pct, new_throttled = compute_active_risk_pct(
        equity_inr, peak_equity_inr, drawdown_throttled, market, direction, regime, rules
    )
    clamped_mult = max(0.5, min(1.35, float(risk_multiplier)))
    risk_budget_inr = equity_inr * (risk_pct / 100.0) * clamped_mult
    fx = usdinr if market == "US" else 1.0
    risk_per_share_local = abs(entry - sl)
    if risk_per_share_local <= 0 or entry <= 0 or fx <= 0:
        return {"qty": 0, "risk_inr": 0.0, "notional_inr": 0.0, "reason": "Invalid entry/SL"}

    total_mult = float(m_rules["max_total_notional_multiplier"])
    picks_n = max(1, int(rules.get("picks_per_market", 5)))
    balanced_per_trade_mult = total_mult / picks_n
    effective_per_trade_mult = min(float(m_rules["max_notional_multiplier_per_trade"]), balanced_per_trade_mult * 1.15)
    per_trade_cap_inr = equity_inr * effective_per_trade_mult
    max_notional_inr = max(0.0, min(per_trade_cap_inr, remaining_notional_inr))

    risk_budget_local = risk_budget_inr / fx
    max_notional_local = max_notional_inr / fx

    raw_qty_by_risk = risk_budget_local / risk_per_share_local
    raw_qty_by_cap = max_notional_local / entry
    raw_qty = min(raw_qty_by_risk, raw_qty_by_cap)

    if m_rules.get("fractional_shares", False):
        qty = round(raw_qty, 4)
        if qty * entry * fx < 1000.0:
            qty = 0.0
    else:
        qty = int(math.floor(raw_qty))
        # Allow 1 share on high-priced NSE leaders only if within remaining notional cap
        if qty == 0 and entry * fx <= max_notional_inr and risk_per_share_local * fx <= risk_budget_inr * 1.15:
            qty = 1
        # Avoid dust positions on NSE where flat brokerage/charges distort R-multiples
        if qty * risk_per_share_local * fx < 100.0:
            qty = 0

    notional_local = qty * entry
    notional_inr = notional_local * fx
    actual_risk_inr = qty * risk_per_share_local * fx
    leverage = (notional_inr / equity_inr) if equity_inr > 0 else 0.0

    return {
        "qty": qty,
        "risk_pct": round(risk_pct, 2),
        "risk_inr": round(actual_risk_inr, 2),
        "risk_local": round(qty * risk_per_share_local, 4),
        "notional_local": round(notional_local, 2),
        "notional_inr": round(notional_inr, 2),
        "leverage_used": round(leverage, 2),
        "drawdown_throttled": new_throttled,
    }


def calculate_leg_pnl_and_charges(
    market: str,
    direction: str,
    entry_price: float,
    exit_price: float,
    qty: float,
    rules: Dict[str, Any],
) -> Dict[str, float]:
    """Compute Gross P&L, slippage cost, statutory/brokerage charges, and Net P&L in local currency."""
    if qty <= 0:
        return {
            "gross_pnl_local": 0.0,
            "slippage_local": 0.0,
            "charges_local": 0.0,
            "net_pnl_local": 0.0,
        }

    ch = rules["markets"][market]["charges"]
    slip_pct = float(ch.get("slippage_per_side_pct", 0.0003))

    entry_turnover = entry_price * qty
    exit_turnover = exit_price * qty
    gross_pnl = (exit_price - entry_price) * qty if direction == "LONG" else (entry_price - exit_price) * qty
    slippage = (entry_turnover + exit_turnover) * slip_pct

    if market == "NSE":
        buy_val = entry_turnover if direction == "LONG" else exit_turnover
        sell_val = exit_turnover if direction == "LONG" else entry_turnover
        brok_cap = float(ch.get("brokerage_cap_inr", 20.0))
        brok_pct = float(ch.get("brokerage_pct", 0.0003))
        brok_buy = min(brok_cap, buy_val * brok_pct)
        brok_sell = min(brok_cap, sell_val * brok_pct)
        brokerage = brok_buy + brok_sell
        stt = sell_val * float(ch.get("stt_sell_pct", 0.00025))
        exch_sebi = (buy_val + sell_val) * float(ch.get("exchange_sebi_pct", 0.0000317))
        stamp = buy_val * float(ch.get("stamp_buy_pct", 0.00003))
        gst = (brokerage + exch_sebi) * float(ch.get("gst_pct", 0.18))
        charges = brokerage + stt + exch_sebi + stamp + gst
    else:
        sell_val = exit_turnover if direction == "LONG" else entry_turnover
        comm = float(ch.get("commission_usd", 0.0)) * 2.0
        sec_finra = sell_val * float(ch.get("sec_finra_sell_pct", 0.00003))
        charges = comm + sec_finra

    net_pnl = gross_pnl - charges - slippage
    return {
        "gross_pnl_local": round(gross_pnl, 4),
        "slippage_local": round(slippage, 4),
        "charges_local": round(charges, 4),
        "net_pnl_local": round(net_pnl, 4),
    }
