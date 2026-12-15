"use strict";

const $ = (sel) => document.querySelector(sel);
const COLORS = ["#4fc3f7", "#ff8a65", "#81c784", "#ba68c8", "#ffd54f",
                "#4db6ac", "#f06292", "#a1887f", "#90a4ae", "#dce775"];
const Y_MIN = 0, Y_MAX = 160, KEEP_S = 65;

let channels = [];        // channel names currently streamed
let rows = [];            // [t, p1..pn, vac, eject], oldest first
let latestT = 0;
let picks = [];           // recent pick start times
let sweep = null;         // {t0} while the heart-monitor dot is sweeping
let echoes = [];          // [{t0, pts}] finished sweeps, oldest first
let paused = false;
// Display delay (to line up with CCTV). Incoming data waits in `pending` until it is
// `delayS` old, then is released into `rows` as if it had just arrived. Display only:
// the Pi records exactly as before.
let pending = [];         // rows received but not shown yet, oldest first
let pendingPicks = [];
let delayOn = pref("delayOn", "0") === "1";
let delayS = Math.min(60, Math.max(0, parseFloat(pref("delayS", "3")) || 0));
let clockOffsets = [];    // recent (newest Pi time - browser time) per batch
let viewCfg = { sweep_s: 2.5, history_pct: 15, echoes: 10 };
let view = pref("view", "heart");
let layout = pref("layout", "overlay");
let settingsLoaded = false;
let lastStatus = null;

function pref(key, fallback) {
  try { return localStorage.getItem("pmtemp." + key) || fallback; } catch (e) { return fallback; }
}
function savePref(key, value) {
  try { localStorage.setItem("pmtemp." + key, value); } catch (e) { /* private window */ }
}

// first index with rows[i][0] >= t
function idx(t) {
  let lo = 0, hi = rows.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (rows[mid][0] < t) lo = mid + 1; else hi = mid;
  }
  return lo;
}

// ---------------------------------------------------------------- picks / sweeps
function endSweep(t1) {
  const pts = rows.slice(idx(sweep.t0), idx(t1 + 1e-6));
  echoes.push({ t0: sweep.t0, pts });
  while (echoes.length > viewCfg.echoes) echoes.shift();
  sweep = null;
}

function settleSweep() {
  if (sweep && latestT >= sweep.t0 + viewCfg.sweep_s) endSweep(sweep.t0 + viewCfg.sweep_s);
}

function onPick(t) {
  if (picks.length && t <= picks[picks.length - 1]) return;
  picks.push(t);
  if (picks.length > 50) picks.shift();
  if (sweep) endSweep(Math.min(t, sweep.t0 + viewCfg.sweep_s));  // option B: cut short
  sweep = { t0: t };
  settleSweep();  // picks from history become echoes straight away
}

// ---------------------------------------------------------------- stream
function connect() {
  const es = new EventSource("/api/stream");
  es.addEventListener("config", (e) => {
    const c = JSON.parse(e.data);
    channels = c.channels;
    rows = []; picks = []; echoes = []; sweep = null;
    pending = []; pendingPicks = [];
    buildLegend();
  });
  es.addEventListener("data", (e) => {
    const d = JSON.parse(e.data);
    const n = channels.length + 3;
    for (const r of d.rows) if (r.length === n) pending.push(r);
    for (const t of d.picks || []) pendingPicks.push(t);
    if (pending.length) {
      clockOffsets.push(pending[pending.length - 1][0] - Date.now() / 1000);
      if (clockOffsets.length > 25) clockOffsets.shift();
    }
    release();
  });
  es.onerror = () => setPill("#pill-source", "reconnecting…", "bad");
}

// Pi time "now", estimated from the browser clock and recent batches.
function piNow() {
  return clockOffsets.length ? Date.now() / 1000 + Math.max(...clockOffsets) : Infinity;
}

// Move data that is old enough into the chart.
function release() {
  const cutoff = delayOn ? piNow() - delayS : Infinity;
  let k = 0;
  while (k < pending.length && pending[k][0] <= cutoff) k++;
  if (k) {
    for (let i = 0; i < k; i++) rows.push(pending[i]);
    pending.splice(0, k);
    latestT = rows[rows.length - 1][0];
  }
  let j = 0;
  while (j < pendingPicks.length && pendingPicks[j] <= cutoff) onPick(pendingPicks[j++]);
  if (j) pendingPicks.splice(0, j);
  if (!k && !j) return;
  settleSweep();
  const cut = idx(latestT - KEEP_S);
  if (cut) rows.splice(0, cut);
}

// ---------------------------------------------------------------- timestamp overlay
const pad = (n, w = 2) => String(n).padStart(w, "0");
function fmtStamp(t) {
  const d = new Date(t * 1000);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function updateClock() {
  $("#clock-time").textContent = rows.length ? fmtStamp(latestT) : "--:--:--";
  const mode = $("#clock-mode");
  mode.textContent = delayOn ? `DELAYED ${delayS.toFixed(1)} s · NOT LIVE` : "LIVE";
  mode.className = "clock-mode " + (delayOn ? "delayed" : "live");
  $("#clock").classList.toggle("delayed", delayOn);
}

function applyDelay() {
  $("#delay-on").checked = delayOn;
  $("#delay-s").value = delayS;
  $(".delay-ctl").classList.toggle("on", delayOn);
  $(".chart-wrap").classList.toggle("delayed", delayOn);
  savePref("delayOn", delayOn ? "1" : "0");
  savePref("delayS", String(delayS));
  release();      // turning it off (or shortening it) catches straight up
  updateClock();
}
$("#delay-on").onchange = () => { delayOn = $("#delay-on").checked; applyDelay(); };
$("#delay-s").onchange = () => {
  const v = parseFloat($("#delay-s").value);
  delayS = Math.min(60, Math.max(0, isFinite(v) ? v : 0));
  applyDelay();
};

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
    const step = L.h < 90 ? 50 : 20;
    for (let p = Y_MIN; p <= Y_MAX; p += step) {
      const y = Math.round(yOf(L, p)) + 0.5;
      ctx.strokeStyle = cssVar("--grid");
      ctx.beginPath(); ctx.moveTo(g.padL, y); ctx.lineTo(g.padL + g.plotW, y); ctx.stroke();
      ctx.fillStyle = cssVar("--grid-label");
      ctx.fillText(String(p), g.padL - 6, y);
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
  ctx.fillText("kPa", 0, 0);
  ctx.restore();
}

// Draw each channel of pts (array of rows) using xFn(t) -> px.
function drawTraces(g, pts, xFn, alpha, width, xMin, xMax) {
  if (!pts.length) return;
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.lineWidth = width;
  ctx.lineJoin = "round";
  for (let c = 0; c < channels.length; c++) {
    const L = g.laneOf[c];
    ctx.save();
    ctx.beginPath();
    ctx.rect(xMin, L.top - 2, xMax - xMin, L.h + 4);
    ctx.clip();
    ctx.strokeStyle = COLORS[c % COLORS.length];
    ctx.beginPath();
    for (let i = 0; i < pts.length; i++) {
      const x = xFn(pts[i][0]), y = yOf(L, pts[i][1 + c]);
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
  if (rows.length && rows[rows.length - 1][channels.length + 1] === null) {
    ctx.textAlign = "center";
    ctx.fillStyle = cssVar("--grid-label");
    ctx.fillText("no solenoid data yet: picks detected from the pressure drop", g.padL + g.plotW / 2, g.solTop + g.solH / 2);
  }
}

function drawWaiting(g) {
  if (rows.length) return;
  ctx.textAlign = "center";
  ctx.fillStyle = cssVar("--muted");
  ctx.font = "14px system-ui, sans-serif";
  ctx.fillText("waiting for data…", g.padL + g.plotW / 2, g.padT + g.plotH / 2);
}

// ---------------------------------------------------------------- heart monitor
function drawHeart(g) {
  settleSweep();
  const frac = viewCfg.history_pct / 100;
  const xLine = g.padL + frac * g.plotW;
  const xEnd = g.padL + g.plotW;
  const pxps = (g.plotW * (1 - frac)) / viewCfg.sweep_s;
  const histS = (xLine - g.padL) / pxps;
  const anchor = sweep ? sweep.t0 : latestT;
  const xOf = (t) => xLine + (t - anchor) * pxps;

  // live-history zone tint
  ctx.fillStyle = "rgba(255,255,255,0.025)";
  ctx.fillRect(g.padL, g.padT, xLine - g.padL, g.plotH);

  // echoes, oldest faintest
  const maxE = Math.max(1, viewCfg.echoes);
  echoes.forEach((e, i) => {
    const age = echoes.length - 1 - i;
    const alpha = 0.07 + 0.38 * (1 - age / maxE);
    drawTraces(g, e.pts, (t) => xLine + (t - e.t0) * pxps, alpha, 1.2, xLine, xEnd);
  });

  // live trace: history before the anchor plus the sweep so far
  const pts = rows.slice(idx(anchor - histS - 0.05));
  drawTraces(g, pts, xOf, 1, 1.8, g.padL, xEnd);
  drawSolenoids(g, pts, xOf, g.padL, xEnd);

  // "now" line
  ctx.save();
  ctx.strokeStyle = cssVar("--muted");
  ctx.globalAlpha = 0.6;
  ctx.setLineDash([3, 4]);
  ctx.beginPath();
  ctx.moveTo(Math.round(xLine) + 0.5, g.padT);
  ctx.lineTo(Math.round(xLine) + 0.5, g.solTop + g.solH);
  ctx.stroke();
  ctx.restore();

  // glowing dots at the current reading
  if (rows.length) {
    const r = rows[rows.length - 1];
    const x = Math.min(xEnd, xOf(r[0]));
    for (let c = 0; c < channels.length; c++) {
      const col = COLORS[c % COLORS.length];
      const y = yOf(g.laneOf[c], r[1 + c]);
      ctx.save();
      ctx.shadowColor = col;
      ctx.shadowBlur = 14;
      ctx.fillStyle = "#fff";
      ctx.beginPath(); ctx.arc(x, y, 3.2, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = col;
      ctx.globalAlpha = 0.35;
      ctx.beginPath(); ctx.arc(x, y, 7, 0, Math.PI * 2); ctx.fill();
      ctx.restore();
    }
  }

  // time labels relative to the pick start
  ctx.font = "11px system-ui, sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  ctx.fillStyle = cssVar("--grid-label");
  const step = viewCfg.sweep_s <= 3 ? 0.5 : viewCfg.sweep_s <= 8 ? 1 : 2;
  for (let s = 0; s <= viewCfg.sweep_s + 1e-9; s += step) {
    ctx.fillText(s === 0 ? "pick" : `+${+s.toFixed(1)}s`, xLine + s * pxps, g.H - g.padB + 4);
  }
  ctx.fillText(`-${histS.toFixed(2)}s`, g.padL + 14, g.H - g.padB + 4);
}

// ---------------------------------------------------------------- strip chart
function drawStrip(g) {
  const win = +$("#win").value;
  const tStart = latestT - win;
  const xOf = (t) => g.padL + ((t - tStart) / win) * g.plotW;
  const pts = rows.slice(Math.max(0, idx(tStart) - 1));
  drawTraces(g, pts, xOf, 1, 1.6, g.padL, g.padL + g.plotW);
  drawSolenoids(g, pts, xOf, g.padL, g.padL + g.plotW);
  ctx.save();
  ctx.strokeStyle = cssVar("--accent");
  ctx.globalAlpha = 0.35;
  ctx.setLineDash([2, 4]);
  for (const t of picks) {
    if (t < tStart) continue;
    ctx.beginPath(); ctx.moveTo(xOf(t), g.padT); ctx.lineTo(xOf(t), g.padT + g.plotH); ctx.stroke();
  }
  ctx.restore();
  const step = win <= 10 ? 1 : win <= 30 ? 5 : 10;
  ctx.font = "11px system-ui, sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  ctx.fillStyle = cssVar("--grid-label");
  for (let s = 0; s <= win; s += step) ctx.fillText(s === 0 ? "now" : `-${s}s`, xOf(latestT - s), g.H - g.padB + 4);
}

function draw() {
  release();
  if (!paused) {
    updateClock();
    const g = geometry();
    ctx.clearRect(0, 0, g.W, g.H);
    drawGrid(g);
    if (view === "strip") drawStrip(g); else drawHeart(g);
    drawWaiting(g);
  }
  requestAnimationFrame(draw);
}

// ---------------------------------------------------------------- view controls
function applyView() {
  document.querySelectorAll("#view-seg button").forEach((b) => b.classList.toggle("on", b.dataset.view === view));
  document.querySelectorAll("#layout-seg button").forEach((b) => b.classList.toggle("on", b.dataset.layout === layout));
  $("#win-wrap").classList.toggle("hidden", view !== "strip");
}
document.querySelectorAll("#view-seg button").forEach((b) => {
  b.onclick = () => { view = b.dataset.view; savePref("view", view); applyView(); };
});
document.querySelectorAll("#layout-seg button").forEach((b) => {
  b.onclick = () => { layout = b.dataset.layout; savePref("layout", layout); applyView(); };
});
$("#pause").onclick = () => {
  paused = !paused;
  $("#pause").textContent = paused ? "Resume" : "Pause";
};

// ---------------------------------------------------------------- legend
function buildLegend() {
  const el = $("#legend");
  el.innerHTML = "";
  channels.forEach((name, i) => {
    const d = document.createElement("div");
    d.className = "item";
    d.innerHTML = `<span class="sw" style="background:${COLORS[i % COLORS.length]}"></span>
      <span class="name"></span><span class="val" id="lv${i}">–</span><span class="unit">kPa</span>`;
    d.querySelector(".name").textContent = name;
    el.appendChild(d);
  });
  for (const [id, label, color] of [["lvac", "vacuum", "--vac"], ["lej", "blow-off", "--eject"]]) {
    const d = document.createElement("div");
    d.className = "sol";
    d.innerHTML = `<span class="dot" id="${id}" data-color="${color}"></span>${label}`;
    el.appendChild(d);
  }
}

function updateLegend() {
  if (!rows.length) return;
  const r = rows[rows.length - 1];
  channels.forEach((_, i) => {
    const el = document.getElementById(`lv${i}`);
    if (el) el.textContent = r[1 + i].toFixed(1);
  });
  for (const [id, v] of [["lvac", r[channels.length + 1]], ["lej", r[channels.length + 2]]]) {
    const el = document.getElementById(id);
    if (el) el.style.background = v === 1 ? cssVar(el.dataset.color) : "";
  }
  document.querySelectorAll("[data-now-name]").forEach((cell) => {
    const i = channels.indexOf(cell.dataset.nowName);
    cell.textContent = i >= 0 ? r[1 + i].toFixed(2) : "–";
  });
}

// ---------------------------------------------------------------- status
function setPill(sel, text, cls) {
  const el = $(sel);
  el.textContent = text;
  el.className = "pill" + (cls ? " " + cls : "");
}

function fmtDuration(s) {
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return h ? `${h}h ${m}m` : m ? `${m}m ${String(sec).padStart(2, "0")}s` : `${sec}s`;
}

async function pollStatus() {
  try {
    const st = await (await fetch("/api/status")).json();
    lastStatus = st;
    $("#pikpak").textContent = st.pikpak;
    document.title = `PMTemp · ${st.pikpak}`;
    viewCfg = st.view;
    while (echoes.length > viewCfg.echoes) echoes.shift();

    const a = st.adc;
    if (a.error) setPill("#pill-source", "ADC error", "bad");
    else if (a.mode === "replay") setPill("#pill-source", "REPLAY", "warn");
    else if (a.simulated) setPill("#pill-source", "SIMULATED", "warn");
    else setPill("#pill-source", "AD HAT live", "ok");
    setPill("#pill-rate", a.error ? "" : `${a.rate_actual} / ${a.rate_target} Hz`,
            a.rate_actual && a.rate_actual < a.rate_target * 0.9 ? "warn" : "");

    const banner = $("#banner");
    if (a.error) {
      banner.className = "banner bad";
      banner.textContent = `ADC problem: ${a.error} (retrying)`;
    } else if (a.mode === "replay") {
      banner.className = "banner warn";
      banner.textContent = `Replaying ${a.replay_file} on a loop. This is recorded data, not live.`;
    } else if (a.simulated) {
      banner.className = "banner warn";
      banner.textContent = "Simulated data. The AD HAT isn't being read, so these traces are not real.";
    } else banner.className = "banner hidden";

    const gaps = picks.slice(-6).map((t, i, arr) => (i ? t - arr[i - 1] : null)).filter((x) => x);
    const avg = gaps.length ? gaps.reduce((s, x) => s + x, 0) / gaps.length : null;
    $("#pick-info").textContent = `· ${st.picks.count} picks` +
      (avg ? ` · every ${avg.toFixed(2)} s` : "") + ` · trigger: ${st.picks.trigger}`;

    const rec = st.recording;
    const startBtn = $("#rec-start"), stopBtn = $("#rec-stop");
    if (rec.active) {
      setPill("#pill-rec", `● REC ${fmtDuration(rec.elapsed_s)}`, "rec");
      startBtn.classList.add("hidden");
      stopBtn.classList.remove("hidden");
      $("#rec-bar").style.width = `${Math.min(100, (100 * rec.elapsed_s) / rec.duration_s)}%`;
      $("#rec-msg").textContent = `${rec.name}: ${rec.rows.toLocaleString()} rows, ` +
        `${fmtDuration(rec.duration_s - rec.elapsed_s)} left`;
    } else {
      setPill("#pill-rec", "", "");
      startBtn.classList.remove("hidden");
      stopBtn.classList.add("hidden");
      $("#rec-bar").style.width = "0";
      const last = rec.last;
      $("#rec-msg").textContent = last ? `Last: ${last.name} (${last.why}, ${last.rows.toLocaleString()} rows)` : "";
    }

    showSchedule(st);
    drawDisk(st.disk);
    drawHealth(st.memory, st.cpu_temp_c);
    if (rec.continuous) setPill("#pill-rec", rec.active ? `● REC ${fmtDuration(rec.elapsed_s)} + continuous` : "● REC continuous", "rec");

    const v = st.version;
    const source = a.error ? "error" : a.mode === "replay" ? `replay: ${a.replay_file}`
      : a.simulated ? "simulator" : "AD HAT (ADS1263)";
    const sys = [
      ["Software", v.commit + (v.date ? ` (${v.date})` : "")],
      ["ADC", source],
      ["Channels", a.channels.join(", ") || "none enabled"],
      ["Sample rate", `${a.rate_actual} Hz actual, ${a.rate_target} Hz set` + (a.overruns ? `, ${a.overruns} overruns` : "")],
      ["Solenoids", a.simulated ? "from the simulator / replay file" : st.solenoids.status],
      ["SKU", st.solenoids.sku || "unknown (not heard from ROS1 yet)"],
      ["Up for", fmtDuration(st.uptime_s)],
    ];
    $("#sys").innerHTML = "";
    for (const [k, val] of sys) {
      const dt = document.createElement("dt"); dt.textContent = k;
      const dd = document.createElement("dd"); dd.textContent = val;
      $("#sys").append(dt, dd);
    }
    if (!settingsLoaded) loadSettings();
  } catch (e) {
    setPill("#pill-source", "Pi unreachable", "bad");
  }
}

// ---------------------------------------------------------------- recording
async function post(url, body) {
  const res = await fetch(url, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

$("#rec-start").onclick = async () => {
  try {
    await post("/api/record/start", { minutes: parseFloat($("#rec-min").value) });
    pollStatus(); loadRecordings();
  } catch (e) { $("#rec-msg").textContent = e.message; }
};
$("#rec-stop").onclick = async () => {
  try { await post("/api/record/stop"); } catch (e) { $("#rec-msg").textContent = e.message; }
  pollStatus(); setTimeout(loadRecordings, 500);
};

function fmtSize(b) {
  return b > 1e6 ? `${(b / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1e3))} kB`;
}

let recsSignature = null;

async function loadRecordings() {
  try {
    const list = await (await fetch("/api/recordings")).json();
    const sig = JSON.stringify(list.map((f) => [f.name, f.size, f.active]));
    if (sig === recsSignature) return;  // unchanged: don't reload the previews
    recsSignature = sig;
    const tb = $("#recs tbody");
    tb.innerHTML = "";
    $("#rec-count").textContent = `${list.length} file${list.length === 1 ? "" : "s"}`;
    if (!list.length) {
      tb.innerHTML = `<tr><td colspan="5" class="muted">No recordings yet</td></tr>`;
      return;
    }
    for (const f of list) {
      const tr = document.createElement("tr");
      const name = document.createElement("td");
      const a = document.createElement("a");
      a.href = `/recordings/${encodeURIComponent(f.name)}`;
      a.textContent = f.name;
      name.appendChild(a);
      if (f.active) name.append(" (recording…)");
      const prev = document.createElement("td");
      prev.className = "thumb";
      if (!f.active) {
        const img = document.createElement("img");
        img.loading = "lazy";
        img.alt = "";
        img.src = `/thumb/${encodeURIComponent(f.name)}?v=${Math.round(f.mtime)}`;
        img.onerror = () => img.remove();
        const link = document.createElement("a");
        link.href = a.href;
        link.appendChild(img);
        prev.appendChild(link);
      }
      const size = document.createElement("td"); size.className = "num"; size.textContent = fmtSize(f.size);
      const when = document.createElement("td"); when.textContent = new Date(f.mtime * 1000).toLocaleString();
      const act = document.createElement("td");
      if (!f.active) {
        const del = document.createElement("button");
        del.className = "link"; del.type = "button"; del.textContent = "Delete";
        del.onclick = async () => {
          if (!confirm(`Delete ${f.name}? This can't be undone.`)) return;
          try { await post("/api/recordings/delete", { name: f.name }); } catch (e) { alert(e.message); }
          recsSignature = null;
          loadRecordings();
        };
        act.appendChild(del);
      }
      tr.append(name, prev, size, when, act);
      tb.appendChild(tr);
    }
  } catch (e) { /* status pill already shows connectivity */ }
}

// ---------------------------------------------------------------- timetable
const DAYS = ["M", "T", "W", "T", "F", "S", "S"];
const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
let schedule = [];

function renderSchedule() {
  const tb = $("#sched tbody");
  tb.innerHTML = "";
  if (!schedule.length) {
    tb.innerHTML = `<tr><td colspan="6" class="muted">No slots. Press "Add slot".</td></tr>`;
    return;
  }
  schedule.forEach((r, i) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td><input type="checkbox" data-k="enabled"></td>
      <td><span class="days"></span></td>
      <td><input type="time" data-k="start"></td>
      <td><input type="number" min="0.1" max="240" step="0.5" data-k="minutes"></td>
      <td><input type="checkbox" data-k="only_picking"></td>
      <td><button type="button" class="link" title="Remove this slot">Remove</button></td>`;
    const en = tr.querySelector('[data-k="enabled"]');
    en.checked = r.enabled;
    en.onchange = () => { r.enabled = en.checked; };
    const st = tr.querySelector('[data-k="start"]');
    st.value = r.start;
    st.onchange = () => { r.start = st.value; };
    const mi = tr.querySelector('[data-k="minutes"]');
    mi.value = r.minutes;
    mi.onchange = () => { r.minutes = mi.value; };
    const op = tr.querySelector('[data-k="only_picking"]');
    op.checked = r.only_picking;
    op.onchange = () => { r.only_picking = op.checked; };
    const days = tr.querySelector(".days");
    DAYS.forEach((label, d) => {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = label;
      b.title = DAY_NAMES[d];
      b.classList.toggle("on", r.days.includes(d));
      b.onclick = () => {
        r.days = r.days.includes(d) ? r.days.filter((x) => x !== d) : [...r.days, d].sort();
        b.classList.toggle("on", r.days.includes(d));
      };
      days.appendChild(b);
    });
    tr.querySelector(".link").onclick = () => { schedule.splice(i, 1); renderSchedule(); };
    tb.appendChild(tr);
  });
}

$("#sched-add").onclick = () => {
  schedule.push({ enabled: true, days: [0, 1, 2, 3, 4], start: "08:00", minutes: 5, only_picking: true });
  renderSchedule();
};

$("#sched-save").onclick = async () => {
  const msg = $("#sched-msg");
  try {
    await post("/api/settings", { schedule, pick_wait_min: $("#pick-wait").value });
    msg.textContent = "Saved.";
    pollStatus();
  } catch (e) { msg.textContent = `Not saved: ${e.message}`; }
};

async function saveContinuous() {
  try {
    await post("/api/settings", {
      continuous: $("#continuous").checked,
      continuous_split_min: $("#cont-split").value,
      continuous_idle_min: $("#cont-idle").value,
    });
    $("#cont-msg").textContent = "";
    pollStatus();
  } catch (e) {
    $("#cont-msg").textContent = `Not saved: ${e.message}`;
  }
}
$("#continuous").onchange = saveContinuous;
$("#cont-split").onchange = saveContinuous;
$("#cont-idle").onchange = saveContinuous;

function fmtClock(ts) {
  return new Date(ts * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });
}

function showSchedule(st) {
  const sc = st.schedule, co = st.recording.continuous;
  $("#cont-msg").textContent = co ? `Writing ${co.name}: ${co.rows.toLocaleString()} rows so far`
    : st.recording.continuous_on ? "On: waiting for the robot to pick." : "";
  const next = $("#next-msg");
  if (sc.waiting) {
    next.innerHTML = `<b>Waiting for picks</b> for the ${sc.waiting.label} (until ${fmtClock(sc.waiting.until)})`;
  } else if (sc.next) {
    const n = sc.next;
    next.innerHTML = `Next: <b></b>`;
    next.querySelector("b").textContent = `${n.text}, ${+n.minutes} min` + (n.only_picking ? ", once picking starts" : "");
  } else {
    next.textContent = "Nothing scheduled.";
  }
  const ul = $("#sched-log");
  ul.innerHTML = "";
  if (!sc.log.length) ul.innerHTML = `<li class="muted">Nothing yet</li>`;
  for (const e of sc.log) {
    const li = document.createElement("li");
    const t = document.createElement("time");
    t.textContent = fmtClock(e.at);
    li.append(t, e.text);
    ul.appendChild(li);
  }
}

// ---------------------------------------------------------------- settings
async function loadReplayFiles(selected) {
  const sel = $('[name="replay_file"]');
  try {
    const files = await (await fetch("/api/replay-files")).json();
    sel.innerHTML = `<option value="">(none)</option>`;
    for (const f of files) {
      const o = document.createElement("option");
      o.value = f; o.textContent = f;
      sel.appendChild(o);
    }
  } catch (e) { /* ignore */ }
  sel.value = selected || "";
}

async function loadSettings() {
  let s;
  try { s = await (await fetch("/api/settings")).json(); } catch (e) { return; }
  settingsLoaded = true;
  await loadReplayFiles(s.replay_file);
  const form = $("#settings-form");
  for (const el of form.querySelectorAll("[name]")) {
    if (s[el.name] !== undefined) el.value = String(s[el.name]);
  }
  if (!$("#rec-min").value) $("#rec-min").value = s.record_minutes;
  schedule = JSON.parse(JSON.stringify(s.schedule));
  renderSchedule();
  $("#continuous").checked = s.continuous;
  $("#cont-split").value = s.continuous_split_min;
  $("#cont-idle").value = s.continuous_idle_min;
  $("#pick-wait").value = s.pick_wait_min;

  const tb = $("#chan-table tbody");
  tb.innerHTML = "";
  for (const ch of s.channels) {
    const tr = document.createElement("tr");
    tr.className = ch.enabled ? "" : "off";
    tr.innerHTML = `<td>AIN${ch.ain}</td>
      <td><input type="checkbox" data-f="enabled"></td>
      <td><input type="text" data-f="name" maxlength="32"></td>
      <td class="num"><input type="number" step="any" data-f="slope"></td>
      <td class="num"><input type="number" step="any" data-f="intercept"></td>
      <td class="num"><input type="number" step="any" data-f="offset_kpa"></td>
      <td class="num" data-now-name="">–</td>`;
    const en = tr.querySelector('[data-f="enabled"]');
    en.checked = ch.enabled;
    en.onchange = () => { tr.className = en.checked ? "" : "off"; };
    for (const f of ["name", "slope", "intercept", "offset_kpa"]) tr.querySelector(`[data-f="${f}"]`).value = ch[f];
    tr.querySelector("[data-now-name]").dataset.nowName = ch.name;
    tr.dataset.ain = ch.ain;
    tb.appendChild(tr);
  }
}

$("#settings-form").onsubmit = async (e) => {
  e.preventDefault();
  const patch = {};
  for (const el of e.target.querySelectorAll("[name]")) patch[el.name] = el.value;
  patch.channels = [...document.querySelectorAll("#chan-table tbody tr")].map((tr) => ({
    ain: +tr.dataset.ain,
    enabled: tr.querySelector('[data-f="enabled"]').checked,
    name: tr.querySelector('[data-f="name"]').value.trim(),
    slope: tr.querySelector('[data-f="slope"]').value,
    intercept: tr.querySelector('[data-f="intercept"]').value,
    offset_kpa: tr.querySelector('[data-f="offset_kpa"]').value,
  }));
  const msg = $("#settings-msg");
  try {
    await post("/api/settings", patch);
    msg.textContent = "Saved.";
    settingsLoaded = false;
    pollStatus();
  } catch (err) {
    msg.textContent = `Not saved: ${err.message}`;
  }
};

$("#replay-upload").onchange = async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const msg = $("#settings-msg");
  try {
    const res = await fetch("/api/replay/upload", {
      method: "POST", headers: { "X-Filename": encodeURIComponent(file.name) }, body: file,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || res.statusText);
    await loadReplayFiles(data.name);
    $('[name="adc_mode"]').value = "replay";
    msg.textContent = `Uploaded ${data.name}. Press Save settings to replay it.`;
  } catch (err) {
    msg.textContent = `Upload failed: ${err.message}`;
  }
  e.target.value = "";
};

// ---------------------------------------------------------------- disk pie
function fmtMB(mb) {
  if (mb >= 1000) return `${(mb / 1000).toFixed(mb >= 10000 ? 0 : 1)} GB`;
  if (mb >= 1) return `${mb.toFixed(0)} MB`;
  return `${Math.max(0, mb * 1000).toFixed(0)} kB`;
}

let diskSig = null;

function drawDisk(d) {
  const rec = Math.max(0, d.recordings_mb);
  const other = Math.max(0, d.used_mb - rec);
  const free = Math.max(0, d.free_mb);
  const whole = rec + other + free || 1;
  const sig = [Math.round(rec), Math.round(other / 100), Math.round(free / 100)].join();
  if (sig === diskSig) return;
  diskSig = sig;

  const slices = [
    { label: "PMTemp recordings", mb: rec, color: cssVar("--accent"),
      note: `${d.recordings_files} file${d.recordings_files === 1 ? "" : "s"}` },
    { label: "Other files on the Pi", mb: other, color: "#5d6b7c" },
    { label: "Free", mb: free, color: cssVar("--line") },
  ];
  // Angles; a non-empty recordings slice gets at least 4° so it stays visible.
  const MIN = (4 / 360) * Math.PI * 2;
  let angles = slices.map((s) => (s.mb / whole) * Math.PI * 2);
  if (rec > 0 && angles[0] < MIN) { angles[1] -= MIN - angles[0]; angles[0] = MIN; }

  const svg = $("#disk-pie");
  const cx = 60, cy = 60, R = 56, r = 34;
  const pt = (rad, a) => [cx + rad * Math.sin(a), cy - rad * Math.cos(a)];
  let a0 = 0, html = "";
  slices.forEach((s, i) => {
    const a1 = a0 + angles[i];
    if (angles[i] <= 0) return;
    const big = angles[i] > Math.PI ? 1 : 0;
    const full = angles[i] >= Math.PI * 2 - 1e-6;
    const end = full ? a1 - 1e-4 : a1;
    const [x0, y0] = pt(R, a0), [x1, y1] = pt(R, end), [x2, y2] = pt(r, end), [x3, y3] = pt(r, a0);
    const pct = ((s.mb / whole) * 100).toFixed(s.mb / whole < 0.01 ? 2 : 0);
    html += `<path d="M${x0},${y0} A${R},${R} 0 ${big} 1 ${x1},${y1} L${x2},${y2} A${r},${r} 0 ${big} 0 ${x3},${y3} Z"
      fill="${s.color}"><title>${s.label}: ${fmtMB(s.mb)} (${pct}%)</title></path>`;
    a0 = a1;
  });
  const freePct = Math.round((free / whole) * 100);
  html += `<text x="60" y="58" text-anchor="middle" font-size="20" font-weight="600" fill="${cssVar("--text")}">${freePct}%</text>
    <text x="60" y="74" text-anchor="middle" font-size="11" fill="${cssVar("--muted")}">free</text>`;
  svg.innerHTML = html;

  const ul = $("#disk-legend");
  ul.innerHTML = "";
  for (const s of slices) {
    const li = document.createElement("li");
    li.innerHTML = `<span class="sw" style="background:${s.color}"></span><span></span><span class="v"></span>`;
    li.children[1].textContent = s.label;
    li.children[2].textContent = fmtMB(s.mb);
    ul.appendChild(li);
    if (s.note) {
      const n = document.createElement("li");
      n.className = "note";
      n.innerHTML = `<span class="sw"></span>`;
      n.append(s.note + ", kept " + (lastStatus && lastStatus.retention_days ? lastStatus.retention_days : 30) + " days");
      ul.appendChild(n);
    }
  }
  const total = document.createElement("li");
  total.className = "note";
  total.innerHTML = `<span class="sw"></span>`;
  total.append(`Card size ${fmtMB(d.total_mb)}`);
  ul.appendChild(total);
}

// ---------------------------------------------------------------- RAM and CPU temperature
function setMeter(id, value, pct, level, note) {
  const el = $(id);
  el.className = `meter ${level}`;
  el.querySelector("b").textContent = value;
  el.querySelector(".meter-track > div").style.width = `${Math.max(0, Math.min(100, pct))}%`;
  el.querySelector(".meter-note").textContent = note;
}

function drawHealth(mem, temp) {
  if (mem) {
    const pct = (100 * mem.used_mb) / mem.total_mb;
    setMeter("#ram", `${Math.round(pct)}%`, pct, pct >= 90 ? "bad" : pct >= 75 ? "warn" : "",
      `${fmtMB(mem.used_mb)} of ${fmtMB(mem.total_mb)} used`);
  } else setMeter("#ram", "–", 0, "", "Not available");

  // A Pi slows its CPU down from 80 °C. The bar runs 0-100 °C.
  if (temp != null) {
    setMeter("#cpu-temp", `${temp.toFixed(1)} °C`, temp, temp >= 80 ? "bad" : temp >= 70 ? "warn" : "",
      temp >= 80 ? "Too hot: the Pi slows down" : temp >= 70 ? "Getting hot" : "Normal");
  } else setMeter("#cpu-temp", "–", 0, "", "No sensor on this computer");
}

// ---------------------------------------------------------------- software update

async function waitForRestart(oldCommit) {
  const msg = $("#update-msg");
  const t0 = Date.now();
  while (Date.now() - t0 < 90000) {
    await new Promise((r) => setTimeout(r, 2000));
    try {
      const st = await (await fetch("/api/status")).json();
      if (st.uptime_s < 30 || st.version.commit !== oldCommit) {
        msg.textContent += "\nRestarted. Reloading the page…";
        setTimeout(() => location.reload(), 1000);
        return;
      }
    } catch (e) { /* still restarting */ }
  }
  msg.textContent += "\nIt's taking a while to come back. Try refreshing the page in a minute.";
}

function updateStarted(res) {
  const msg = $("#update-msg");
  msg.textContent = `Updating ${res.from} → ${res.to}` +
    (res.changes && res.changes.length ? `\n• ${res.changes.slice(0, 8).join("\n• ")}` : "") +
    "\nRestarting PMTemp…";
  waitForRestart(res.from);
}

$("#update-btn").onclick = async () => {
  const msg = $("#update-msg");
  const busy = lastStatus && (lastStatus.recording.active || lastStatus.recording.continuous);
  if (busy && !confirm("A recording is running. Updating will stop it (the file is kept) and restart PMTemp. Carry on?")) return;
  const btn = $("#update-btn");
  btn.disabled = true;
  msg.textContent = "Checking GitHub for a newer version…";
  try {
    const res = await post("/api/update");
    if (res.status === "up_to_date") msg.textContent = `Already up to date (${res.commit}).`;
    else updateStarted(res);
  } catch (e) {
    msg.textContent = `Update failed: ${e.message}`;
  }
  btn.disabled = false;
};

$("#update-zip").onchange = async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const msg = $("#update-msg");
  msg.textContent = "Uploading…";
  try {
    const res = await fetch("/api/update/upload", { method: "POST", body: file });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || res.statusText);
    updateStarted(data);
  } catch (err) {
    msg.textContent = `Upload failed: ${err.message}`;
  }
  e.target.value = "";
};

// ---------------------------------------------------------------- start
applyView();
applyDelay();
connect();
pollStatus();
loadRecordings();
setInterval(pollStatus, 1500);
setInterval(loadRecordings, 10000);
setInterval(updateLegend, 150);
requestAnimationFrame(draw);
