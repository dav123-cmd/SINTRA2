(() => {
  const SYMBOL = document.body.dataset.symbol;
  const STEPS = { M1: 60, M5: 300, M15: 900, M30: 1800, H1: 3600, H4: 14400, D1: 86400 };
  const el = (id) => document.getElementById(id);
  const csrf = () => (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || "";
  let tf = "M15";
  let lastCandle = null;
  let lastTickAt = null;
  let status = null;

  const setPill = (id, text, cls) => {
    el(id).textContent = text;
    el(id).className = "pill " + cls;
  };

  const chart = LightweightCharts.createChart(el("chart"), {
    autoSize: true,
    layout: { background: { color: "#0a1224" }, textColor: "#8fa3c4" },
    grid: { vertLines: { color: "#101a30" }, horzLines: { color: "#101a30" } },
    timeScale: { timeVisible: true, secondsVisible: false, borderColor: "#1b2a4a" },
    rightPriceScale: { borderColor: "#1b2a4a" },
  });
  const series = chart.addCandlestickSeries({
    upColor: "#19c37d", downColor: "#e5484d", borderVisible: false,
    wickUpColor: "#19c37d", wickDownColor: "#e5484d",
    priceFormat: { type: "price", precision: 5, minMove: 0.00001 },
  });










  async function loadCandles() {
    el("chart-note").textContent = "Loading candles...";
    const res = await fetch(`/api/candles/?symbol=${SYMBOL}&timeframe=${tf}&limit=1000`);
    if (!res.ok) { el("chart-note").textContent = "Failed to load candles."; return; }
    const data = await res.json();
    series.setData(data);
    lastCandle = data.length ? data[data.length - 1] : null;
    if (!data.length) {
      el("chart-note").textContent = "No stored candles for this timeframe. Run backfill_candles.";
    } else if (!STEPS[tf]) {
      el("chart-note").textContent = `${data.length} stored candles. Live candle not available for ${tf}.`;
    } else {
      el("chart-note").textContent = `${data.length} stored candles. The forming candle is built from live ticks.`;
    }
    chart.timeScale().fitContent();
  }

  function onTick(t) {
    lastTickAt = Date.now();
    const mid = (t.bid + t.ask) / 2;
    el("bid").textContent = t.bid.toFixed(5);
    el("ask").textContent = t.ask.toFixed(5);
    el("spread").textContent = ((t.ask - t.bid) * 10000).toFixed(1) + " pips";
    const step = STEPS[tf];
    if (!step || !lastCandle) return;
    const bucket = Math.floor(t.epoch / step) * step;
    if (bucket < lastCandle.time) return;
    if (bucket === lastCandle.time) {
      lastCandle = { ...lastCandle,
        high: Math.max(lastCandle.high, mid),
        low: Math.min(lastCandle.low, mid), close: mid };
    } else {
      lastCandle = { time: bucket, open: mid, high: mid, low: mid, close: mid };
    }
    series.update(lastCandle);
  }

  let backoff = 1000;
  function connectWs() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/ticks/${SYMBOL}/`);
    ws.onopen = () => { backoff = 1000; setPill("ws-pill", "Socket: connected", "ok"); };
    ws.onmessage = (e) => onTick(JSON.parse(e.data));
    ws.onclose = () => {
      setPill("ws-pill", "Socket: disconnected", "bad");
      setTimeout(connectWs, backoff);
      backoff = Math.min(backoff * 2, 15000);
    };
  }

  setInterval(() => {
    if (lastTickAt === null) { setPill("feed-pill", "Feed: no ticks yet", "warn"); return; }
    const age = (Date.now() - lastTickAt) / 1000;
    if (age > 10) setPill("feed-pill", `Feed: stale (${Math.round(age)}s)`, "bad");
    else setPill("feed-pill", "Feed: live", "ok");
  }, 1000);

  function updateSession() {
    const now = new Date();
    const h = now.getUTCHours();
    const d = now.getUTCDay();
    if (d === 6 || (d === 5 && h >= 21) || (d === 0 && h < 21)) {
      setPill("session-pill", "Market closed (weekend)", "warn");
      return;
    }
    const open = [];
    if (h >= 21 || h < 6) open.push("Sydney");
    if (h < 9) open.push("Tokyo");
    if (h >= 7 && h < 16) open.push("London");
    if (h >= 12 && h < 21) open.push("New York");
    setPill("session-pill", "Session: " + (open.join(" / ") || "quiet"), "info");
  }
  updateSession();
  setInterval(updateSession, 60000);

  async function pollStatus() {
    try {
      const res = await fetch("/api/status/");
      if (!res.ok) throw new Error("status " + res.status);
      status = await res.json();
    } catch (err) {
      setPill("mode-pill", "Backend unreachable", "bad");
      return;
    }
    if (status.emergency_stop) setPill("mode-pill", "EMERGENCY STOP", "bad");
    else if (status.live_env_enabled && status.live_authorised) setPill("mode-pill", "LIVE AUTHORISED", "bad");
    else setPill("mode-pill", "Mode: paper only", "info");

    const btn = el("estop");
    btn.disabled = status.role !== "owner";
    btn.classList.toggle("active", status.emergency_stop);
    el("estop-label").textContent = status.emergency_stop ? "Stop active - clear" : "Emergency stop";

    const list = el("services");
    list.replaceChildren();
    if (!status.services.length) {
      const li = document.createElement("li");
      li.textContent = "No services reporting.";
      list.appendChild(li);
    }
    status.services.forEach((s) => {
      const li = document.createElement("li");
      const name = document.createElement("span");
      name.textContent = s.name;
      const state = document.createElement("em");
      state.className = "st-" + s.state;
      state.textContent = s.state;
      state.title = s.detail || "";
      li.append(name, state);
      list.appendChild(li);
    });
  }

  el("estop").addEventListener("click", async () => {
    if (!status) return;
    const activate = !status.emergency_stop;
    if (!activate && !confirm("Clear the emergency stop?")) return;
    const res = await fetch("/api/emergency-stop/", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
      body: JSON.stringify({ active: activate }),
    });
    if (!res.ok) { alert("Action refused. Owner permission is required."); return; }
    pollStatus();
  });

  el("tfs").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    tf = b.dataset.tf;
    document.querySelectorAll("#tfs button").forEach((x) => x.classList.toggle("active", x === b));
    loadCandles();
  });

  const line = (color) => chart.addLineSeries({
    color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false,
    crosshairMarkerVisible: false,
  });
  const emaFast = line("#22d3ee");
  const emaSlow = line("#f5c542");
  const bbUp = line("#6b7fa3");
  const bbLow = line("#6b7fa3");
  let overlayData = null;
  let srLines = [];

  function applyOverlays() {
    const d = overlayData || { ema_20: [], ema_50: [], bb_upper: [], bb_lower: [], zones: [] };
    const ema = el("ov-ema").checked, bb = el("ov-bb").checked, sr = el("ov-sr").checked;
    emaFast.setData(ema ? d.ema_20 : []);
    emaSlow.setData(ema ? d.ema_50 : []);
    bbUp.setData(bb ? d.bb_upper : []);
    bbLow.setData(bb ? d.bb_lower : []);
    srLines.forEach((l) => series.removePriceLine(l));
    srLines = [];
    if (sr) {
      d.zones.forEach((z) => {
        srLines.push(series.createPriceLine({
          price: z.price, color: z.kind === "support" ? "#19c37d" : "#e5484d",
          lineWidth: 1, lineStyle: 2, axisLabelVisible: true,
          title: (z.kind === "support" ? "S" : "R") + z.touches,
        }));
      });
    }
  }



  async function loadMtf() {
    const list = el("mtf-list");
    let r;
    try {
      const res = await fetch(`/api/intelligence/mtf/?symbol=${SYMBOL}`);
      r = await res.json();
    } catch (err) {
      list.replaceChildren();
      el("mtf-note").textContent = "Multi-timeframe service unreachable.";
      return;
    }
    list.replaceChildren();
    const a = r.alignment;
    el("mtf-align").textContent = `${a.label.replace(/_/g, " ")} (${a.bullish} up, ${a.bearish} down of ${a.available})`;
    ["M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1"].forEach((t) => {
      const s = r.per_timeframe[t];
      const su = r.suitability[t];
      const li = document.createElement("li");
      const name = document.createElement("span");
      name.textContent = t;
      const right = document.createElement("em");
      if (!s.available) {
        right.className = "muted";
        right.textContent = "not enough data";
      } else {
        right.className = s.bias === "bullish" ? "st-operational"
          : s.bias === "bearish" ? "st-disconnected" : "muted";
        const cost = su.cost_ratio === null ? su.rating : `${su.rating} (${su.cost_ratio})`;
        right.textContent = `${s.bias}  ADX ${s.adx === null ? "n/a" : s.adx.toFixed(0)}  cost ${cost}`;
      }
      li.append(name, right);
      list.appendChild(li);
    });
    r.conflicts.forEach((c) => {
      const li = document.createElement("li");
      li.className = "st-degraded";
      li.textContent = c;
      list.appendChild(li);
    });
    el("mtf-note").textContent = r.spread_used === null
      ? "No tick data yet, so suitability is unknown. Run collect_ticks."
      : `Average spread used: ${(r.spread_used * 10000).toFixed(1)} pips.`;
  }
  loadMtf();
  setInterval(loadMtf, 60000);






  async function loadOverlays() {
    try {
      const res = await fetch(`/api/intelligence/overlays/?symbol=${SYMBOL}&timeframe=${tf}&limit=1000`);
      overlayData = res.ok ? await res.json() : null;
    } catch (err) {
      overlayData = null;
    }
    applyOverlays();
  }
  ["ov-ema", "ov-bb", "ov-sr"].forEach((id) => el(id).addEventListener("change", applyOverlays));
  el("tfs").addEventListener("click", loadOverlays);
  setInterval(loadOverlays, 60000);
  loadOverlays();

  const fcMid = chart.addLineSeries({ color: "#22d3ee", lineWidth: 2, lineStyle: 2,
    priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
  const fcLo = line("#3b82f6");
  const fcHi = line("#3b82f6");
  let fcData = null;

  function applyForecast() {
    const on = el("ov-fc").checked && fcData && fcData.available;
    const pts = on ? fcData.points : [];
    fcMid.setData(pts.map((p) => ({ time: p.time, value: p.close })));
    fcLo.setData(pts.map((p) => ({ time: p.time, value: p.lo })));
    fcHi.setData(pts.map((p) => ({ time: p.time, value: p.hi })));
    el("fc-note").textContent = !fcData ? ""
      : fcData.available
        ? `Forecast (${fcData.mode}, model ${fcData.model}): dashed line is the median close, blue lines the 80% interval. A probability range, not a price target.`
        : "No current forecast for this timeframe: " + fcData.reason;
  }

  async function loadForecast() {
    try {
      const res = await fetch(`/api/forecasts/ohlc/overlay/?symbol=${SYMBOL}&timeframe=${tf}`);
      fcData = res.ok ? await res.json() : null;
    } catch (err) {
      fcData = null;
    }
    applyForecast();
  }
  el("ov-fc").addEventListener("change", applyForecast);
  el("tfs").addEventListener("click", loadForecast);
  setInterval(loadForecast, 60000);
  loadForecast();

  const TA_ROWS = [
    ["RSI 14", (r) => r.indicators.rsi_14, (r) => r.observations.rsi_zone],
    ["MACD hist", (r) => r.indicators.macd_hist, (r) => r.observations.macd_state],
    ["EMA 20", (r) => r.indicators.ema_20, (r) => r.observations.ema_trend],
    ["EMA 50", (r) => r.indicators.ema_50, () => null],
    ["Bollinger", (r) => r.indicators.bb_mid, (r) => r.observations.bollinger_position],
    ["ATR 14", (r) => r.indicators.atr_14, () => null],
    ["ADX 14", (r) => r.indicators.adx_14, (r) => r.observations.trend_strength],
    ["Stoch %K", (r) => r.indicators.stoch_k, (r) => r.observations.stochastic_zone],
  ];

  async function loadIndicators() {
    const list = el("ta-list");
    el("ta-tf").textContent = tf;
    let r;
    try {
      const res = await fetch(`/api/intelligence/indicators/?symbol=${SYMBOL}&timeframe=${tf}`);
      r = await res.json();
    } catch (err) {
      list.replaceChildren();
      el("ta-note").textContent = "Indicator service unreachable.";
      return;
    }
    list.replaceChildren();
    if (r.error) { el("ta-note").textContent = r.error; return; }
    TA_ROWS.forEach(([label, val, obs]) => {
      const li = document.createElement("li");
      const name = document.createElement("span");
      name.textContent = label;
      const right = document.createElement("em");
      right.className = "muted";
      const v = val(r);
      const o = obs(r);
      right.textContent = (v === null || v === undefined ? "n/a" : v.toFixed(5)) + (o ? "  " + o : "");
      li.append(name, right);
      list.appendChild(li);
    });


    const s = r.structure;
    const zoneText = (z) => (z ? `${z.price.toFixed(5)} (${z.touches} touches)` : "none found");
    const extra = [
      ["Momentum (ROC 10)", `${s.momentum.roc_10.toFixed(3)}%  ${s.momentum.state}`],
      ["Breakout", s.breakout.direction
        ? `${s.breakout.direction} through ${s.breakout.level.toFixed(5)}` : "none"],
      ["Support", zoneText(s.nearest_support)],
      ["Resistance", zoneText(s.nearest_resistance)],
      ["Fib 61.8%", s.fibonacci
        ? `${s.fibonacci.direction} leg, ${s.fibonacci.levels["0.618"].toFixed(5)}` : "no swing leg"],
      ["Patterns", s.patterns.length
        ? s.patterns.map((p) => `${p.pattern} (${p.candles_ago})`).join(", ") : "none"],
      ["Structure", s.market_structure.state],
      ["Swing sequence", s.market_structure.sequence],
      ["Last event", s.market_structure.events.length
        ? (() => { const e = s.market_structure.events[s.market_structure.events.length - 1];
            return `${e.type.toUpperCase()} ${e.direction} (${e.candles_ago} ago)`; })()
        : "none"],
      ["Consolidation", s.market_structure.consolidation.active === null ? "n/a"
        : s.market_structure.consolidation.active ? "yes" : "no"],
    
      ["Equal levels", (() => {
        const q = s.liquidity.equal_levels || [];
        const open = q.filter((x) => !x.swept);
        return `${q.length} found, ${open.length} untouched`; })()],
      ["Latest sweep", (() => {
        const q = s.liquidity.sweeps || [];
        if (!q.length) return "none in last 10";
        const x = q[q.length - 1];
        return `${x.side.replace("_", "-")} at ${x.level.toFixed(5)} (${x.candles_ago} ago), hypothesis`; })()],
      ["Fair value gaps", (() => {
        const q = s.liquidity.fair_value_gaps || [];
        return q.length ? q.map((g) => `${g.kind[0].toUpperCase()} ${g.low.toFixed(5)}-${g.high.toFixed(5)} ${g.status}`).join(", ") : "none open"; })()],
      ["Displacement", (() => {
        const q = s.liquidity.displacements || [];
        return q.length ? q.map((d) => `${d.direction} ${d.body_atr}xATR (${d.candles_ago})`).join(", ") : "none in last 50"; })()],
      ["Order blocks", (() => {
        const q = s.liquidity.order_blocks || [];
        return q.length ? q.map((b) => `${b.kind[0].toUpperCase()} ${b.low.toFixed(5)}-${b.high.toFixed(5)}`).join(", ") : "none unmitigated"; })()],
      ];
    extra.forEach(([label, text]) => {
      const li = document.createElement("li");
      const name = document.createElement("span");
      name.textContent = label;
      const right = document.createElement("em");
      right.className = "muted";
      right.textContent = text;
      li.append(name, right);
      list.appendChild(li);
    });


    const markers = s.market_structure.events.map((e) => ({
      time: e.time,
      position: e.direction === "up" ? "belowBar" : "aboveBar",
      color: e.type === "choch" ? "#f5c542" : e.direction === "up" ? "#19c37d" : "#e5484d",
      shape: e.direction === "up" ? "arrowUp" : "arrowDown",
      text: e.type === "choch" ? "CHoCH" : "BOS",
    })).sort((a, b) => a.time - b.time);
    series.setMarkers(markers);



    const age = Math.round((Date.now() / 1000 - r.last_candle_time) / 60);
    el("ta-note").textContent = `${r.candles_used} candles, last completed candle opened ${age} min ago.`;
  }
  el("tfs").addEventListener("click", loadIndicators);
  loadIndicators();
  setInterval(loadIndicators, 30000);




  async function loadEconomic() {
    const list = el("eco-list");
    let r;
    try {
      const res = await fetch(`/api/intelligence/economic/?symbol=${SYMBOL}`);
      r = await res.json();
    } catch (err) {
      list.replaceChildren();
      setPill("eco-pill", "unreachable", "bad");
      return;
    }
    const cls = { blocked: "bad", caution: "warn", clear: "ok", unknown: "info" };
    setPill("eco-pill", r.risk, cls[r.risk] || "info");
    list.replaceChildren();
    const addRow = (left, right, css) => {
      const li = document.createElement("li");
      const a = document.createElement("span");
      a.textContent = left;
      const b = document.createElement("em");
      b.className = css || "muted";
      b.textContent = right;
      li.append(a, b);
      list.appendChild(li);
    };
    r.active.forEach((a) => addRow(
      `${a.currency} ${a.title}`,
      `${a.impact}, ${a.phase === "before" ? "in " + a.minutes_to_event + " min" : "released"}`,
      "st-disconnected"));
    if (r.next_high) {
      const t = new Date(r.next_high.scheduled_at);
      addRow("Next high impact", `${r.next_high.currency} ${r.next_high.title}, ${t.toLocaleString()}`);
    }
    r.upcoming.slice(0, 5).forEach((e) => addRow(
      `${e.currency} ${e.title}`, `${e.impact}, ${new Date(e.scheduled_at).toLocaleString()}`));
    if (!r.upcoming.length && !r.active.length) addRow("No events in the next 7 days", "");
    el("eco-note").textContent = r.calendar_status === "ok"
      ? `Calendar covers events until ${new Date(r.covered_until).toLocaleString()}.`
      : r.calendar_status === "stale"
        ? "Calendar coverage ends within 24 hours. Import newer events."
        : "No imported calendar data. Risk is unknown, not clear.";
  }
  loadEconomic();
  setInterval(loadEconomic, 30000);


  async function loadScanner() {
    const list = el("scan-list");
    const only = el("scan-only").checked ? "&status=candidate" : "";
    let r;
    try {
      const res = await fetch(`/api/intelligence/scanner/?symbol=${SYMBOL}${only}`);
      r = await res.json();
    } catch (err) {
      list.replaceChildren();
      el("scan-note").textContent = "Scanner service unreachable.";
      return;
    }
    list.replaceChildren();
    const m = r.market;
    el("scan-market").textContent = m.closed ? "market closed" : (m.open_sessions.join(" / ") || "quiet");
    if (!r.results.length) {
      const li = document.createElement("li");
      li.textContent = "No results for this filter.";
      list.appendChild(li);
    }
    r.results.forEach((row) => {
      const li = document.createElement("li");
      const name = document.createElement("span");
      name.textContent = `${row.timeframe} ${row.direction || "-"} (${row.style_hint || "n/a"})`;
      const right = document.createElement("em");
      right.className = row.status === "candidate" ? "st-operational"
        : row.status === "rejected" ? "st-disconnected" : "muted";
      right.textContent = row.score === null ? row.status.replace("_", " ")
        : `${row.status} ${row.score} ${row.quality}`;
      li.title = row.components.map((c) => `${c.name}: ${c.points}/${c.max} (${c.detail})`).join("\n");
      li.append(name, right);
      list.appendChild(li);
      if (row.status === "rejected") {
        const why = document.createElement("li");
        why.className = "muted";
        why.textContent = row.reasons.join(" ");
        list.appendChild(why);
      }
    });
    el("scan-note").textContent = `Event risk: ${r.economic_risk}. Alignment: ${r.alignment.label.replace(/_/g, " ")}. Hover a row for its score breakdown.`;
  }
  el("scan-only").addEventListener("change", loadScanner);
  loadScanner();
  setInterval(loadScanner, 60000);


  async function loadAI() {
    let s, d;
    try {
      [s, d] = await Promise.all([
        fetch("/api/ai/state/").then((r) => r.json()),
        fetch("/api/ai/decisions/").then((r) => r.json()),
      ]);
    } catch (err) {
      setPill("ai-pill", "unreachable", "bad");
      return;
    }
    const cls = s.state === "ERROR" || s.state === "EMERGENCY_STOP" ? "bad"
      : ["INITIALIZING", "CONNECTING"].includes(s.state) ? "warn"
      : ["MONITORING", "IDLE"].includes(s.state) ? "ok" : "info";
    setPill("ai-pill", s.brain_running ? s.state.replace(/_/g, " ") : "brain not running",
      s.brain_running ? cls : "warn");
    el("ai-detail").textContent = s.brain_running ? s.detail
      : `Last known state: ${s.state}. Start it with: python manage.py run_brain`;
    const list = el("ai-list");
    list.replaceChildren();
    if (!d.length) {
      const li = document.createElement("li");
      li.textContent = "No decisions recorded yet.";
      list.appendChild(li);
    }
    d.slice(0, 6).forEach((x) => {
      const li = document.createElement("li");
      const left = document.createElement("span");
      left.textContent = `${new Date(x.created_at).toLocaleTimeString()} ${x.timeframe}`;
      const right = document.createElement("em");
      right.className = x.action === "BUY" ? "st-operational"
        : x.action === "SELL" ? "st-disconnected" : "muted";
      right.textContent = `${x.action}${x.strategy ? " " + x.strategy.replace("_", " ") : ""}`;
      li.title = x.explanation;
      li.append(left, right);
      list.appendChild(li);
    });
    el("ai-note").textContent = d.length
      ? d[0].explanation + (d[0].edge_validated ? "" : " (no validated model evidence)")
      : "Proposals are recommendations only until the risk engine exists.";
  }
  loadAI();
  setInterval(loadAI, 5000);



  loadCandles();
  connectWs();
  pollStatus();
  setInterval(pollStatus, 5000);
})();
  const ticketMsg = (text, bad) => {
    el("ticket-msg").textContent = text;
    el("ticket-msg").className = "note " + (bad ? "st-disconnected" : "st-operational");
  };

  async function post(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
      body: JSON.stringify(body || {}),
    });
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok, data };
  }

  async function placeOrder(side) {
    const buttons = [el("btn-buy"), el("btn-sell")];
    buttons.forEach((b) => (b.disabled = true));
    const { ok, data } = await post("/api/paper/order/", {
      symbol: SYMBOL, side,
      volume: el("t-vol").value,
      stop_loss: el("t-sl").value || null,
      take_profit: el("t-tp").value || null,
    });
    buttons.forEach((b) => (b.disabled = false));
    if (ok) ticketMsg(`Paper ${side} filled at ${data.position.open_price}.`, false);
    else ticketMsg(data.error || data.detail || "Order refused.", true);
    refreshPositions();
  }
  el("btn-buy").addEventListener("click", () => placeOrder("buy"));
  el("btn-sell").addEventListener("click", () => placeOrder("sell"));

  const ORIGIN_LABEL = { sintra_automated: "SINTRA auto", owner_approved: "Owner-approved",
    manual: "Manual", external: "External" };

  function pnlNode(value) {
    const em = document.createElement("em");
    if (value === null || value === undefined) {
      em.className = "muted"; em.textContent = "-";
    } else {
      em.className = value >= 0 ? "st-operational" : "st-disconnected";
      em.textContent = value.toFixed(2);
    }
    return em;
  }

  function renderPositions(data) {
    const openList = el("open-positions");
    const closedList = el("closed-positions");
    openList.replaceChildren();
    closedList.replaceChildren();

    if (!data.open.length) {
      const li = document.createElement("li");
      li.textContent = "No open paper positions.";
      openList.appendChild(li);
    }
    data.open.forEach((p) => {
      const li = document.createElement("li");
      const left = document.createElement("span");
      left.textContent = `${p.side.toUpperCase()} ${p.volume} @ ${p.open_price} [${ORIGIN_LABEL[p.origin] || p.origin}]`;
      left.title = `SL ${p.stop_loss || "none"} / TP ${p.take_profit || "none"}`;
      const right = document.createElement("span");
      right.className = "right";
      const btn = document.createElement("button");
      btn.className = "close-btn";
      btn.textContent = "Close";
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        const { ok, data: d } = await post(`/api/paper/positions/${p.id}/close/`);
        if (!ok) ticketMsg(d.error || d.detail || "Close refused.", true);
        else ticketMsg(`Closed, P&L ${d.position.pnl.toFixed(2)}.`, d.position.pnl < 0);
        refreshPositions();
      });
      right.append(data.prices_live ? pnlNode(p.pnl) : pnlNode(null), btn);
      li.append(left, right);
      openList.appendChild(li);
    });

    if (!data.closed.length) {
      const li = document.createElement("li");
      li.textContent = "No closed trades yet.";
      closedList.appendChild(li);
    }
    data.closed.forEach((p) => {
      const li = document.createElement("li");
      const left = document.createElement("span");
      left.textContent = `${p.side.toUpperCase()} ${p.volume} ${p.open_price} to ${p.close_price}`;
      li.append(left, pnlNode(p.pnl));
      closedList.appendChild(li);
    });
  }

  async function refreshPositions() {
    try {
      const res = await fetch("/api/positions/");
      if (res.ok) renderPositions(await res.json());
    } catch (err) { /* transient network error; next poll retries */ }
  }
  refreshPositions();
  setInterval(refreshPositions, 3000);