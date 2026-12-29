"""Compiles ledger, playbook, picks, and preview data into standalone dashboard/index.html."""

from __future__ import annotations

import datetime as dt
import json
import re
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


def _latest_audits(limit: int = 4) -> List[Dict[str, Any]]:
    audits_dir = ROOT / "data" / "audits"
    if not audits_dir.exists():
        return []
    files = sorted(audits_dir.glob("*.json"), key=lambda p: p.name, reverse=True)[:limit]
    out = []
    for f in files:
        d = _load_json(f)
        if d:
            out.append(d)
    return out


def build_dashboard(smoke_summary: Optional[Dict[str, Any]] = None) -> Path:
    """Embed compiled JSON payload into dashboard/index.html for offline file:// viewing."""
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
        "recent_audits": _latest_audits(6),
        "smoke_test": smoke_summary,
    }

    html_path = ROOT / "dashboard" / "index.html"
    html = html_path.read_text(encoding="utf-8")
    data_js = json.dumps(payload, ensure_ascii=False).replace("</script>", "<\\/script>")
    block = f'<script id="alpha-lab-data">\nwindow.__ALPHA_LAB_DATA__ = {data_js};\n</script>'

    pattern = re.compile(r'<script id="alpha-lab-data">.*?</script>', re.DOTALL)
    if pattern.search(html):
        new_html = pattern.sub(lambda _m: block, html)
    else:
        new_html = html.replace("</body>", block + "\n</body>")
    html_path.write_text(new_html, encoding="utf-8")
    return html_path
