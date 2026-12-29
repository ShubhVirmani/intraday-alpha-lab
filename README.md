# Intraday Alpha Lab

Cloud-hosted, self-improving intraday paper-trading research and exact entry-to-exit replay journal for **India NSE** (cash MIS, Long & Short) and **US Equities** (cash account, Long-only), running on a shared **₹50,000** capital pool.

> Research and paper-trading performance engine only — not SEBI-registered investment advice.

## Automated Cloud Schedule (Netlify Scheduled Functions → GitHub Actions)
Exact-minute UTC triggers run inside **Netlify Scheduled Functions** (`netlify/functions/*.mjs`) and dispatch `intraday-loop.yml` on GitHub Actions via `workflow_dispatch` (requiring `GH_WORKFLOW_TOKEN` env var in Netlify with fine-grained `Actions: Read and write` scope on this repo). US triggers check exact `America/New_York` time inside Netlify first so inactive DST slots use **0 GitHub minutes**.

| Function | Job | Schedule (UTC) | Local Market Time |
|---|---|---|---|
| `nse-morning.mjs` | `nse_morning` | `55 3 * * 1-5` | Mon–Fri `09:25 IST` |
| `nse-monitor.mjs` | `nse_monitor` | `15,45 4-9 * * 1-5` | Mon–Fri `09:45–15:15 IST` (every 30m) |
| `nse-audit.mjs` | `nse_audit` | `15 10 * * 1-5` | Mon–Fri `15:45 IST` |
| `us-morning-edt.mjs` / `est` | `us_morning` | `40 13/14 * * 1-5` | Mon–Fri `09:40 ET` |
| `us-monitor.mjs` | `us_monitor` | `0,30 14-20 * * 1-5` | Mon–Fri `10:00–15:40 ET` (every 30m) |
| `us-audit-edt.mjs` / `est` | `us_audit` | `15 20/21 * * 1-5` | Mon–Fri `16:15 ET` |
| `weekly-fundamentals.mjs` | `weekly_fundamentals` | `30 4 * * 0` | Sunday `10:00 IST` |

## Live 30-Second Dashboard Quotes
While the hosted Netlify dashboard tab is open, `netlify/functions/live-quotes.mjs` (`/api/live-quotes`) refreshes live prices and floating P&L every 30 seconds straight from Yahoo Finance — **0 GitHub Actions minutes used**.

## Key Safeguards
- **Strict scan windows & zero retroactive fills:** Live picks (including mid-session replacements) record `fill_start_time = max(scan_time, actual_run_time)`.
- **Adaptive mid-day management:** The 30-min monitor tracks open/T1/closed states, cancels pending setups that fight a flipped strong regime or already missed T1, and replenishes slots cleanly with current-breadth setups.
- **Honest replay:** Same-candle SL + Target conflicts count SL first; unfilled orders record `NO_FILL`; cancelled orders record `CANCELLED`.
- **Realistic costs:** Tracks Gross and Net P&L after NSE brokerage/STT/exchange/stamp/GST or US SEC/FINRA fees plus `0.03%` slippage per side.
