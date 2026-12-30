"""Free headline keyword hazard filter (ported from day-trader-skill trader-news).

Tags Yahoo Finance headlines for catalysts and flags severe trading hazards
(halts, delistings, bankruptcy, F&O bans, fraud probes, earnings risk).
Pure Python stdlib, zero paid APIs.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

KEYWORDS = [
    ("earnings", r"\bearnings\b|\bresults\b|\bEPS\b|\bguidance\b|\bforecast\b|\bQ[1-4]\b"),
    ("analyst", r"\bupgrade[sd]?\b|\bdowngrade[sd]?\b|price target|\boutperform\b|\bunderperform\b"),
    ("legal", r"\blawsuit\b|\bsued\b|\bprobe\b|\binvestigation\b|\bSEC charges\b|\bantitrust\b|\bjudge\b|\bcourt\b|\bfraud\b"),
    ("deal", r"\bacqui(?:re|res|red|sition)\b|\bmerger\b|\bbuyout\b|\btakeover\b|\bdeal\b"),
    ("capital", r"\bdividend\b|\bbuyback\b|\brepurchase\b|\bstock split\b|\boffering\b|\bQIP\b|\braise[sd]?\b"),
    ("people", r"\bCEO\b|\bCFO\b|\bresign|\bsteps down\b|\bappoint"),
    ("risk", r"\brecall\b|\bbankrupt|\bdefault\b|\bdelist|\bhack|\bbreach\b|\boutage\b|\bASM\b|\bESM\b|\bcircuit\b"),
    ("halt", r"\bhalt(?:s|ed)?\b|\btrading (?:pause|suspen)|\bF&O ban\b|\bsuspended\b"),
    ("regulatory", r"\bFDA\b|\bapproval\b|\bapproves\b|\bclinical\b|\bFTC\b|\bDOJ\b|\bSEBI\b|\bRBI\b"),
    ("macro", r"\bFed\b|\bFOMC\b|\bCPI\b|\binflation\b|\bjobs report\b|\bpayrolls\b|\btariffs?\b|\bfutures\b"),
]

BLOCK_PATTERN = re.compile(
    r"\bhalt(?:s|ed)?\b|\btrading (?:pause|suspen)|\bdelist|\bbankrupt|\bdefault\b|\bF&O ban\b|\btrading suspended\b",
    re.IGNORECASE,
)

WARN_PATTERN = re.compile(
    r"\blawsuit\b|\bsued\b|\bprobe\b|\binvestigation\b|\bSEC charges\b|\bfraud\b"
    r"|\bearnings\b|\bQ[1-4] results\b|\bquarterly results\b|\brecall\b|\bhack|\bbreach\b"
    r"|\bdowngrade[sd]?\b|\boffering\b|\bASM\b|\bESM\b|\blower circuit\b|\bSEBI\b.{0,20}\b(order|penalty|ban)\b",
    re.IGNORECASE,
)

COMPILED_KEYWORDS = [(name, re.compile(rx, re.IGNORECASE)) for name, rx in KEYWORDS]


def analyze_headlines(headlines: List[Dict[str, str]]) -> Dict[str, Any]:
    """Inspect recent headlines and return tags, hazard_level, and hazard_reasons."""
    tags_found: List[str] = []
    tags_set = set()
    hazard_reasons: List[str] = []
    level = "CLEAR"

    for item in headlines or []:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        for name, rx in COMPILED_KEYWORDS:
            if rx.search(title) and name not in tags_set:
                tags_set.add(name)
                tags_found.append(name)
        m_block = BLOCK_PATTERN.search(title)
        if m_block:
            level = "BLOCK"
            hazard_reasons.append(f"Hazard ({m_block.group(0)}): {title[:90]}")
            continue
        m_warn = WARN_PATTERN.search(title)
        if m_warn:
            if level != "BLOCK":
                level = "WARN"
            hazard_reasons.append(f"Watch ({m_warn.group(0)}): {title[:90]}")

    return {
        "tags": tags_found,
        "hazard_level": level,
        "hazard_reasons": hazard_reasons[:4],
    }
