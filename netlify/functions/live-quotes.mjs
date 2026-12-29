const SAFE_SYMBOL = /^[A-Za-z0-9.\-^&]{1,20}$/;

async function fetchQuote(symbol) {
  const enc = encodeURIComponent(symbol);
  const url = `https://query1.finance.yahoo.com/v8/finance/chart/${enc}?interval=1m&range=1d`;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 6000);
  try {
    const resp = await fetch(url, {
      signal: ctrl.signal,
      headers: {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        Accept: "application/json",
      },
    });
    if (!resp.ok) return null;
    const data = await resp.json();
    const res = data?.chart?.result?.[0];
    if (!res) return null;
    const meta = res.meta || {};
    const closes = res.indicators?.quote?.[0]?.close || [];
    let lastClose = null;
    for (let i = closes.length - 1; i >= 0; i--) {
      if (closes[i] !== null && closes[i] !== undefined) {
        lastClose = Number(closes[i]);
        break;
      }
    }
    const price = Number(meta.regularMarketPrice ?? lastClose);
    const prevClose = Number(meta.chartPreviousClose ?? meta.previousClose ?? price);
    if (!Number.isFinite(price)) return null;
    const changePct = prevClose ? ((price - prevClose) / prevClose) * 100 : 0;
    return {
      symbol,
      price: Number(price.toFixed(2)),
      prev_close: Number(prevClose.toFixed(2)),
      change_pct: Number(changePct.toFixed(2)),
    };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

export default async (req) => {
  const url = new URL(req.url);
  const raw = url.searchParams.get("symbols") || "";
  const symbols = [...new Set(raw.split(",").map((s) => s.trim()).filter((s) => SAFE_SYMBOL.test(s)))].slice(0, 15);

  if (!symbols.length) {
    return new Response(JSON.stringify({ fetched_at: new Date().toISOString(), quotes: {} }), {
      status: 200,
      headers: {
        "Content-Type": "application/json",
        "Cache-Control": "public, max-age=15",
      },
    });
  }

  const settled = await Promise.allSettled(symbols.map((s) => fetchQuote(s)));
  const quotes = {};
  for (const item of settled) {
    if (item.status === "fulfilled" && item.value) {
      quotes[item.value.symbol] = {
        price: item.value.price,
        prev_close: item.value.prev_close,
        change_pct: item.value.change_pct,
      };
    }
  }

  return new Response(
    JSON.stringify({
      fetched_at: new Date().toISOString(),
      quotes,
    }),
    {
      status: 200,
      headers: {
        "Content-Type": "application/json",
        "Cache-Control": "public, max-age=15",
      },
    }
  );
};

export const config = {
  path: "/api/live-quotes",
};
