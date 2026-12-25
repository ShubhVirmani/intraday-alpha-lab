"""CLI entrypoint for Intraday Alpha Lab.

Commands:
  python run.py refresh-fundamentals --market NSE|US|BOTH
  python run.py scan --market NSE|US|BOTH [--force-preview] [--date YYYY-MM-DD]
  python run.py audit --market NSE|US|BOTH [--date YYYY-MM-DD] [--dry-run]
  python run.py smoke-test [--market NSE|US|BOTH]
  python run.py build-dashboard
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.auditor import audit_market
from engine.dashboard_builder import build_dashboard
from engine.market_data import YahooClient
from engine.scanner import load_json, refresh_fundamentals_for_market, save_json, scan_market


def _markets_arg(val: str) -> List[str]:
    v = val.upper()
    if v == "BOTH":
        return ["NSE", "US"]
    if v in ("NSE", "US"):
        return [v]
    raise SystemExit(f"Unsupported market: {val}")


def _print_scan_summary(res: dict) -> None:
    if res.get("skipped"):
        print(f"[{res['market']}] SKIPPED ({res['date']}): {res.get('reason')}")
        return
    b = res["breadth"]
    tag = "PREVIEW" if res.get("is_preview") else "LIVE"
    print(f"\n=== {res['market']} {tag} SCAN — {res['date']} ({res['scan_time']} {res['timezone']}) ===")
    print(f"Regime: {b['regime']} | Index: {b['primary_index_change_pct']:+.2f}% | VIX: {b.get('vix', 'N/A')} | Adv: {b['adv_pct']:.1f}% | Above VWAP: {b['above_vwap_pct']:.1f}%")
    print(f"Stats: {res['stats']['tickers_with_data']} data, {res['stats']['passed_fundamentals']} pass fund, {res['stats']['valid_setups']} valid SMC, {res['stats']['selected']} picked")
    curr = "₹" if res["market"] == "NSE" else "$"
    for i, p in enumerate(res["picks"], 1):
        print(
            f"  {i}. {p['symbol']:13s} {p['direction']:5s} {p['setup_type']:25s} "
            f"E:{curr}{p['entry_price']:.2f} SL:{curr}{p['stop_loss']:.2f} "
            f"T1:{curr}{p['target_1']:.2f} T2:{curr}{p['target_2']:.2f} "
            f"Qty:{p['qty']} Risk:₹{p['risk_inr']:.0f} Fund:{p['fundamental_score']:.0f} Score:{p['confluence_score']:.1f}"
        )


def _print_audit_summary(res: dict) -> None:
    if res.get("skipped"):
        print(f"[{res['market']}] AUDIT SKIPPED ({res['date']}): {res.get('reason')}")
        return
    tag = "DRY-RUN" if res.get("dry_run") else "LIVE"
    print(f"\n=== {res['market']} {tag} AUDIT — {res['date']} ({res['candle_interval']} replay) ===")
    print(
        f"Filled: {res['filled_count']} ({res['wins']}W/{res['losses']}L/{res['breakeven']}BE) | "
        f"No-Fill: {res['no_fill_count']} | Gross: ₹{res['session_gross_pnl_inr']:+.2f} | "
        f"Charges+Slip: ₹{res['session_charges_inr']:.2f} | Net: ₹{res['session_net_pnl_inr']:+.2f}"
    )
    for r in res["results"]:
        print(
            f"  - {r['symbol']:13s} {r['direction']:5s} {r['status']:10s} "
            f"Reason:{r['exit_reason']:18s} Net:₹{r['net_pnl_inr']:+8.2f} ({r['r_multiple_net']:+.2f}R) [{r['diagnostic_tag']}]"
        )
    if res.get("rule_changes"):
        print("Rule Updates:")
        for c in res["rule_changes"]:
            print(f"  * {c}")


def cmd_refresh_fundamentals(args: argparse.Namespace) -> None:
    client = YahooClient(min_delay=0.14)
    for m in _markets_arg(args.market):
        print(f"Refreshing {m} fundamentals from Yahoo Finance...")
        stats = refresh_fundamentals_for_market(m, client=client)
        print(f"  [{m}] updated={stats['updated']}, failed={stats['failed']}, total={stats['total']}")


def cmd_scan(args: argparse.Namespace) -> None:
    client = YahooClient(min_delay=0.06)
    for m in _markets_arg(args.market):
        res = scan_market(
            market=m,
            target_date=args.date,
            preview=args.force_preview,
            slice_to_scan_time=True,
            client=client,
            save_files=True,
        )
        _print_scan_summary(res)


def cmd_audit(args: argparse.Namespace) -> None:
    client = YahooClient(min_delay=0.06)
    for m in _markets_arg(args.market):
        res = audit_market(
            market=m,
            target_date=args.date,
            dry_run=args.dry_run,
            client=client,
        )
        _print_audit_summary(res)


def cmd_smoke_test(args: argparse.Namespace) -> None:
    """Zero-lookahead historical dry-run replay on the latest completed session."""
    client = YahooClient(min_delay=0.05)
    rules = load_json(ROOT / "config" / "rules.json")
    smoke_out = {"markets": {}}

    for m in _markets_arg(args.market):
        m_rules = rules["markets"][m]
        uni = load_json(ROOT / "config" / f"universe_{m.lower()}.json")
        print(f"\nFetching real market data for {m} smoke test...")

        usdinr, usdinr_live = client.fetch_usdinr(float(rules.get("fallback_usdinr", 84.5)))
        daily_map = {}
        intraday_map = {}
        index_map = {}
        index_intra_map = {}
        sector_etf_map = {}

        for idx_sym in m_rules.get("indices", []):
            bars, _ = client.fetch_chart(idx_sym, interval="1d", range_str="1mo", market=m)
            index_map[idx_sym] = bars
            if "VIX" not in idx_sym.upper():
                ibars, _ = client.fetch_chart(idx_sym, interval="5m", range_str="5d", market=m)
                if ibars:
                    index_intra_map[idx_sym] = ibars
        for etf in (m_rules.get("sector_etfs") or {}).values():
            bars, _ = client.fetch_chart(etf, interval="1d", range_str="1mo", market=m)
            sector_etf_map[etf] = bars

        for item in uni["tickers"]:
            sym = item["symbol"]
            d_bars, _ = client.fetch_chart(sym, interval="1d", range_str="3mo", market=m)
            i_bars, _ = client.fetch_chart(sym, interval="5m", range_str="5d", market=m)
            if d_bars:
                daily_map[sym] = d_bars
            if i_bars:
                intraday_map[sym] = i_bars

        # Find most recent completed session with >= 30 intraday bars across liquid leaders
        date_counts = {}
        for bars in intraday_map.values():
            per_date = {}
            for b in bars:
                per_date[b["date"]] = per_date.get(b["date"], 0) + 1
            for d, cnt in per_date.items():
                if cnt >= 25:
                    date_counts[d] = date_counts.get(d, 0) + 1
        if not date_counts:
            print(f"[{m}] No completed session with sufficient intraday bars found.")
            continue
        target_date = max(d for d, c in date_counts.items() if c >= min(10, max(date_counts.values())))

        cached = {
            "usdinr": usdinr,
            "usdinr_live": usdinr_live,
            "daily_map": daily_map,
            "intraday_map": intraday_map,
            "index_map": index_map,
            "index_intra_map": index_intra_map,
            "sector_etf_map": sector_etf_map,
        }

        # Zero-lookahead scan sliced strictly <= scan_time on target_date
        picks_payload = scan_market(
            market=m,
            target_date=target_date,
            preview=True,
            slice_to_scan_time=True,
            client=client,
            save_files=False,
            use_cached_data=cached,
        )
        _print_scan_summary(picks_payload)

        # Replay strictly on subsequent bars (dry_run=True -> ledger untouched)
        audit_res = audit_market(
            market=m,
            target_date=target_date,
            dry_run=True,
            picks_payload_override=picks_payload,
            client=client,
        )
        _print_audit_summary(audit_res)

        # Also save a non-ledger preview watchlist using the FULL completed session snapshot
        preview_payload = scan_market(
            market=m,
            target_date=target_date,
            preview=True,
            slice_to_scan_time=False,
            client=client,
            save_files=True,
            use_cached_data=cached,
        )
        print(f"  -> Saved next-session preview watchlist for {m} ({preview_payload['stats']['selected']} picks) from {target_date} close.")

        smoke_out["markets"][m] = {
            "date": target_date,
            "regime": picks_payload["breadth"]["regime"],
            "candle_interval": audit_res.get("candle_interval", "5m"),
            "picks_count": len(picks_payload["picks"]),
            "filled_count": audit_res.get("filled_count", 0),
            "no_fill_count": audit_res.get("no_fill_count", 0),
            "wins": audit_res.get("wins", 0),
            "losses": audit_res.get("losses", 0),
            "breakeven": audit_res.get("breakeven", 0),
            "gross_pnl_inr": audit_res.get("session_gross_pnl_inr", 0.0),
            "charges_inr": audit_res.get("session_charges_inr", 0.0),
            "net_pnl_inr": audit_res.get("session_net_pnl_inr", 0.0),
            "results": audit_res.get("results", []),
        }

    save_json(ROOT / "data" / "audits" / "latest_smoke_test.json", smoke_out)
    ledger = load_json(ROOT / "data" / "ledger.json")
    print(f"\nLive ledger integrity check -> Equity: ₹{ledger['current_equity_inr']:,.2f} | Live trades: {len(ledger['trades'])}")


def cmd_build_dashboard(_args: argparse.Namespace) -> None:
    path = build_dashboard()
    print(f"Dashboard rebuilt: {path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Intraday Alpha Lab CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_fund = sub.add_parser("refresh-fundamentals")
    p_fund.add_argument("--market", default="BOTH")
    p_fund.set_defaults(func=cmd_refresh_fundamentals)

    p_scan = sub.add_parser("scan")
    p_scan.add_argument("--market", default="BOTH")
    p_scan.add_argument("--force-preview", action="store_true")
    p_scan.add_argument("--date", default=None)
    p_scan.set_defaults(func=cmd_scan)

    p_audit = sub.add_parser("audit")
    p_audit.add_argument("--market", default="BOTH")
    p_audit.add_argument("--date", default=None)
    p_audit.add_argument("--dry-run", action="store_true")
    p_audit.set_defaults(func=cmd_audit)

    p_smoke = sub.add_parser("smoke-test")
    p_smoke.add_argument("--market", default="BOTH")
    p_smoke.set_defaults(func=cmd_smoke_test)

    p_dash = sub.add_parser("build-dashboard")
    p_dash.set_defaults(func=cmd_build_dashboard)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
