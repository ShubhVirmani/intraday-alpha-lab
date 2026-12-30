"""Standalone DST-aware orchestrator for Windows Task Scheduler (pythonw.exe).

Runs completely independently of Antigravity. All logs go to logs/scheduler.log
with automatic rotation when exceeding 2 MB.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.auditor import audit_market
from engine.dashboard_builder import build_dashboard
from engine.dts_engine import audit_dts, monitor_dts
from engine.fno_engine import audit_fno, monitor_fno, scan_fno
from engine.market_data import YahooClient, market_now, parse_hhmm
from engine.monitor import monitor_market
from engine.scanner import load_json, refresh_fundamentals_for_market, scan_market
from engine.strategy_lab import run_walk_forward_evolution

LOG_DIR = ROOT / "logs"
LOG_FILE = LOG_DIR / "scheduler.log"
LOCK_FILE = LOG_DIR / ".runner.lock"
MAX_LOG_BYTES = 2 * 1024 * 1024
LOCK_STALE_SECONDS = 15 * 60


def log(msg: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if LOG_FILE.exists() and LOG_FILE.stat().st_size > MAX_LOG_BYTES:
        bak = LOG_DIR / "scheduler.log.1"
        if bak.exists():
            bak.unlink()
        LOG_FILE.rename(bak)
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    with LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(line, flush=True)


def acquire_lock() -> bool:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if LOCK_FILE.exists():
        age = time.time() - LOCK_FILE.stat().st_mtime
        if age < LOCK_STALE_SECONDS:
            log(f"Skipping run: lock held (age {age:.0f}s)")
            return False
        log(f"Clearing stale lock (age {age:.0f}s)")
    LOCK_FILE.write_text(str(os.getpid()), encoding="utf-8")
    return True


def release_lock() -> None:
    try:
        if LOCK_FILE.exists():
            LOCK_FILE.unlink()
    except OSError:
        pass


def _pending_audit_dates(market: str) -> List[str]:
    """Return sorted dates of live pick files with unaudited picks whose session close passed."""
    rules = load_json(ROOT / "config" / "rules.json")
    ledger = load_json(ROOT / "data" / "ledger.json")
    audited_ids = set(ledger.get("audited_pick_ids", []))
    picks_dir = ROOT / "data" / "picks"
    if not picks_dir.exists():
        return []

    now_dt = market_now(market)
    today_str = now_dt.strftime("%Y-%m-%d")
    close_h, close_m = parse_hhmm(rules["markets"][market]["market_close"])
    now_hm = (now_dt.hour, now_dt.minute)

    pending: List[str] = []
    for f in sorted(picks_dir.glob(f"*_{market}.json")):
        if f.name.startswith("preview_"):
            continue
        try:
            payload = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if payload.get("skipped") or not payload.get("picks"):
            continue
        p_date = str(payload.get("date") or "")
        if not p_date:
            continue
        # Only audit once market close has passed for that date
        if p_date > today_str:
            continue
        if p_date == today_str and now_hm < (close_h, close_m):
            continue
        pick_ids = {p["pick_id"] for p in payload["picks"] if "pick_id" in p}
        if pick_ids and not pick_ids.issubset(audited_ids):
            pending.append(p_date)
    return pending


def run_nse_morning() -> None:
    now_dt = market_now("NSE")
    if now_dt.weekday() >= 5 or not ((9, 25) <= (now_dt.hour, now_dt.minute) < (14, 0)):
        log(f"nse_morning outside IST window: {now_dt.strftime('%Y-%m-%d %H:%M %Z')}")
        return
    res = scan_market("NSE", preview=False, slice_to_scan_time=True, save_files=True)
    if res.get("already_exists"):
        log(f"nse_morning idempotent skip: {res['date']} NSE picks already exist")
    elif res.get("skipped"):
        log(f"nse_morning skipped ({res['date']}): {res.get('reason')}")
    else:
        log(
            f"nse_morning OK ({res['date']}): regime={res['breadth']['regime']} "
            f"selected={res['stats']['selected']}"
        )
    fno_res = scan_fno(preview=False, slice_to_scan_time=True, save_files=True)
    if fno_res.get("already_exists"):
        log(f"fno_morning idempotent skip: {fno_res['date']} FNO picks already exist")
    elif fno_res.get("skipped"):
        log(f"fno_morning skipped: {fno_res.get('reason')}")
    else:
        log(f"fno_morning OK ({fno_res['date']}): selected={len(fno_res.get('picks', []))} vix={fno_res.get('india_vix')}")
    build_dashboard()


def run_us_morning() -> None:
    now_dt = market_now("US")
    hm = (now_dt.hour, now_dt.minute)
    if now_dt.weekday() >= 5 or not ((9, 40) <= hm < (15, 0)):
        log(f"us_morning outside ET window: {now_dt.strftime('%Y-%m-%d %H:%M %Z')}")
        return
    us_date = now_dt.strftime("%Y-%m-%d")
    picks_path = ROOT / "data" / "picks" / f"{us_date}_US.json"
    if picks_path.exists():
        log(f"us_morning idempotent skip: {us_date} US picks already exist")
        return
    res = scan_market("US", preview=False, slice_to_scan_time=True, save_files=True)
    if res.get("skipped"):
        log(f"us_morning skipped ({res['date']}): {res.get('reason')}")
        return
    log(
        f"us_morning OK ({res['date']}): regime={res['breadth']['regime']} "
        f"selected={res['stats']['selected']}"
    )
    build_dashboard()


def run_nse_monitor() -> None:
    res = monitor_market("NSE")
    if res.get("skipped"):
        log(f"nse_monitor skipped: {res.get('reason')}")
    else:
        log(
            f"nse_monitor OK ({res['date']} {res['updated_hhmm']}): regime={res['regime']} "
            f"cancelled={res['cancelled_this_run']} added={res['added_this_run']} "
            f"realized={res['total_realized_inr']:+.2f} unrealized={res['total_unrealized_inr']:+.2f}"
        )
    fno_res = monitor_fno()
    if fno_res.get("skipped"):
        log(f"fno_monitor skipped: {fno_res.get('reason')}")
    else:
        log(f"fno_monitor OK ({fno_res['date']} {fno_res['updated_hhmm']}): total_pnl={fno_res['total_pnl_inr']:+.2f}")
    now_nse = market_now("NSE")
    if (now_nse.hour, now_nse.minute) >= (9, 35):
        dts_res = monitor_dts("NSE")
        if dts_res.get("skipped"):
            log(f"dts_nse_monitor skipped: {dts_res.get('reason')}")
        else:
            log(f"dts_nse_monitor OK ({dts_res['date']} {dts_res['updated_hhmm']}): total_pnl={dts_res['total_pnl_inr']:+.2f}")
    build_dashboard()


def run_us_monitor() -> None:
    res = monitor_market("US")
    if res.get("skipped"):
        log(f"us_monitor skipped: {res.get('reason')}")
    else:
        log(
            f"us_monitor OK ({res['date']} {res['updated_hhmm']}): regime={res['regime']} "
            f"cancelled={res['cancelled_this_run']} added={res['added_this_run']} "
            f"realized={res['total_realized_inr']:+.2f} unrealized={res['total_unrealized_inr']:+.2f}"
        )
    now_us = market_now("US")
    if (now_us.hour, now_us.minute) >= (9, 50):
        dts_res = monitor_dts("US")
        if dts_res.get("skipped"):
            log(f"dts_us_monitor skipped: {dts_res.get('reason')}")
        else:
            log(f"dts_us_monitor OK ({dts_res['date']} {dts_res['updated_hhmm']}): total_pnl={dts_res['total_pnl_inr']:+.2f}")
    build_dashboard()


def run_pending_audits(markets: List[str]) -> None:
    client = YahooClient(min_delay=0.06)
    audited_any = False
    for m in markets:
        dates = _pending_audit_dates(m)
        if not dates:
            log(f"audit ({m}): no pending unaudited sessions")
            continue
        for d in dates:
            res = audit_market(m, target_date=d, dry_run=False, client=client)
            if res.get("skipped"):
                log(f"audit ({m} {d}) skipped: {res.get('reason')}")
                continue
            audited_any = True
            log(
                f"audit ({m} {d}) OK: filled={res['filled_count']} "
                f"({res['wins']}W/{res['losses']}L/{res['breakeven']}BE) "
                f"net_inr={res['session_net_pnl_inr']:+.2f} eq={res['equity_after_inr']:.2f} "
                f"rule_changes={len(res.get('rule_changes', []))}"
            )
    # Check any pending F&O sessions whenever NSE audits run
    if "NSE" in markets:
        fno_ledger = load_json(ROOT / "data" / "ledger_fno.json")
        fno_audited = set(fno_ledger.get("audited_pick_ids", []))
        now_nse = market_now("NSE")
        today_nse = now_nse.strftime("%Y-%m-%d")
        picks_dir = ROOT / "data" / "picks"
        for f in sorted(picks_dir.glob("*_FNO.json")):
            if f.name.startswith("preview_"):
                continue
            try:
                p_data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            pd = str(p_data.get("date") or "")
            if not pd or pd > today_nse or (pd == today_nse and (now_nse.hour, now_nse.minute) < (15, 30)):
                continue
            pids = {p["pick_id"] for p in p_data.get("picks", []) if "pick_id" in p}
            if pids and not pids.issubset(fno_audited):
                fres = audit_fno(target_date=pd, dry_run=False, client=client)
                if not fres.get("skipped"):
                    audited_any = True
                    log(
                        f"audit (FNO {pd}) OK: filled={fres['filled_count']} "
                        f"({fres['wins']}W/{fres['losses']}L) net_inr={fres['session_net_pnl_inr']:+.2f} "
                        f"eq={fres['equity_after_inr']:.2f}"
                    )
    # Check any pending Day-Trader Skill (DTS) sessions for requested markets
    dts_ledger = load_json(ROOT / "data" / "ledger_dts.json")
    dts_audited = set(dts_ledger.get("audited_pick_ids", []))
    picks_dir = ROOT / "data" / "picks"
    for m in markets:
        now_m = market_now(m)
        today_m = now_m.strftime("%Y-%m-%d")
        close_hm = (15, 30) if m == "NSE" else (16, 0)
        for f in sorted(picks_dir.glob(f"*_DTS_{m}.json")):
            if f.name.startswith("preview_"):
                continue
            try:
                p_data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            pd = str(p_data.get("date") or "")
            if not pd or pd > today_m or (pd == today_m and (now_m.hour, now_m.minute) < close_hm):
                continue
            pids = {p["pick_id"] for p in p_data.get("picks", []) if "pick_id" in p}
            if pids and not pids.issubset(dts_audited):
                dres = audit_dts(m, target_date=pd, dry_run=False, client=client)
                if not dres.get("skipped"):
                    audited_any = True
                    log(
                        f"audit (DTS {m} {pd}) OK: filled={dres['filled_count']} "
                        f"({dres['wins']}W/{dres['losses']}L) net_inr={dres['session_net_pnl_inr']:+.2f} "
                        f"eq={dres['equity_after_inr']:.2f}"
                    )
    if audited_any:
        build_dashboard()


def run_weekly_fundamentals() -> None:
    client = YahooClient(min_delay=0.14)
    for m in ("NSE", "US"):
        stats = refresh_fundamentals_for_market(m, client=client)
        log(
            f"weekly_fundamentals ({m}) OK: updated={stats['updated']} "
            f"failed={stats['failed']} total={stats['total']}"
        )
    rep = run_walk_forward_evolution(apply_updates=True)
    log(
        f"weekly_evolution OK: equity_actions={len(rep.get('actions', []))} "
        f"nse_days={rep['nse'].get('days_total',0)} us_days={rep['us'].get('days_total',0)} "
        f"fno_days={rep['fno'].get('days_total',0)}"
    )
    build_dashboard()


def run_evolve() -> None:
    rep = run_walk_forward_evolution(apply_updates=True)
    log(
        f"evolve OK: actions={len(rep.get('actions', []))} "
        f"nse_days={rep['nse'].get('days_total',0)} us_days={rep['us'].get('days_total',0)} "
        f"fno_days={rep['fno'].get('days_total',0)}"
    )
    build_dashboard()


def main() -> int:
    parser = argparse.ArgumentParser(description="Standalone scheduler runner")
    parser.add_argument(
        "--job",
        required=True,
        choices=[
            "nse_morning",
            "nse_monitor",
            "nse_audit",
            "us_morning",
            "us_monitor",
            "us_audit",
            "weekly_fundamentals",
            "evolve",
            "catchup",
        ],
    )
    args = parser.parse_args()

    if not acquire_lock():
        return 0
    try:
        log(f"=== START job={args.job} ===")
        if args.job == "nse_morning":
            run_nse_morning()
        elif args.job == "nse_monitor":
            run_nse_monitor()
        elif args.job == "nse_audit":
            run_pending_audits(["NSE"])
        elif args.job == "us_morning":
            run_us_morning()
        elif args.job == "us_monitor":
            run_us_monitor()
        elif args.job == "us_audit":
            run_pending_audits(["US"])
        elif args.job == "weekly_fundamentals":
            run_weekly_fundamentals()
        elif args.job == "evolve":
            run_evolve()
        elif args.job == "catchup":
            run_pending_audits(["NSE", "US"])
        log(f"=== DONE job={args.job} ===")
        return 0
    except Exception:
        log(f"ERROR job={args.job}\n{traceback.format_exc()}")
        return 1
    finally:
        release_lock()


if __name__ == "__main__":
    raise SystemExit(main())
