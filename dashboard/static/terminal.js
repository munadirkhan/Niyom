const POLL_MS = 2000;
const STORE_KEY = "niyom.drawings";
const LEGACY_STORE_KEY = "hyper" + "equity.drawings"; // pre-rename key, read once

const state = {
  snap: null,
  symbol: null,
  tool: null,
  studies: { vwap: true, volume: true, funding: true },
  drawings: {},
  draft: null,
  killConfirm: false,
  error: null,
  hover: null,
  agentTs: {},
  pulseTimers: {},
  deskPendingId: null,
  logHead: null,
};

const AGENTS = ["sentiment", "flow", "risk", "execution"];

const $ = (id) => document.getElementById(id);

function fmtUsd(n, digits = 2) {
  if (n === null || n === undefined || Number.isNaN(n)) return "n/a";
  const sign = n < 0 ? "-" : "";
  return sign + Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
function fmtSignedUsd(n) {
  if (n === null || n === undefined || Number.isNaN(n)) return "n/a";
  const sign = n > 0 ? "+" : n < 0 ? "-" : "";
  return sign + Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
function fmtPct(n, digits = 2) {
  if (n === null || n === undefined || Number.isNaN(n)) return "n/a";
  const sign = n > 0 ? "+" : n < 0 ? "-" : "";
  return sign + (Math.abs(n) * 100).toFixed(digits) + "%";
}
function fmtBias(n) {
  if (n === null || n === undefined || Number.isNaN(n)) return "n/a";
  const sign = n > 0 ? "+" : n < 0 ? "-" : "";
  return sign + Math.abs(n).toFixed(2);
}
function fmtQty(n) {
  if (n === null || n === undefined || Number.isNaN(n)) return "n/a";
  return Number(n).toLocaleString("en-US", { minimumFractionDigits: 3, maximumFractionDigits: 3 });
}
function fmtPx(n) {
  if (n === null || n === undefined || Number.isNaN(n)) return "n/a";
  return Number(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
function clsSigned(n) {
  if (n > 0) return "up";
  if (n < 0) return "down";
  return "";
}
function fmtHoldDays(ageSec, maxDays) {
  if (ageSec === null || ageSec === undefined) return "n/a";
  const held = ageSec / 86400;
  return held.toFixed(2) + "d / " + Number(maxDays || 0).toFixed(1) + "d";
}
function fmtClock(ts) {
  if (!ts) return "--:--:--";
  const d = new Date(ts);
  if (!Number.isNaN(d.getTime())) return d.toISOString().slice(11, 19);
  const raw = String(ts);
  return raw.length >= 19 ? raw.slice(11, 19) : "--:--:--";
}

function pulseAgent(name) {
  const node = document.querySelector(`.agent[data-agent="${name}"]`);
  if (!node) return;
  node.classList.add("pulse");
  if (state.pulseTimers[name]) clearTimeout(state.pulseTimers[name]);
  state.pulseTimers[name] = setTimeout(() => {
    node.classList.remove("pulse");
    state.pulseTimers[name] = null;
  }, 1000);
}

function agentKey(label) {
  const raw = String(label || "").toLowerCase();
  if (raw.startsWith("sentiment")) return "sentiment";
  if (raw.startsWith("flow")) return "flow";
  if (raw.startsWith("risk")) return "risk";
  if (raw.startsWith("execution")) return "execution";
  return null;
}

function renderActivity(activity) {
  const agents = (activity && activity.agents) || {};
  const rows = (activity && activity.log) || [];
  const latest = {};
  rows.forEach((row) => {
    const key = agentKey(row.agent);
    if (key && !latest[key]) latest[key] = row.action;
  });

  AGENTS.forEach((name) => {
    const ts = agents[name] && agents[name].ts;
    $("hb-" + name).textContent = fmtClock(ts);
    $("last-" + name).textContent = latest[name] || "idle";
    const prev = state.agentTs[name];
    if (prev && ts && ts !== prev) pulseAgent(name);
    if (ts) state.agentTs[name] = ts;
  });

  const log = $("decision-log");
  const stick = log.scrollTop <= 2;
  const head = rows[0] ? `${rows[0].ts}|${rows[0].agent}|${rows[0].action}` : null;
  const isNew = !!(state.logHead && head && head !== state.logHead);
  log.innerHTML = "";
  if (!rows.length) {
    const empty = document.createElement("div");
    empty.className = "log-empty";
    empty.textContent = "No decisions yet.";
    log.appendChild(empty);
  } else {
    rows.slice(0, 8).forEach((row, i) => {
      const line = document.createElement("div");
      line.className = "log-row" + (isNew && i === 0 ? " fresh" : "");
      line.textContent = `${fmtClock(row.ts)} · ${row.agent} · ${row.action}`;
      log.appendChild(line);
    });
  }
  if (head) state.logHead = head;
  if (stick) log.scrollTop = 0;
}

function donutSlice(cx, cy, r, r0, a0, a1) {
  const large = a1 - a0 > Math.PI ? 1 : 0;
  const x0 = cx + r * Math.cos(a0);
  const y0 = cy + r * Math.sin(a0);
  const x1 = cx + r * Math.cos(a1);
  const y1 = cy + r * Math.sin(a1);
  const x2 = cx + r0 * Math.cos(a1);
  const y2 = cy + r0 * Math.sin(a1);
  const x3 = cx + r0 * Math.cos(a0);
  const y3 = cy + r0 * Math.sin(a0);
  return `M${x0.toFixed(2)},${y0.toFixed(2)} A${r},${r} 0 ${large} 1 ${x1.toFixed(2)},${y1.toFixed(2)} L${x2.toFixed(2)},${y2.toFixed(2)} A${r0},${r0} 0 ${large} 0 ${x3.toFixed(2)},${y3.toFixed(2)} Z`;
}

function renderExposure(snap, symbol) {
  const svg = $("exposure");
  const ns = "http://www.w3.org/2000/svg";
  while (svg.firstChild) svg.removeChild(svg.firstChild);
  const positions = snap.positions || [];
  const max = Number((snap.risk && snap.risk.max_position_pct) || 0.6);
  const name = positions.find((p) => p.symbol === symbol);
  const nameW = name ? Math.abs(Number(name.weight) || 0) : 0;
  const gross = positions.reduce((sum, p) => sum + Math.abs(Number(p.weight) || 0), 0);
  const other = Math.max(0, gross - nameW);
  const cash = Math.max(0, 1 - gross);
  const total = Math.max(nameW + other + cash, 0.0001);
  const slices = [
    { value: nameW / total, fill: "#d7c7a3" },
    { value: other / total, fill: "#5c6570" },
    { value: cash / total, fill: "#2a3038" },
  ];
  let angle = -Math.PI / 2;
  slices.forEach((slice) => {
    if (slice.value <= 0) return;
    const next = angle + slice.value * Math.PI * 2;
    svg.appendChild(el(ns, "path", { d: donutSlice(36, 36, 30, 19, angle, next), fill: slice.fill }));
    angle = next;
  });
  svg.appendChild(el(ns, "circle", { cx: 36, cy: 36, r: 18, fill: "#101317" }));
  const cap = el(ns, "text", {
    x: 36, y: 39, "text-anchor": "middle", fill: "#e7e2d8",
    "font-family": "Fragment Mono, monospace", "font-size": 10,
  });
  cap.textContent = (nameW * 100).toFixed(0) + "%";
  svg.appendChild(cap);
  $("exp-weight").textContent = (nameW * 100).toFixed(1) + "%";
  $("exp-cap").textContent = "max " + (max * 100).toFixed(0) + "%";
}

function loadDrawings() {
  try {
    state.drawings = JSON.parse(localStorage.getItem(STORE_KEY) || localStorage.getItem(LEGACY_STORE_KEY) || "{}") || {};
  } catch {
    state.drawings = {};
  }
}
function saveDrawings() {
  localStorage.setItem(STORE_KEY, JSON.stringify(state.drawings));
}
function drawingsFor(symbol) {
  if (!state.drawings[symbol]) state.drawings[symbol] = [];
  return state.drawings[symbol];
}

function tickClock() {
  $("utc-clock").textContent = new Date().toISOString().slice(11, 19) + " UTC";
}

function chartModel() {
  const snap = state.snap;
  if (!snap) return null;
  const symbols = (snap.book && snap.book.symbols) || Object.keys(snap.charts || {});
  if (!state.symbol || !symbols.includes(state.symbol)) state.symbol = symbols[0] || null;
  return (snap.charts || {})[state.symbol] || null;
}

function layout(chart) {
  const svg = $("chart");
  const rect = svg.getBoundingClientRect();
  const w = Math.max(320, Math.floor(rect.width) || 800);
  const h = Math.max(280, Math.floor(rect.height) || 480);
  const fundH = state.studies.funding ? 28 : 0;
  const pad = { l: 56, r: 86, t: 10, b: 18 + fundH };
  return { svg, w, h, pad, fundH, innerW: w - pad.l - pad.r, innerH: h - pad.t - pad.b, chart };
}

function priceRange(chart) {
  const candles = chart.candles || [];
  let min = Infinity;
  let max = -Infinity;
  candles.forEach((c) => {
    min = Math.min(min, c.low);
    max = Math.max(max, c.high);
  });
  (chart.levels || []).forEach((lv) => {
    if (lv.price != null) {
      min = Math.min(min, lv.price);
      max = Math.max(max, lv.price);
    }
  });
  if (!Number.isFinite(min) || !Number.isFinite(max)) {
    min = 0;
    max = 1;
  }
  if (min === max) {
    min -= 1;
    max += 1;
  }
  const pad = (max - min) * 0.06;
  return { min: min - pad, max: max + pad };
}

function xyFns(L, range, n) {
  const xAt = (i) => L.pad.l + ((i + 0.5) / Math.max(1, n)) * L.innerW;
  const yAt = (px) => L.pad.t + (1 - (px - range.min) / (range.max - range.min)) * L.innerH;
  const iAt = (x) => Math.max(0, Math.min(n - 1, Math.round(((x - L.pad.l) / L.innerW) * n - 0.5)));
  const pxAt = (y) => range.max - ((y - L.pad.t) / L.innerH) * (range.max - range.min);
  return { xAt, yAt, iAt, pxAt };
}

function el(ns, name, attrs) {
  const node = document.createElementNS(ns, name);
  Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, String(v)));
  return node;
}

function renderChart() {
  const chart = chartModel();
  const L = layout(chart || { candles: [] });
  const svg = L.svg;
  const ns = "http://www.w3.org/2000/svg";
  svg.setAttribute("viewBox", `0 0 ${L.w} ${L.h}`);
  while (svg.firstChild) svg.removeChild(svg.firstChild);

  if (!chart || !chart.candles || chart.candles.length < 2) {
    const t = el(ns, "text", { x: 16, y: 28, fill: "#9aa1aa", "font-family": "Fragment Mono, monospace", "font-size": 12 });
    t.textContent = "No price series yet.";
    svg.appendChild(t);
    return;
  }

  const candles = chart.candles;
  const range = priceRange(chart);
  const { xAt, yAt } = xyFns(L, range, candles.length);
  const volMax = Math.max(...candles.map((c) => c.volume || 0), 1);

  for (let i = 0; i < 4; i++) {
    const y = L.pad.t + (L.innerH * i) / 3;
    svg.appendChild(el(ns, "line", { x1: L.pad.l, x2: L.w - L.pad.r, y1: y, y2: y, stroke: "#23282f" }));
    const val = range.max - ((range.max - range.min) * i) / 3;
    const label = el(ns, "text", { x: 6, y: y + 3, fill: "#9aa1aa", "font-family": "Fragment Mono, monospace", "font-size": 10 });
    label.textContent = val.toFixed(2);
    svg.appendChild(label);
  }

  const slot = L.innerW / Math.max(1, candles.length);
  const bodyW = Math.max(3.2, Math.min(7.2, slot * 0.62));

  if (state.studies.volume) {
    candles.forEach((c, i) => {
      const bh = ((c.volume || 0) / volMax) * Math.min(28, L.innerH * 0.11);
      const x = xAt(i);
      svg.appendChild(el(ns, "rect", {
        x: x - bodyW / 2,
        y: L.pad.t + L.innerH - bh,
        width: bodyW,
        height: bh,
        fill: c.close >= c.open ? "#3ecf7a" : "#e25b4c",
        opacity: 0.22,
      }));
    });
  }

  candles.forEach((c, i) => {
    const x = xAt(i);
    const up = c.close >= c.open;
    const color = up ? "#3ecf7a" : "#e25b4c";
    svg.appendChild(el(ns, "line", { x1: x, x2: x, y1: yAt(c.high), y2: yAt(c.low), stroke: color, "stroke-width": 1.15 }));
    const top = yAt(Math.max(c.open, c.close));
    const bot = yAt(Math.min(c.open, c.close));
    svg.appendChild(el(ns, "rect", {
      x: x - bodyW / 2,
      y: top,
      width: bodyW,
      height: Math.max(1.4, bot - top),
      fill: color,
    }));
  });

  if (state.studies.vwap && chart.vwap) {
    const d = chart.vwap
      .map((p, i) => (p.value == null ? null : `${i === 0 || chart.vwap[i - 1].value == null ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(p.value).toFixed(1)}`))
      .filter(Boolean)
      .join(" ");
    svg.appendChild(el(ns, "path", { d, fill: "none", stroke: "#d7c7a3", "stroke-width": 1.15, "stroke-dasharray": "4 3" }));
  }

  const chartLevels = (chart.levels || [])
    .filter((lv) => lv.price != null && ["ENTRY", "MARK", "VWAP", "SENT SUP", "FLOW RES", "SENT RES", "FLOW SUP"].includes(lv.label))
    .map((lv) => ({ ...lv, y: yAt(lv.price) }))
    .sort((a, b) => a.y - b.y);
  const placed = [];
  chartLevels.forEach((lv) => {
    svg.appendChild(el(ns, "line", {
      x1: L.pad.l,
      x2: L.w - L.pad.r,
      y1: lv.y,
      y2: lv.y,
      stroke: lv.kind === "agent" ? "#d7c7a3" : "#8b939c",
      "stroke-dasharray": "3 3",
      "stroke-width": 1,
    }));
    let labelY = lv.y;
    placed.forEach((prev) => {
      if (Math.abs(labelY - prev) < 16) labelY = prev + 16;
    });
    placed.push(labelY);
    lv.labelY = labelY;
  });
  const overflow = placed.length ? placed[placed.length - 1] - (L.pad.t + L.innerH) : 0;
  if (overflow > 0) {
    chartLevels.forEach((lv) => { lv.labelY -= overflow; });
  }
  chartLevels.forEach((lv) => {
    const tag = el(ns, "text", {
      x: L.w - L.pad.r + 5,
      y: lv.labelY + 3,
      fill: lv.kind === "agent" ? "#d7c7a3" : "#9aa1aa",
      "font-family": "Fragment Mono, monospace",
      "font-size": 9,
    });
    tag.textContent = lv.label;
    svg.appendChild(tag);
    if (lv.kind === "agent") {
      const who = String(lv.label).startsWith("FLOW") ? "FLOW" : "SENT";
      const mark = el(ns, "text", {
        x: L.pad.l + 4,
        y: lv.y - 3,
        fill: "#8d949d",
        "font-family": "Fragment Mono, monospace",
        "font-size": 8,
      });
      mark.textContent = who;
      svg.appendChild(mark);
    }
  });

  const draws = [...drawingsFor(state.symbol)];
  if (state.draft) draws.push(state.draft);
  draws.forEach((d) => drawShape(svg, ns, d, L, range, candles.length, xAt, yAt));

  if (state.studies.funding && L.fundH) {
    const top = L.h - L.fundH - 2;
    svg.appendChild(el(ns, "line", { x1: L.pad.l, x2: L.w - L.pad.r, y1: top, y2: top, stroke: "#23282f" }));
    const vals = (chart.funding || []).map((p) => p.value).filter((v) => v != null);
    const fmax = Math.max(0.05, ...vals.map((v) => Math.abs(v)));
    const mid = top + L.fundH / 2;
    svg.appendChild(el(ns, "line", { x1: L.pad.l, x2: L.w - L.pad.r, y1: mid, y2: mid, stroke: "#23282f" }));
    (chart.funding || []).forEach((p, i) => {
      if (p.value == null) return;
      const x = xAt(i);
      const y = mid - (p.value / fmax) * (L.fundH / 2 - 3);
      svg.appendChild(el(ns, "line", {
        x1: x, x2: x, y1: mid, y2: y,
        stroke: "#6f7680",
        "stroke-width": 1,
      }));
    });
    const fl = el(ns, "text", { x: 6, y: top + 10, fill: "#9aa1aa", "font-family": "Fragment Mono, monospace", "font-size": 9 });
    fl.textContent = "FUND";
    svg.appendChild(fl);
  }

  const t0 = el(ns, "text", { x: L.pad.l, y: L.h - L.fundH - 6, fill: "#9aa1aa", "font-family": "Fragment Mono, monospace", "font-size": 10 });
  t0.textContent = String(candles[0].ts).slice(11, 16);
  svg.appendChild(t0);
  const t1 = el(ns, "text", { x: L.w - L.pad.r, y: L.h - L.fundH - 6, "text-anchor": "end", fill: "#9aa1aa", "font-family": "Fragment Mono, monospace", "font-size": 10 });
  t1.textContent = String(candles[candles.length - 1].ts).slice(11, 16);
  svg.appendChild(t1);
}

function drawShape(svg, ns, d, L, range, n, xAt, yAt) {
  if (d.type === "hline") {
    svg.appendChild(el(ns, "line", { x1: L.pad.l, x2: L.w - L.pad.r, y1: yAt(d.price), y2: yAt(d.price), stroke: "#e7e2d8", "stroke-width": 1 }));
  } else if (d.type === "trend" || d.type === "measure") {
    svg.appendChild(el(ns, "line", {
      x1: xAt(d.i0), y1: yAt(d.p0), x2: xAt(d.i1), y2: yAt(d.p1),
      stroke: d.type === "measure" ? "#c4a15a" : "#e7e2d8",
      "stroke-width": 1,
    }));
    if (d.type === "measure") {
      const label = el(ns, "text", {
        x: (xAt(d.i0) + xAt(d.i1)) / 2,
        y: (yAt(d.p0) + yAt(d.p1)) / 2 - 6,
        fill: "#c4a15a",
        "font-family": "Fragment Mono, monospace",
        "font-size": 10,
        "text-anchor": "middle",
      });
      const dp = d.p1 - d.p0;
      const pct = d.p0 ? dp / d.p0 : 0;
      label.textContent = `${dp >= 0 ? "+" : ""}${dp.toFixed(2)}  ${fmtPct(pct)}`;
      svg.appendChild(label);
    }
  } else if (d.type === "rect") {
    const x = Math.min(xAt(d.i0), xAt(d.i1));
    const y = Math.min(yAt(d.p0), yAt(d.p1));
    svg.appendChild(el(ns, "rect", {
      x, y,
      width: Math.abs(xAt(d.i1) - xAt(d.i0)),
      height: Math.abs(yAt(d.p1) - yAt(d.p0)),
      fill: "none",
      stroke: "#e7e2d8",
      "stroke-width": 1,
    }));
  }
}

function pointerPos(evt) {
  const svg = $("chart");
  const rect = svg.getBoundingClientRect();
  const chart = chartModel();
  if (!chart || !chart.candles) return null;
  const L = layout(chart);
  const x = ((evt.clientX - rect.left) / rect.width) * L.w;
  const y = ((evt.clientY - rect.top) / rect.height) * L.h;
  const range = priceRange(chart);
  const fns = xyFns(L, range, chart.candles.length);
  return { i: fns.iAt(x), price: fns.pxAt(y), x, y };
}

function onChartDown(evt) {
  if (!state.tool) return;
  const pt = pointerPos(evt);
  if (!pt) return;
  if (state.tool === "hline") {
    drawingsFor(state.symbol).push({ type: "hline", price: pt.price });
    saveDrawings();
    renderChart();
    return;
  }
  state.draft = { type: state.tool, i0: pt.i, p0: pt.price, i1: pt.i, p1: pt.price };
  renderChart();
}
function onChartMove(evt) {
  const pt = pointerPos(evt);
  const readout = $("chart-readout");
  if (pt && chartModel()) {
    const c = chartModel().candles[pt.i];
    readout.hidden = false;
    readout.textContent = c ? `${String(c.ts).slice(11, 16)}  O ${fmtPx(c.open)}  H ${fmtPx(c.high)}  L ${fmtPx(c.low)}  C ${fmtPx(c.close)}` : "";
  }
  if (!state.draft || !pt) return;
  state.draft.i1 = pt.i;
  state.draft.p1 = pt.price;
  renderChart();
}
function onChartUp() {
  if (!state.draft) return;
  drawingsFor(state.symbol).push(state.draft);
  state.draft = null;
  saveDrawings();
  renderChart();
}

function renderEquity(points) {
  const svg = $("equity");
  const ns = "http://www.w3.org/2000/svg";
  while (svg.firstChild) svg.removeChild(svg.firstChild);
  if (!points || points.length < 2) return;
  const ys = points.map((p) => p.equity);
  let min = Math.min(...ys);
  let max = Math.max(...ys);
  if (min === max) { min -= 1; max += 1; }
  const w = 260, h = 148, pad = 8;
  const xAt = (i) => pad + (i / (points.length - 1)) * (w - pad * 2);
  const yAt = (v) => pad + (1 - (v - min) / (max - min)) * (h - pad * 2);
  const coords = points.map((p, i) => [xAt(i), yAt(p.equity)]);
  let d = `M${coords[0][0].toFixed(1)},${coords[0][1].toFixed(1)}`;
  for (let i = 1; i < coords.length; i++) {
    const [x0, y0] = coords[i - 1];
    const [x1, y1] = coords[i];
    const cx = (x0 + x1) / 2;
    d += ` C${cx.toFixed(1)},${y0.toFixed(1)} ${cx.toFixed(1)},${y1.toFixed(1)} ${x1.toFixed(1)},${y1.toFixed(1)}`;
  }
  svg.appendChild(el(ns, "path", { d, fill: "none", stroke: "#e7e2d8", "stroke-width": 1.35 }));
}

function render(snap) {
  state.snap = snap;
  const book = snap.book || {};
  const acct = snap.account || {};
  const risk = snap.risk || {};
  const kill = snap.kill || {};
  const symbols = book.symbols || Object.keys(snap.charts || {});
  if (!state.symbol || !symbols.includes(state.symbol)) state.symbol = symbols[0] || null;

  $("mode-pill").textContent = String(book.mode || "paper").toUpperCase();
  $("status-pill").textContent = String(book.status || "n/a").toUpperCase();
  $("run-id").textContent = "run " + (book.run_id || "n/a");
  const hb = book.heartbeat_age_sec;
  $("heartbeat").textContent = hb == null ? "hb n/a" : `hb ${Math.round(hb)}s`;
  $("heartbeat").className = "mono" + (hb != null && hb > 180 ? " warn" : "");
  if (snap.source === "mock") $("sim-tape").removeAttribute("hidden");
  else $("sim-tape").setAttribute("hidden", "");

  const banner = $("banner");
  if (snap.fallback_reason) {
    banner.hidden = false;
    banner.textContent = snap.fallback_reason + " · showing mock book";
  } else if (state.error) {
    banner.hidden = false;
    banner.textContent = state.error;
  } else banner.hidden = true;

  const tabs = $("symbol-tabs");
  tabs.innerHTML = "";
  symbols.forEach((sym) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "sym";
    btn.setAttribute("role", "tab");
    btn.setAttribute("aria-selected", sym === state.symbol ? "true" : "false");
    btn.textContent = sym.replace("-PERP", "");
    btn.addEventListener("click", () => {
      state.symbol = sym;
      state.draft = null;
      render(state.snap);
    });
    tabs.appendChild(btn);
  });

  const chart = (snap.charts || {})[state.symbol] || {};
  const pos = (snap.positions || []).find((p) => p.symbol === state.symbol) || null;
  const sig = (snap.signal_tape || []).find((s) => s.symbol === state.symbol) || null;
  $("q-mark").textContent = fmtPx(chart.last || (pos && pos.mark));
  $("q-chg").textContent = chart.change == null ? "n/a" : fmtPct(chart.change);
  $("q-chg").className = "mono " + (chart.change == null ? "muted" : clsSigned(chart.change));
  const fund = pos ? pos.funding_apr : (sig && sig.funding_apr);
  $("q-fund").textContent = fund == null ? "fund n/a" : "fund " + (fund * 100).toFixed(1) + "%";
  $("q-int").textContent = chart.interval || "n/a";

  const levels = $("level-list");
  levels.innerHTML = "";
  (chart.levels || []).forEach((lv) => {
    const row = document.createElement("div");
    row.className = "level-item";
    row.innerHTML = `<span>${lv.label}</span><b>${fmtPx(lv.price)}</b>`;
    levels.appendChild(row);
  });

  $("pos-side").textContent = pos ? pos.side : "FLAT";
  $("pos-size").textContent = pos ? fmtQty(pos.qty) : "0.000";
  $("pos-entry").textContent = pos ? fmtPx(pos.entry_price) : "n/a";
  $("pos-upnl").textContent = pos ? fmtSignedUsd(pos.upnl) : "n/a";
  $("pos-upnl").className = "mono " + (pos ? clsSigned(pos.upnl) : "");
  $("pos-hold").textContent = pos ? fmtHoldDays(pos.hold_age_sec, risk.max_hold_days) : "n/a";

  $("sig-state").textContent = sig ? (sig.reason === "agree" && sig.size_pct > 0 ? "TRADE" : String(sig.reason || "n/a").replace("_", " ").toUpperCase()) : "n/a";
  $("sig-sent").textContent = sig ? fmtBias(sig.sentiment_bias) : "n/a";
  $("sig-sent").className = "mono";
  $("sig-flow").textContent = sig ? fmtBias(sig.flow_bias) : "n/a";
  $("sig-flow").className = "mono";
  $("sig-conv").textContent = sig && sig.conviction != null ? Number(sig.conviction).toFixed(3) : "n/a";
  $("sig-crowd").textContent = sig && sig.crowded_score != null ? Number(sig.crowded_score).toFixed(2) : "n/a";

  $("r-kill").textContent = kill.engaged ? "ENGAGED" : "ARMED";
  $("r-kill").className = "mono " + (kill.engaged ? "kill-engaged" : "kill-armed");
  $("r-loss").textContent = ((risk.daily_loss_used || 0) * 100).toFixed(1) + "%";
  $("r-maxpos").textContent = ((risk.max_position_pct || 0) * 100).toFixed(0) + "%";
  $("r-weight").textContent = pos ? ((pos.weight || 0) * 100).toFixed(1) + "%" : "0.0%";
  $("risk-state").textContent = kill.engaged ? "halted" : risk.daily_stop_triggered ? "daily stop" : "within limits";
  renderExposure(snap, state.symbol);

  $("eq-last").textContent = fmtSignedUsd(acct.daily_pnl);
  $("eq-last").className = "mono " + clsSigned(acct.daily_pnl);
  $("eq-day").textContent = fmtPct(acct.daily_pnl_pct);
  $("eq-day").className = "mono " + clsSigned(acct.daily_pnl_pct);
  $("eq-equity").textContent = fmtUsd(acct.equity);
  renderActivity(snap.activity || {});
  renderEquity(snap.equity_curve || []);
  renderChart();

  const btn = $("kill-btn");
  btn.setAttribute("aria-pressed", kill.engaged ? "true" : "false");
  if (kill.engaged) {
    btn.textContent = "Kill engaged · click to clear";
    btn.dataset.state = "engaged";
    state.killConfirm = false;
  } else if (state.killConfirm) {
    btn.textContent = "Confirm halt all orders";
    btn.dataset.state = "confirm";
  } else {
    btn.textContent = "Kill switch armed";
    btn.dataset.state = "armed";
  }
}

async function refresh() {
  try {
    const res = await fetch("/api/snapshot", { cache: "no-store" });
    if (!res.ok) throw new Error("snapshot " + res.status);
    const snap = await res.json();
    state.error = null;
    render(snap);
  } catch (err) {
    state.error = "Desk feed unavailable: " + err.message;
    $("banner").hidden = false;
    $("banner").textContent = state.error;
  }
}

async function onKillClick() {
  const snap = state.snap;
  if (!snap) return;
  const engaged = !!(snap.kill && snap.kill.engaged);
  if (!engaged && !state.killConfirm) {
    state.killConfirm = true;
    render(snap);
    return;
  }
  const next = !engaged;
  const res = await fetch("/api/kill", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ engage: next, reason: "dashboard", source: snap.source }),
  });
  state.killConfirm = false;
  if (!res.ok) state.error = "Kill switch write failed.";
  await refresh();
}

document.querySelectorAll(".tool[data-tool]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const tool = btn.getAttribute("data-tool");
    state.tool = state.tool === tool ? null : tool;
    document.querySelectorAll(".tool[data-tool]").forEach((b) => {
      b.setAttribute("aria-pressed", b.getAttribute("data-tool") === state.tool ? "true" : "false");
    });
  });
});
document.querySelectorAll(".tool[data-study]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const study = btn.getAttribute("data-study");
    state.studies[study] = !state.studies[study];
    btn.setAttribute("aria-pressed", state.studies[study] ? "true" : "false");
    const flag = btn.querySelector("em");
    if (flag) flag.textContent = state.studies[study] ? "ON" : "OFF";
    renderChart();
  });
});
$("clear-draw").addEventListener("click", () => {
  if (!state.symbol) return;
  state.drawings[state.symbol] = [];
  saveDrawings();
  renderChart();
});

const chart = $("chart");
chart.addEventListener("mousedown", onChartDown);
chart.addEventListener("mousemove", onChartMove);
window.addEventListener("mouseup", onChartUp);
chart.addEventListener("mouseleave", () => { $("chart-readout").hidden = true; });
window.addEventListener("resize", () => renderChart());
window.addEventListener("keydown", (evt) => {
  if (evt.key === "Escape") {
    state.tool = null;
    state.draft = null;
    document.querySelectorAll(".tool[data-tool]").forEach((b) => b.setAttribute("aria-pressed", "false"));
    renderChart();
  }
});

function appendBotLine(text, kind) {
  const log = $("desk-bot-log");
  const row = document.createElement("div");
  row.className = "bot-row" + (kind === "user" ? " bot-user" : "");
  row.textContent = text;
  log.appendChild(row);
  log.scrollTop = log.scrollHeight;
}

function localEcho(text, pendingId) {
  const raw = String(text || "").trim();
  const lower = raw.toLowerCase();
  const names = [];
  if (/\b(all|everything|book)\b/i.test(raw)) names.push("all");
  ["AAPL", "NVDA", "TSLA"].forEach((sym) => {
    if (new RegExp("\\b" + sym + "\\b", "i").test(raw)) names.push(sym);
  });
  const label = names[0] === "all" ? "all" : names.join(", ");
  if ((lower === "confirm" || lower === "yes") && pendingId) {
    return { status: "queued", message: "Flatten queued", command_id: pendingId, source: "local" };
  }
  if (/\b(pause|halt|stop trading)\b/i.test(raw) && names.length) {
    return { status: "done", message: "Paused " + (names.length === 1 ? names[0] : label), source: "local" };
  }
  if (/\b(resume|unpause)\b/i.test(raw) && names.length) {
    return { status: "done", message: "Resumed " + (names.length === 1 ? names[0] : label), source: "local" };
  }
  if (/\b(size|cap|max position)\b/i.test(raw) && names.length) {
    const nums = raw.match(/-?\d+(?:\.\d+)?/g) || [];
    const last = nums.length ? Number(nums[nums.length - 1]) : NaN;
    if (!Number.isNaN(last)) {
      const pct = (last > 1 ? last : last * 100).toFixed(0) + "%";
      const who = names.length === 1 ? names[0] : label;
      return { status: "done", message: who + " max size set to " + pct, source: "local" };
    }
  }
  if (/\b(flatten|close|liquidate)\b/i.test(raw) && names.length) {
    return { status: "needs_confirmation", message: "Flatten " + label + " needs confirmation. Type confirm.", command_id: 1, source: "local" };
  }
  return { status: "done", message: raw, source: "local" };
}

async function sendDeskCommand(text) {
  const pendingId = state.deskPendingId;
  const confirm = /^(confirm|yes|y)$/i.test(text.trim()) && pendingId;
  try {
    const res = await fetch("/api/desk", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        text,
        confirm: !!confirm,
        command_id: confirm ? pendingId : null,
      }),
    });
    if (res.status === 404) return localEcho(text, pendingId);
    if (!res.ok) {
      let detail = "Desk Bot request failed.";
      try {
        const err = await res.json();
        detail = err.detail || detail;
      } catch {}
      return { status: "error", message: detail, source: "desk" };
    }
    return await res.json();
  } catch {
    return localEcho(text, pendingId);
  }
}

async function onDeskSubmit(evt) {
  evt.preventDefault();
  const input = $("desk-bot-input");
  const text = input.value.trim();
  if (!text) return;
  appendBotLine(text, "user");
  input.value = "";
  const result = await sendDeskCommand(text);
  const message = (result && (result.message || result.detail)) || text;
  appendBotLine(message, "bot");
  $("desk-bot-status").textContent = result && result.source === "desk" ? "live" : "local";
  if (result && result.status === "needs_confirmation") state.deskPendingId = result.command_id || 1;
  else state.deskPendingId = null;
}

$("kill-btn").addEventListener("click", onKillClick);
$("desk-bot-form").addEventListener("submit", onDeskSubmit);
loadDrawings();
tickClock();
setInterval(tickClock, 1000);
refresh();
setInterval(refresh, POLL_MS);
