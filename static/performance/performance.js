(() => {
  const root = document.getElementById("perf");
  const mk = (tag, text, cls) => {
    const e = document.createElement(tag);
    if (text !== undefined) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  };
  const pct = (v) => (v === null || v === undefined ? "n/a" : (v * 100).toFixed(1) + "%");
  const ci = (c) => (c && c[0] !== null && c[0] !== undefined ? `${pct(c[0])} to ${pct(c[1])}` : "n/a");
  const num = (v, d = 2) => (v === null || v === undefined ? "n/a" : Number(v).toFixed(d));
  const words = (s) => String(s).replace(/_/g, " ");
  const VERDICT_CLASS = { positive_edge: "st-operational", negative_edge: "st-disconnected" };
  const CATEGORY = {
    not_sent: "Proposals never sent (execution off)",
    risk_rejected: "Rejected by the risk engine",
    owner_rejected: "Rejected by the owner",
    owner_expired: "Expired waiting for the owner",
    rate_limited: "Skipped by the hourly cap",
    cancelled: "Cancelled by emergency stop",
    execution_failed: "Approved but the order failed",
    held: "Held back (HOLD with a direction)",
  };
  const note = (t) => mk("div", t, "note");

  function cell(v) {
    const td = mk("td");
    if (v && typeof v === "object") {
      td.textContent = v.text;
      if (v.cls) td.className = v.cls;
    } else {
      td.textContent = String(v);
    }
    return td;
  }

  function tableOf(headers, rows) {
    const wrap = mk("div");
    wrap.style.overflowX = "auto";
    const t = mk("table", undefined, "tbl");
    const hr = mk("tr");
    headers.forEach((h) => hr.appendChild(mk("th", h)));
    t.appendChild(hr);
    if (!rows.length) {
      const tr = mk("tr");
      const td = mk("td", "Nothing recorded yet.");
      td.colSpan = headers.length;
      tr.appendChild(td);
      t.appendChild(tr);
    }
    rows.forEach((r) => {
      const tr = mk("tr");
      r.forEach((v) => tr.appendChild(cell(v)));
      t.appendChild(tr);
    });
    wrap.appendChild(t);
    return wrap;
  }

  function panel(title, ...children) {
    const p = mk("section", undefined, "panel");
    const head = mk("div", undefined, "panel-head");
    head.appendChild(mk("strong", title));
    p.appendChild(head);
    children.forEach((c) => p.appendChild(c));
    return p;
  }

  const TRADE_HEAD = ["Group", "Trades", "Win rate (95% CI)", "Net USD", "Expectancy USD",
    "Expectancy R", "Profit factor", "Max drawdown USD", "Verdict"];

  function tradeRows(groups) {
    return Object.entries(groups).map(([k, s]) => {
      const has = s.trades > 0;
      return [words(k), s.trades,
        has ? `${pct(s.win_rate)} (${ci(s.win_rate_ci)})` : "n/a",
        has ? num(s.net_pnl) : "n/a", has ? num(s.expectancy_usd, 3) : "n/a",
        num(s.expectancy_r, 3), num(s.profit_factor), has ? num(s.max_drawdown_usd) : "n/a",
        { text: words(s.verdict) + (s.edge ? ` (${s.edge.mean} ${s.edge.unit})` : ""),
          cls: VERDICT_CLASS[s.verdict] || "muted" }];
    });
  }

  function cfRows(by) {
    return Object.entries(by).map(([k, c]) => [
      CATEGORY[k] || words(k), c.resolved, c.void === undefined ? "-" : c.void,
      c.resolved ? `${num(c.mean_r, 3)}${c.mean_r_ci ? ` (${num(c.mean_r_ci[0])} to ${num(c.mean_r_ci[1])})` : ""}` : "n/a",
      c.resolved ? pct(c.target_share) : "n/a", c.resolved ? pct(c.stop_share) : "n/a",
      c.resolved ? pct(c.timeout_share) : "n/a", { text: words(c.verdict), cls: "muted" }]);
  }
  const CF_HEAD = ["Group", "Resolved", "Void", "Mean R (95% CI)", "Hit target", "Hit stop", "Timed out", "Verdict"];

  function renderReport(d) {
    root.replaceChildren();
    if (!d.available) {
      root.appendChild(panel("Performance", note(d.message),
        note(`Waiting to be evaluated: ${d.pending_work.closed} closed trades, `
          + `${d.pending_work.forecasts + d.pending_work.vol_forecasts} evaluated forecasts, `
          + `${d.pending_work.cf_ready} rejected setups ready.`)));
      return;
    }
    const r = d.report, ev = r.evidence;

    const status = mk("ul", undefined, "list");
    const add = (ul, a, b, cls) => {
      const li = mk("li");
      li.append(mk("span", a), mk("em", String(b), cls || "muted"));
      ul.appendChild(li);
    };
    add(status, "Report generated", `${Math.round(d.age_seconds / 60)} min ago`
      + (d.refresh_due ? " (new results are waiting)" : ""), d.refresh_due ? "st-degraded" : "muted");
    add(status, "Closed paper trades", `${ev.closed_trades} (${ev.brain_trades} brain, ${ev.manual_trades} manual)`);
    add(status, "Rejected or unsent setups", `${ev.counterfactual_resolved} resolved, ${ev.counterfactual_void} void`);
    add(status, "Forecasts evaluated", `${ev.direction_forecasts_evaluated} direction, ${ev.volatility_forecasts_evaluated} volatility`);
    root.appendChild(panel("Evidence", status));

    const fl = mk("ul", undefined, "list");
    if (!r.findings.length) fl.appendChild(mk("li", "No findings yet."));
    r.findings.forEach((f) => {
      const li = mk("li");
      li.appendChild(mk("span", `${f.severity.toUpperCase()}: ${f.message}`,
        f.severity === "warning" ? "st-degraded" : "muted"));
      fl.appendChild(li);
    });
    root.appendChild(panel("Findings (recommendations only)", fl));

    const t = r.trades;
    root.appendChild(panel("Paper trades: overall",
      tableOf(TRADE_HEAD, tradeRows({ overall: t.overall }))));
    root.appendChild(panel("By strategy", tableOf(TRADE_HEAD, tradeRows(t.by_strategy))));
    root.appendChild(panel("By market regime", tableOf(TRADE_HEAD, tradeRows(t.by_regime))));
    root.appendChild(panel("By timeframe", tableOf(TRADE_HEAD, tradeRows(t.by_timeframe))));
    root.appendChild(panel("By trade origin", tableOf(TRADE_HEAD, tradeRows(t.by_origin))));
    root.appendChild(panel("By exit reason", tableOf(TRADE_HEAD, tradeRows(t.by_exit))));

    const q = r.execution_quality;
    const eq = mk("ul", undefined, "list");
    add(eq, "Brain trades", q.brain_trades);
    if (q.brain_trades) {
      add(eq, "Mean slippage", q.slippage_trades ? `${q.mean_slippage_pips} pips over ${q.slippage_trades} trades (max ${q.max_slippage_pips}, adverse ${pct(q.adverse_share)})` : "n/a");
      add(eq, "Estimated spread cost", q.spread_cost_trades ? `${q.total_spread_cost} USD total, ${q.mean_spread_cost} per trade` : "n/a");
      add(eq, "Exit mix", Object.entries(q.exit_mix).map(([k, v]) => `${words(k)} ${v}`).join(", "));
      add(eq, "Share ended at stop-loss", pct(q.stop_share));
      add(eq, "Mean duration", `${q.mean_duration_min} min`);
    }
    root.appendChild(panel("Execution quality", eq));

    const c = r.counterfactual;
    root.appendChild(panel("Rejected and unsent opportunities (hypothetical)",
      tableOf(CF_HEAD, cfRows(c.by_category)),
      note("Never executed, so these are simulations, not results.")));
    root.appendChild(panel("Unsent proposals by strategy", tableOf(CF_HEAD, cfRows(c.not_sent_by_strategy))));
    root.appendChild(panel("Unsent proposals by regime", tableOf(CF_HEAD, cfRows(c.not_sent_by_regime))));

    const dm = r.models.direction;
    root.appendChild(panel("Direction models, live",
      tableOf(["Model", "Stage", "Evaluated", "Live accuracy (95% CI)", "Momentum baseline", "Walk-forward accuracy"],
        dm.map((m) => [m.model, m.stage, m.evaluated,
          m.overall ? `${pct(m.overall.accuracy)} (${ci(m.overall.ci)})` : "n/a",
          m.overall ? pct(m.overall.baseline_accuracy) : "n/a", pct(m.walk_forward_accuracy)])),
      tableOf(["Model", "Regime", "Forecasts", "Accuracy (95% CI)", "Baseline"],
        dm.flatMap((m) => Object.entries(m.regimes).map(([k, g]) => [m.model, k, g.n,
          g.note ? g.note : `${pct(g.accuracy)} (${ci(g.ci)})`, g.note ? "-" : pct(g.baseline_accuracy)])))));
    const vm = r.models.volatility;
    root.appendChild(panel("Volatility models, live",
      tableOf(["Model", "Stage", "Evaluated", "80% interval hit rate (95% CI)", "Skill vs baseline"],
        vm.map((m) => [m.model, m.stage, m.evaluated,
          m.overall ? `${pct(m.overall.coverage)} (${ci(m.overall.coverage_ci)})` : "n/a",
          m.overall ? pct(m.overall.skill) : "n/a"])),
      tableOf(["Model", "Regime", "Forecasts", "Hit rate (95% CI)", "Skill"],
        vm.flatMap((m) => Object.entries(m.regimes).map(([k, g]) => [m.model, k, g.n,
          g.note ? g.note : `${pct(g.coverage)} (${ci(g.coverage_ci)})`, g.note ? "-" : pct(g.skill)])))));

    const nl = mk("ul", undefined, "list");
    r.notes.forEach((n) => nl.appendChild(mk("li", n)));
    root.appendChild(panel("How to read this", nl));
  }

  const REC = {
    propose_replacement: "Propose replacement (owner decides)",
    blocked_validation: "Better, but fails validation",
    keep_incumbent: "Keep incumbent",
    insufficient_data: "Not enough fresh data",
  };

  function retrainPanel(runs) {
    const rows = runs.map((r) => [
      new Date(r.created_at).toLocaleString(), r.incumbent,
      r.challenger || "-", r.status, r.fresh_rows == null ? "-" : r.fresh_rows,
      r.verdict
        ? { text: words(r.verdict) + (r.paired ? ` (${r.paired.mean_diff}, CI ${r.paired.ci[0]} to ${r.paired.ci[1]})` : ""),
            cls: r.verdict === "challenger_better" ? "st-operational"
              : r.verdict === "challenger_worse" ? "st-disconnected" : "muted" }
        : "-",
      r.status === "failed"
        ? { text: "failed: " + r.detail, cls: "st-disconnected" }
        : (REC[r.recommendation] || r.recommendation),
      r.failed_checks.length ? r.failed_checks.join(", ") : "none"]);
    return panel("Retraining runs (challengers are proposals only)",
      tableOf(["Time", "Incumbent", "Challenger", "Status", "Fresh rows", "Paired result",
        "Recommendation", "Failing validation checks"], rows),
      note("A challenger is registered as experimental and never replaces anything on its own. "
        + "Promotion needs validation and the owner's explicit promote command."));
  }

  function render(d, runs) {
    renderReport(d);
    root.appendChild(retrainPanel(runs));
  }

    async function load() {
    try {
      const [res, rr] = await Promise.all([
        fetch("/api/performance/report/"), fetch("/api/performance/retrain/")]);
      if (!res.ok) throw new Error(res.status);
      render(await res.json(), rr.ok ? await rr.json() : []);
    } catch (err) {
      root.replaceChildren(note("Performance service unreachable."));
    }
  }
  load();
  setInterval(load, 30000);
})();