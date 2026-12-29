# Intraday Alpha Lab

Cloud-hosted, self-improving intraday paper-trading research and exact entry-to-exit replay journal for **India NSE** (cash MIS, Long & Short) and **US Equities** (cash account, Long-only), running on a shared **₹50,000** capital pool.

> Research and paper-trading performance engine only — not SEBI-registered investment advice.

## Automated Cloud Schedule (Netlify Scheduled Functions → GitHub Actions)
Exact-minute UTC triggers run inside **Netlify Scheduled Functions** (`netlify/functions/*.mjs`) and dispatch `intraday-loop.yml` on GitHub Actions via `workflow_dispatch` (requiring `GH_WORKFLOW_TOKEN` env var in Netlify with fine-grained `Actions: Read and write` scope on this repo):

| Function | Job | Schedule (UTC) | Local Market Time |
|---|---|---|---|
| `nse-morning.mjs` | `nse_morning` | `55 3 * * 1-5` | Mon–Fri `09:25 IST` |
| `nse-audit.mjs` | `nse_audit` | `15 10 * * 1-5` | Mon–Fri `15:45 IST` |
| `us-morning-edt.mjs` | `us_morning` | `40 13 * * 1-5` | Mon–Fri `09:40 EDT` |
| `us-morning-est.mjs` | `us_morning` | `40 14 * * 1-5` | Mon–Fri `09:40 EST` |
| `us-audit-edt.mjs` | `us_audit` | `15 20 * * 1-5` | Mon–Fri `16:15 EDT` |
| `us-audit-est.mjs` | `us_audit` | `15 21 * * 1-5` | Mon–Fri `16:15 EST` |
| `weekly-fundamentals.mjs` | `weekly_fundamentals` | `30 4 * * 0` | Sunday `10:00 IST` |

Every run automatically commits updated picks, chronological `1m`/`5m` replay audits, `data/ledger.json`, `data/trades.csv`, `playbook/playbook.md`, `playbook/lessons.json`, and rebuilt `dashboard/index.html`.

## Manual Trigger
Open **Actions → Intraday Alpha Lab Daily Loop → Run workflow** on GitHub and select any job (`catchup`, `nse_morning`, `nse_audit`, `us_morning`, `us_audit`, `weekly_fundamentals`).

## Live Dashboard
Published from `dashboard/` (`netlify.toml`) as a zero-backend static site (`dashboard/index.html` embeds the latest compiled JSON payload).

## Key Safeguards
- **Strict scan windows:** `nse_morning` only runs inside `09:25–14:00 IST`; `us_morning` only runs inside `09:40–15:00 ET`. Late triggers outside those windows are safely ignored.
- **Zero retroactive fills:** Live scans record `fill_start_time = max(scan_time, actual_run_time)` so any minor trigger delay never grants hindsight fills.
- **Honest tie-breaking:** Same-candle SL + Target conflicts count SL hit first; unfilled limit/stop orders record `NO_FILL`.
- **Realistic costs:** Tracks both Gross P&L and Net P&L after NSE brokerage/STT/exchange/stamp/GST or US SEC/FINRA fees plus `0.03%` slippage per side.
- **Anti-overfitting:** Setup weights and SL/pullback parameters adjust only after at least `5` closed trades.
