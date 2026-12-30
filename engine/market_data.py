"""Pure-Python market data, timezone handling, and breadth calculation.

Uses Yahoo Finance public v8 chart and v10 quoteSummary endpoints via requests
with zero external pandas/yfinance/tzdata dependencies.
"""

from __future__ import annotations

import datetime as dt
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import requests

IST_TZ = dt.timezone(dt.timedelta(hours=5, minutes=30), name="IST")
EST_TZ = dt.timezone(dt.timedelta(hours=-5), name="EST")
EDT_TZ = dt.timezone(dt.timedelta(hours=-4), name="EDT")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> dt.date:
    """Return the n-th occurrence (1-indexed) of weekday (0=Mon..6=Sun) in month."""
    first = dt.date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + dt.timedelta(days=offset + 7 * (n - 1))


def _is_us_dst_utc(utc_dt: dt.datetime) -> bool:
    """Return True if a UTC datetime falls within US Eastern Daylight Time (EDT).

    DST begins on the 2nd Sunday of March at 02:00 EST (07:00 UTC) and ends
    on the 1st Sunday of November at 02:00 EDT (06:00 UTC).
    """
    year = utc_dt.year
    start_day = _nth_weekday_of_month(year, 3, 6, 2)  # 2nd Sunday of March
    end_day = _nth_weekday_of_month(year, 11, 6, 1)   # 1st Sunday of November
    dst_start_utc = dt.datetime(year, start_day.month, start_day.day, 7, 0, tzinfo=dt.timezone.utc)
    dst_end_utc = dt.datetime(year, end_day.month, end_day.day, 6, 0, tzinfo=dt.timezone.utc)
    return dst_start_utc <= utc_dt < dst_end_utc


def to_market_dt(ts_utc: float | int, market: str) -> dt.datetime:
    """Convert a Unix UTC timestamp into a timezone-aware market datetime."""
    utc_dt = dt.datetime.fromtimestamp(float(ts_utc), tz=dt.timezone.utc)
    if market == "NSE":
        return utc_dt.astimezone(IST_TZ)
    tz = EDT_TZ if _is_us_dst_utc(utc_dt) else EST_TZ
    return utc_dt.astimezone(tz)


def market_now(market: str) -> dt.datetime:
    """Current timezone-aware datetime in the target market's local timezone."""
    utc_now = dt.datetime.now(tz=dt.timezone.utc)
    if market == "NSE":
        return utc_now.astimezone(IST_TZ)
    tz = EDT_TZ if _is_us_dst_utc(utc_now) else EST_TZ
    return utc_now.astimezone(tz)


def parse_hhmm(hhmm: str) -> Tuple[int, int]:
    parts = hhmm.strip().split(":")
    return int(parts[0]), int(parts[1])


def is_market_holiday_or_weekend(date_str: str, market: str, holidays: Dict[str, Any]) -> Tuple[bool, str]:
    """Return (is_closed, reason)."""
    d = dt.date.fromisoformat(date_str)
    if d.weekday() >= 5:
        return True, f"Weekend ({d.strftime('%A')})"
    market_holidays = set(holidays.get(market, []))
    if date_str in market_holidays:
        return True, f"Official {market} holiday ({date_str})"
    return False, ""


class YahooClient:
    """Lightweight resilient Yahoo Finance HTTP client."""

    def __init__(self, timeout: int = 12, min_delay: float = 0.08):
        self.timeout = timeout
        self.min_delay = min_delay
        self._last_req = 0.0
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "application/json,text/plain,*/*",
            "Accept-Language": "en-US,en;q=0.9",
        })
        self._crumb: Optional[str] = None
        self._crumb_attempted = False

    def _pace(self) -> None:
        elapsed = time.time() - self._last_req
        if elapsed < self.min_delay:
            time.sleep(self.min_delay - elapsed)
        self._last_req = time.time()

    def _get_json(self, url: str, params: Optional[Dict[str, Any]] = None, retries: int = 2) -> Optional[Dict[str, Any]]:
        for attempt in range(retries + 1):
            self._pace()
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
                if resp.status_code == 200:
                    return resp.json()
                if resp.status_code in (429, 500, 502, 503, 504):
                    time.sleep(0.6 * (attempt + 1))
                    continue
                return None
            except requests.RequestException:
                if attempt < retries:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                return None
        return None

    def fetch_chart(
        self,
        symbol: str,
        interval: str = "5m",
        range_str: str = "5d",
        market: str = "US",
        include_pre_post: bool = False,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """Fetch OHLCV candles and meta dictionary from Yahoo v8 chart endpoint.

        Tries query2 first, falling back to query1 on transient failures/429s.
        """
        enc = quote(symbol, safe="")
        params = {
            "interval": interval,
            "range": range_str,
            "includePrePost": "true" if include_pre_post else "false",
        }
        data: Optional[Dict[str, Any]] = None
        for host in ("query2.finance.yahoo.com", "query1.finance.yahoo.com"):
            url = f"https://{host}/v8/finance/chart/{enc}"
            data = self._get_json(url, params=params, retries=1)
            if data and ((data.get("chart") or {}).get("result")):
                break
        if not data:
            return [], {}
        chart = data.get("chart") or {}
        results = chart.get("result") or []
        if not results:
            return [], {}
        res = results[0]
        meta = res.get("meta") or {}
        timestamps = res.get("timestamp") or []
        indicators = res.get("indicators") or {}
        quotes = (indicators.get("quote") or [{}])[0]
        opens = quotes.get("open") or []
        highs = quotes.get("high") or []
        lows = quotes.get("low") or []
        closes = quotes.get("close") or []
        volumes = quotes.get("volume") or []

        candles: List[Dict[str, Any]] = []
        for i, ts in enumerate(timestamps):
            if i >= len(opens) or i >= len(highs) or i >= len(lows) or i >= len(closes):
                break
            o, h, l, c = opens[i], highs[i], lows[i], closes[i]
            if o is None or h is None or l is None or c is None:
                continue
            v = volumes[i] if i < len(volumes) and volumes[i] is not None else 0
            local_dt = to_market_dt(ts, market)
            candles.append({
                "ts": int(ts),
                "date": local_dt.strftime("%Y-%m-%d"),
                "time": local_dt.strftime("%H:%M"),
                "dt_local": local_dt.strftime("%Y-%m-%d %H:%M"),
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": int(v),
            })
        return candles, meta

    def fetch_usdinr(self, fallback: float = 84.5) -> Tuple[float, bool]:
        """Return (usdinr_rate, is_live)."""
        candles, meta = self.fetch_chart("USDINR=X", interval="1d", range_str="5d", market="NSE")
        if meta.get("regularMarketPrice"):
            try:
                return float(meta["regularMarketPrice"]), True
            except (TypeError, ValueError):
                pass
        if candles:
            return float(candles[-1]["close"]), True
        return float(fallback), False

    def _ensure_crumb(self) -> Optional[str]:
        if self._crumb_attempted:
            return self._crumb
        self._crumb_attempted = True
        try:
            self._pace()
            self.session.get("https://fc.yahoo.com", timeout=self.timeout, allow_redirects=True)
            self._pace()
            resp = self.session.get(
                "https://query1.finance.yahoo.com/v1/test/getcrumb",
                timeout=self.timeout,
            )
            if resp.status_code == 200:
                text = resp.text.strip()
                if text and "<html" not in text.lower() and len(text) < 40:
                    self._crumb = text
        except requests.RequestException:
            self._crumb = None
        return self._crumb

    def fetch_fundamentals(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Fetch live fundamental snapshot via Yahoo v10 quoteSummary."""
        crumb = self._ensure_crumb()
        if not crumb:
            return None
        enc = quote(symbol, safe="")
        url = f"https://query1.finance.yahoo.com/v10/finance/quoteSummary/{enc}"
        params = {
            "modules": "financialData,defaultKeyStatistics,summaryDetail,price",
            "crumb": crumb,
        }
        data = self._get_json(url, params=params, retries=1)
        if not data:
            return None
        qs = data.get("quoteSummary") or {}
        results = qs.get("result") or []
        if not results:
            return None
        r = results[0]
        fd = r.get("financialData") or {}
        sd = r.get("summaryDetail") or {}
        ks = r.get("defaultKeyStatistics") or {}
        pr = r.get("price") or {}

        def _raw(d: Dict[str, Any], key: str) -> Optional[float]:
            val = d.get(key)
            if isinstance(val, dict):
                v = val.get("raw")
                if v is None:
                    return None
                try:
                    return float(v)
                except (TypeError, ValueError):
                    return None
            if val is None:
                return None
            try:
                return float(val)
            except (TypeError, ValueError):
                return None

        return {
            "source": "YAHOO_LIVE",
            "market_cap": _raw(pr, "marketCap") or _raw(sd, "marketCap"),
            "current_price": _raw(fd, "currentPrice") or _raw(pr, "regularMarketPrice"),
            "currency": pr.get("currency"),
            "trailing_pe": _raw(sd, "trailingPE"),
            "forward_pe": _raw(sd, "forwardPE") or _raw(ks, "forwardPE"),
            "price_to_book": _raw(ks, "priceToBook"),
            "roe": _raw(fd, "returnOnEquity"),
            "profit_margin": _raw(fd, "profitMargins"),
            "operating_margin": _raw(fd, "operatingMargins"),
            "revenue_growth": _raw(fd, "revenueGrowth"),
            "earnings_growth": _raw(fd, "earningsGrowth"),
            "debt_to_equity": _raw(fd, "debtToEquity"),
            "free_cash_flow": _raw(fd, "freeCashflow"),
            "avg_volume": _raw(sd, "averageVolume") or _raw(pr, "averageDailyVolume3Month"),
            "beta": _raw(sd, "beta") or _raw(ks, "beta"),
        }

    def fetch_news(self, symbol: str, count: int = 3) -> List[Dict[str, str]]:
        """Fetch recent news headlines for a ticker via free Yahoo Finance search endpoint."""
        url = "https://query1.finance.yahoo.com/v1/finance/search"
        params = {"q": symbol, "newsCount": count, "quotesCount": 0}
        data = self._get_json(url, params=params, retries=1)
        if not data:
            return []
        items = data.get("news") or []
        out: List[Dict[str, str]] = []
        for it in items[:count]:
            title = str(it.get("title") or "").strip()
            publisher = str(it.get("publisher") or "").strip()
            if title:
                out.append({"title": title, "publisher": publisher})
        return out


def filter_complete_grid_bars(
    candles: List[Dict[str, Any]],
    interval_sec: int = 300,
    now_ts_utc: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Keep only bars aligned to the exact interval grid and already closed.

    Drops Yahoo's off-grid live tick (e.g. 10:49:45) and any still-forming bar.
    """
    out: List[Dict[str, Any]] = []
    for c in candles:
        ts = int(c.get("ts", -1))
        if ts < 0:
            continue
        if interval_sec > 0 and (ts % interval_sec) != 0:
            continue
        if now_ts_utc is not None and (ts + interval_sec) > now_ts_utc:
            continue
        out.append(c)
    return out


def compute_session_vwap(candles: List[Dict[str, Any]]) -> Optional[float]:
    """Compute VWAP across a single session's candles."""
    pv = 0.0
    vol = 0.0
    for c in candles:
        tp = (c["high"] + c["low"] + c["close"]) / 3.0
        v = float(c["volume"])
        if v <= 0:
            v = 1.0
        pv += tp * v
        vol += v
    if vol <= 0:
        return None
    return pv / vol


def compute_market_breadth(
    market: str,
    target_date: str,
    universe_items: List[Dict[str, Any]],
    daily_map: Dict[str, List[Dict[str, Any]]],
    intraday_map: Dict[str, List[Dict[str, Any]]],
    index_map: Dict[str, List[Dict[str, Any]]],
    sector_etf_map: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    rules_market: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute macro regime, index trends, advance/decline breadth, and sector ranking."""
    index_snapshot: Dict[str, Dict[str, Any]] = {}
    vix_level: Optional[float] = None
    primary_idx_chg: float = 0.0

    for sym, bars in index_map.items():
        if not bars:
            continue
        dated = [b for b in bars if b["date"] <= target_date]
        if not dated:
            continue
        # If intraday index bars are passed (have 'time' key), use the sliced scan-time close
        prev_bars = [b for b in dated if b["date"] < target_date]
        last_close = dated[-1]["close"]
        prev_close = prev_bars[-1]["close"] if prev_bars else dated[0]["open"]
        chg_pct = ((last_close - prev_close) / prev_close * 100.0) if prev_close else 0.0
        index_snapshot[sym] = {
            "price": round(last_close, 2),
            "prev_close": round(prev_close, 2),
            "change_pct": round(chg_pct, 2),
        }
        if "VIX" in sym.upper():
            vix_level = round(last_close, 2)
        if sym in ("^NSEI", "^GSPC"):
            primary_idx_chg = chg_pct

    advancers = 0
    decliners = 0
    above_vwap = 0
    total_checked = 0
    sector_perf: Dict[str, List[float]] = {}
    item_by_sym = {x["symbol"]: x for x in universe_items}

    for sym, intra in intraday_map.items():
        day_bars = [b for b in intra if b["date"] == target_date]
        if not day_bars:
            continue
        daily = [b for b in daily_map.get(sym, []) if b["date"] < target_date]
        prev_close = daily[-1]["close"] if daily else day_bars[0]["open"]
        last_price = day_bars[-1]["close"]
        chg_pct = ((last_price - prev_close) / prev_close * 100.0) if prev_close else 0.0
        total_checked += 1
        if chg_pct >= 0:
            advancers += 1
        else:
            decliners += 1
        vwap = compute_session_vwap(day_bars)
        if vwap is not None and last_price >= vwap:
            above_vwap += 1
        sector = item_by_sym.get(sym, {}).get("sector", "Other")
        sector_perf.setdefault(sector, []).append(chg_pct)

    adv_pct = round((advancers / total_checked * 100.0), 1) if total_checked else 50.0
    above_vwap_pct = round((above_vwap / total_checked * 100.0), 1) if total_checked else 50.0

    # Incorporate US sector ETFs if provided
    sector_avg: Dict[str, float] = {}
    for sec, vals in sector_perf.items():
        sector_avg[sec] = round(sum(vals) / len(vals), 2)
    if sector_etf_map and rules_market and rules_market.get("sector_etfs"):
        etf_lookup = rules_market["sector_etfs"]
        for sec, etf in etf_lookup.items():
            ebars = [b for b in sector_etf_map.get(etf, []) if b["date"] <= target_date]
            if len(ebars) >= 2:
                prev_c = ebars[-2]["close"]
                curr_c = ebars[-1]["close"]
                if prev_c:
                    etf_chg = round((curr_c - prev_c) / prev_c * 100.0, 2)
                    if sec in sector_avg:
                        sector_avg[sec] = round((sector_avg[sec] + etf_chg) / 2.0, 2)
                    else:
                        sector_avg[sec] = etf_chg

    ranked_sectors = sorted(sector_avg.items(), key=lambda kv: kv[1], reverse=True)
    leading_sectors = [s for s, _ in ranked_sectors[:3]]
    lagging_sectors = [s for s, _ in ranked_sectors[-3:]] if len(ranked_sectors) >= 3 else []

    # Regime classification
    vix_high_threshold = 19.0 if market == "NSE" else 22.0
    if vix_level is not None and vix_level >= vix_high_threshold:
        regime = "HIGH_VOL_CHOP"
    elif (adv_pct >= 65.0 and above_vwap_pct >= 58.0) or (primary_idx_chg >= 0.45 and adv_pct >= 52.0):
        regime = "STRONG_BULL"
    elif (adv_pct <= 35.0 and above_vwap_pct <= 42.0) or (primary_idx_chg <= -0.45 and adv_pct <= 48.0):
        regime = "STRONG_BEAR"
    elif 42.0 <= adv_pct <= 58.0 and abs(primary_idx_chg) < 0.25:
        regime = "HIGH_VOL_CHOP" if (vix_level and vix_level >= (vix_high_threshold - 2.5)) else "ROTATIONAL"
    else:
        regime = "ROTATIONAL"

    return {
        "market": market,
        "date": target_date,
        "regime": regime,
        "primary_index_change_pct": round(primary_idx_chg, 2),
        "vix": vix_level,
        "total_checked": total_checked,
        "advancers": advancers,
        "decliners": decliners,
        "adv_pct": adv_pct,
        "above_vwap_pct": above_vwap_pct,
        "indices": index_snapshot,
        "sector_performance": dict(ranked_sectors),
        "leading_sectors": leading_sectors,
        "lagging_sectors": lagging_sectors,
    }
