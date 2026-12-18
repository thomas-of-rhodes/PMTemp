"use strict";
// Shared by the live page (app.js) and the History page (history.js). The drawing
// helpers use that page's own `channels` (names) and `layout` ("overlay" or "stacked").

const $ = (sel) => document.querySelector(sel);
// The same hues in both modes, darker on white so they can be read.
const COLORS = document.documentElement.classList.contains("light")
  ? ["#0277bd", "#d84315", "#2e7d32", "#8e24aa", "#a67c00",
     "#00796b", "#c2185b", "#6d4c41", "#546e7a", "#7a7a10"]
  : ["#4fc3f7", "#ff8a65", "#81c784", "#ba68c8", "#ffd54f",
     "#4db6ac", "#f06292", "#a1887f", "#90a4ae", "#dce775"];
// Test Mode: all the colours go blue. Channels differ in shade, so they can still be told apart.
const REAL_COLORS = [...COLORS];
const TEST_COLORS = document.documentElement.classList.contains("light")
  ? ["#1565c0", "#4aa3e8", "#0b2f6b", "#00a0c6", "#7d8fe0",
     "#2f5f9e", "#79c2ea", "#3949ab", "#4f7f9f", "#0d6f8c"]
  : ["#4da3ff", "#b8dcff", "#2b6fe0", "#4fe0ff", "#8d9bff",
     "#7fb2e0", "#1fa8d8", "#d3e6ff", "#5b86c4", "#9adcf0"];
let testLook = false;
function lookLikeTest(on) {     // true if it changed
  if (on === testLook) return false;
  testLook = on;
  document.documentElement.classList.toggle("test", on);
  COLORS.splice(0, COLORS.length, ...(on ? TEST_COLORS : REAL_COLORS));
  return true;
}
const Y_MIN = 0, Y_MAX = 160;

// What people read is % vacuum: 0 at ambient, 100 a perfect vacuum, from each channel's own ambient. The data stays in
// kPa, as the ADC gives it; so do calibration and the pick trigger, which are about the sensors.
let axisAmbient = () => null;  // kPa: the ambient the chart's axis is labelled from, once the page knows it
const BLOWN_KPA = 5;           // this far above ambient is a blow-off, which has no % vacuum
// An unreliable sensor (see picks.py): what to say beside its figures
function sensorWords(s, name) {
  const off = s && s.sensor_kpa ? s.sensor_kpa[s.channels.indexOf(name)] : null;
  return `UNRELIABLE SENSOR: ${name}` + (off === null || off === undefined ? "" : ` reads ${Math.abs(off)} kPa ${off > 0 ? "above" : "below"} the others at rest, so its kPa and % vacuum are wrong`);
}
const unreliable = (s, name) => !!(s && (s.unreliable_channels || []).includes(name));

function fmtVacuum(p, ambient) {
  if (p === null || p === undefined || !ambient) return "–";
  if (p > ambient + BLOWN_KPA) return "blow-off";
  return `${Math.max(0, Math.round(100 * (ambient - p) / ambient))}%`;
}

function pref(key, fallback) {
  try { return localStorage.getItem("pmtemp." + key) || fallback; } catch (e) { return fallback; }
}
function savePref(key, value) {
  try { localStorage.setItem("pmtemp." + key, value); } catch (e) { /* private window */ }
}

const pad = (n, w = 2) => String(n).padStart(w, "0");
function fmtStamp(t) {
  const d = new Date(t * 1000);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

// A moment as it appears in a History link, with the UTC offset so that it means the
// same moment wherever the link is opened.
function stampParam(t) {
  const d = new Date(Math.round(t * 1000)), off = -d.getTimezoneOffset(), o = Math.abs(off);
  return `${fmtStamp(d / 1000).replace(" ", "T")}.${pad(d.getMilliseconds(), 3)}` +
    `${off < 0 ? "-" : "+"}${pad(Math.floor(o / 60))}:${pad(o % 60)}`;
}

async function post(url, body) {
  const res = await fetch(url, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

// ---------------------------------------------------------------- drawing helpers
const canvas = $("#chart");
const ctx = canvas.getContext("2d");
const css = getComputedStyle(document.documentElement);
const cssVar = (n) => css.getPropertyValue(n).trim();

function geometry() {
  const dpr = window.devicePixelRatio || 1;
  const W = canvas.clientWidth, H = canvas.clientHeight;
  if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const padL = 40, padR = 12, padT = 8, padB = 18, solH = 26, gap = 8;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB - solH - gap;
  const n = Math.max(1, channels.length);
  let lanes;
  if (layout === "stacked" && channels.length > 1) {
    const lg = 6, h = (plotH - lg * (n - 1)) / n;
    lanes = channels.map((_, c) => ({ top: padT + c * (h + lg), h, chs: [c] }));
  } else {
    lanes = [{ top: padT, h: plotH, chs: channels.map((_, c) => c) }];
  }
  const laneOf = [];
  lanes.forEach((L) => L.chs.forEach((c) => { laneOf[c] = L; }));
  return { W, H, padL, padR, padT, padB, plotW, plotH, solTop: padT + plotH + gap, solH, lanes, laneOf };
}

const yOf = (L, p) => L.top + L.h * (1 - (Math.min(Y_MAX + 5, Math.max(Y_MIN - 5, p)) - Y_MIN) / (Y_MAX - Y_MIN));

function drawGrid(g) {
  ctx.font = "11px system-ui, sans-serif";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  ctx.lineWidth = 1;
  for (const L of g.lanes) {
    const A = axisAmbient(), step = L.h < 90 ? 50 : 20;
    const ticks = A ? Array.from({ length: 100 / step + 1 }, (_, k) => [A * (1 - k * step / 100), `${k * step}%`])
      : Array.from({ length: (Y_MAX - Y_MIN) / step + 1 }, (_, k) => [Y_MIN + k * step, String(Y_MIN + k * step)]);
    for (const [p, text] of ticks) {
      const y = Math.round(yOf(L, p)) + 0.5;
      ctx.strokeStyle = cssVar("--grid");
      ctx.beginPath(); ctx.moveTo(g.padL, y); ctx.lineTo(g.padL + g.plotW, y); ctx.stroke();
      ctx.fillStyle = cssVar("--grid-label");
      ctx.fillText(text, g.padL - 6, y);
    }
    if (A && L === g.lanes[0]) {
      ctx.fillStyle = cssVar("--grid-label");
      ctx.fillText("blow-off", g.padL - 6, Math.round(yOf(L, A + 40)) + 0.5);
    }
    if (g.lanes.length > 1) {
      const c = L.chs[0];
      ctx.textAlign = "left";
      ctx.fillStyle = COLORS[c % COLORS.length];
      ctx.fillText(channels[c], g.padL + 6, L.top + 8);
      ctx.textAlign = "right";
    }
  }
  ctx.save();
  ctx.translate(10, g.padT + g.plotH / 2);
  ctx.rotate(-Math.PI / 2);
  ctx.textAlign = "center";
  ctx.fillStyle = cssVar("--grid-label");
  ctx.fillText(axisAmbient() ? "vacuum" : "kPa", 0, 0);
  ctx.restore();
}

let traceShift = () => 0;      // kPa added to a channel when it is drawn: the live page's "Line up at ambient"
let traceColor = (c) => COLORS[c % COLORS.length];  // the History page greys out capped channels
let traceDash = () => null;    // or [dash, gap]: the History page draws secondary and open channels dashed, as expected losses
const SECONDARY_DASH = [7, 5], OPEN_DASH = [2, 4];

// Draw each channel of pts (array of rows) using xFn(t) -> px.
function drawTraces(g, pts, xFn, alpha, width, xMin, xMax) {
  if (!pts.length) return;
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.lineWidth = width;
  ctx.lineJoin = "round";
  for (let c = 0; c < channels.length; c++) {
    const L = g.laneOf[c], shift = traceShift(c);
    ctx.save();
    ctx.beginPath();
    ctx.rect(xMin, L.top - 2, xMax - xMin, L.h + 4);
    ctx.clip();
    ctx.strokeStyle = traceColor(c);
    const dash = traceDash(c);
    if (dash) { ctx.setLineDash(dash); ctx.lineWidth = width * 0.75; ctx.globalAlpha = alpha * 0.8; }
    ctx.beginPath();
    for (let i = 0; i < pts.length; i++) {
      const x = xFn(pts[i][0]), y = yOf(L, pts[i][1 + c] + shift);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
    ctx.stroke();
    ctx.restore();
  }
  ctx.restore();
}

function drawSolenoids(g, pts, xFn, xMin, xMax) {
  const lane = (g.solH - 4) / 2;
  const lanes = [
    { idx: channels.length + 1, color: cssVar("--vac"), label: "vac", top: g.solTop },
    { idx: channels.length + 2, color: cssVar("--eject"), label: "blow", top: g.solTop + lane + 4 },
  ];
  ctx.font = "11px system-ui, sans-serif";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  for (const L of lanes) {
    ctx.fillStyle = cssVar("--panel-2");
    ctx.fillRect(g.padL, L.top, g.plotW, lane);
    ctx.fillStyle = cssVar("--grid-label");
    ctx.fillText(L.label, g.padL - 6, L.top + lane / 2);
    ctx.fillStyle = L.color;
    let start = null;
    const flush = (tEnd) => {
      const x0 = Math.max(xMin, xFn(start)), x1 = Math.min(xMax, xFn(tEnd));
      if (x1 > x0) ctx.fillRect(x0, L.top, x1 - x0, lane);
    };
    for (const r of pts) {
      const on = r[L.idx] === 1;
      if (on && start === null) start = r[0];
      if (!on && start !== null) { flush(r[0]); start = null; }
    }
    if (start !== null && pts.length) flush(pts[pts.length - 1][0]);
  }
  if (pts.length && pts[pts.length - 1][channels.length + 1] === null) {
    ctx.textAlign = "center";
    ctx.fillStyle = cssVar("--grid-label");
    ctx.fillText("no solenoid data yet: picks detected from the pressure drop", g.padL + g.plotW / 2, g.solTop + g.solH / 2);
  }
}
