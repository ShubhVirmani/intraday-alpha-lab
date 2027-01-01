# Intraday Alpha Lab — Trader Playbook (`v1.0.0`)

Systematic intraday research and paper-trading journal across **India NSE** (cash MIS, Long & Short) and **US Equities** (cash account, Long-only) with a shared **₹50,000** capital pool.

> Research & paper-trading performance engine only — not SEBI-registered investment advice.

## 1. Fundamental Quality Gate (Non-Negotiable)
Every candidate must pass the quality screen before any chart setup is considered:
- **Profitability:** Positive profit margin (`> 5%`) or reasonable trailing P/E (`0 < P/E < 120`).
- **Capital Efficiency:** Healthy ROE (`>= 12%` for non-financials, sector-adjusted for banks/insurers/NBFCs).
- **Growth:** Positive revenue or earnings growth (or strong defensive compounder score).
- **Balance Sheet:** Reasonable Debt-to-Equity for non-financials (financials evaluated separately).
- **Liquidity:** High average daily turnover for tight intraday spreads and honest fills.

## 2. Market Breadth & Regime Filter
Before ranking setups, the scanner measures index trend, VIX, internal advance/decline ratio, `% above intraday VWAP`, and sector leadership:
- **STRONG_BULL:** Favor longs in leading sectors; penalize shorts heavily on NSE.
- **STRONG_BEAR:** On NSE favor shorts in lagging sectors; on US (long-only) require high-confluence reversal/relative-strength setups and halve risk per trade (`0.5%`).
- **ROTATIONAL:** Trade relative-strength leaders long and laggards short (NSE) with sector alignment bonus.
- **HIGH_VOL_CHOP:** Reduce risk per trade to `0.75%`, raise selectivity, prefer sweep reversals over breakouts.

## 3. Core SMC + Technical Setup Library
1. **LIQUIDITY_SWEEP_REVERSAL** — Sweep of prior day high/low (PDH/PDL) or opening range high/low (ORH/ORL) followed by decisive close back inside range.
2. **SMC_OB_RETEST** — Opposing candle before displacement (`> 1.4x ATR`) that breaks structure (BOS); limit entry on clean retest.
3. **FVG_MITIGATION** — Unfilled 3-candle Fair Value Gap aligned with higher-timeframe bias and VWAP.
4. **ORB_BREAKOUT** — Clean break of the 10-minute opening range with relative volume (`RVOL >= min_rvol`) and VWAP confirmation.
5. **VWAP_TREND_PULLBACK** — Established HTF trend + controlled pullback to VWAP/EMA20 zone with constructive RSI (45–68 Long / 32–55 Short).

## 4. Risk Management & Position Sizing
- **Starting Capital:** ₹50,000.00 (scales dynamically with live net equity).
- **Base Risk:** `1.0%` per trade (`₹500` at start). Throttles to `0.5%` if drawdown exceeds `5.0%` (resets below `2.5%` drawdown).
- **Daily Circuit Breaker:** Hard stop for the market session at `-3.0%` realized daily net P&L.
- **Minimum Risk:Reward:** `2.0R` to T2. Reject stops tighter than `0.35x ATR` (noise) or wider than `2.5x ATR`.
- **Two-Stage Mechanical Exit:** Exit `50%` at `T1 (1.5R)` and move stop-loss on remaining `50%` to breakeven from the next candle onward. Exit remaining `50%` at `T2 (>= 2.5R)`. Single-share NSE positions (`qty = 1`) exit 100% at T2/SL/square-off.
- **Notional Caps:** NSE MIS `<= 2.0x` equity per trade, `<= 4.5x` total concurrent. US cash `<= 0.25x` equity per trade, `<= 0.95x` total concurrent.
- **Diversification:** Maximum `2` picks from the same sector in a single market's 5-stock slate.

## 5. Honest Execution Replay Rules
- Entries trigger **strictly after** scan time (`09:25 IST` / `09:40 ET`) and before entry cutoff (`14:00 IST` / `14:30 ET`).
- Never-touched limit/stop entries log `NO_FILL` (₹0 P&L).
- If SL and Target fall inside the same candle before T1 is reached, conservatively assume **SL hit first**.
- Open positions auto square-off at `15:15 IST` (NSE) or `15:45 ET` (US).
- Both **Gross P&L** and **Net P&L** (brokerage, STT/SEC, exchange/SEBI, stamp duty, GST, and `0.03%` slippage per side) are tracked.

## 6. Self-Improvement Protocol
- Every setup starts at weight `1.0`.
- Rule and weight changes require a **minimum sample size of 5 closed trades** (no overfitting on a single session).
- High `WICK_STOP_HUNT` rates gradually widen `atr_sl_buffer`; high `MISSED_FILL` rates tighten `limit_entry_offset_atr`.
- Setups with strong expectancy earn higher selection weight; persistently negative setups are down-weighted.

## 7. Lessons & Rule Evolution Log
*(Automatically updated after live post-market audits when statistical thresholds are met.)*

### 2026-12-30 — Autonomous 60d Walk-Forward Evolution (`v2.x`)
- QUARANTINED FVG_MITIGATION: IS -0.20R & OOS -0.38R (n=137)
- QUARANTINED INSIDE_BAR_EXPANSION: IS -0.31R & OOS -0.47R (n=31)
- BANNED GAP_AND_GO_RETEST in ROTATIONAL (NSE lab avg -0.85R, n=9)
- BANNED GAP_AND_GO_RETEST in STRONG_BULL (NSE lab avg -0.42R, n=26)
- BANNED INSIDE_BAR_EXPANSION in STRONG_BULL (US lab avg -0.46R, n=9)
- BANNED LIQUIDITY_SWEEP_REVERSAL in STRONG_BEAR (US lab avg -0.40R, n=27)
- BANNED SMC_OB_RETEST in ROTATIONAL (US lab avg -0.39R, n=20)
- BANNED ORB_BREAKOUT in ROTATIONAL (US lab avg -0.37R, n=64)
- BANNED VWAP_TREND_PULLBACK in HIGH_VOL_CHOP (US lab avg -0.37R, n=57)
- BANNED FVG_MITIGATION in HIGH_VOL_CHOP (US lab avg -0.69R, n=36)
- F&O QUARANTINED FNO_FAILED_BREAKOUT_TRAP: IS -1.09R & OOS -1.08R (n=6)

### 2026-12-30 — `day-trader-skill` 60d Benchmark & Selective Adoption (`v2.1.0`)
- ADOPTED **Soft Time Machine Gate**: combined OOS `-0.165R` (PF `0.71`, n=325) -> `-0.142R` (PF `0.77`, n=176). Nuance: strong on US (`-0.200R -> -0.073R`, PF `0.87`), weaker on NSE (`-0.130R -> -0.218R`, PF `0.67`).
- ADOPTED **News Hazard Filter** in main scanner & monitor (blocks `halt`, `bankruptcy`, `delist`, `F&O ban` headlines).
- PROMOTED `DTS_RECLAIM_MA20` (US OOS **`+0.600R`, PF `3.87`, WR `64.3%`, n=14**; NSE OOS `+0.013R`, PF `1.02`, n=5).
- PROMOTED `DTS_BREAKOUT_20D` (**NSE ONLY**: NSE OOS **`+0.147R`, PF `1.32`, WR `50.0%`, n=20**; excluded on US where OOS was `-0.324R`, PF `0.43`).
- KEPT raw `DTS_ORB_15M`, `DTS_BULL_FLAG`, and `DTS_OVERSOLD_BOUNCE` in separate ₹50,000 DTS test book only (NSE ORB `-0.243R` OOS, US ORB `-0.065R` OOS).

### 2026-12-30 — Playbook `v2.2.0`
- Adjusted weight for `LIQUIDITY_SWEEP_REVERSAL`: 1.00 -> 0.92 (n=5, avg R=-0.53, WR=40.0%)

### 2026-12-30 — EQUITY Accountability Review
- QUARANTINED LIQUIDITY_SWEEP_REVERSAL (weight -> 0.0): losing live edge (n=5, 2W/3L, avg R=-0.53)
- ACTIVATED DEFENSIVE MODE (EQUITY): red_streak=2, dd=3.91% -> max picks 3, +8 min score

### 2026-12-31 — Playbook `v2.3.0`
- Adjusted weight for `LIQUIDITY_SWEEP_REVERSAL`: 0.00 -> 0.55 (n=5, avg R=-0.53, WR=40.0%)

### 2026-12-31 — EQUITY Accountability Review
- QUARANTINED LIQUIDITY_SWEEP_REVERSAL (weight -> 0.0): losing live edge (n=5, 2W/3L, avg R=-0.53)

### 2026-12-31 — Playbook `v2.4.0`
- Adjusted weight for `LIQUIDITY_SWEEP_REVERSAL`: 0.00 -> 0.55 (n=5, avg R=-0.53, WR=40.0%)
- Adjusted weight for `VWAP_TREND_PULLBACK`: 0.80 -> 0.72 (n=7, avg R=-0.49, WR=28.6%)

### 2026-12-31 — EQUITY Accountability Review
- QUARANTINED LIQUIDITY_SWEEP_REVERSAL (weight -> 0.0): losing live edge (n=5, 2W/3L, avg R=-0.53)
- QUARANTINED VWAP_TREND_PULLBACK (weight -> 0.0): losing live edge (n=7, 2W/5L, avg R=-0.49)
- BANNED VWAP_TREND_PULLBACK in ROTATIONAL regime (n=6, avg R=-0.47)

### 2027-01-01 — Playbook `v2.5.0`
- Adjusted weight for `LIQUIDITY_SWEEP_REVERSAL`: 0.00 -> 0.55 (n=5, avg R=-0.53, WR=40.0%)
- Adjusted weight for `VWAP_TREND_PULLBACK`: 0.00 -> 0.55 (n=7, avg R=-0.49, WR=28.6%)
- Adjusted weight for `GAP_AND_GO_RETEST`: 1.00 -> 0.92 (n=7, avg R=-0.30, WR=42.9%)

### 2027-01-01 — EQUITY Accountability Review
- QUARANTINED LIQUIDITY_SWEEP_REVERSAL (weight -> 0.0): losing live edge (n=5, 2W/3L, avg R=-0.53)
- QUARANTINED VWAP_TREND_PULLBACK (weight -> 0.0): losing live edge (n=7, 2W/5L, avg R=-0.49)
- TRIMMED GAP_AND_GO_RETEST: weight 0.92 -> 0.77, risk 0.65x (n=7, avg R=-0.30)

### 2027-01-01 — FNO Accountability Review
- ACTIVATED DEFENSIVE MODE (FNO): red_streak=2, dd=4.45% -> max picks 2, +8 min score
