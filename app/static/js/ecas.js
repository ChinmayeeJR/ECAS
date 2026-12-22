/* ECAS front-end interactions. All data shown comes from the server; this file only renders
   and enhances it. Every action still posts to a server route that re-validates. */
(function () {
  "use strict";
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const csrf = () => ($('meta[name="csrf-token"]') || {}).content;

  // ---- shell --------------------------------------------------------------------------
  document.addEventListener("click", (e) => {
    const t = e.target.closest("[data-toggle-sidebar]");
    if (t) document.body.classList.toggle("sidebar-open");
  });
  document.addEventListener("submit", (e) => {
    const msg = e.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) { e.preventDefault(); return; }
    const btn = e.target.querySelector("[data-loading]");
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>' + btn.getAttribute("data-loading"); }
  });
  // client-side quick filter for already-rendered tables (server-side search also exists)
  $$("[data-filter-table]").forEach((input) => {
    const table = $(input.getAttribute("data-filter-table"));
    input.addEventListener("input", () => {
      const q = input.value.trim().toLowerCase();
      $$("tbody tr", table).forEach((tr) => { tr.style.display = tr.textContent.toLowerCase().includes(q) ? "" : "none"; });
    });
  });
  // demo credential fillers on the login page
  $$("[data-fill-login]").forEach((b) => b.addEventListener("click", () => {
    const [u, p] = b.getAttribute("data-fill-login").split("|");
    $("#username").value = u; $("#password").value = p; $("#password").focus();
  }));
  // auto-dismiss success flashes
  setTimeout(() => $$(".flash-stack .alert-success").forEach((a) => a.classList.add("fade")), 6000);

  // ---- charts (Chart.js, single-hue magnitude bars, recessive axes) -------------------
  const INK = "#3e4757", MUTED = "#667085", GRID = "#eceef2", SERIES = "#1f4f8f";
  if (window.Chart) { Chart.defaults.font.family = '"IBM Plex Sans", "Segoe UI", system-ui, sans-serif'; Chart.defaults.color = MUTED; }
  const STATUS = { good: "#138a4b", warn: "#b97500", bad: "#c4323a" };
  function baseOpts(extra) {
    return Object.assign({
      responsive: true, maintainAspectRatio: false, animation: { duration: 500 },
      plugins: { legend: { display: false },
        tooltip: { backgroundColor: "#1b2230", padding: 10, cornerRadius: 4, titleFont: { weight: "600" }, displayColors: false } },
      scales: {
        x: { grid: { display: false }, ticks: { color: MUTED, font: { size: 11 } }, border: { color: GRID } },
        y: { beginAtZero: true, grid: { color: GRID }, ticks: { color: MUTED, font: { size: 11 }, precision: 0 }, border: { display: false } },
      },
    }, extra || {});
  }
  window.ECAS = window.ECAS || {};
  ECAS.bar = function (id, labels, data, o = {}) {
    const el = document.getElementById(id);
    if (!el || !window.Chart) return;
    const colors = o.colorFn ? data.map(o.colorFn) : SERIES;
    const opts = baseOpts();
    if (o.horizontal) { opts.indexAxis = "y"; opts.scales = { x: opts.scales.y, y: opts.scales.x }; }
    if (o.max) (o.horizontal ? opts.scales.x : opts.scales.y).max = o.max;
    if (o.suffix) opts.plugins.tooltip.callbacks = { label: (c) => `${c.formattedValue}${o.suffix}` };
    if (o.tooltip) opts.plugins.tooltip.callbacks = { label: o.tooltip };
    return new Chart(el, { type: "bar", data: { labels, datasets: [{ label: o.label || "", data, backgroundColor: colors,
      borderRadius: 4, borderSkipped: "start", maxBarThickness: o.thick || 26, borderColor: "#fff", borderWidth: { top: 0, right: 0, bottom: 0, left: 0 } }] }, options: opts });
  };
  ECAS.STATUS = STATUS;
  // render charts declared in markup: <canvas data-chart='{"labels":[], "data":[], ...}'>
  function bootCharts() {
    $$("canvas[data-chart]").forEach((c) => {
      const cfg = JSON.parse(c.getAttribute("data-chart"));
      if (cfg.statusThreshold) {
        const [warn, bad] = cfg.statusThreshold;
        cfg.colorFn = (v) => (v >= bad ? STATUS.bad : v >= warn ? STATUS.warn : SERIES);
      }
      ECAS.bar(c.id, cfg.labels, cfg.data, cfg);
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bootCharts); else bootCharts();

  // ---- conflict graph (force-directed layout on canvas, hover to inspect) -------------
  ECAS.graph = function (canvas, graph, assigned) {
    const ctx = canvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    let W, H;
    function size() { W = canvas.clientWidth; H = canvas.clientHeight; canvas.width = W * dpr; canvas.height = H * dpr; ctx.setTransform(dpr, 0, 0, dpr, 0, 0); }
    size();
    const nodes = graph.nodes.map((n, i) => {
      const a = (i / graph.nodes.length) * Math.PI * 2;
      return Object.assign({}, n, { x: W / 2 + Math.cos(a) * W * 0.32, y: H / 2 + Math.sin(a) * H * 0.32, vx: 0, vy: 0 });
    });
    const byId = Object.fromEntries(nodes.map((n) => [n.id, n]));
    const edges = graph.edges.map((e) => ({ s: byId[e.source], t: byId[e.target], w: e.weight }));
    const maxW = Math.max(1, ...edges.map((e) => e.w));
    const radius = (n) => 7 + Math.sqrt(n.students) * 1.6;
    let hover = null;
    // simple deterministic force simulation (repulsion + springs + centering)
    function step() {
      for (let i = 0; i < nodes.length; i++) for (let j = i + 1; j < nodes.length; j++) {
        const a = nodes[i], b = nodes[j]; let dx = a.x - b.x, dy = a.y - b.y; let d2 = dx * dx + dy * dy + 0.01;
        const f = 2600 / d2; const d = Math.sqrt(d2); dx /= d; dy /= d;
        a.vx += dx * f; a.vy += dy * f; b.vx -= dx * f; b.vy -= dy * f;
      }
      edges.forEach((e) => { const dx = e.t.x - e.s.x, dy = e.t.y - e.s.y; const d = Math.sqrt(dx * dx + dy * dy) || 1;
        const f = (d - 110) * 0.012; e.s.vx += dx / d * f; e.s.vy += dy / d * f; e.t.vx -= dx / d * f; e.t.vy -= dy / d * f; });
      nodes.forEach((n) => { n.vx += (W / 2 - n.x) * 0.004; n.vy += (H / 2 - n.y) * 0.004; n.vx *= 0.82; n.vy *= 0.82;
        n.x = Math.max(24, Math.min(W - 24, n.x + n.vx)); n.y = Math.max(24, Math.min(H - 24, n.y + n.vy)); });
    }
    for (let i = 0; i < 300; i++) step();
    function draw() {
      ctx.clearRect(0, 0, W, H);
      const nb = hover ? new Set(edges.filter((e) => e.s === hover || e.t === hover).flatMap((e) => [e.s, e.t])) : null;
      edges.forEach((e) => {
        const on = hover && (e.s === hover || e.t === hover);
        ctx.strokeStyle = on ? "rgba(51,70,194,.85)" : hover ? "rgba(165,171,196,.12)" : "rgba(107,114,144,.28)";
        ctx.lineWidth = on ? 1 + (e.w / maxW) * 5 : 0.6 + (e.w / maxW) * 2.4;
        ctx.beginPath(); ctx.moveTo(e.s.x, e.s.y); ctx.lineTo(e.t.x, e.t.y); ctx.stroke();
      });
      nodes.forEach((n) => {
        const dim = nb && !nb.has(n);
        ctx.globalAlpha = dim ? 0.25 : 1;
        ctx.beginPath(); ctx.arc(n.x, n.y, radius(n), 0, Math.PI * 2);
        ctx.fillStyle = n === hover ? "#13203a" : "#1f4f8f"; ctx.fill();
        ctx.lineWidth = 2; ctx.strokeStyle = "#fff"; ctx.stroke();
        ctx.fillStyle = "#1b2230"; ctx.font = "600 11px 'IBM Plex Sans', Segoe UI, system-ui"; ctx.textAlign = "center";
        ctx.fillText(n.code, n.x, n.y - radius(n) - 5);
        const slot = assigned[n.id];
        if (slot !== undefined && slot !== null) { ctx.fillStyle = "#fff"; ctx.font = "600 10px 'IBM Plex Sans', Segoe UI"; ctx.fillText("S" + (slot + 1), n.x, n.y + 3.5); }
        ctx.globalAlpha = 1;
      });
    }
    draw();
    const tip = document.getElementById(canvas.dataset.tip);
    canvas.addEventListener("mousemove", (ev) => {
      const r = canvas.getBoundingClientRect(); const x = ev.clientX - r.left, y = ev.clientY - r.top;
      const found = nodes.find((n) => Math.hypot(n.x - x, n.y - y) < radius(n) + 6) || null;
      if (found !== hover) { hover = found; draw(); }
      if (tip) {
        if (hover) {
          const slot = assigned[hover.id];
          tip.innerHTML = `<b>${hover.code}</b><br>${hover.students} students · ${hover.degree} conflicting exams` +
            (slot !== undefined ? `<br>Scheduled in slot S${slot + 1}` : "");
          tip.style.display = "block"; tip.style.left = x + 16 + "px"; tip.style.top = y + 10 + "px";
        } else tip.style.display = "none";
      }
    });
    canvas.addEventListener("mouseleave", () => { hover = null; draw(); if (tip) tip.style.display = "none"; });
  };

  // ---- drag & drop timetable (server pre-check + server-side move with full validation) --
  ECAS.timetable = function (root) {
    const checkUrl = root.dataset.checkUrl, form = $("#move-form");
    const cache = {};
    let dragged = null;
    $$(".exam-pill[draggable=true]", root).forEach((p) => {
      p.addEventListener("dragstart", async (e) => {
        dragged = p; p.classList.add("dragging"); e.dataTransfer.setData("text/plain", p.dataset.exam);
        const id = p.dataset.exam;
        if (!cache[id]) {
          const r = await fetch(`${checkUrl}?exam_id=${id}`, { headers: { "X-CSRFToken": csrf() } });
          cache[id] = await r.json();
        }
        $$(".tt-slot", root).forEach((s) => {
          const reasons = cache[id][s.dataset.slot] || [];
          s.classList.toggle("drop-ok", !reasons.length && s.dataset.slot !== p.dataset.slot);
          s.classList.toggle("drop-bad", !!reasons.length);
          s.title = reasons.join(", ");
        });
      });
      p.addEventListener("dragend", () => { p.classList.remove("dragging"); $$(".tt-slot", root).forEach((s) => s.classList.remove("drop-ok", "drop-bad")); });
    });
    $$(".tt-slot", root).forEach((s) => {
      s.addEventListener("dragover", (e) => e.preventDefault());
      s.addEventListener("drop", (e) => {
        e.preventDefault();
        if (!dragged || s.dataset.slot === dragged.dataset.slot) return;
        const reasons = (cache[dragged.dataset.exam] || {})[s.dataset.slot] || [];
        const msg = `Move ${dragged.dataset.code} to ${s.dataset.label}?` + (reasons.length ? `\n\nWarning: ${reasons.join(", ")}. The server will reject an invalid move.` : "\n\nRooms, seats and invigilators will be reallocated and the schedule re-validated.");
        if (!window.confirm(msg)) return;
        form.exam_id.value = dragged.dataset.exam; form.slot_id.value = s.dataset.slot; form.submit();
      });
    });
  };

  // ---- seating plan search ------------------------------------------------------------
  const seatSearch = $("#seat-search");
  if (seatSearch) seatSearch.addEventListener("input", () => {
    const q = seatSearch.value.trim().toUpperCase();
    $$(".seat.occ").forEach((s) => s.classList.toggle("hl", q.length >= 3 && (s.dataset.usn || "").includes(q)));
  });

  // ---- availability grid --------------------------------------------------------------
  $$(".av-cell").forEach((cell) => cell.addEventListener("click", (e) => {
    e.preventDefault();
    const cb = $("input", cell); cb.checked = !cb.checked;
    cell.classList.toggle("off", cb.checked); $("i", cell).className = cb.checked ? "bi bi-x-lg" : "bi bi-check-lg";
  }));
  $$("[data-av-row]").forEach((b) => b.addEventListener("click", () => {
    const cells = $$(`.av-cell[data-row="${b.dataset.avRow}"]`); const anyOn = cells.some((c) => !$("input", c).checked);
    cells.forEach((c) => { const cb = $("input", c); cb.checked = anyOn; c.classList.toggle("off", anyOn); $("i", c).className = anyOn ? "bi bi-x-lg" : "bi bi-check-lg"; });
  }));
})();
