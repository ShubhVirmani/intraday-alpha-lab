# Day-Trader Skill 60-Day Walk-Forward Benchmark — 2026-12-30

- **Generated:** 2026-12-30T23:57:52

## India NSE (60d 5m) — 2026-10-01 to 2026-12-30 (39 IS / 21 OOS days)
### Standalone Day-Trader Skill Setups (2.0R bracket, after charges)
| Setup | IS n | IS Avg R | OOS n | OOS Avg R | OOS PF | OOS WR |
|---|---:|---:|---:|---:|---:|---:|
| `DTS_BREAKOUT_20D` | 92 | -0.018R | 20 | +0.147R | 1.32 | 50.0% |
| `DTS_RECLAIM_MA20` | 23 | -0.440R | 5 | +0.013R | 1.02 | 40.0% |
| `DTS_OVERSOLD_BOUNCE` | 11 | -0.208R | 0 | +0.000R | 0.00 | 0.0% |
| `DTS_ORB_15M_ORLOW` | 442 | -0.069R | 172 | -0.241R | 0.53 | 34.9% |
| `DTS_ORB_15M_ORMID` | 457 | -0.046R | 173 | -0.243R | 0.58 | 35.3% |
| `DTS_ORB_15M_ORMID_TM` | 0 | +0.000R | 87 | -0.315R | 0.52 | 32.2% |
| `DTS_BULL_FLAG` | 54 | +0.130R | 6 | -0.670R | 0.21 | 16.7% |

### Time Machine A/B on Main v2.0.0 Active Strategies (OOS)
| Variant | Trades | Win Rate | Avg R | Total R | Profit Factor |
|---|---:|---:|---:|---:|---:|
| Control (No TM Gate) | 164 | 40.2% | -0.130R | -21.30R | 0.76 |
| Soft TM Gate | 84 | 33.3% | -0.218R | -18.35R | 0.67 |
| Strict TM Gate (>=0R) | 85 | 36.5% | -0.213R | -18.10R | 0.67 |

## US Equities (60d 5m) — 2026-10-06 to 2026-12-30 (39 IS / 21 OOS days)
### Standalone Day-Trader Skill Setups (2.0R bracket, after charges)
| Setup | IS n | IS Avg R | OOS n | OOS Avg R | OOS PF | OOS WR |
|---|---:|---:|---:|---:|---:|---:|
| `DTS_RECLAIM_MA20` | 17 | +0.094R | 14 | +0.600R | 3.87 | 64.3% |
| `DTS_BULL_FLAG` | 7 | -0.071R | 6 | +0.046R | 1.09 | 50.0% |
| `DTS_ORB_15M_ORMID_TM` | 0 | +0.000R | 83 | -0.055R | 0.89 | 43.4% |
| `DTS_OVERSOLD_BOUNCE` | 11 | -0.004R | 8 | -0.061R | 0.89 | 37.5% |
| `DTS_ORB_15M_ORMID` | 403 | -0.102R | 216 | -0.065R | 0.87 | 43.5% |
| `DTS_ORB_15M_ORLOW` | 327 | -0.093R | 182 | -0.081R | 0.75 | 44.5% |
| `DTS_BREAKOUT_20D` | 37 | -0.350R | 26 | -0.324R | 0.43 | 26.9% |

### Time Machine A/B on Main v2.0.0 Active Strategies (OOS)
| Variant | Trades | Win Rate | Avg R | Total R | Profit Factor |
|---|---:|---:|---:|---:|---:|
| Control (No TM Gate) | 161 | 37.3% | -0.200R | -32.23R | 0.67 |
| Soft TM Gate | 92 | 43.5% | -0.073R | -6.73R | 0.87 |
| Strict TM Gate (>=0R) | 81 | 43.2% | -0.099R | -8.05R | 0.82 |

## Combined (NSE + US) Time Machine A/B on Main v2.0.0 (OOS)
| Variant | Trades | Win Rate | Avg R | Total R | Profit Factor |
|---|---:|---:|---:|---:|---:|
| Control (No TM Gate) | 325 | 38.8% | -0.165R | -53.53R | 0.71 |
| Soft TM Gate | 176 | 38.6% | -0.142R | -25.08R | 0.77 |
| Strict TM Gate (>=0R) | 166 | 39.8% | -0.158R | -26.15R | 0.74 |

## Adoption Decisions
- ADOPT Soft Time Machine Gate: OOS -0.165R (PF 0.71) -> -0.142R (PF 0.77), 176/325 trades kept
- KEEP DTS_ORB_15M_ORMID in separate DTS book only (did not meet OOS >= +0.05R & PF >= 1.10, n>=5)
- KEEP DTS_ORB_15M_ORLOW in separate DTS book only (did not meet OOS >= +0.05R & PF >= 1.10, n>=5)
- PROMOTE DTS_BREAKOUT_20D candidate: NSE +0.147R PF 1.32 n=20
- KEEP DTS_BULL_FLAG in separate DTS book only (did not meet OOS >= +0.05R & PF >= 1.10, n>=5)
- PROMOTE DTS_RECLAIM_MA20 candidate: US +0.600R PF 3.87 n=14
- KEEP DTS_OVERSOLD_BOUNCE in separate DTS book only (did not meet OOS >= +0.05R & PF >= 1.10, n>=5)
