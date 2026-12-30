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
from engine.dts_benchmark import run_dts_benchmark
from engine.dts_engine import audit_dts, scan_dts
from engine.fno_engine import audit_fno, scan_fno
from engine.market_data import YahooClient
from engine.scanner import load_json, refresh_fundamentals_for_market, save_json, scan_market
from engine.strategy_lab import run_walk_forward_evolution


def _markets_arg(val: str) -> List[str]:
    v = val.upper()
    if v == "BOTH":
        return ["NSE", "US"]
    if v == "ALL":
        return ["NSE", "US", "FNO", "DTS"]
    if v in ("NSE", "US", "FNO", "DTS"):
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
        if m == "FNO":
            res = scan_fno(target_date=args.date, preview=args.force_preview, slice_to_scan_time=True, client=client, save_files=True)
            print(f"[FNO] {res.get('date')} skipped={res.get('skipped')} picks={len(res.get('picks', []))}")
            for i, p in enumerate(res.get("picks", []), 1):
                print(f"  {i}. {p['contract']} Lots:{p['lots']} E:₹{p['entry_price']:.2f} SL:₹{p['stop_loss']:.2f} T1:₹{p['target_1']:.2f} T2:₹{p['target_2']:.2f} Risk:₹{p['risk_inr']:.0f} Prem:₹{p['premium_deployed_inr']:.0f}")
            continue
        if m == "DTS":
            for dm in ("NSE", "US"):
                res = scan_dts(dm, target_date=args.date, preview=args.force_preview, client=client, save_files=True)
                print(f"[DTS {dm}] {res.get('date')} skipped={res.get('skipped')} picks={len(res.get('picks', []))} tm_skip={res.get('skipped_by_tm', 0)} news_skip={res.get('skipped_by_news', 0)}")
                for i, p in enumerate(res.get("picks", []), 1):
                    curr = "₹" if dm == "NSE" else "$"
                    print(f"  {i}. {p['symbol']:13s} {p['setup_type']:20s} E:{curr}{p['entry_price']:.2f} SL:{curr}{p['stop_loss']:.2f} T:{curr}{p['target_1']:.2f} Risk:₹{p['risk_inr']:.0f} TM:{p.get('tm_avg_r')}")
            continue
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
        if m == "FNO":
            res = audit_fno(target_date=args.date, dry_run=args.dry_run, client=client)
            print(f"[FNO AUDIT] {res.get('date')} skipped={res.get('skipped')} net=₹{res.get('session_net_pnl_inr', 0):+.2f} eq=₹{res.get('equity_after_inr', 50000):.2f}")
            continue
        if m == "DTS":
            for dm in ("NSE", "US"):
                res = audit_dts(dm, target_date=args.date, dry_run=args.dry_run, client=client)
                print(f"[DTS {dm} AUDIT] {res.get('date')} skipped={res.get('skipped')} net=₹{res.get('session_net_pnl_inr', 0):+.2f} eq=₹{res.get('equity_after_inr', 50000):.2f}")
            continue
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
        if m == "FNO":
            print("\nRunning F&O BS-Merton zero-lookahead smoke test...")
            # Discover latest completed NSE session via ^NSEI 5m bars
            idx_5m, _ = client.fetch_chart("^NSEI", interval="5m", range_str="5d", market="NSE")
            counts = {}
            for b in idx_5m:
                counts[b["date"]] = counts.get(b["date"], 0) + 1
            if not counts:
                print("[FNO] No ^NSEI 5m bars returned.")
                continue
            target_date = max(d for d, c in counts.items() if c >= 25)
            picks = scan_fno(target_date=target_date, preview=True, slice_to_scan_time=True, client=client, save_files=False)
            print(f"=== FNO PREVIEW SCAN — {target_date} (VIX {picks.get('india_vix')}) | {len(picks.get('picks', []))} picks ===")
            for i, p in enumerate(picks.get("picks", []), 1):
                print(
                    f"  {i}. {p['contract']:22s} {p['setup_type']:23s} Lots:{p['lots']}({p['qty_units']}) "
                    f"E:₹{p['entry_price']:.2f} SL:₹{p['stop_loss']:.2f} T1:₹{p['target_1']:.2f} T2:₹{p['target_2']:.2f} "
                    f"Risk:₹{p['risk_inr']:.0f} Prem:₹{p['premium_deployed_inr']:.0f}"
                )
            aud = audit_fno(target_date=target_date, dry_run=True, picks_override=picks, client=client)
            print(
                f"=== FNO DRY-RUN AUDIT — {target_date} ({aud.get('candle_interval')}) ===\n"
                f"Filled: {aud.get('filled_count', 0)} ({aud.get('wins', 0)}W/{aud.get('losses', 0)}L) | "
                f"Gross: ₹{aud.get('session_gross_pnl_inr', 0):+.2f} | Charges+Slip: ₹{aud.get('session_charges_inr', 0):.2f} | "
                f"Net: ₹{aud.get('session_net_pnl_inr', 0):+.2f}"
            )
            for r in aud.get("results", []):
                print(
                    f"  - {r['contract']:22s} {r['status']:8s} {r['exit_reason']:18s} "
                    f"Net:₹{r['net_pnl_inr']:+8.2f} ({r['r_multiple_net']:+.2f}R)"
                )
            # Save preview_FNO.json for dashboard viewing (non-ledger)
            scan_fno(target_date=target_date, preview=True, slice_to_scan_time=False, client=client, save_files=True)
            fno_led = load_json(ROOT / "data" / "ledger_fno.json")
            print(f"F&O ledger integrity check -> Equity: ₹{fno_led['current_equity_inr']:,.2f} | Live trades: {len(fno_led['trades'])}")
            smoke_out["markets"]["FNO"] = aud
            continue
        if m == "DTS":
            print("\nRunning Day-Trader Skill (DTS ₹50k) zero-lookahead smoke test...")
            dts_smoke = {}
            for dm in ("NSE", "US"):
                idx_sym = "^NSEI" if dm == "NSE" else "^GSPC"
                idx_5m, _ = client.fetch_chart(idx_sym, interval="5m", range_str="5d", market=dm)
                counts = {}
                for b in idx_5m:
                    counts[b["date"]] = counts.get(b["date"], 0) + 1
                if not counts:
                    print(f"[DTS {dm}] No intraday index data.")
                    continue
                target_date = max(d for d, c in counts.items() if c >= 25)
                picks = scan_dts(dm, target_date=target_date, preview=True, client=client, save_files=True)
                curr = "₹" if dm == "NSE" else "$"
                print(f"=== DTS {dm} PREVIEW SCAN — {target_date} | {len(picks.get('picks', []))} picks (cands={picks.get('candidates_found',0)}, tm_skip={picks.get('skipped_by_tm',0)}, news_skip={picks.get('skipped_by_news',0)}) ===")
                for i, p in enumerate(picks.get("picks", []), 1):
                    print(f"  {i}. {p['symbol']:13s} {p['setup_type']:20s} E:{curr}{p['entry_price']:.2f} SL:{curr}{p['stop_loss']:.2f} T:{curr}{p['target_1']:.2f} Risk:₹{p['risk_inr']:.0f} TM:{p.get('tm_avg_r')} News:{p.get('news_hazard')}")
                aud = audit_dts(dm, target_date=target_date, dry_run=True, picks_override=picks, client=client)
                print(f"=== DTS {dm} DRY-RUN AUDIT — {target_date} ({aud.get('candle_interval')}) | Filled:{aud.get('filled_count',0)} ({aud.get('wins',0)}W/{aud.get('losses',0)}L) Net:₹{aud.get('session_net_pnl_inr',0):+.2f} ===")
                dts_smoke[dm] = aud
            dts_led = load_json(ROOT / "data" / "ledger_dts.json")
            print(f"DTS ledger integrity check -> Equity: ₹{dts_led['current_equity_inr']:,.2f} | Live trades: {len(dts_led['trades'])}")
            smoke_out["markets"]["DTS"] = dts_smoke
            continue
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


def cmd_evolve(_args: argparse.Namespace) -> None:
    print("Running 60-day walk-forward strategy evolution (NSE + US + Indian F&O)...")
    rep = run_walk_forward_evolution(apply_updates=True)
    for label, sec in (("NSE", rep["nse"]), ("US", rep["us"]), ("FNO", rep["fno"])):
        print(f"\n=== {label} ({sec.get('date_range', 'N/A')} | {sec.get('is_days', 0)} IS / {sec.get('oos_days', 0)} OOS days) ===")
        for st, d in sorted((sec.get("strategies") or {}).items(), key=lambda kv: kv[1]["oos"]["avg_r"], reverse=True):
            print(
                f"  {st:25s} IS:{d['is']['trades']:3d}({d['is']['avg_r']:+.2f}R) "
                f"OOS:{d['oos']['trades']:3d}({d['oos']['avg_r']:+.2f}R, PF {d['oos']['profit_factor']:.2f}) "
                f"Comb:{d['combined']['avg_r']:+.2f}R"
            )
    print("\n=== Autonomous Decisions Applied ===")
    for a in rep.get("actions", []):
        print(" -", a)
    if not rep.get("actions"):
        print(" - No strategy threshold crossed.")


def cmd_dts_benchmark(_args: argparse.Namespace) -> None:
    print("Running 60-day Day-Trader Skill walk-forward benchmark (NSE + US)...")
    rep = run_dts_benchmark()
    for label, sec in (("NSE", rep["nse"]), ("US", rep["us"])):
        print(f"\n=== DTS {label} ({sec.get('date_range', 'N/A')} | {sec.get('is_days', 0)} IS / {sec.get('oos_days', 0)} OOS days) ===")
        for st, d in sorted((sec.get("dts_strategies") or {}).items(), key=lambda kv: kv[1]["oos"]["avg_r"], reverse=True):
            print(
                f"  {st:22s} IS:{d['is']['trades']:3d}({d['is']['avg_r']:+.3f}R) "
                f"OOS:{d['oos']['trades']:3d}({d['oos']['avg_r']:+.3f}R, PF {d['oos']['profit_factor']:.2f}, WR {d['oos']['win_rate_pct']:.1f}%)"
            )
        ab = sec.get("tm_ab_main_v2_oos") or {}
        print(f"  [TM A/B Main v2.0.0 OOS | tm_eval={ab.get('tm_evaluated',0)}]")
        for vl, vk in (("Control", "control"), ("Soft TM", "soft_tm_gate"), ("Strict TM", "strict_tm_gate")):
            m = ab.get(vk) or {}
            print(f"    {vl:10s}: n={m.get('trades',0):3d} WR={m.get('win_rate_pct',0):5.1f}% AvgR={m.get('avg_r',0):+.3f}R TotalR={m.get('total_r',0):+.2f}R PF={m.get('profit_factor',0):.2f}")
    print("\n=== Combined NSE+US Time Machine A/B (OOS) ===")
    for vl, vk in (("Control", "control"), ("Soft TM", "soft_tm_gate"), ("Strict TM", "strict_tm_gate")):
        m = (rep.get("combined_tm_ab_oos") or {}).get(vk) or {}
        print(f"  {vl:10s}: n={m.get('trades',0):3d} WR={m.get('win_rate_pct',0):5.1f}% AvgR={m.get('avg_r',0):+.3f}R TotalR={m.get('total_r',0):+.2f}R PF={m.get('profit_factor',0):.2f}")
    print("\n=== Adoption Decisions ===")
    for dec in rep.get("adoption_decisions", []):
        print(" -", dec)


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

    p_ev = sub.add_parser("evolve")
    p_ev.set_defaults(func=cmd_evolve)

    p_db = sub.add_parser("dts-benchmark")
    p_db.set_defaults(func=cmd_dts_benchmark)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
