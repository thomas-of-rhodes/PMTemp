"use strict";
// The History page: the recording CSVs, shown as one timeline. `pos` is the moment
// being looked at. Data is fetched in CHUNK_S pieces around it as needed.

const CHUNK_S = 30, MAX_CHUNKS = 40;
const query = new URLSearchParams(location.search);
const source = query.get("file");     // a CSV from somewhere else, or null for this robot
const srcParam = source ? `&file=${encodeURIComponent(source)}` : "";

let channels = [];
let view = pref("histView", "heart");
let layout = pref("layout", "overlay");
let viewCfg = { sweep_s: 2.5, history_pct: 15, echoes: 10 };
let pos = null;                       // seconds since 1970
let playing = false, lastFrame = 0;
let range = { first: null, last: null };
let day = null;                       // {from, to, spans, picks} for the day around pos
let dayLoading = null;
const chunks = new Map();             // chunk number -> {segments, at, partial, loading}
let segNow = null;                    // the segment pos is in
let dirty = true;

async function getJSON(url) {
  const res = await fetch(url);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}
const say = (text) => { $("#msg").textContent = text || ""; };

// first index in a sorted list with key(list[i]) >= t
function lower(list, t, key = (x) => x) {
  let lo = 0, hi = list.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (key(list[mid]) < t) lo = mid + 1; else hi = mid;
  }
  return lo;
}
const rowT = (r) => r[0];

// ---------------------------------------------------------------- data
// Fetch what's missing between a and b. True once all of it has arrived.
function needChunks(a, b) {
  let ready = true;
  for (let k = Math.floor(a / CHUNK_S); k <= Math.floor(b / CHUNK_S); k++) {
    const c = chunks.get(k);
    if (!c || !c.segments) ready = false;
    if (c && c.loading) continue;
    // A piece that was still being recorded (or failed) is fetched again after a while.
    if (!c || (c.partial && Date.now() - c.at > 1000)) fetchChunk(k, c);
  }
  return ready;
}

async function fetchChunk(k, old) {
  chunks.set(k, { ...(old || {}), loading: true });
  const from = k * CHUNK_S, to = from + CHUNK_S, at = Date.now();
  try {
    const d = await getJSON(`/api/history/window?from=${from}&to=${to}${srcParam}`);
    // Clocks here and on the Pi can differ a little, hence the wide margin.
    chunks.set(k, { segments: d.segments, at, partial: !source && to > at / 1000 - 60 });
  } catch (e) {
    chunks.set(k, { segments: old && old.segments, at, partial: true });
    say(`Could not load: ${e.message}`);
  }
  if (chunks.size > MAX_CHUNKS) {
    const here = pos / CHUNK_S;
    const far = [...chunks.keys()].sort((x, y) => Math.abs(y - here) - Math.abs(x - here));
    for (const key of far.slice(0, chunks.size - MAX_CHUNKS)) chunks.delete(key);
  }
  dirty = true;
}

function segmentAt(t) {
  const c = chunks.get(Math.floor(t / CHUNK_S));
  return ((c && c.segments) || []).find((s) => t >= s.start - 0.05 && t <= s.end + 0.05) || null;
}

// Loaded rows from a up to b that have the same channels as the ones on show.
function rowsBetween(a, b) {
  const out = [];
  for (let k = Math.floor(a / CHUNK_S); k <= Math.floor(b / CHUNK_S); k++) {
    const c = chunks.get(k);
    for (const s of (c && c.segments) || []) {
      if (s.channels.join() !== channels.join()) continue;
      const j = lower(s.rows, b, rowT);
      for (let n = lower(s.rows, a, rowT); n < j; n++) out.push(s.rows[n]);
    }
  }
  return out;
}

function dayBounds(t) {
  const d = new Date(t * 1000);
  return [new Date(d.getFullYear(), d.getMonth(), d.getDate()) / 1000,
          new Date(d.getFullYear(), d.getMonth(), d.getDate() + 1) / 1000];
}

// The day around t, plus half an hour either side so picks near midnight still work.
function loadDay(t, force) {
  const [from, to] = dayBounds(t);
  if (!force && day && day.from === from) return Promise.resolve();
  if (dayLoading && dayLoading.from === from) return dayLoading.promise;
  const mine = { from };
  mine.promise = (async () => {
    try {
      const d = await getJSON(`/api/history/day?from=${from - 1800}&to=${to + 1800}${srcParam}`);
      if (dayLoading === mine) day = { from, to, ...d };
      dirty = true;
    } catch (e) { say(`Could not load the day: ${e.message}`); }
    if (dayLoading === mine) dayLoading = null;
  })();
  dayLoading = mine;
  return mine.promise;
}

const pickList = () => (day && day.picks) || [];
// Start of the pick that is under way, or last happened, at t.
function pickAt(t) {
  const list = pickList(), i = lower(list, t + 0.0005);
  return i ? list[i - 1] : null;
}
function nextPickAfter(t) {
  const list = pickList();
  return list[lower(list, t + 0.0005)] ?? Infinity;
}
// When the sweep of the pick that started at p is over
const sweepEnd = (p) => Math.min(p + viewCfg.sweep_s, nextPickAfter(p));
// The pick on show, if there is one
function currentPick() {
  const p = pickAt(pos);
  return p !== null && pos - p <= viewCfg.sweep_s ? p : null;
}

// ---------------------------------------------------------------- moving about
function moveTo(t) {
  pos = t;
  dirty = true;
  needChunks(t - 45, t + 8);
  return loadDay(t);
}

// Show a whole pick: the dots stop where the sweep ends.
async function showPick(p) {
  say("");
  followPick(p).catch((e) => say(e.message));
  setPlaying(false);
  await moveTo(p);
  pos = sweepEnd(p) - 0.001;
  dirty = true;
  saveLink();
}

async function step(dir) {
  if (pos === null) return;
  const inTiles = stepInTiles(currentPick() ?? pos, dir);
  if (inTiles) return showPick(inTiles.t);
  if (inTiles === null) return say("That's the last of the picks shown below.");
  try {
    const { t } = await getJSON(`/api/history/pick?t=${currentPick() ?? pos}&dir=${dir}${srcParam}`);
    if (t === null) return say(dir === "next" ? "That's the newest pick." : "That's the oldest pick.");
    if (day && t >= day.from && t < day.to && !pickList().some((p) => Math.abs(p - t) < 0.005)) await loadDay(t, true);
    await showPick(t);
  } catch (e) { say(e.message); }
}

async function latest() {
  try {
    await refreshRange();
    // The newest pick that has been recorded to the end, else one still under way
    for (const before of [(range.last || 0) - viewCfg.sweep_s, 1e11]) {
      const { t } = await getJSON(`/api/history/pick?t=${before}&dir=prev${srcParam}`);
      if (t === null) continue;
      await loadDay(t, true);
      return await showPick(t);
    }
    if (range.last) await goTo(range.last); else showEmpty();
  } catch (e) { say(e.message); }
}

// Go to a moment: the pick under way then, or the moment itself if there wasn't one.
async function goTo(t) {
  say("");
  setPlaying(false);
  await moveTo(t);
  const p = currentPick();
  if (p !== null) return showPick(p);
  saveLink();
}

function showEmpty() {
  const g = $("#gap");
  g.classList.remove("hidden");
  g.querySelector("b").textContent = "No recordings yet";
  g.querySelector("span").textContent = "History fills up by itself while the robot is picking.";
}

// Keep the address bar pointing at what is on show.
function saveLink() {
  if (pos === null) return;
  history.replaceState(null, "", `/history?t=${stampParam(currentPick() ?? pos)}${srcParam}`);
}

function setPlaying(on) {
  if (on && pos !== null) {
    // If the pick has already been shown to the end, start it again
    const p = currentPick();
    if (p !== null && pos >= sweepEnd(p) - 0.01) pos = p - 0.3;
  }
  const stopped = playing && !on;
  playing = on;
  if (stopped) saveLink();
  lastFrame = performance.now();
  $("#play").textContent = on ? "Pause" : "Play";
  dirty = true;
}

// ---------------------------------------------------------------- charts
let toTime = null;       // px -> time while a pick is on show; null when dragging pans instead
let pxPerS = 1;

function drawDots(g, r, x) {
  for (let c = 0; c < channels.length; c++) {
    ctx.beginPath();
    ctx.arc(x, yOf(g.laneOf[c], r[1 + c]), 4.5, 0, Math.PI * 2);
    ctx.fillStyle = traceColor(c);
    ctx.fill();
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = "#fff";
    ctx.stroke();
  }
}

function drawLine(g, x, color, dash, alpha = 1) {
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.strokeStyle = color;
  ctx.setLineDash(dash);
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(Math.round(x) + 0.5, g.padT);
  ctx.lineTo(Math.round(x) + 0.5, g.solTop + g.solH);
  ctx.stroke();
  ctx.restore();
}

function drawLabels(g, items) {
  ctx.font = "11px system-ui, sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  ctx.fillStyle = cssVar("--grid-label");
  for (const [x, text] of items) ctx.fillText(text, x, g.H - g.padB + 4);
}

// Where a channel starts to count as weak, in the run on show
function drawLimit(g) {
  const s = runSet && runSet.summary, p = currentPick();
  if (!s || s.limit_kpa === null || p === null || !findPick(runSet.items, p)) return;
  ctx.save();
  ctx.strokeStyle = ctx.fillStyle = "rgba(198,40,40,.6)";
  ctx.setLineDash([5, 4]);
  ctx.font = "11px system-ui, sans-serif";
  ctx.textAlign = "right";
  ctx.textBaseline = "bottom";
  g.lanes.forEach((L, i) => {
    const y = Math.round(yOf(L, s.limit_kpa)) + 0.5;
    ctx.beginPath(); ctx.moveTo(g.padL, y); ctx.lineTo(g.padL + g.plotW, y); ctx.stroke();
    if (!i) ctx.fillText("weak above this line", g.padL + g.plotW - 4, y - 1);
  });
  ctx.restore();
}

// The last row at pos, unless the recording has a hole there
function rowAtPos(pts) {
  const r = pts[lower(pts, pos + 0.0005, rowT) - 1];
  return r && pos - r[0] < 1 ? r : null;
}

// Same layout as live: some ambient, then the pick from its start, over faint earlier picks.
// What comes after the dots is drawn pale, so the whole pick can be seen at once.
function drawHeart(g) {
  const frac = viewCfg.history_pct / 100, sweep = viewCfg.sweep_s;
  const xLine = g.padL + frac * g.plotW, xEnd = g.padL + g.plotW;
  pxPerS = (g.plotW * (1 - frac)) / sweep;
  const scale = pxPerS, histS = (xLine - g.padL) / scale;
  const p = currentPick(), anchor = p ?? pos, end = p === null ? pos : sweepEnd(p);
  const xOf = (t) => xLine + (t - anchor) * scale;
  toTime = p === null ? null : (x) => Math.max(p, Math.min(end - 0.001, p + (x - xLine) / scale));

  ctx.fillStyle = "rgba(0,0,0,0.03)";
  ctx.fillRect(g.padL, g.padT, xLine - g.padL, g.plotH);

  const list = pickList(), upto = lower(list, anchor - 0.0005);
  const earlier = list.slice(Math.max(0, upto - viewCfg.echoes), upto).filter((e) => e > anchor - 60);
  earlier.forEach((e, i) => {
    const alpha = 0.06 + 0.2 * ((i + 1) / earlier.length);
    drawTraces(g, rowsBetween(e, sweepEnd(e)), (t) => xLine + (t - e) * scale, alpha, 1.1, xLine, xEnd);
  });

  const all = rowsBetween(anchor - histS - 0.05, Math.max(end, pos) + 0.0005);
  drawTraces(g, all, xOf, 0.3, 1.8, g.padL, xEnd);
  drawTraces(g, all.slice(0, lower(all, pos + 0.0005, rowT)), xOf, 1, 2, g.padL, xEnd);
  drawSolenoids(g, all, xOf, g.padL, xEnd);
  drawLine(g, xLine, cssVar("--muted"), [3, 4]);
  const r = rowAtPos(all);
  if (r) drawDots(g, r, xOf(r[0]));

  const step = sweep <= 3 ? 0.5 : sweep <= 8 ? 1 : 2, marks = [[g.padL + 14, `-${histS.toFixed(2)}s`]];
  if (p !== null) for (let s = 0; s <= sweep + 1e-9; s += step) marks.push([xLine + s * scale, s ? `+${+s.toFixed(1)}s` : "pick"]);
  drawLabels(g, marks);
  return r;
}

// pos is in the middle; dragging moves the chart.
function drawStrip(g) {
  const win = +$("#win").value, t0 = pos - win / 2;
  pxPerS = g.plotW / win;
  toTime = null;
  const xOf = (t) => g.padL + (t - t0) * pxPerS, xEnd = g.padL + g.plotW;
  const pts = rowsBetween(t0 - 0.1, t0 + win + 0.1);
  let from = 0;
  for (let i = 1; i <= pts.length; i++) {  // don't draw a line across a hole in the recording
    if (i === pts.length || pts[i][0] - pts[i - 1][0] > 1) {
      drawTraces(g, pts.slice(from, i), xOf, 1, 1.7, g.padL, xEnd);
      from = i;
    }
  }
  drawSolenoids(g, pts, xOf, g.padL, xEnd);
  const list = pickList();
  for (let i = lower(list, t0); i < list.length && list[i] <= t0 + win; i++) {
    drawLine(g, xOf(list[i]), cssVar("--accent"), [2, 4], 0.6);
  }
  drawLine(g, xOf(pos), cssVar("--text"), []);
  const r = rowAtPos(pts);
  if (r) drawDots(g, r, xOf(r[0]));
  const step = win <= 10 ? 1 : win <= 30 ? 5 : 10, marks = [];
  for (let t = Math.ceil(t0 / step) * step; t <= t0 + win; t += step) marks.push([xOf(t), fmtStamp(t).slice(11)]);
  drawLabels(g, marks);
  return r;
}

// ---------------------------------------------------------------- timelines
function drawTimeline(cv, from, to, near) {
  const dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight;
  cv.width = Math.round(W * dpr);
  cv.height = Math.round(H * dpr);
  const c = cv.getContext("2d");
  c.setTransform(dpr, 0, 0, dpr, 0, 0);
  const x = (t) => ((t - from) / (to - from)) * W, barH = H - 16;
  c.fillStyle = cssVar("--panel-2");
  c.fillRect(0, 0, W, barH);
  c.font = "11px system-ui, sans-serif";
  c.textAlign = "center";
  c.textBaseline = "middle";
  if (day) {
    const spans = day.spans.filter(([a, b]) => b > from && a < to);
    c.fillStyle = testLook ? "#bcd9f3" : "#b9e0d0";
    for (const [a, b] of spans) {
      const x0 = x(Math.max(a, from));
      c.fillRect(x0, 0, Math.max(1.5, x(Math.min(b, to)) - x0), barH);
    }
    // Name the gaps that are wide enough, up to now
    c.fillStyle = cssVar("--grid-label");
    const now = Math.min(to, Math.max(from, Date.now() / 1000));
    let at = from;
    for (const [a, b] of [...spans, [now, now]]) {
      if (x(a) - x(at) > 80) c.fillText("not picking", (x(a) + x(at)) / 2, barH / 2);
      at = Math.max(at, b);
    }
  }
  if (near) {
    const list = pickList();
    c.fillStyle = cssVar("--accent");
    for (let i = lower(list, from); i < list.length && list[i] <= to; i++) c.fillRect(x(list[i]), 6, 1, barH - 12);
  }
  c.fillStyle = cssVar("--grid-label");
  c.textBaseline = "top";
  const step = near ? 300 : W < 700 ? 4 * 3600 : 2 * 3600;
  for (let t = near ? Math.ceil(from / step) * step : from; t <= to; t += step) {
    const px = x(t);
    if (px < 16 || px > W - 16) continue;
    c.fillRect(px, barH, 1, 3);
    c.fillText(fmtStamp(t).slice(11, 16), px, barH + 4);
  }
  c.fillStyle = cssVar("--danger");
  c.fillRect(x(pos) - 1, 0, 2, barH);
}

const nearRange = () => [pos - 900, pos + 900];
for (const [id, limits] of [["#tl-near", nearRange], ["#tl-day", () => [day.from, day.to]]]) {
  $(id).onclick = (e) => {
    if (pos === null || !day) return;
    const [a, b] = limits();
    goTo(a + (e.offsetX / e.target.clientWidth) * (b - a));
  };
}

// ---------------------------------------------------------------- everything around the chart
function buildLegend() {
  const el = $("#legend");
  el.innerHTML = "";
  channels.forEach((name, i) => {
    const d = document.createElement("div");
    d.className = "item";
    d.innerHTML = `<span class="sw" style="background:${COLORS[i % COLORS.length]}"></span>
      <span class="name"></span><span class="val" id="lv${i}">–</span><span class="unit">vacuum</span>
      <span class="verdict" id="lx${i}"></span>`;
    d.querySelector(".name").textContent = name;
    el.appendChild(d);
  });
}

// % vacuum needs each channel's ambient: the run's, from its picks
function ambientOf(name) {
  const s = runSet && runSet.summary, c = s && s.ambients ? s.channels.indexOf(name) : -1;
  return c >= 0 ? s.ambients[c] : null;
}
axisAmbient = () => (runSet && runSet.summary && runSet.summary.ambient) || null;
const vacuumOf = (info, c) => (info.vac && info.vac[c] !== null && info.vac[c] !== undefined ? `${Math.round(info.vac[c])}% vacuum` : "–");

function showDetails(r, ready) {
  channels.forEach((name, i) => { document.getElementById(`lv${i}`).textContent = r ? fmtVacuum(r[1 + i], ambientOf(name)) : "–"; });
  $("#clock-time").textContent = `${fmtStamp(pos)}.${Math.floor((pos % 1) * 10)}`;
  const p = currentPick(), list = pickList();
  const inDay = day ? list.slice(lower(list, day.from), lower(list, day.to)) : [];
  $("#pick-info").textContent = p === null ? ""
    : `pick ${(lower(inDay, p) + 1).toLocaleString()} of ${inDay.length.toLocaleString()} that day`;
  const info = p === null ? null : pickInfo(p), chip = $("#pick-label");
  showPhotos(p).catch(() => {});
  chip.classList.toggle("hidden", !info);
  if (info) {
    chip.textContent = wordsOf(info);
    chip.style.background = coloursOf(info.test)[info.colour].color;
  }
  channels.forEach((name, i) => {
    const el = document.getElementById(`lx${i}`), c = info ? info.channels.indexOf(name) : -1;
    const ok = c >= 0 && measured(info), plug = ok && info.plugged >> c & 1, weak = ok && info.weak >> c & 1;
    const open = ok && (info.open || 0) >> c & 1, spare = weak && isSpare(name) && !(info.very >> c & 1);
    const unlatched = ok && (info.unlatched || 0) >> c & 1;
    el.className = "verdict" + ((weak && !spare) || open ? " weak" : "");
    el.textContent = !ok ? "" : (plug ? `suspected capped, not counted: held ${vacuumOf(info, c)}` : `${open ? "open, not counted: " : unlatched ? "failed to latch: " : spare ? "weak, secondary: " : weak ? "weak: " : ""}held ${vacuumOf(info, c)}, ${info.pct[c]}% of best`)
      + (unreliable(runSet && runSet.summary, name) ? " · unreliable sensor" : "");
  });
  $("#tl-day-label").textContent = new Date(pos * 1000)
    .toLocaleDateString([], { weekday: "long", day: "numeric", month: "long", year: "numeric" });
  $("#tl-day-info").textContent = day ? `${inDay.length.toLocaleString()} picks` : "loading…";

  const gap = $("#gap"), empty = !r && !segNow;
  gap.classList.toggle("hidden", !empty);
  if (empty) {
    const tooNew = !source && pos > Date.now() / 1000 - 5;
    gap.querySelector("b").textContent = !ready ? "Loading…" : tooNew ? "Still being recorded…" : "Not picking";
    gap.querySelector("span").textContent = ready && !tooNew
      ? "Nothing was recorded at this time. Previous and Next pick jump to the nearest." : "";
  }
  $("#keep").classList.toggle("hidden", p === null || !!source);
  $("#download").classList.toggle("hidden", p === null);
  if (p !== null) {
    $("#keep").textContent = isKept(p) ? "★ Kept" : "Keep pick";
    $("#download").href = `/api/history/pick.csv?t=${p}${srcParam}`;
  }
  const hour = segNow && !source && !segNow.kept;
  $("#download-hour").classList.toggle("hidden", !hour);
  if (hour) $("#download-hour").href = `/recordings/${encodeURIComponent(segNow.file)}`;
  $("#pill-sim").classList.toggle("hidden", !(segNow && segNow.simulated));
  $("#pill-sku").textContent = info && info.sku ? skuName(info.sku) : "";
  if (!$("#at-form").contains(document.activeElement)) {
    $("#at-date").value = fmtStamp(pos).slice(0, 10);
    $("#at-time").value = fmtStamp(pos).slice(11);
  }
}

function frame(now) {
  requestAnimationFrame(frame);
  if (pos === null) return;
  const ready = needChunks(pos - 45, pos + (playing ? 20 : 8));
  if (playing) {
    if (segmentAt(pos) || ready) {  // wait for data rather than run ahead of it
      pos += Math.min(0.25, (now - lastFrame) / 1000) * +$("#speed").value;
      if (range.last && pos > range.last && !segmentAt(pos)) {
        pos = range.last;
        setPlaying(false);
        refreshRange();
      }
      loadDay(pos);
    }
    lastFrame = now;
    dirty = true;
  }
  if (!dirty) return;
  dirty = false;
  segNow = segmentAt(pos);
  if (segNow && segNow.channels.join() !== channels.join()) {
    channels = segNow.channels;
    buildLegend();
  }
  const p = currentPick(), info = p === null ? null : pickInfo(p);
  const bit = (mask, c) => info && (mask || 0) >> info.channels.indexOf(channels[c]) & 1;
  traceColor = (c) => (bit(info && (info.open || 0), c) ? PLUG_GREY : COLORS[c % COLORS.length]);
  // A secondary channel's trace is dashed: its vacuum can be seen going, and that it's expected
  traceDash = (c) => (bit(info && info.open, c) ? OPEN_DASH : info && (isSpare(channels[c]) || bit(info.plugged, c)) ? SECONDARY_DASH : null);   // capped too: it's inferred
  const g = geometry();
  ctx.clearRect(0, 0, g.W, g.H);
  drawGrid(g);
  if (view !== "strip") drawLimit(g);
  const r = view === "strip" ? drawStrip(g) : drawHeart(g);
  showDetails(r, ready);
  drawTimeline($("#tl-near"), ...nearRange(), true);
  if (day) drawTimeline($("#tl-day"), day.from, day.to, false);
}

async function refreshRange() {
  try { range = await getJSON(`/api/history/range?x=1${srcParam}`); } catch (e) { /* tried again later */ }
}

// ---------------------------------------------------------------- controls
function applyView() {
  document.querySelectorAll("#view-seg button").forEach((b) => b.classList.toggle("on", b.dataset.view === view));
  document.querySelectorAll("#layout-seg button").forEach((b) => b.classList.toggle("on", b.dataset.layout === layout));
  $("#win-wrap").classList.toggle("hidden", view !== "strip");
  dirty = true;
}
document.querySelectorAll("#view-seg button").forEach((b) => {
  b.onclick = () => { view = b.dataset.view; savePref("histView", view); applyView(); };
});
document.querySelectorAll("#layout-seg button").forEach((b) => {
  b.onclick = () => { layout = b.dataset.layout; savePref("layout", layout); applyView(); };
});
$("#win").onchange = () => { dirty = true; };
window.addEventListener("resize", () => { dirty = true; });

$("#prev").onclick = () => step("prev");
$("#next").onclick = () => step("next");
$("#play").onclick = () => setPlaying(!playing);
$("#latest").onclick = latest;
$("#ago-form").onsubmit = async (e) => {
  e.preventDefault();
  const min = parseFloat($("#ago").value);
  if (!isFinite(min)) return;
  const t = Date.now() / 1000 - min * 60;
  await loadDay(t, true);
  goTo(t);
};
$("#at-form").onsubmit = (e) => {
  e.preventDefault();
  document.activeElement.blur();
  const t = new Date(`${$("#at-date").value}T${$("#at-time").value}`) / 1000;
  if (isFinite(t)) goTo(t);
};

canvas.onpointerdown = (e) => {
  if (pos === null) return;
  setPlaying(false);
  canvas.setPointerCapture(e.pointerId);
  // Settled for the whole drag, even if it crosses into another pick
  const x0 = e.offsetX, pos0 = pos, timeAt = toTime, scale = pxPerS;
  const move = (ev) => {
    pos = timeAt ? timeAt(ev.offsetX) : pos0 - (ev.offsetX - x0) / scale;
    dirty = true;
    loadDay(pos);
  };
  move(e);
  canvas.onpointermove = move;
  canvas.onpointerup = canvas.onpointercancel = () => {
    canvas.onpointermove = canvas.onpointerup = canvas.onpointercancel = null;
    saveLink();
  };
};

document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.altKey || e.metaKey || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
  if (e.key === "ArrowLeft") step("prev");
  else if (e.key === "ArrowRight") step("next");
  else if (e.key === " ") setPlaying(!playing);
  else return;
  e.preventDefault();
});

$("#keep").onclick = async () => {
  const p = currentPick();
  if (p === null) return;
  try { await keepPicks([p], !isKept(p)); } catch (e) { say(e.message); }
  dirty = true;
};

$("#copy").onclick = async () => {
  saveLink();
  const url = location.href;
  let ok = false;
  try {
    await navigator.clipboard.writeText(url);
    ok = true;
  } catch (e) {  // that needs https, which the Pi doesn't have
    const box = document.createElement("textarea");
    box.value = url;
    document.body.appendChild(box);
    box.select();
    try { ok = document.execCommand("copy"); } catch (err) { /* the link is shown instead */ }
    box.remove();
  }
  say(ok ? "Link copied." : url);
};

$("#upload").onchange = async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  $("#upload-msg").textContent = "Uploading…";
  try {
    const res = await fetch("/api/replay/upload", {
      method: "POST", headers: { "X-Filename": encodeURIComponent(file.name) }, body: file,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || res.statusText);
    location.href = `/history?file=${encodeURIComponent(data.name)}`;
  } catch (err) { $("#upload-msg").textContent = `Upload failed: ${err.message}`; }
};
$("#others").onchange = (e) => {
  if (e.target.value) location.href = `/history?file=${encodeURIComponent(e.target.value)}`;
};

// ---------------------------------------------------------------- start
async function start() {
  applyView();
  try {
    const st = await getJSON("/api/status");
    viewCfg = st.view;
    photoSetup(st);
    $("#pikpak").textContent = source || st.pikpak;
    document.title = `History · ${source || st.pikpak}`;
    const banner = $("#banner");
    if (source) {
      banner.className = "banner warn";
      banner.innerHTML = `This is a file that was uploaded, not this robot's history. <a href="/history">Back to this robot</a>`;
      $("#ago-form").classList.add("hidden");
      $("#latest").textContent = "Last pick";
    } else if (!st.recording.on) {
      banner.className = "banner warn";
      banner.textContent = "Nothing new is being added to History: \"Record while picking\" is off. Turn it on under Recording on the live page.";
    }
    for (const f of await getJSON("/api/replay-files")) {
      const o = document.createElement("option");
      o.value = o.textContent = f;
      $("#others").appendChild(o);
    }
  } catch (e) { say(`Pi unreachable: ${e.message}`); }
  await refreshRange();
  requestAnimationFrame(frame);
  loadRuns().catch((e) => say(e.message));
  loadKept().catch((e) => say(e.message));
  // "+" in a link reads back as a space
  const asked = query.get("t") ? new Date(query.get("t").replace(" ", "+")) / 1000 : NaN;
  if (isFinite(asked)) return goTo(asked + 0.001);
  if (source && range.first) {
    const { t } = await getJSON(`/api/history/pick?t=${range.first - 1}&dir=next${srcParam}`);
    return t === null ? goTo(range.first) : showPick(t);
  }
  return latest();
}
// After tiles.js, which this needs, has loaded too
window.addEventListener("DOMContentLoaded", () => start().catch((e) => say(e.message)));

// While looking at today, keep up with what is still being recorded.
setInterval(() => {
  if (source || pos === null) return;
  refreshRange();
  if (day && day.to + 1800 > Date.now() / 1000) loadDay(pos, true);
}, 10000);
