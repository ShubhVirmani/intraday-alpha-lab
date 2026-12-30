(function () {
  const data = window.__ALPHA_LAB_DATA__ || {};
  const eqLedger = data.ledger || {};
  const eqLessons = data.lessons || {};
  const fno = data.fno || {};
  const fnoLedger = fno.ledger || {};
  const fnoLessons = fno.lessons || {};
  const dts = data.dts || {};
  const dtsLedger = dts.ledger || {};
  const dtsLessons = dts.lessons || {};

  const NSE_START = 50000;
  const US_START = 50000;
  const FNO_START = Number(fnoLedger.starting_capital_inr || (fno.rules && fno.rules.starting_capital_inr) || 50000);
  const DTS_START = Number(dtsLedger.starting_capital_inr || (dts.rules && dts.rules.starting_capital_inr) || 50000);

  const state = {
    tab: "ALL",
    basis: "NET",
    liveOn: true,
    quotes: {},
    liveTime: "",
  };

  const REASON_LABELS = {
    SL_HIT: "Stopped out",
    T1_AND_T2_HIT: "Hit both targets",
    T2_HIT_SINGLE: "Hit target 2",
    BE_STOP_AFTER_T1: "Hit T1, exited flat",
    SQUARE_OFF: "Closed at day end",
    EOD_CLOSE: "Closed at market close",
    NO_FILL: "Never triggered",
    CIRCUIT_BREAKER_SKIP: "Skipped (daily loss limit)",
  };

  const STRATEGY_LABELS = {
    LIQUIDITY_SWEEP_REVERSAL: "Liquidity sweep",
    SMC_OB_RETEST: "Order block retest",
    FVG_MITIGATION: "Fair value gap",
    ORB_BREAKOUT: "Opening breakout",
    VWAP_TREND_PULLBACK: "VWAP pullback",
    FNO_ORB_EXPANSION: "Opening breakout (options)",
    FNO_SWEEP_DISPLACEMENT: "Liquidity sweep (options)",
    FNO_VWAP_MOMENTUM: "VWAP momentum (options)",
    RS_LEADER_BREAKOUT: "RS leader breakout",
    INSIDE_BAR_EXPANSION: "Inside bar coil",
    GAP_AND_GO_RETEST: "Gap and go retest",
    FAILED_BREAKOUT_TRAP: "Failed breakout trap",
    FNO_FAILED_BREAKOUT_TRAP: "Failed breakout trap (options)",
    FNO_INSIDE_BAR_EXPANSION: "Inside bar coil (options)",
    DTS_ORB_15M: "15m ORB (DTS)",
    DTS_BREAKOUT_20D: "20d breakout (DTS)",
    DTS_BULL_FLAG: "Bull flag (DTS)",
    DTS_RECLAIM_MA20: "MA20 reclaim (DTS)",
    DTS_OVERSOLD_BOUNCE: "Oversold bounce (DTS)",
  };

  const STATUS_LABELS = {
    PENDING: "Waiting",
    OPEN: "In trade",
    T1_HIT_RUNNING: "Hit target 1",
    CLOSED_T2: "Won",
    CLOSED_SL: "Stopped out",
    CLOSED_BE: "Broke even",
    EXPIRED: "Expired",
  };

  function esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function inr(num, signed) {
    const n = Number(num || 0);
    const body = Math.abs(n).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (signed) return (n >= 0 ? "+" : "-") + "₹" + body;
    return (n < 0 ? "-" : "") + "₹" + body;
  }

  function localPrice(val, currency) {
    if (val === null || val === undefined || val === "") return "N/A";
    const sym = currency === "USD" ? "$" : "₹";
    return sym + Number(val).toFixed(2);
  }

  function pnlKey() {
    return state.basis === "GROSS" ? "gross_pnl_inr" : "net_pnl_inr";
  }

  function currentStartCap() {
    if (state.tab === "NSE") return NSE_START;
    if (state.tab === "US") return US_START;
    if (state.tab === "FNO") return FNO_START;
    if (state.tab === "DTS") return DTS_START;
    return NSE_START + US_START + FNO_START;
  }

  function allNormalizedTrades() {
    const eq = (eqLedger.trades || []).map((t) => Object.assign({ _book: t.market }, t));
    const fo = (fnoLedger.trades || []).map((t) => Object.assign({ _book: "FNO", market: "FNO" }, t));
    return eq.concat(fo);
  }

  function visibleTrades() {
    if (state.tab === "DTS") {
      return (dtsLedger.trades || []).map((t) => Object.assign({ _book: "DTS " + t.market }, t));
    }
    const all = allNormalizedTrades();
    if (state.tab === "ALL") return all;
    return all.filter((t) => t._book === state.tab);
  }

  function statusLabel(raw, isPreview) {
    if (isPreview) return "Preview";
    const s = String(raw || "PENDING");
    if (s.indexOf("CANCELLED") === 0) return "Cancelled";
    return STATUS_LABELS[s] || s;
  }

  function statusClass(raw) {
    const s = String(raw || "");
    if (s === "WIN" || s === "CLOSED_T2" || s === "T1_HIT_RUNNING") return "badge-win";
    if (s === "LOSS" || s === "CLOSED_SL" || s.indexOf("CANCELLED") === 0) return "badge-loss";
    if (s === "NO_FILL" || s === "EXPIRED") return "badge-warn";
    return "";
  }

  function plainReason(trade) {
    if (trade.status === "CANCELLED") return "Cancelled mid-day";
    const raw = trade.exit_reason || trade.status || "";
    return REASON_LABELS[raw] || raw;
  }

  function niceDate(dateStr) {
    if (!dateStr) return "";
    const parts = dateStr.split("-");
    if (parts.length !== 3) return dateStr;
    const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    const m = months[Number(parts[1]) - 1] || parts[1];
    return Number(parts[2]) + " " + m + " " + parts[0];
  }

  function cleanSymbol(sym) {
    return String(sym || "").replace(/\.NS$/i, "");
  }

  function renderHero() {
    const startCap = currentStartCap();
    const trades = visibleTrades();
    const filled = trades.filter((t) => t.status === "WIN" || t.status === "LOSS" || t.status === "BREAKEVEN");
    const wins = filled.filter((t) => t.status === "WIN").length;
    const losses = filled.filter((t) => t.status === "LOSS").length;
    const key = pnlKey();
    const totalPnl = filled.reduce((sum, t) => sum + Number(t[key] || 0), 0);
    const balance = startCap + totalPnl;
    const pct = startCap > 0 ? (totalPnl / startCap) * 100 : 0;
    const wr = filled.length ? (wins / filled.length) * 100 : 0;

    const byDate = {};
    trades.forEach((t) => {
      if (!byDate[t.date]) byDate[t.date] = { pnl: 0, books: {} };
      if (t.status === "WIN" || t.status === "LOSS" || t.status === "BREAKEVEN") {
        byDate[t.date].pnl += Number(t[key] || 0);
      }
      byDate[t.date].books[t._book === "FNO" ? "F&O" : t._book] = true;
    });
    const dates = Object.keys(byDate).sort();
    const latestDate = dates.length ? dates[dates.length - 1] : null;
    const latestPnl = latestDate ? byDate[latestDate].pnl : 0;
    const latestSub = latestDate
      ? niceDate(latestDate) + " (" + Object.keys(byDate[latestDate].books).join(", ") + ")"
      : "No audited day yet";

    const balLabel = {
      ALL: "Combined main balance",
      NSE: "India NSE balance",
      US: "US stocks balance",
      FNO: "Indian F&O balance",
      DTS: "Day-Trader Skill balance",
    }[state.tab];

    const totalCls = totalPnl > 0 ? "pos" : (totalPnl < 0 ? "neg" : "");
    const dayCls = latestPnl > 0 ? "pos" : (latestPnl < 0 ? "neg" : "");
    const basisText = state.basis === "GROSS" ? "before charges" : "after charges";

    document.getElementById("hero-grid").innerHTML = [
      { label: balLabel, value: inr(balance, false), sub: "Started " + inr(startCap, false), cls: "" },
      { label: "Total P&L", value: inr(totalPnl, true), sub: (pct >= 0 ? "+" : "") + pct.toFixed(2) + "% " + basisText, cls: totalCls },
      { label: "Win rate", value: wr.toFixed(1) + "%", sub: filled.length ? wins + " wins, " + losses + " losses" : "No filled trades yet", cls: "" },
      { label: "Latest day P&L", value: inr(latestPnl, true), sub: latestSub, cls: dayCls },
    ]
      .map(
        (c) =>
          '<div class="hero-card">' +
          '<div class="hero-label">' + esc(c.label) + "</div>" +
          '<div class="hero-value ' + c.cls + '">' + esc(c.value) + "</div>" +
          '<div class="hero-sub">' + esc(c.sub) + "</div>" +
          "</div>"
      )
      .join("");
  }

  function renderChart() {
    const startCap = currentStartCap();
    const trades = visibleTrades().filter((t) => t.status === "WIN" || t.status === "LOSS" || t.status === "BREAKEVEN");
    const key = pnlKey();
    const byDate = {};
    trades.forEach((t) => {
      byDate[t.date] = (byDate[t.date] || 0) + Number(t[key] || 0);
    });
    const dates = Object.keys(byDate).sort();
    const points = [{ label: "Start", val: startCap }];
    let running = startCap;
    dates.forEach((d) => {
      running += byDate[d];
      points.push({ label: niceDate(d), val: running });
    });

    const W = 900;
    const H = 210;
    const padL = 82;
    const padR = 24;
    const padT = 18;
    const padB = 34;
    const vals = points.map((p) => p.val);
    let minV = Math.min.apply(null, vals.concat([startCap - 500]));
    let maxV = Math.max.apply(null, vals.concat([startCap + 500]));
    if (maxV - minV < 200) {
      minV -= 500;
      maxV += 500;
    }

    const x = (i) =>
      padL + (points.length === 1 ? (W - padL - padR) / 2 : (i / (points.length - 1)) * (W - padL - padR));
    const y = (v) => padT + ((maxV - v) / (maxV - minV)) * (H - padT - padB);

    const path =
      points.length === 1
        ? "M " + padL + " " + y(startCap).toFixed(1) + " L " + (W - padR) + " " + y(startCap).toFixed(1)
        : points.map((p, i) => (i === 0 ? "M " : "L ") + x(i).toFixed(1) + " " + y(p.val).toFixed(1)).join(" ");

    const ticks = [maxV, startCap, minV];
    const grid = ticks
      .map(
        (tv) =>
          '<line x1="' + padL + '" y1="' + y(tv).toFixed(1) + '" x2="' + (W - padR) + '" y2="' + y(tv).toFixed(1) + '" class="' + (tv === startCap ? "svg-base" : "svg-grid") + '" />' +
          '<text x="' + (padL - 10) + '" y="' + (y(tv) + 4).toFixed(1) + '" text-anchor="end" class="svg-label">₹' + Math.round(tv).toLocaleString("en-IN") + "</text>"
      )
      .join("");

    const dots = points
      .map((p, i) => '<circle cx="' + x(i).toFixed(1) + '" cy="' + y(p.val).toFixed(1) + '" r="4" class="svg-dot" />')
      .join("");

    const xLabels =
      points.length === 1
        ? '<text x="' + padL + '" y="' + (H - 10) + '" class="svg-label">Start (' + inr(startCap, false) + ")</text>"
        : '<text x="' + padL + '" y="' + (H - 10) + '" class="svg-label">' + esc(points[0].label) + "</text>" +
          '<text x="' + (W - padR) + '" y="' + (H - 10) + '" text-anchor="end" class="svg-label">' + esc(points[points.length - 1].label) + "</text>";

    document.getElementById("chart-box").innerHTML =
      '<svg viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="Account balance chart">' +
      grid +
      '<path d="' + path + '" class="svg-line" />' +
      dots +
      xLabels +
      "</svg>";

    document.getElementById("chart-caption").textContent =
      dates.length === 0
        ? "No filled trades yet. Starting budget is " + inr(startCap, false) + "."
        : dates.length + " trading day(s) plotted (" + (state.basis === "GROSS" ? "before charges" : "after charges and slippage") + ").";
  }

  function getActiveSymbols() {
    if (state.tab === "FNO") return [];
    const markets = state.tab === "ALL" ? ["NSE", "US"] : [state.tab];
    const syms = [];
    markets.forEach((m) => {
      const live = (data.latest_live_picks || {})[m];
      const prev = (data.preview_picks || {})[m];
      const payload = live && live.picks && live.picks.length ? live : prev;
      if (!payload || !payload.picks) return;
      payload.picks.forEach((p) => {
        if (p.symbol && syms.indexOf(p.symbol) < 0) syms.push(p.symbol);
      });
    });
    return syms.slice(0, 15);
  }

  function buildEquityBlock(m) {
    const live = (data.latest_live_picks || {})[m];
    const prev = (data.preview_picks || {})[m];
    const payload = live && live.picks && live.picks.length ? live : prev;
    if (!payload || !payload.picks || !payload.picks.length) return "";

    const isPreview = Boolean(payload.is_preview);
    const lsRaw = (data.live_status || {})[m];
    const ls = lsRaw && lsRaw.date === payload.date ? lsRaw : null;
    const lsMap = {};
    if (ls && ls.picks) {
      ls.picks.forEach((item) => {
        lsMap[item.pick_id] = item;
      });
    }

    const marketLabel = m === "NSE" ? "India NSE (₹50k book)" : "US stocks (₹50k book)";
    const headerRight =
      (isPreview ? "Preview watchlist" : "Live picks") +
      ", " + niceDate(payload.date) +
      (ls && ls.updated_hhmm ? ", checked " + ls.updated_hhmm : "");

    const cards = payload.picks
      .map((p) => {
        const sideLabel = p.direction === "SHORT" ? "Sell" : "Buy";
        const sideCls = p.direction === "SHORT" ? "badge-sell" : "badge-buy";
        const lpick = lsMap[p.pick_id] || null;
        const quote = state.quotes[p.symbol] || null;
        const rawStatus = lpick ? lpick.live_status : "PENDING";
        const stLabel = statusLabel(rawStatus, isPreview);
        const stCls = isPreview ? "" : statusClass(rawStatus);

        const priceVal = quote ? quote.price : (lpick ? lpick.current_price : null);
        const priceStr = priceVal != null ? localPrice(priceVal, p.currency) : "Waiting";
        const chgStr = quote
          ? " (" + (quote.change_pct >= 0 ? "+" : "") + Number(quote.change_pct).toFixed(2) + "%)"
          : "";

        let pnlHtml = '<span class="updated-note">Not in trade yet</span>';
        if (lpick && rawStatus !== "PENDING" && String(rawStatus).indexOf("CANCELLED") < 0) {
          const fx = m === "US" ? Number(payload.usdinr || 84.5) : 1;
          let pnlVal = Number(lpick.total_pnl_inr || 0);
          if (quote && (rawStatus === "OPEN" || rawStatus === "T1_HIT_RUNNING") && lpick.entry_fill != null && lpick.qty_open > 0) {
            const floatLocal =
              p.direction === "LONG"
                ? (quote.price - lpick.entry_fill) * lpick.qty_open
                : (lpick.entry_fill - quote.price) * lpick.qty_open;
            pnlVal = Number(lpick.realized_pnl_inr || 0) + floatLocal * fx;
          }
          const cls = pnlVal > 0 ? "pos" : (pnlVal < 0 ? "neg" : "");
          pnlHtml = '<span class="live-pnl ' + cls + '">' + esc(inr(pnlVal, true)) + "</span>";
        }

        const setupName = STRATEGY_LABELS[p.setup_type] || p.setup_type;
        const quality = Math.round(Number(p.fundamental_score || 0));

        return (
          '<article class="pick-card">' +
          '<div class="pick-top">' +
          "<div>" +
          '<div class="pick-symbol">' + esc(cleanSymbol(p.symbol)) + "</div>" +
          '<div class="pick-company">' + esc(p.name || p.sector || "") + "</div>" +
          "</div>" +
          '<div class="badge-row">' +
          '<span class="badge ' + sideCls + '">' + sideLabel + "</span>" +
          '<span class="badge ' + stCls + '">' + esc(stLabel) + "</span>" +
          "</div>" +
          "</div>" +
          '<div class="live-strip">' +
          '<span class="live-price">' + esc(priceStr) + '<span class="updated-note">' + esc(chgStr) + "</span></span>" +
          pnlHtml +
          "</div>" +
          '<div class="levels-grid">' +
          '<div><div class="level-label">Entry</div><div class="level-val">' + esc(localPrice(p.entry_price, p.currency)) + "</div></div>" +
          '<div><div class="level-label">Stop</div><div class="level-val">' + esc(localPrice(p.stop_loss, p.currency)) + "</div></div>" +
          '<div><div class="level-label">Target 1</div><div class="level-val">' + esc(localPrice(p.target_1, p.currency)) + "</div></div>" +
          '<div><div class="level-label">Target 2</div><div class="level-val">' + esc(localPrice(p.target_2, p.currency)) + "</div></div>" +
          "</div>" +
          '<div class="pick-foot">' +
          esc(setupName) + ", Qty " + esc(p.qty) + ", Risk " + esc(inr(p.risk_inr, false)) + ", Quality " + quality + "/100" +
          "</div>" +
          "</article>"
        );
      })
      .join("");

    return (
      '<div class="market-block">' +
      '<div class="market-header"><h3>' + esc(marketLabel) + '</h3><span class="section-meta">' + esc(headerRight) + "</span></div>" +
      '<div class="pick-grid">' + cards + "</div>" +
      "</div>"
    );
  }

  function buildFnoBlock() {
    const live = fno.latest_live_picks;
    const prev = fno.preview_picks;
    const payload = live && live.picks && live.picks.length ? live : prev;
    if (!payload || !payload.picks || !payload.picks.length) return "";

    const isPreview = Boolean(payload.is_preview);
    const lsRaw = fno.live_status;
    const ls = lsRaw && lsRaw.date === payload.date ? lsRaw : null;
    const lsMap = {};
    if (ls && ls.picks) {
      ls.picks.forEach((x) => {
        lsMap[x.pick_id] = x;
      });
    }

    const cards = payload.picks
      .map((p) => {
        const lpick = lsMap[p.pick_id] || null;
        const rawStatus = lpick ? lpick.live_status : "PENDING";
        const stLabel = statusLabel(rawStatus, isPreview);
        const stCls = isPreview ? "" : statusClass(rawStatus);
        const sideCls = p.option_type === "CE" ? "badge-buy" : "badge-sell";
        const curPrem = lpick ? lpick.current_price : p.entry_price;
        let pnlHtml = '<span class="updated-note">Not triggered yet</span>';
        if (lpick && rawStatus !== "PENDING") {
          const v = Number(lpick.net_pnl_inr || 0);
          const pc = v > 0 ? "pos" : (v < 0 ? "neg" : "");
          pnlHtml = '<span class="live-pnl ' + pc + '">' + esc(inr(v, true)) + "</span>";
        }
        return (
          '<article class="pick-card">' +
          '<div class="pick-top">' +
          "<div>" +
          '<div class="pick-symbol">' + esc(p.contract) + "</div>" +
          '<div class="pick-company">' + esc(p.display) + " option (exp " + esc(niceDate(p.expiry)) + ")</div>" +
          "</div>" +
          '<div class="badge-row">' +
          '<span class="badge ' + sideCls + '">Buy ' + esc(p.option_type) + "</span>" +
          '<span class="badge ' + stCls + '">' + esc(stLabel) + "</span>" +
          "</div>" +
          "</div>" +
          '<div class="live-strip">' +
          '<span class="live-price">' + esc(inr(curPrem, false)) + '<span class="updated-note"> (est. prem)</span></span>' +
          pnlHtml +
          "</div>" +
          '<div class="levels-grid">' +
          '<div><div class="level-label">Entry</div><div class="level-val">₹' + Number(p.entry_price).toFixed(2) + "</div></div>" +
          '<div><div class="level-label">Stop</div><div class="level-val">₹' + Number(p.stop_loss).toFixed(2) + "</div></div>" +
          '<div><div class="level-label">Target 1</div><div class="level-val">₹' + Number(p.target_1).toFixed(2) + "</div></div>" +
          '<div><div class="level-label">Target 2</div><div class="level-val">₹' + Number(p.target_2).toFixed(2) + "</div></div>" +
          "</div>" +
          '<div class="pick-foot">' +
          esc(STRATEGY_LABELS[p.setup_type] || p.setup_type) +
          ", " + esc(p.lots) + " lot (" + esc(p.qty_units) + " qty), Risk " + esc(inr(p.risk_inr, false)) +
          ", Prem " + esc(inr(p.premium_deployed_inr, false)) + ", R:R 1:" + Number(p.rr_ratio || 2).toFixed(1) +
          "</div>" +
          "</article>"
        );
      })
      .join("");

    const headText =
      (isPreview ? "Preview watchlist" : "Live F&O picks") +
      ", " + niceDate(payload.date) +
      ", India VIX " + Number(payload.india_vix || 0).toFixed(2) +
      " (BS model on live spot + Theta)";
    return (
      '<div class="market-block">' +
      '<div class="market-header"><h3>Indian F&amp;O options (₹50k book)</h3><span class="section-meta">' + esc(headText) + "</span></div>" +
      '<div class="pick-grid">' + cards + "</div>" +
      "</div>"
    );
  }

  function buildDtsBlock(m) {
    const live = (dts.latest_live_picks || {})[m];
    const prev = (dts.preview_picks || {})[m];
    const payload = live && live.picks && live.picks.length ? live : prev;
    if (!payload || !payload.picks || !payload.picks.length) return "";

    const isPreview = Boolean(payload.is_preview);
    const lsRaw = (dts.live_status || {})[m];
    const ls = lsRaw && lsRaw.date === payload.date ? lsRaw : null;
    const lsMap = {};
    if (ls && ls.picks) {
      ls.picks.forEach((item) => {
        lsMap[item.pick_id] = item;
      });
    }

    const cards = payload.picks
      .map((p) => {
        const lpick = lsMap[p.pick_id] || null;
        const rawStatus = lpick ? lpick.live_status : "PENDING";
        const stLabel = statusLabel(rawStatus, isPreview);
        const stCls = isPreview ? "" : statusClass(rawStatus);
        const priceVal = lpick ? lpick.current_price : p.entry_price;
        const tmText = p.tm_avg_r != null
          ? "Time Machine: " + (p.tm_avg_r >= 0 ? "+" : "") + Number(p.tm_avg_r).toFixed(2) + "R"
          : "Time Machine: N/A";
        const newsTag = p.news_hazard && p.news_hazard !== "CLEAR" ? "News: " + p.news_hazard : "News: Clear";
        let pnlHtml = '<span class="updated-note">Long only (2R bracket)</span>';
        if (lpick && rawStatus !== "PENDING") {
          const pv = Number(lpick.net_pnl_inr || 0);
          pnlHtml = '<span class="live-pnl ' + (pv > 0 ? "pos" : (pv < 0 ? "neg" : "")) + '">' + esc(inr(pv, true)) + "</span>";
        }
        return (
          '<article class="pick-card">' +
          '<div class="pick-top">' +
          "<div>" +
          '<div class="pick-symbol">' + esc(cleanSymbol(p.symbol)) + "</div>" +
          '<div class="pick-company">' + esc(p.name || p.sector || "") + "</div>" +
          "</div>" +
          '<div class="badge-row">' +
          '<span class="badge badge-buy">Buy</span>' +
          '<span class="badge ' + stCls + '">' + esc(stLabel) + "</span>" +
          "</div>" +
          "</div>" +
          '<div class="live-strip">' +
          '<span class="live-price">' + esc(localPrice(priceVal, p.currency)) + "</span>" +
          pnlHtml +
          "</div>" +
          '<div class="levels-grid">' +
          '<div><div class="level-label">Entry</div><div class="level-val">' + esc(localPrice(p.entry_price, p.currency)) + "</div></div>" +
          '<div><div class="level-label">Stop</div><div class="level-val">' + esc(localPrice(p.stop_loss, p.currency)) + "</div></div>" +
          '<div><div class="level-label">Target (2R)</div><div class="level-val">' + esc(localPrice(p.target_1, p.currency)) + "</div></div>" +
          '<div><div class="level-label">Risk</div><div class="level-val">' + esc(inr(p.risk_inr, false)) + "</div></div>" +
          "</div>" +
          '<div class="pick-foot">' +
          esc(STRATEGY_LABELS[p.setup_type] || p.setup_type) +
          ", " + esc(tmText) + ", " + esc(newsTag) +
          "</div>" +
          "</article>"
        );
      })
      .join("");

    const headText =
      (isPreview ? "Preview watchlist" : "Live DTS picks") +
      ", " + niceDate(payload.date) +
      ", TM skipped " + Number(payload.skipped_by_tm || 0) +
      ", News skipped " + Number(payload.skipped_by_news || 0);
    return (
      '<div class="market-block">' +
      '<div class="market-header"><h3>Day-Trader Skill ' + esc(m === "NSE" ? "India NSE" : "US stocks") + '</h3><span class="section-meta">' + esc(headText) + "</span></div>" +
      '<div class="pick-grid">' + cards + "</div>" +
      "</div>"
    );
  }

  function renderPicks() {
    const box = document.getElementById("picks-container");
    const blocks = [];
    if (state.tab === "DTS") {
      blocks.push(buildDtsBlock("NSE"));
      blocks.push(buildDtsBlock("US"));
    } else {
      if (state.tab === "ALL" || state.tab === "NSE") blocks.push(buildEquityBlock("NSE"));
      if (state.tab === "ALL" || state.tab === "US") blocks.push(buildEquityBlock("US"));
      if (state.tab === "ALL" || state.tab === "FNO") blocks.push(buildFnoBlock());
    }
    const clean = blocks.filter(Boolean);

    if (!clean.length) {
      box.innerHTML = '<div class="empty-box">No active picks in this book yet.</div>';
    } else {
      box.innerHTML = clean.join("");
    }

    document.getElementById("picks-meta").textContent =
      state.tab === "FNO"
        ? "Option premiums modeled via Black-Scholes on live spot + India VIX"
        : (state.tab === "DTS"
          ? "Separate ₹50,000 test book running jakeschincariol/day-trader-skill rules"
          : (state.liveTime ? "Live stock prices checked at " + state.liveTime : "Refreshes automatically during market hours"));
  }

  function renderHistory() {
    const trades = visibleTrades();
    const box = document.getElementById("history-container");
    const byDate = {};
    trades.forEach((t) => {
      if (!byDate[t.date]) byDate[t.date] = [];
      byDate[t.date].push(t);
    });

    const dates = Object.keys(byDate).sort().reverse();
    document.getElementById("history-meta").textContent = dates.length + " day(s) recorded";

    if (!dates.length) {
      box.innerHTML = '<div class="empty-box">No trade days recorded in this book yet.</div>';
      return;
    }

    const key = pnlKey();
    box.innerHTML = dates
      .map((d) => {
        const list = byDate[d];
        const dayTotal = list.reduce((sum, t) => sum + Number(t[key] || 0), 0);
        const dayCls = dayTotal > 0 ? "pos" : (dayTotal < 0 ? "neg" : "");
        const tags = [];
        list.forEach((t) => {
          const lb = t._book === "FNO" ? "F&O" : t._book;
          if (tags.indexOf(lb) < 0) tags.push(lb);
        });

        const rows = list
          .map((t) => {
            const isF = t._book === "FNO";
            const name = isF ? t.contract : cleanSymbol(t.symbol);
            const side = isF ? "Buy " + t.option_type : (t.direction === "SHORT" ? "Sell" : "Buy");
            const sideCls = isF ? (t.option_type === "CE" ? "badge-buy" : "badge-sell") : (t.direction === "SHORT" ? "badge-sell" : "badge-buy");
            const curr = isF ? "INR" : t.currency;
            const val = Number(t[key] || 0);
            const pCls = val > 0 ? "pos" : (val < 0 ? "neg" : "");
            return (
              "<tr>" +
              '<td class="num-font"><strong>' + esc(name) + "</strong></td>" +
              '<td><span class="badge ' + sideCls + '">' + esc(side) + "</span></td>" +
              '<td class="num">' + esc(localPrice(t.entry_fill, curr)) + "</td>" +
              '<td class="num">' + esc(localPrice(t.exit_fill, curr)) + "</td>" +
              '<td class="num ' + pCls + '">' + esc(inr(val, true)) + "</td>" +
              "<td>" + esc(plainReason(t)) + "</td>" +
              "</tr>"
            );
          })
          .join("");

        return (
          '<div class="day-card">' +
          '<div class="day-head">' +
          '<span class="day-title">' + esc(niceDate(d)) + " (" + esc(tags.join(", ")) + ")</span>" +
          '<span class="day-pnl ' + dayCls + '">' + esc(inr(dayTotal, true)) + "</span>" +
          "</div>" +
          '<div class="table-scroll"><table><thead><tr>' +
          '<th>Symbol</th><th>Side</th><th class="num">Entry</th><th class="num">Exit</th><th class="num">P&amp;L</th><th>Why</th>' +
          "</tr></thead><tbody>" +
          rows +
          "</tbody></table></div>" +
          "</div>"
        );
      })
      .join("");
  }

  function renderBrain() {
    if (state.tab === "DTS") {
      const bench = dts.benchmark || {};
      const nseDts = (bench.nse && bench.nse.dts_strategies) || {};
      const usDts = (bench.us && bench.us.dts_strategies) || {};
      document.getElementById("brain-meta").textContent =
        "DTS Playbook v" + (dtsLessons.version || "1.0.0") + " (separate ₹50k test)";
      const allDtsKeys = Object.keys(Object.assign({}, nseDts, usDts, dtsLessons.setup_weights || {}));
      const dtsStats = dtsLedger.setup_stats || {};
      document.getElementById("strategy-tbody").innerHTML = allDtsKeys
        .map((k) => {
          const st = dtsStats[k] || { net_pnl_inr: 0 };
          const w = (dtsLessons.setup_weights && dtsLessons.setup_weights[k] != null) ? Number(dtsLessons.setup_weights[k]) : 1.0;
          const oosN = nseDts[k] && nseDts[k].oos ? Number(nseDts[k].oos.avg_r).toFixed(2) + "R" : null;
          const oosU = usDts[k] && usDts[k].oos ? Number(usDts[k].oos.avg_r).toFixed(2) + "R" : null;
          const oosLabel = [oosN ? "IN " + oosN : "", oosU ? "US " + oosU : ""].filter(Boolean).join(" / ") || "Pending";
          const cls = st.net_pnl_inr > 0 ? "pos" : (st.net_pnl_inr < 0 ? "neg" : "");
          return (
            "<tr>" +
            "<td>" + esc(STRATEGY_LABELS[k] || k) + "</td>" +
            '<td><span class="badge">DTS Test</span></td>' +
            '<td class="num">' + esc(oosLabel) + "</td>" +
            '<td class="num ' + cls + '">' + esc(inr(st.net_pnl_inr, true)) + "</td>" +
            '<td class="num">' + w.toFixed(2) + "</td>" +
            '<td class="num">1.00x</td>' +
            "</tr>"
          );
        })
        .join("");

      const dItems = [];
      (bench.adoption_decisions || []).forEach((d) => dItems.push("<li>" + esc(d) + "</li>"));
      if (!dItems.length) {
        ((dtsLessons.changelog || []).slice().reverse()).forEach((c) => dItems.push("<li>" + esc(c.date) + ": " + esc(c.detail) + "</li>"));
      }
      document.getElementById("changelog-list").innerHTML = dItems.length
        ? dItems.join("")
        : "<li>Benchmark running.</li>";
      return;
    }

    const isFno = state.tab === "FNO";
    const lessons = isFno ? fnoLessons : eqLessons;
    const led = isFno ? fnoLedger : eqLedger;
    const lab = data.strategy_lab || {};
    const labSection = isFno
      ? ((lab.fno && lab.fno.strategies) || {})
      : (state.tab === "NSE" ? ((lab.nse && lab.nse.strategies) || {}) : ((lab.us && lab.us.strategies) || {}));
    const statuses = lessons.strategy_statuses || {};
    const rMults = lessons.setup_risk_multipliers || {};
    const defLabel = lessons.defensive_mode ? " (defensive mode)" : "";
    document.getElementById("brain-meta").textContent =
      (isFno ? "F&O " : "Stocks ") + "Playbook v" + (lessons.version || "2.0.0") + defLabel;

    const weights = lessons.setup_weights || {};
    const stats = led.setup_stats || {};
    const keys = Object.keys(Object.assign({}, weights, stats, statuses));

    document.getElementById("strategy-tbody").innerHTML = keys
      .map((k) => {
        const st = stats[k] || { trades: 0, win_rate_pct: 0, net_pnl_inr: 0 };
        const w = weights[k] != null ? Number(weights[k]) : 1.0;
        const rm = rMults[k] != null ? Number(rMults[k]) : 1.0;
        const rawStatus = statuses[k] || (w <= 0.05 ? "QUARANTINED" : (w >= 1.3 ? "DOUBLED_DOWN" : "ACTIVE"));
        const badgeText = rawStatus === "DOUBLED_DOWN" ? "Doubled down" : (rawStatus === "QUARANTINED" ? "Quarantined" : "Active");
        const badgeCls = rawStatus === "DOUBLED_DOWN" ? "badge-win" : (rawStatus === "QUARANTINED" ? "badge-loss" : "");
        const labOos = labSection[k] && labSection[k].oos ? Number(labSection[k].oos.avg_r).toFixed(2) + "R" : "N/A";
        const cls = st.net_pnl_inr > 0 ? "pos" : (st.net_pnl_inr < 0 ? "neg" : "");
        return (
          "<tr>" +
          "<td>" + esc(STRATEGY_LABELS[k] || k) + "</td>" +
          '<td><span class="badge ' + badgeCls + '">' + badgeText + "</span></td>" +
          '<td class="num">' + esc(labOos) + "</td>" +
          '<td class="num ' + cls + '">' + esc(inr(st.net_pnl_inr, true)) + "</td>" +
          '<td class="num">' + w.toFixed(2) + "</td>" +
          '<td class="num">' + rm.toFixed(2) + "x</td>" +
          "</tr>"
        );
      })
      .join("");

    const banned = lessons.banned_setup_regimes || [];
    const accLog = (data.accountability_log || []).slice().reverse().slice(0, 6);
    const items = [];
    if (banned.length) {
      items.push("<li><strong>Regime bans:</strong> " + esc(banned.map((b) => (STRATEGY_LABELS[b[0]] || b[0]) + " in " + b[1]).join(", ")) + "</li>");
    }
    if (accLog.length) {
      accLog.forEach((e) => {
        const detail = (e.actions || []).slice(0, 3).join("; ");
        items.push("<li><strong>" + esc(e.date) + " (" + esc(e.book) + "):</strong> " + esc(e.summary) + (detail ? " | " + esc(detail) : "") + "</li>");
      });
    } else {
      const cl = (lessons.changelog || []).slice().reverse();
      cl.forEach((c) => items.push("<li>" + esc(c.date) + ": " + esc(c.detail) + "</li>"));
    }
    document.getElementById("changelog-list").innerHTML = items.length
      ? items.join("")
      : "<li>No automatic rule changes yet.</li>";
  }

  function renderAll() {
    const subs = {
      ALL: "Three independent ₹50,000 main books: India NSE, US stocks, and Indian F&O (~₹1,000 SL, 1:2+ R:R)",
      NSE: "India NSE book: ₹50,000 capital, ~₹1,000 SL, 1:2+ R:R, max 3 same-direction picks",
      US: "US stocks book: ₹50,000 capital, 1x cash long-only, 1:2+ R:R",
      FNO: "Indian F&O book: ₹50,000 capital, CE/PE option buying, ~₹1,000 SL, 1:2+ R:R",
      DTS: "Separate ₹50,000 test book: jakeschincariol/day-trader-skill (15m ORB, Time Machine, News filter, 2R bracket)",
    };
    document.getElementById("book-subtitle").textContent = subs[state.tab];
    renderHero();
    renderChart();
    renderPicks();
    renderHistory();
    renderBrain();
  }

  if (data.built_at) {
    document.getElementById("updated-at").textContent = "Updated " + data.built_at;
  }

  document.querySelectorAll("[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.tab = btn.getAttribute("data-tab");
      document.querySelectorAll("[data-tab]").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
      renderAll();
      if (state.tab !== "FNO") pollQuotes();
    });
  });

  document.querySelectorAll("[data-basis]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.basis = btn.getAttribute("data-basis");
      document.querySelectorAll("[data-basis]").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
      renderAll();
    });
  });

  renderAll();

  const isHttp = window.location.protocol === "http:" || window.location.protocol === "https:";
  const isNetlify = window.location.hostname.indexOf("netlify.app") >= 0;
  const liveBtn = document.getElementById("live-btn");

  function reloadDataJs() {
    if (!isHttp || !state.liveOn || document.hidden) return;
    const old = document.getElementById("hot-data-js");
    if (old) old.remove();
    const s = document.createElement("script");
    s.id = "hot-data-js";
    s.src = "data.js?t=" + Date.now();
    s.onload = () => {
      if (window.__ALPHA_LAB_DATA__) {
        const next = window.__ALPHA_LAB_DATA__;
        Object.assign(data, next);
        Object.assign(eqLedger, next.ledger || {});
        Object.assign(eqLessons, next.lessons || {});
        Object.assign(fno, next.fno || {});
        Object.assign(fnoLedger, (next.fno && next.fno.ledger) || {});
        Object.assign(fnoLessons, (next.fno && next.fno.lessons) || {});
        Object.assign(dts, next.dts || {});
        Object.assign(dtsLedger, (next.dts && next.dts.ledger) || {});
        Object.assign(dtsLessons, (next.dts && next.dts.lessons) || {});
        if (next.built_at) document.getElementById("updated-at").textContent = "Updated " + next.built_at;
        renderAll();
      }
    };
    document.body.appendChild(s);
  }

  async function pollQuotes() {
    if (!isHttp || !state.liveOn || document.hidden) return;
    if (!isNetlify) {
      reloadDataJs();
      return;
    }
    if (state.tab === "FNO") return;
    const syms = getActiveSymbols();
    if (!syms.length) return;
    try {
      const resp = await fetch("/api/live-quotes?symbols=" + encodeURIComponent(syms.join(",")));
      if (!resp.ok) return;
      const json = await resp.json();
      if (json && json.quotes) {
        state.quotes = Object.assign({}, state.quotes, json.quotes);
        state.liveTime = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
        renderPicks();
      }
    } catch (_err) {
      // Keep last known snapshot silently
    }
  }

  if (isHttp && liveBtn) {
    liveBtn.hidden = false;
    const labelOn = isNetlify ? "Live prices: On" : "Auto-refresh: On";
    const labelOff = isNetlify ? "Live prices: Off" : "Auto-refresh: Off";
    liveBtn.textContent = labelOn;
    liveBtn.addEventListener("click", () => {
      state.liveOn = !state.liveOn;
      liveBtn.setAttribute("aria-pressed", String(state.liveOn));
      liveBtn.textContent = state.liveOn ? labelOn : labelOff;
      if (state.liveOn) pollQuotes();
    });
    if (isNetlify) pollQuotes();
    setInterval(pollQuotes, isNetlify ? 30000 : 60000);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && state.liveOn) pollQuotes();
    });
  }
})();
