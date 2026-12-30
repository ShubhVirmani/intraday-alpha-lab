# Autonomous Walk-Forward Strategy Lab — 2026-12-30

- **Generated:** 2026-12-30T18:29:53
- **Equity Statuses:** 0 doubled down · 7 active · 2 quarantined
- **F&O Statuses:** 0 doubled down · 4 active · 1 quarantined

## India NSE (60d 5m) — 2026-10-01 to 2026-12-30 (60 days: 39 IS / 21 OOS)
| Strategy | IS n | IS Avg R | OOS n | OOS Avg R | OOS PF | Comb Avg R |
|---|---:|---:|---:|---:|---:|---:|
| `RS_LEADER_BREAKOUT` | 11 | -0.43R | 1 | +2.24R | 9.99 | -0.21R |
| `GAP_AND_GO_RETEST` | 42 | -0.52R | 7 | +0.52R | 3.03 | -0.37R |
| `LIQUIDITY_SWEEP_REVERSAL` | 77 | +0.05R | 39 | +0.06R | 1.16 | +0.06R |
| `VWAP_TREND_PULLBACK` | 300 | -0.13R | 139 | -0.16R | 0.71 | -0.14R |
| `ORB_BREAKOUT` | 65 | -0.04R | 24 | -0.25R | 0.59 | -0.10R |
| `FVG_MITIGATION` | 37 | -0.01R | 14 | -0.25R | 0.57 | -0.08R |
| `SMC_OB_RETEST` | 22 | +0.06R | 21 | -0.29R | 0.44 | -0.11R |
| `INSIDE_BAR_EXPANSION` | 10 | -0.35R | 1 | -1.24R | 0.00 | -0.43R |

## US Equities (60d 5m) — 2026-10-05 to 2026-12-29 (60 days: 39 IS / 21 OOS)
| Strategy | IS n | IS Avg R | OOS n | OOS Avg R | OOS PF | Comb Avg R |
|---|---:|---:|---:|---:|---:|---:|
| `RS_LEADER_BREAKOUT` | 73 | -0.06R | 41 | -0.06R | 0.92 | -0.06R |
| `GAP_AND_GO_RETEST` | 60 | +0.12R | 37 | -0.06R | 0.89 | +0.05R |
| `SMC_OB_RETEST` | 29 | -0.19R | 11 | -0.13R | 0.76 | -0.17R |
| `LIQUIDITY_SWEEP_REVERSAL` | 111 | -0.17R | 62 | -0.25R | 0.57 | -0.20R |
| `ORB_BREAKOUT` | 143 | -0.10R | 90 | -0.25R | 0.65 | -0.16R |
| `VWAP_TREND_PULLBACK` | 119 | +0.01R | 57 | -0.27R | 0.53 | -0.08R |
| `INSIDE_BAR_EXPANSION` | 16 | -0.28R | 4 | -0.28R | 0.18 | -0.28R |
| `FAILED_BREAKOUT_TRAP` | 8 | -0.13R | 3 | -0.41R | 0.43 | -0.21R |
| `FVG_MITIGATION` | 45 | -0.35R | 41 | -0.43R | 0.43 | -0.39R |

## Indian F&O Options (60d 5m) — 2026-10-01 to 2026-12-30 (60 days: 39 IS / 21 OOS)
| Strategy | IS n | IS Avg R | OOS n | OOS Avg R | OOS PF | Comb Avg R |
|---|---:|---:|---:|---:|---:|---:|
| `FNO_SWEEP_DISPLACEMENT` | 27 | -0.34R | 17 | +0.40R | 2.13 | -0.05R |
| `FNO_INSIDE_BAR_EXPANSION` | 23 | -0.08R | 16 | +0.07R | 1.12 | -0.01R |
| `FNO_ORB_EXPANSION` | 76 | -0.04R | 41 | -0.21R | 0.62 | -0.10R |
| `FNO_VWAP_MOMENTUM` | 98 | -0.01R | 48 | -0.46R | 0.42 | -0.16R |
| `FNO_FAILED_BREAKOUT_TRAP` | 4 | -1.09R | 2 | -1.08R | 0.00 | -1.09R |

## Autonomous Decisions Applied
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
