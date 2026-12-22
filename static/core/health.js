(() => {
  const root = document.getElementById("health");
  const mk = (tag, text, cls) => {
    const e = document.createElement(tag);
    if (text !== undefined) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  };
  const LEVEL = { ok: "st-operational", warning: "st-degraded", critical: "st-disconnected" };
  const PILL = { ok: "ok", warning: "warn", critical: "bad" };
  const GROUPS = ["Infrastructure", "Data", "Services", "Backups", "Safety"];
  const bytes = (n) => {
    if (n === null || n === undefined) return "n/a";
    const u = ["B", "KB", "MB", "GB", "TB"];
    let i = 0, v = n;
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i += 1; }
    return `${v.toFixed(i ? 1 : 0)} ${u[i]}`;
  };

  function panel(title, ...children) {
    const p = mk("section", undefined, "panel");
    p.appendChild(mk("div", undefined, "panel-head")).appendChild(mk("strong", title));
    children.forEach((c) => p.appendChild(c));
    return p;
  }

  function table(headers, rows) {
    const wrap = mk("div");
    wrap.style.overflowX = "auto";
    const t = mk("table", undefined, "tbl");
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
  }

  function render(d) {
    root.replaceChildren();
    const pill = document.getElementById("overall");
    pill.textContent = "Overall: " + d.overall;
    pill.className = "pill " + PILL[d.overall];
    const counts = { ok: 0, warning: 0, critical: 0 };
    d.checks.forEach((c) => { counts[c.status] += 1; });
    root.appendChild(mk("div",
      `${counts.critical} critical, ${counts.warning} warning, ${counts.ok} ok. `
      + (d.market_closed ? "The forex market is closed, so tick and candle freshness is not alarmed. " : "")
      + `Generated ${new Date(d.generated_at).toLocaleTimeString()}. Refreshes every 10 seconds.`, "note"));
    GROUPS.forEach((g) => {
      const rows = d.checks.filter((c) => c.group === g).map((c) => [
        c.name, { text: c.status, cls: LEVEL[c.status] }, c.detail]);
      if (rows.length) root.appendChild(panel(g, table(["Check", "Status", "Detail"], rows)));
    });
    const i = d.info || {};
    const facts = [];
    if (i.db_size_bytes !== undefined) facts.push(["Database size", bytes(i.db_size_bytes)]);
    if (i.disk) facts.push(["Disk free", `${bytes(i.disk.free_bytes)} of ${bytes(i.disk.total_bytes)}`]);
    Object.entries(i.dirs || {}).forEach(([k, v]) => facts.push([`Folder: ${k}`, bytes(v)]));
    (i.tables || []).forEach((t) => facts.push([`Rows (estimate): ${t.table}`,
      t.rows_estimate === null ? "not analysed yet" : t.rows_estimate.toLocaleString()]));
    if (facts.length) root.appendChild(panel("Storage", table(["Item", "Value"], facts)));
    root.appendChild(mk("div",
      "This page shows state. It does not send alerts. To be told about problems, schedule "
      + "python manage.py check_health and watch its exit code.", "note"));
  }

  async function load() {
    try {
      const res = await fetch("/api/health/");
      if (!res.ok) throw new Error(res.status);
      render(await res.json());
    } catch (err) {
      root.replaceChildren(mk("div", "Health service unreachable. The web process may be down.", "note"));
    }
  }
  load();
  setInterval(load, 10000);
})();