(() => {
  const NS = "http://www.w3.org/2000/svg";
  const CX = 380, CY = 260, RX = 270, RY = 190;
  const DIR = { "-1": "down", "0": "flat", "1": "up" };
  const $ = (id) => document.getElementById(id);
  const csrf = () => (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || "";
  const mk = (tag, text, cls) => {
    const e = document.createElement(tag);
    if (text !== undefined) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  };
  const svg = (tag, attrs) => {
    const e = document.createElementNS(NS, tag);
    Object.entries(attrs || {}).forEach(([k, v]) => e.setAttribute(k, v));
    return e;
  };
  const getJSON = async (url) => {
    const r = await fetch(url);
    if (!r.ok) throw new Error(url + " " + r.status);
    return r.json();
  };

    const postJSON = async (url, body) => {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
      body: JSON.stringify(body || {}),
    });
    const data = await r.json().catch(() => ({}));
    return { ok: r.ok, data };
  };
  const ORIGIN = { sintra_automated: "SINTRA automated", owner_approved: "Owner-approved SINTRA",
    manual: "Owner manual", external: "External" };
  const fmt = (v) => (v === null || v === undefined ? "n/a" : Number(v).toFixed(2));
  const clock = (iso) => new Date(iso).toLocaleTimeString();
  const words = (s) => String(s).replace(/_/g, " ");
  const setPill = (id, text, cls, title) => {
    const e = $(id);
    e.textContent = text;
    e.className = "pill " + cls;
    e.title = title || "";
  };
  const row = (ul, left, right, cls, title) => {
    const li = mk("li");
    li.append(mk("span", left), mk("em", String(right), cls || "muted"));
    if (title) li.title = title;
    ul.appendChild(li);
    return li;
  };

  let overview = null, stateInfo = null, built = false, centerText = null;
  let lastSeen = null, selected = null;
  const nodes = {};

  /* ---------- brain visualisation ---------- */
  function buildBrain(engines) {
    const root = $("brain");
    root.replaceChildren();
    const edges = svg("g"), pulses = svg("g", { id: "pulses" }), layer = svg("g");
    root.append(edges, pulses, layer);
    engines.forEach((e, i) => {
      const a = ((-90 + (360 / engines.length) * i) * Math.PI) / 180;
      const x = CX + RX * Math.cos(a), y = CY + RY * Math.sin(a);
      const cos = Math.cos(a), sin = Math.sin(a);
      const line = svg("line", { x1: CX, y1: CY, x2: x, y2: y, class: "edge s-pending" });
      edges.appendChild(line);
      const g = svg("g", { class: "node s-pending" });
      const title = svg("title");
      const circle = svg("circle", { cx: x, cy: y, r: 22 });
      const label = svg("text", {
        x: x + cos * 38, y: y + sin * 38 + 4, class: "nlabel",
        "text-anchor": cos > 0.3 ? "start" : cos < -0.3 ? "end" : "middle",
      });
      label.textContent = e.short;
      g.append(title, circle, label);
      layer.appendChild(g);
      nodes[e.key] = { g, title, line, x, y };
    });
    const center = svg("g");
    center.appendChild(svg("circle", { cx: CX, cy: CY, r: 62, class: "core" }));
    const head = svg("text", { x: CX, y: CY - 22, "text-anchor": "middle", class: "clabel" });
    head.textContent = "CENTRAL AI";
    centerText = svg("text", { x: CX, y: CY - 4, "text-anchor": "middle", class: "cstate" });
    center.append(head, centerText);
    root.appendChild(center);
    built = true;
    if (stateInfo) setCenter(stateInfo);
  }

  function setCenter(s) {
    if (!centerText) return;
    centerText.replaceChildren();
    const ws = (s.brain_running ? s.state : "NOT RUNNING").replace(/_/g, " ").split(" ");
    const lines = [];
    let cur = "";
    ws.forEach((w) => {
      if ((cur + " " + w).trim().length > 13) {
        if (cur) lines.push(cur);
        cur = w;
      } else {
        cur = (cur + " " + w).trim();
      }
    });
    if (cur) lines.push(cur);
    lines.slice(0, 3).forEach((ln, i) => {
      const t = svg("tspan", { x: CX, dy: i === 0 ? 0 : 13 });
      t.textContent = ln;
      centerText.appendChild(t);
    });
    $("brain").setAttribute("class", "brain" + (s.brain_running ? "" : " offline"));
  }

  function applyEngines(list) {
    list.forEach((e) => {
      const n = nodes[e.key];
      if (!n) return;
      n.g.setAttribute("class", "node s-" + e.status);
      n.line.setAttribute("class", "edge s-" + e.status);
      n.title.textContent = `${e.label}: ${words(e.status)}. ${e.detail}` +
        (e.duration_ms !== null ? ` (${e.duration_ms} ms)` : "");
    });
  }

  function pulse(key, ok) {
    const n = nodes[key];
    const layer = $("pulses");
    if (!n || !layer) return;
    const dot = svg("circle", { r: 5, cx: n.x, cy: n.y, class: "dot" + (ok ? "" : " bad") });
    layer.appendChild(dot);
    const t0 = performance.now(), dur = 900;
    const step = (t) => {
      const k = Math.min(1, (t - t0) / dur);
      dot.setAttribute("cx", n.x + (CX - n.x) * k);
      dot.setAttribute("cy", n.y + (CY - n.y) * k);
      if (k < 1) requestAnimationFrame(step); else dot.remove();
    };
    requestAnimationFrame(step);
  }

  async function loadEngines() {
    let d;
    try { d = await getJSON("/api/ai/engines/"); }
    catch (err) { $("act-note").textContent = "Engine service unreachable."; return; }
    if (!built) buildBrain(d.engines);
    applyEngines(d.engines);
    if (lastSeen !== null) {
      d.recent.filter((e) => e.id > lastSeen).reverse()
        .forEach((e, i) => setTimeout(() => pulse(e.engine, e.ok), i * 180));
    }
    lastSeen = d.last_event_id;
    const ul = $("act-list");
    ul.replaceChildren();
    if (!d.recent.length) ul.appendChild(mk("li", "No engine activity recorded yet."));
    d.recent.slice(0, 14).forEach((e) => row(ul,
      `${clock(e.time)} ${e.engine.replace(/_/g, " ")}`,
      e.ok ? (e.duration_ms !== null ? e.duration_ms + " ms" : "ok") : "failed",
      e.ok ? "muted" : "st-disconnected", e.detail));
    $("act-note").textContent = "Hover a row for its detail.";
  }

  /* ---------- AI state ---------- */
  async function loadState() {
    let s;
    try { s = await getJSON("/api/ai/state/"); }
    catch (err) { setPill("ai-pill", "unreachable", "bad"); return; }
    stateInfo = s;
    setCenter(s);
    const cls = !s.brain_running ? "warn"
      : ["ERROR", "EMERGENCY_STOP"].includes(s.state) ? "bad"
      : ["INITIALIZING", "CONNECTING"].includes(s.state) ? "warn"
      : ["MONITORING", "IDLE"].includes(s.state) ? "ok" : "info";
    setPill("ai-pill", s.brain_running ? words(s.state) : "brain not running", cls);
    $("ai-detail").textContent = s.brain_running ? s.detail
      : `Last known state: ${words(s.state)}. Start it with: python manage.py run_brain`;
    const ul = $("state-list");
    ul.replaceChildren();
    s.all_states.forEach((name) => {
      const current = name === s.state;
      const pending = s.pending_states.includes(name);
      row(ul, words(name), current ? (s.brain_running ? "current" : "last known")
        : pending ? "not reachable yet" : "",
        current ? "st-operational" : "muted");
    });
    const tl = $("trans-list");
    tl.replaceChildren();
    if (!s.transitions.length) tl.appendChild(mk("li", "No transitions yet."));
    s.transitions.forEach((t) => row(tl, `${words(t.from)} to ${words(t.to)}`,
      clock(t.time), "muted", t.reason));
  }

  /* ---------- status bar ---------- */
  async function loadOverview() {
    let o;
    try { o = await getJSON("/api/ai/overview/"); }
    catch (err) { setPill("mode-pill", "Backend unreachable", "bad"); return; }
    overview = o;
    if (o.mode === "emergency_stop") setPill("mode-pill", "EMERGENCY STOP", "bad");
    else if (o.mode === "live_authorised") setPill("mode-pill", "LIVE AUTHORISED", "bad");
    else setPill("mode-pill", "Mode: paper only", "info");
    setPill("broker-pill", "Broker: none connected", "warn", o.broker.detail);
    const md = o.market_data;
    setPill("md-pill",
      md.state === "live" ? "Market data: live"
        : md.state === "stale" ? `Market data: stale (${Math.round(md.last_tick_age)}s)`
        : "Market data: no ticks",
      md.state === "live" ? "ok" : md.state === "stale" ? "bad" : "warn");
    setPill("session-pill", o.session.closed ? "Market closed (weekend)"
      : "Session: " + (o.session.open.join(" / ") || "quiet"), "info");

    const m = $("metrics");
    m.replaceChildren();
    const add = (label, value, title, dim) => {
      const s = mk("span", label, "metric" + (dim ? " dim" : ""));
      s.appendChild(mk("b", value));
      if (title) s.title = title;
      m.appendChild(s);
    };
    const why = o.account.reason;
    add("Balance", "n/a", why, true);
    add("Equity", "n/a", why, true);
    add("Free margin", "n/a", why, true);
    add("Used margin", "n/a", why, true);
    add("Daily P&L (paper)", fmt(o.paper.realized_today), "Paper trades closed today, UTC");
    add("Unrealised P&L (paper)", fmt(o.paper.unrealized), o.paper.unrealized_note);
    add("Open positions (paper)", String(o.paper.open_positions));
    add("Pending orders", "n/a", "Pending orders are not implemented", true);
    add("Pending approvals", "n/a", "The approval workflow arrives in Phase 5", true);
    add("Alerts", String(o.alerts.length), o.alerts.join("\n"));

    const al = $("alerts-list");
    al.replaceChildren();
    if (!o.alerts.length) al.appendChild(mk("li", "No alerts."));
    o.alerts.forEach((a) => al.appendChild(mk("li", a, "st-degraded")));

    const btn = $("estop");
    btn.disabled = o.role !== "owner";
    btn.classList.toggle("active", o.emergency_stop);
    $("estop-label").textContent = o.emergency_stop ? "Stop active - clear" : "Emergency stop";
  }

  $("estop").addEventListener("click", async () => {
    if (!overview) return;
    const activate = !overview.emergency_stop;
    if (!activate && !confirm("Clear the emergency stop?")) return;
    const res = await fetch("/api/emergency-stop/", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
      body: JSON.stringify({ active: activate }),
    });
    if (!res.ok) { alert("Action refused. Owner permission is required."); return; }

    async function loadExec() {
    let o;
    try { o = await getJSON("/api/exec/overview/"); }
    catch (err) { setPill("exec-pill", "unreachable", "bad"); return; }
    const s = o.settings;
    setPill("exec-pill", { off: "OFF", approval: "OWNER APPROVAL", auto_paper: "AUTO (PAPER)" }[s.mode],
      s.mode === "off" ? "warn" : s.mode === "auto_paper" ? "bad" : "info");
    const ul = $("exec-list");
    ul.replaceChildren();
    row(ul, "Mode", { off: "proposals are not sent to risk",
      approval: "risk check, then owner approval",
      auto_paper: "risk check, then automatic paper order" }[s.mode]);
    row(ul, "On emergency stop", s.emergency_policy === "close_all"
      ? "close all paper positions" : "hold, keep stop and target protection");
    row(ul, "Stop and target monitor",
      o.monitor.running ? o.monitor.detail : "not running (start run_monitor)",
      o.monitor.running && o.monitor.state === "operational" ? "st-operational" : "st-degraded");
    if (!o.positions.length) ul.appendChild(mk("li", "No open paper positions."));
    o.positions.forEach((p) => row(ul, `${p.side.toUpperCase()} ${p.volume} @ ${p.open_price}`,
      ORIGIN[p.origin] || p.origin, "muted", `Stop ${p.stop_loss || "none"} / target ${p.take_profit || "none"}`));
    $("exec-note").textContent = "Paper only. No live execution path exists.";

    const box = $("approvals");
    box.replaceChildren();
    if (!o.pending.length) box.appendChild(mk("div", "No requests waiting.", "note"));
    o.pending.forEach((r) => {
      const card = mk("div", undefined, "apv");
      card.appendChild(mk("strong", `${r.side.toUpperCase()} ${r.timeframe} ${r.strategy ? words(r.strategy) : ""}`));
      card.appendChild(mk("div", r.explanation, "note"));
      const p = r.preview;
      card.appendChild(mk("div",
        `Risk check at queue time: ${p.volume} lots, stop ${p.stop_loss}, target ${p.take_profit}, ` +
        `risk ${p.risk_money} USD. It is checked again when you approve and the order uses the new figures.`, "note"));
      card.appendChild(mk("div", `Expires ${new Date(r.expires_at).toLocaleTimeString()}`, "note"));
      const btns = mk("div", undefined, "btns");
      const make = (label, cls, approve) => {
        const b = mk("button", label, cls);
        b.disabled = o.role !== "owner";
        b.addEventListener("click", async () => {
          btns.querySelectorAll("button").forEach((x) => (x.disabled = true));
          const { ok, data } = await postJSON(`/api/exec/requests/${r.id}/decide/`, { approve });
          $("exec-note").textContent = ok ? `Request ${words(data.status)}: ${data.detail}`
            : (data.error || data.detail || "Refused.");
          loadExec(); loadEngines(); loadDecisions(); loadRisk();
        });
        return b;
      };
      btns.append(make("Approve", "go", true), make("Reject", "no", false));
      card.appendChild(btns);
      box.appendChild(card);
    });

    const tape = $("tape-list");
    tape.replaceChildren();
    if (!o.events.length) tape.appendChild(mk("li", "No execution activity yet."));
    o.events.slice(0, 14).forEach((e) => row(tape, `${clock(e.time)} ${words(e.kind)}`, e.decision_id || "",
      /fail|rejected|cancel|expired/.test(e.kind) ? "st-disconnected"
        : ["executed", "closed"].includes(e.kind) ? "st-operational" : "muted", e.detail));
  }

    loadOverview();
    
      async function loadRisk() {
    let r;
    try { r = await getJSON("/api/risk/status/"); }
    catch (err) { $("risk-note").textContent = "Risk service unreachable."; return; }
    const ul = $("risk-list");
    ul.replaceChildren();
    if (!r.account) {
      ul.appendChild(mk("li", r.account_reason || "Account unavailable.", "st-degraded"));
    } else {
      row(ul, "Paper equity", r.account.equity.toFixed(2) + " USD");
      r.utilization.forEach((u) => {
        const f = u.limit ? u.value / u.limit : 0;
        row(ul, u.name, `${u.value}${u.unit} of ${u.limit}${u.unit}`,
          f >= 1 ? "st-disconnected" : f >= 0.7 ? "st-degraded" : "muted");
      });
    }
    r.recent.slice(0, 6).forEach((v) => row(ul,
      `${clock(v.created_at)} ${v.side} ${v.timeframe}${v.purpose === "preview" ? " (preview)" : ""}`,
      v.approved ? `approved ${v.volume} lots` : "rejected",
      v.approved ? "st-operational" : "st-disconnected", v.reasons.join("\n")));
    $("risk-note").textContent = "Paper account only. Hover a verdict for its failing checks.";
  }
    
    loadState();
  });

  /* ---------- decisions ---------- */
  async function loadDecisions() {
    const action = $("dec-filter").value;
    let d;
    try { d = await getJSON("/api/ai/decisions/?limit=30" + (action ? "&action=" + action : "")); }
    catch (err) { return; }
    const t = $("dec-table");
    t.replaceChildren();
    const hr = mk("tr");
    ["Time", "TF", "Action", "Strategy", "Score", "Evidence", "Risk"].forEach(
      (h) => hr.appendChild(mk("th", h)));
    t.appendChild(hr);
    if (!d.length) {
      const tr = mk("tr");
      const td = mk("td", "No decisions recorded yet.");
      td.colSpan = 7;
      tr.appendChild(td);
      t.appendChild(tr);
    }
    d.forEach((x) => {
      const tr = mk("tr", undefined, "click" + (x.id === selected ? " sel" : ""));
      const act = mk("td", x.action,
        x.action === "BUY" ? "st-operational" : x.action === "SELL" ? "st-disconnected" : "muted");
      [new Date(x.created_at).toLocaleString(), x.timeframe].forEach(
        (v) => tr.appendChild(mk("td", v)));
      tr.appendChild(act);
      [x.strategy ? words(x.strategy) : "-", x.score === null ? "-" : x.score,
        x.edge_validated ? "validated model" : "none validated",
        words(x.risk_status)].forEach((v) => tr.appendChild(mk("td", String(v))));
      tr.title = x.explanation;
      tr.addEventListener("click", () => { selected = x.id; showDecision(x.id); loadDecisions(); });
      t.appendChild(tr);
    });
  }
  $("dec-filter").addEventListener("change", loadDecisions);

  async function showDecision(id) {
    const box = $("decision-detail");
    let d;
    try { d = await getJSON("/api/ai/decisions/" + id + "/"); }
    catch (err) { box.replaceChildren(mk("div", "Could not load this decision.", "note")); return; }
    box.replaceChildren();
    box.appendChild(mk("strong", `${d.action} ${d.timeframe} (decision ${d.id.slice(0, 8)})`));
    box.appendChild(mk("p", d.explanation));

    const facts = mk("ul", undefined, "list");
    row(facts, "Time", new Date(d.created_at).toLocaleString());
    row(facts, "Bid / ask / spread", d.bid === null ? "n/a (no fresh tick)"
      : `${d.bid} / ${d.ask} / ${(d.spread * 10000).toFixed(1)} pips`);
    row(facts, "Regime", d.regime ? words(d.regime) : "n/a");
    row(facts, "Strategy", d.strategy ? words(d.strategy) : "none");
    row(facts, "Score", d.score === null ? "n/a" : `${d.score} (${d.quality})`);
    row(facts, "Validated model evidence", d.edge_validated ? "yes" : "no");
    row(facts, "Recommendation only", d.recommendation_only ? "yes" : "no");
    row(facts, "Risk / approval", `${words(d.risk_status)} / ${words(d.approval_status)}`);
    row(facts, "Execution / outcome", `${words(d.execution_status)} / ${words(d.outcome)}`);
    box.appendChild(facts);

    if (d.lifecycle && d.lifecycle.events.length) {
      box.appendChild(mk("h4", "LIFECYCLE"));
      const lc = mk("ul", undefined, "list");
      d.lifecycle.events.forEach((e) => row(lc, `${clock(e.time)} ${words(e.kind)}`,
        e.detail.slice(0, 90), "muted", e.detail));
      box.appendChild(lc);
    }

    box.appendChild(mk("h4", "REASONS"));
    const rs = mk("ul", undefined, "list");
    d.reasons.forEach((r) => rs.appendChild(mk("li", r)));
    box.appendChild(rs);
    if (d.evidence.skipped && d.evidence.skipped.length) {
      box.appendChild(mk("h4", "SKIPPED"));
      const sk = mk("ul", undefined, "list");
      d.evidence.skipped.forEach((r) => sk.appendChild(mk("li", r)));
      box.appendChild(sk);
    }

    const scan = d.evidence.scan;
    if (scan) {
      box.appendChild(mk("h4", "SCANNER ROWS"));
      const t = mk("table", undefined, "tbl");
      const hr = mk("tr");
      ["TF", "Status", "Direction", "Score", "Quality", "Notes"].forEach((h) => hr.appendChild(mk("th", h)));
      t.appendChild(hr);
      scan.rows.forEach((r) => {
        const tr = mk("tr");
        [r.timeframe, r.status, r.direction || "-", r.score === null ? "-" : r.score,
          r.quality || "-", (r.reasons || []).join(" ")].forEach((v) => tr.appendChild(mk("td", String(v))));
        t.appendChild(tr);
      });
      const wrap = mk("div");
      wrap.style.overflowX = "auto";
      wrap.appendChild(t);
      box.appendChild(wrap);
      const ev = mk("ul", undefined, "list");
      row(ev, "Economic risk", scan.economic_risk);
      row(ev, "Alignment", words(scan.alignment.label));
      row(ev, "Market", scan.market.closed ? "closed" : scan.market.open_sessions.join(" / "));
      box.appendChild(ev);
    }

    box.appendChild(mk("h4", "ANALYSIS (calculated observations)"));
    const an = d.evidence.analysis;
    const al = mk("ul", undefined, "list");
    if (an && an.available) {
      Object.entries(an.observations).forEach(([k, v]) => row(al, words(k), words(v)));
      row(al, "Market structure", words(an.market_structure.state));
    } else {
      al.appendChild(mk("li", "No analysis available for this timeframe."));
    }
    box.appendChild(al);

    box.appendChild(mk("h4", "PRODUCTION FORECASTS"));
    const fc = d.evidence.forecasts || {};
    const fl = mk("ul", undefined, "list");
    if (fc.direction) row(fl, "Direction", `${DIR[fc.direction.predicted]}, confidence ${fc.direction.confidence} (${fc.direction.model})`);
    if (fc.volatility) row(fl, "Range (ATR units)", `${fc.volatility.q10} / ${fc.volatility.q50} / ${fc.volatility.q90} (${fc.volatility.model})`);
    if (!fc.direction && !fc.volatility) fl.appendChild(mk("li", "No production forecasts for this timeframe."));
    box.appendChild(fl);
  }

  loadOverview(); loadState(); loadEngines(); loadDecisions();
  setInterval(loadOverview, 5000);
  setInterval(loadRisk, 5000);
  setInterval(loadExec, 4000);
  setInterval(loadState, 3000);
  setInterval(loadEngines, 3000);
  setInterval(loadDecisions, 15000);
})();
