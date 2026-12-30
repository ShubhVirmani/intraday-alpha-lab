"""Compiles ledger, playbook, picks, and live status into standalone dashboard/data.js."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent


def _load_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _latest_live_picks(market: str) -> Optional[Dict[str, Any]]:
    picks_dir = ROOT / "data" / "picks"
    if not picks_dir.exists():
        return None
    files = sorted(
        [p for p in picks_dir.glob(f"*_{market}.json") if not p.name.startswith("preview_")],
        key=lambda p: p.name,
        reverse=True,
    )
    return _load_json(files[0]) if files else None


def _latest_audits(limit: int = 6) -> List[Dict[str, Any]]:
    audits_dir = ROOT / "data" / "audits"
    if not audits_dir.exists():
        return []
    files = sorted(
        [p for p in audits_dir.glob("*.json") if p.name != "latest_smoke_test.json"],
        key=lambda p: p.name,
        reverse=True,
    )[:limit]
    out = []
    for f in files:
        d = _load_json(f)
        if d:
            out.append(d)
    return out


def build_dashboard(smoke_summary: Optional[Dict[str, Any]] = None) -> Path:
    """Write compiled JSON payload to dashboard/data.js (zero HTML regex splicing)."""
    ledger = _load_json(ROOT / "data" / "ledger.json") or {}
    lessons = _load_json(ROOT / "playbook" / "lessons.json") or {}
    rules = _load_json(ROOT / "config" / "rules.json") or {}
    uni_nse = _load_json(ROOT / "config" / "universe_nse.json") or {}
    uni_us = _load_json(ROOT / "config" / "universe_us.json") or {}

    if smoke_summary is None:
        smoke_summary = _load_json(ROOT / "data" / "audits" / "latest_smoke_test.json")

    payload: Dict[str, Any] = {
        "built_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "rules": {
            "starting_capital_inr": rules.get("starting_capital_inr", 50000.0),
            "base_risk_per_trade_pct": rules.get("base_risk_per_trade_pct", 1.0),
            "daily_max_loss_pct": rules.get("daily_max_loss_pct", 3.0),
            "min_risk_reward": rules.get("min_risk_reward", 2.0),
        },
        "ledger": ledger,
        "lessons": lessons,
        "fundamentals_updated": {
            "NSE": uni_nse.get("updated_at"),
            "US": uni_us.get("updated_at"),
        },
        "latest_live_picks": {
            "NSE": _latest_live_picks("NSE"),
            "US": _latest_live_picks("US"),
        },
        "preview_picks": {
            "NSE": _load_json(ROOT / "data" / "picks" / "preview_NSE.json"),
            "US": _load_json(ROOT / "data" / "picks" / "preview_US.json"),
        },
        "live_status": {
            "NSE": _load_json(ROOT / "data" / "live_status_NSE.json"),
            "US": _load_json(ROOT / "data" / "live_status_US.json"),
        },
        "fno": {
            "rules": rules.get("fno", {}),
            "ledger": _load_json(ROOT / "data" / "ledger_fno.json") or {},
            "lessons": _load_json(ROOT / "playbook" / "lessons_fno.json") or {},
            "latest_live_picks": _latest_live_picks("FNO"),
            "preview_picks": _load_json(ROOT / "data" / "picks" / "preview_FNO.json"),
            "live_status": _load_json(ROOT / "data" / "live_status_FNO.json"),
        },
        "dts": {
            "rules": rules.get("dts", {}),
            "ledger": _load_json(ROOT / "data" / "ledger_dts.json") or {},
            "lessons": _load_json(ROOT / "playbook" / "lessons_dts.json") or {},
            "latest_live_picks": {
                "NSE": _latest_live_picks("DTS_NSE"),
                "US": _latest_live_picks("DTS_US"),
            },
            "preview_picks": {
                "NSE": _load_json(ROOT / "data" / "picks" / "preview_DTS_NSE.json"),
                "US": _load_json(ROOT / "data" / "picks" / "preview_DTS_US.json"),
            },
            "live_status": {
                "NSE": _load_json(ROOT / "data" / "live_status_DTS_NSE.json"),
                "US": _load_json(ROOT / "data" / "live_status_DTS_US.json"),
            },
            "benchmark": _load_json(ROOT / "data" / "dts_benchmark_report.json"),
        },
        "recent_audits": _latest_audits(6),
        "strategy_lab": _load_json(ROOT / "data" / "strategy_lab_report.json"),
        "accountability_log": _load_json(ROOT / "data" / "accountability_log.json") or [],
        "smoke_test": smoke_summary,
    }

    out_path = ROOT / "dashboard" / "data.js"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Escape closing script tags safely in case JSON ever contains literal "</script>"
    data_json = json.dumps(payload, ensure_ascii=False).replace("</script>", "<\\/script>")
    out_path.write_text(f"window.__ALPHA_LAB_DATA__ = {data_json};\n", encoding="utf-8")
    return out_path
