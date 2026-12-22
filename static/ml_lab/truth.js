(() => {
  const root = document.getElementById("truth");
  const mk = (tag, text, cls) => {
    const e = document.createElement(tag);
    if (text !== undefined) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  };
  const pct = (v) => (v === null || v === undefined ? "n/a" : (v * 100).toFixed(1) + "%");
  const ci = (c) => (c && c[0] !== null ? `${pct(c[0])} to ${pct(c[1])}` : "n/a");
  const DIR = { "-1": "down", "0": "flat", "1": "up" };

  function row(ul, left, right, cls) {
    const li = mk("li");
    li.append(mk("span", left), mk("em", right, cls || "muted"));
    ul.appendChild(li);
  }

  function modelPanel(m) {
    const p = mk("section", undefined, "panel");
    const head = mk("div", undefined, "panel-head");
    head.append(mk("strong", m.model), mk("span", m.stage, "pill info"),
      mk("span", `${m.by_mode.production} production / ${m.by_mode.research} research`, "muted"));
    p.appendChild(head);
    const ul = mk("ul", undefined, "list");
    row(ul, "Forecasts", `${m.forecasts} (${m.evaluated} evaluated, ${m.pending} pending, ${m.void} void)`);
    if (m.model_metrics) {
      const mm = m.model_metrics;
      row(ul, "Model accuracy", `${pct(mm.accuracy)}  95% CI ${ci(mm.accuracy_ci)}`);
      ["momentum_last", "always_flat"].forEach((b) => {
        row(ul, `Baseline: ${b}`, `${pct(m.baselines[b].accuracy)}  95% CI ${ci(m.baselines[b].accuracy_ci)}`);
      });
      row(ul, "Non-flat calls", `${mm.calls} calls, hit rate ${pct(mm.call_hit_rate)}`);
      row(ul, "Calibration", `Brier ${m.calibration.brier}, ECE ${m.calibration.ece}`);
      const v = m.verdict;
      row(ul, "Verdict", v.replace(/_/g, " "), v === "better_than_best_baseline" ? "ok"
        : v === "worse_than_best_baseline" ? "bad" : "muted");
      if (m.trading_net_1x && m.trading_net_1x.trades) {
        row(ul, "Net expectancy after 1x spread",
          `${m.trading_net_1x.expectancy_bp} bp over ${m.trading_net_1x.trades} calls`);
      }
    }
    if (!m.enough_evidence) {
      row(ul, "Evidence", `Need ${m.min_for_verdict} evaluated forecasts for a verdict; have ${m.evaluated}.`);
    }
    p.appendChild(ul);
    return p;
  }

  function recentPanel(rows) {
    const p = mk("section", undefined, "panel");
    p.appendChild(mk("div", undefined, "panel-head")).appendChild(mk("strong", "Recent forecasts"));
    const t = mk("table");
    const hr = mk("tr");
    ["Base candle (UTC)", "Model", "Mode", "Predicted", "Confidence", "Outcome"].forEach(
      (h) => hr.appendChild(mk("th", h)));
    t.appendChild(hr);
    rows.forEach((r) => {
      const tr = mk("tr");
      const when = new Date(r.base_time * 1000).toISOString().slice(0, 16).replace("T", " ");
      let outcome = r.status;
      let cls = "muted";
      if (r.status === "evaluated") {
        outcome = `${DIR[r.actual]} (${r.correct ? "correct" : "wrong"})`;
        cls = r.correct ? "ok" : "bad";
      } else if (r.status === "void") {
        outcome = "void: " + r.reason;
      }
      [when, r.model, r.mode, `${DIR[r.predicted]} over ${r.horizon}x${r.timeframe}`,
        r.confidence.toFixed(2)].forEach((v) => tr.appendChild(mk("td", v)));
      tr.appendChild(mk("td", outcome, cls));
      t.appendChild(tr);
    });
    const wrap = mk("div");
    wrap.style.overflowX = "auto";
    wrap.appendChild(t);
    p.appendChild(wrap);
    return p;
  }

  function volPanel(m) {
    const p = mk("section", undefined, "panel");
    const head = mk("div", undefined, "panel-head");
    head.append(mk("strong", m.model + " (range forecast)"), mk("span", m.stage, "pill info"),
      mk("span", `${m.by_mode.production} production / ${m.by_mode.research} research`, "muted"));
    p.appendChild(head);
    const ul = mk("ul", undefined, "list");
    row(ul, "Forecasts", `${m.forecasts} (${m.evaluated} evaluated, ${m.pending} pending, ${m.void} void)`);
    if (m.evaluated) {
      row(ul, "80% interval hit rate", `${pct(m.coverage_80)}  95% CI ${ci(m.coverage_ci)}  (nominal 80%)`);
      row(ul, "Mean pinball loss", `model ${m.mean_pinball_model}, hour-of-day baseline ${m.mean_pinball_baseline}`);
      row(ul, "Median abs error (ATR units)", `model ${m.mae_model}, baseline ${m.mae_baseline}`);
      row(ul, "Skill vs baseline", m.skill === null ? "n/a" : pct(m.skill));
      row(ul, "Verdict", m.verdict.replace(/_/g, " "),
        m.verdict === "better_than_baseline" ? "ok" : m.verdict === "worse_than_baseline" ? "bad" : "muted");
    }
    if (!m.enough_evidence) {
      row(ul, "Evidence", `Need ${m.min_for_verdict} evaluated forecasts for a verdict; have ${m.evaluated}.`);
    }
    p.appendChild(ul);
    return p;
  }

  function volRecent(rows) {
    const p = mk("section", undefined, "panel");
    p.appendChild(mk("div", undefined, "panel-head")).appendChild(mk("strong", "Recent range forecasts (ATR units)"));
    const t = mk("table");
    const hr = mk("tr");
    ["Base candle (UTC)", "Model", "Mode", "Forecast (10/50/90)", "Actual", "Outcome"].forEach(
      (h) => hr.appendChild(mk("th", h)));
    t.appendChild(hr);
    rows.forEach((r) => {
      const tr = mk("tr");
      const when = new Date(r.base_time * 1000).toISOString().slice(0, 16).replace("T", " ");
      let outcome = r.status;
      let cls = "muted";
      if (r.status === "evaluated") {
        outcome = r.inside ? "inside interval" : "outside interval";
        cls = r.inside ? "ok" : "bad";
      } else if (r.status === "void") {
        outcome = "void: " + r.reason;
      }
      [when, r.model, r.mode, `${r.q10} / ${r.q50} / ${r.q90} over ${r.horizon}x${r.timeframe}`,
        r.actual === null ? "-" : r.actual].forEach((v) => tr.appendChild(mk("td", String(v))));
      tr.appendChild(mk("td", outcome, cls));
      t.appendChild(tr);
    });
    const wrap = mk("div");
    wrap.style.overflowX = "auto";
    wrap.appendChild(t);
    p.appendChild(wrap);
    return p;
  }

  const SVGNS = "http://www.w3.org/2000/svg";
  const sv = (tag, attrs) => {
    const e = document.createElementNS(SVGNS, tag);
    Object.entries(attrs || {}).forEach(([k, v]) => e.setAttribute(k, v));
    return e;
  };
  const tbl = (headers, rows) => {
    const wrap = mk("div");
    wrap.style.overflowX = "auto";
    const t = mk("table");
    const hr = mk("tr");
    headers.forEach((h) => hr.appendChild(mk("th", h)));
    t.appendChild(hr);
    rows.forEach((r) => {
      const tr = mk("tr");
      r.forEach((v) => {
        const td = mk("td", typeof v === "object" ? v.text : String(v));
        if (typeof v === "object" && v.cls) td.className = v.cls;
        tr.appendChild(td);
      });
      t.appendChild(tr);
    });
    wrap.appendChild(t);
    return wrap;
  };
  const px = (v) => (v === null || v === undefined ? "-" : Number(v).toFixed(5));

  function ohlcPanel(m) {
    const p = mk("section", undefined, "panel");
    const head = mk("div", undefined, "panel-head");
    head.append(mk("strong", m.model + " (OHLC forecast)"), mk("span", m.stage, "pill info"),
      mk("span", `${m.by_mode.production} production / ${m.by_mode.research} research`, "muted"));
    p.appendChild(head);
    const ul = mk("ul", undefined, "list");
    row(ul, "Forecasts", `${m.forecasts} (${m.evaluated} horizon results evaluated, ${m.void} void, ${m.pending} pending)`);
    if (m.overall) {
      const o = m.overall;
      row(ul, "80% interval hit rate", `close ${pct(o.coverage.close)}, high ${pct(o.coverage.high)}, low ${pct(o.coverage.low)} (nominal 80%)`);
      row(ul, "Pinball skill vs hour-of-day baseline", o.skill === null ? "n/a" : pct(o.skill));
      row(ul, "Open price error (pips)", `model ${o.open_mae_pips}, base-close persistence ${o.open_persist_mae_pips}`);
      row(ul, "Verdict", o.verdict.replace(/_/g, " "),
        o.verdict === "better_than_baseline" ? "ok" : o.verdict === "worse_than_baseline" ? "bad" : "muted");
    }
    if (!m.enough_evidence) row(ul, "Evidence", `A verdict needs ${m.min_for_verdict} evaluated forecasts at every horizon.`);
    p.appendChild(ul);
    p.appendChild(tbl(["Horizon", "Evaluated", "Close hit", "High hit", "Low hit", "Skill", "Direction (95% CI)", "Close MAE pips"],
      m.by_horizon.map((r) => r.n ? [r.h, r.n, pct(r.coverage.close), pct(r.coverage.high), pct(r.coverage.low),
        r.skill === null ? "n/a" : pct(r.skill),
        r.direction.n ? `${pct(r.direction.accuracy)} (${ci(r.direction.ci)})` : "n/a", r.mae_pips]
        : [r.h, 0, "-", "-", "-", "-", "-", "-"])));
    if (m.overall) {
      p.appendChild(mk("div", "Close error distribution (actual minus predicted median, ATR units)", "note"));
      p.appendChild(tbl(["Error", "Count", "Share"],
        m.overall.error_distribution.map((b) => [b.bin, b.count, pct(b.share)])));
    }
    return p;
  }

  function fanChart(f) {
    const W = 640, Hh = 260, L = 64, R = 12, T = 12, B = 22, n = f.rows.length;
    const svg = sv("svg", { viewBox: `0 0 ${W} ${Hh}`, width: "100%" });
    const vals = [f.base_close];
    f.rows.forEach((r) => {
      vals.push(r.close_band[0], r.close_band[1], r.high_band[1], r.low_band[0]);
      if (r.actual) vals.push(r.actual.high, r.actual.low);
    });
    let lo = Math.min(...vals), hi = Math.max(...vals);
    const pad = (hi - lo) * 0.06 || 0.0005;
    lo -= pad; hi += pad;
    const x = (i) => L + ((W - L - R) * i) / n;
    const y = (v) => T + (Hh - T - B) * (1 - (v - lo) / (hi - lo));
    [lo, f.base_close, hi].forEach((v) => {
      svg.appendChild(sv("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), stroke: "#1b2a4a", "stroke-width": 1 }));
      const t = sv("text", { x: 4, y: y(v) + 4, fill: "#6b7fa3", "font-size": 11 });
      t.textContent = v.toFixed(5);
      svg.appendChild(t);
    });
    const up = f.rows.map((r, i) => `${x(i + 1)},${y(r.close_band[1])}`);
    const dn = f.rows.map((r, i) => `${x(i + 1)},${y(r.close_band[0])}`).reverse();
    svg.appendChild(sv("polygon", { points: `${x(0)},${y(f.base_close)} ${up.join(" ")} ${dn.join(" ")}`,
      fill: "rgba(34,211,238,0.15)", stroke: "none" }));
    svg.appendChild(sv("polyline", { points: `${x(0)},${y(f.base_close)} ` + f.rows.map((r, i) => `${x(i + 1)},${y(r.close)}`).join(" "),
      fill: "none", stroke: "#22d3ee", "stroke-width": 2, "stroke-dasharray": "5 4" }));
    f.rows.forEach((r, i) => {
      const cx = x(i + 1);
      svg.appendChild(sv("line", { x1: cx - 6, x2: cx + 6, y1: y(r.high), y2: y(r.high), stroke: "#6b7fa3", "stroke-width": 2 }));
      svg.appendChild(sv("line", { x1: cx - 6, x2: cx + 6, y1: y(r.low), y2: y(r.low), stroke: "#6b7fa3", "stroke-width": 2 }));
      if (r.actual) {
        svg.appendChild(sv("line", { x1: cx, x2: cx, y1: y(r.actual.high), y2: y(r.actual.low), stroke: "#cfdcf2", "stroke-width": 1 }));
        svg.appendChild(sv("circle", { cx, cy: y(r.actual.close), r: 4, fill: r.inside.close ? "#19c37d" : "#e5484d" }));
      }
      const t = sv("text", { x: cx - 3, y: Hh - 6, fill: "#6b7fa3", "font-size": 11 });
      t.textContent = r.h;
      svg.appendChild(t);
    });
    return svg;
  }

  function ohlcSection(list) {
    const p = mk("section", undefined, "panel");
    const head = mk("div", undefined, "panel-head");
    head.appendChild(mk("strong", "OHLC forecast vs live candles"));
    const sel = mk("select");
    list.forEach((f, i) => {
      const o = mk("option", `${new Date(f.base_time * 1000).toISOString().slice(0, 16).replace("T", " ")} UTC ${f.timeframe} ${f.mode} ${f.model}`);
      o.value = i;
      sel.appendChild(o);
    });
    head.appendChild(sel);
    p.appendChild(head);
    const body = mk("div", undefined, "detail");
    p.appendChild(body);
    function show(f) {
      body.replaceChildren();
      body.appendChild(fanChart(f));
      body.appendChild(mk("div",
        "Dashed line: predicted median close. Shaded: 80% interval for the close. Grey ticks: predicted high and low (median, adjusted to fit the candle body). Dots: actual close, green inside the interval, red outside. White lines: actual high to low.", "note"));
      body.appendChild(tbl(["H", "Pred open", "Pred high", "Pred low", "Pred close", "Close 80% interval", "Actual close", "Outcome"],
        f.rows.map((r) => [r.h, px(r.open), px(r.high), px(r.low) + (r.adjusted ? " *" : ""), px(r.close),
          `${px(r.close_band[0])} to ${px(r.close_band[1])}`, r.actual ? px(r.actual.close) : "-",
          r.status === "evaluated" ? { text: r.inside.close ? "inside" : "outside", cls: r.inside.close ? "ok" : "bad" }
            : r.status === "void" ? { text: "void: " + r.reason, cls: "muted" } : { text: "pending", cls: "muted" }])));
      body.appendChild(mk("div", "* the median high or low was adjusted to be consistent with the predicted body.", "note"));
    }
    sel.addEventListener("change", () => show(list[Number(sel.value)]));
    show(list[0]);
    return p;
  }

  async function load() {
    try {
      const get = (u) => fetch(u).then((x) => x.json());
      const [s, r, vs, vr, os, orc] = await Promise.all([
        get("/api/forecasts/summary/"), get("/api/forecasts/recent/"),
        get("/api/forecasts/volatility/summary/"), get("/api/forecasts/volatility/recent/"),
        get("/api/forecasts/ohlc/summary/"), get("/api/forecasts/ohlc/recent/"),
      ]);
      root.replaceChildren();
      if (!s.models.length && !vs.length && !os.length) {
        root.appendChild(mk("div", "No forecasts recorded yet. Run: python manage.py run_forecasts", "note"));
        return;
      }
      s.models.forEach((m) => root.appendChild(modelPanel(m)));
      if (s.models.length) root.appendChild(recentPanel(r));
      vs.forEach((m) => root.appendChild(volPanel(m)));
      if (vs.length) root.appendChild(volRecent(vr));
      os.forEach((m) => root.appendChild(ohlcPanel(m)));
      if (orc.length) root.appendChild(ohlcSection(orc));
      root.appendChild(mk("div", s.note, "note"));
    } catch (err) {
      root.replaceChildren(mk("div", "Forecast service unreachable.", "note"));
    }
  }

  load();
})();