"use strict";
// History page: the list of runs, and the open run (or the kept picks) as a wall of tiles.
// Works with history.js, which draws the pick that is opened.

// A pick's colour follows from the rules on the Labelling page; the words say what was measured.
const COLOURS = {
  g: { color: "#1a9c5b", text: "Green" }, a: { color: "#e39a00", text: "Amber" }, r: { color: "#c62828", text: "Red" },
  p: { color: "#8895a3", text: "All capped" }, n: { color: "#b9c2cc", text: "Not measured" },
};
// A run in Test Mode: the same, in blue
const TEST_COLOURS = {
  g: { color: "#6db3ee", text: "Good" }, a: { color: "#2474c8", text: "Fair" }, r: { color: "#0b2f6b", text: "Poor" },
  p: COLOURS.p, n: COLOURS.n,
};
const coloursOf = (test) => (test ? TEST_COLOURS : COLOURS);
const WEAK_WORDS = ["All strong", "1 weak", "2 weak", "3+ weak"];   // 3 stands for 3 or more
const NONCRITICAL = "#7f93ad";
const PLUG_GREY = "#b4bdc7";
const TILE_MIN_W = 132, TILE_GAP = 8, MAX_PICKED = 1000;

let runs = [];                  // summaries, newest first
let keptSet = null;             // {kind: "kept", items}: every kept pick
let runSet = null;              // {kind: "run", summary, items}: the run being looked at
let openSet = null;             // whichever of those the tiles show
let order = [];                 // the items on show, filtered and sorted
let filter = "all", sortBy = pref("tileSort", "new");
let selecting = false, anchorTile = null;
const selected = new Set();     // pick starts
const traces = new Map();       // pick start -> {x, y}, or "wait"

const bits = (m) => { let n = 0; for (; m; m >>= 1) n += m & 1; return n; };
const measured = (item) => item.pct.length > 0 && item.pct[0] >= 0;
const weakKey = (item) => ("np".includes(item.colour) ? "" : String(Math.min(3, bits(item.weak))));
// What was measured, in words: "2 weak"
function wordsOf(item) {
  if ("np".includes(item.colour)) return COLOURS[item.colour].text;
  const n = bits(item.weak), gaps = bits(item.open || 0);
  const words = item.colour === "r" && !n && gaps ? "Nothing counted" : n ? `${n} weak` : "All strong";
  return gaps ? `${words}, ${gaps} open` : words;
}
const badgeOf = (item) => (item.colour === "n" ? "?" : item.colour === "p" ? "P" : bits(item.weak) || "✓");
// A secondary channel, in the run on show: weak there doesn't count against a pick
function isSpare(name) {
  const s = runSet && runSet.summary, c = s ? s.channels.indexOf(name) : -1;
  return c >= 0 && s.kinds[c] !== "critical";
}
const matches = (item, key) => key === "all" || item.colour === key || weakKey(item) === key;
// The worst channel that counts, as % of the run's best vacuum
function weakest(item) {
  if (!measured(item)) return 1000;
  const p = item.pct.filter((_, c) => !((item.plugged | (item.open || 0)) >> c & 1));
  return p.length ? Math.min(...p) : 999;
}

function findPick(items, t) {   // items are sorted by time, oldest first
  const i = lower(items, t - 0.005, (x) => x.t);
  return i < items.length && Math.abs(items[i].t - t) < 0.005 ? items[i] : null;
}
// What is known about the pick that started at t
const pickInfo = (t) => (runSet && findPick(runSet.items, t)) || (keptSet && findPick(keptSet.items, t)) || null;
const isKept = (t) => !!(keptSet && findPick(keptSet.items, t));

// ---------------------------------------------------------------- runs
async function loadRuns() {
  const d = await getJSON(`/api/history/runs?x=1${srcParam}`);
  runs = d.runs;
  $("#runs-note").textContent = d.waiting
    ? `Reading ${d.waiting} older recording${d.waiting === 1 ? "" : "s"}… they'll appear here when done.` : "";
  const skus = [...new Set(runs.map((r) => r.sku).filter(Boolean))].sort();
  const sel = $("#sku-filter"), was = sel.value;
  sel.innerHTML = `<option value="">All SKUs</option>`;
  for (const s of skus) sel.add(new Option(skuName(s), s));
  sel.value = skus.includes(was) ? was : "";
  $("#sku-wrap").classList.toggle("hidden", skus.length < 2);
  drawRuns();
  return d.waiting;
}

async function loadKept() {
  if (source) return;
  const d = await getJSON("/api/history/kept");
  keptSet = { kind: "kept", items: d.picks.reverse() };
  if (openSet && openSet.kind === "kept") { openSet = keptSet; arrange(); }
  drawRuns();
  dirty = true;
}

const clock = (t) => fmtStamp(t).slice(11, 16);
const dayName = (t) => new Date(t * 1000).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
// "Sat 5 Dec, 08:46–10:12", or with both days if it went past midnight
const fromTo = (r) => `${dayName(r.start)}, ${clock(r.start)}–${dayName(r.end) === dayName(r.start) ? "" : `${dayName(r.end)}, `}${clock(r.end)}`;
const skuName = (s) => (s && s !== "unknown" ? s.replace(/_/g, " ") : "Unknown SKU");

function drawRuns() {
  const box = $("#runs");
  const top = box.scrollTop;
  box.innerHTML = "";
  const card = (on, title, line, counts, click, test) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "run" + (on ? " on" : "") + (test ? " test" : "");
    b.innerHTML = `<b></b><span></span><i class="mix"></i>`;
    b.querySelector("b").textContent = title;
    b.querySelector("span").textContent = line;
    const total = Object.values(counts).reduce((s, n) => s + n, 0) || 1;
    for (const k of "garpn") {
      const n = counts[k] || 0;
      if (!n) continue;
      const bar = document.createElement("i");
      bar.style.width = `${(100 * n) / total}%`;
      bar.style.background = coloursOf(test)[k].color;
      b.querySelector(".mix").appendChild(bar);
    }
    b.onclick = click;
    box.appendChild(b);
  };
  if (keptSet && keptSet.items.length) {
    const counts = {};
    for (const i of keptSet.items) counts[i.colour] = (counts[i.colour] || 0) + 1;
    card(openSet === keptSet, "★ Kept picks", `${keptSet.items.length} saved for good`, counts, () => openTiles(keptSet));
  }
  const sku = $("#sku-filter").value;
  for (const r of runs) {
    if (sku && r.sku !== sku) continue;
    const on = openSet && openSet.kind === "run" && Math.abs(openSet.summary.start - r.start) < 0.01;
    card(on, (r.test ? "TEST · " : "") + (r.simulated ? "SIM · " : "") + skuName(r.sku),
      `${fromTo(r)} · ${r.picks.toLocaleString()} pick${r.picks === 1 ? "" : "s"}`,
      r.colours, () => openRun(r.start).catch((e) => say(e.message)), r.test);
  }
  if (!box.children.length) box.innerHTML = `<p class="muted small">No runs yet. They appear as the robot picks.</p>`;
  box.scrollTop = top;
}

async function fetchRun(t) {
  const d = await getJSON(`/api/history/run?t=${t}${srcParam}`);
  if (!d.run) return null;
  const n = d.run.channels.length;
  return { kind: "run", summary: d.run, items: d.t.map((at, k) => ({
    t: at, test: d.run.test, channels: d.run.channels, sku: d.run.sku, weak: d.weak[k], very: d.very[k], plugged: d.plugged[k], open: d.open ? d.open[k] : 0,
    unlatched: d.unlatched ? d.unlatched[k] : 0, colour: d.colour[k],
    pct: d.pct.slice(k * n, k * n + n), held: d.held.slice(k * n, k * n + n), vac: d.vac ? d.vac.slice(k * n, k * n + n) : null })) };
}

// Open a run from the list
async function openRun(t) {
  const set = await fetchRun(t);
  if (!set) return say("That run isn't in the recordings any more.");
  runSet = set;
  openTiles(set);
  const worst = set.items.filter(measured).sort((a, b) => weakest(a) - weakest(b))[0];
  if (worst) await showPick((sortBy === "weak" ? worst : order[0] || worst).t);
}

// Called for every pick that is opened, however it was reached
async function followPick(p) {
  if (openSet && openSet.kind === "kept" && isKept(p)) { markTile(p); return; }
  if (!runSet || !findPick(runSet.items, p)) {
    const set = await fetchRun(p);
    if (!set) { markTile(p); return; }
    runSet = set;
    photosFor = undefined;     // the pick before is known now
  }
  if (openSet !== runSet) openTiles(runSet); else markTile(p);
  dirty = true;
}

// ---------------------------------------------------------------- the open run
function openTiles(set) {
  const same = openSet && openSet.kind === set.kind && (set.kind === "kept" || openSet.summary.start === set.summary.start);
  openSet = set;
  if (!same) { filter = "all"; selected.clear(); setSelecting(false); $("#tiles").scrollTop = 0; }
  arrange();
  drawRuns();
  dirty = true;
}

const LABELLING_URL = "/labelling#fixed";

// What was measured on each channel in this run, so that a pick's colour can be followed back to numbers
function drawMeasured(s) {
  const box = $("#run-measured");
  box.innerHTML = "";
  if (!s || !s.ambients) return;
  const n = s.channels.length, fmt = (x, unit) => (x === null || x === undefined ? "–" : `${Math.round(x * 10) / 10}${unit}`);
  const weak = Array(n).fill(0), unlatched = Array(n).fill(0);
  for (const i of openSet.items) for (let c = 0; c < n; c++) {
    weak[c] += i.weak >> c & 1;
    unlatched[c] += (i.unlatched || 0) >> c & 1;
  }
  const rows = [["Channel", "Ambient", "Open-air level", "Failed to latch at or under", "Weak picks", "Failed to latch"]];
  s.channels.forEach((name, c) => rows.push([name, fmt(s.ambients[c], " kPa"), fmt((s.air_vac || [])[c], "% vacuum"),
    fmt((s.latch_vac || [])[c], "% vacuum"), weak[c].toLocaleString(), unlatched[c].toLocaleString()]));
  const t = document.createElement("table");
  t.className = "measured";
  rows.forEach((r, k) => {
    const tr = t.insertRow();
    r.forEach((x) => { const td = document.createElement(k ? "td" : "th"); td.textContent = x; tr.append(td); });
  });
  const d = document.createElement("details"), sum = document.createElement("summary");
  sum.textContent = "Measured in this run";
  const note = document.createElement("p");
  note.className = "muted small";
  note.textContent = `Best vacuum ${fmt(s.best_vac, "%")}, weak under ${fmt(s.limit_vac, "%")}. The open-air level is how deep the cups pull ` +
    "before they touch anything; a channel holding no deeper than the next column failed to latch. – : not measured " +
    "(too few picks, no solenoid data, or cups that touch at once). How each is worked out: ";
  const a = document.createElement("a");
  a.href = LABELLING_URL; a.textContent = "the Labelling page"; a.target = "_blank";
  note.append(a, ".");
  d.append(sum, t, note);
  box.append(d);
}

function arrange() {
  const s = openSet.summary, colours = coloursOf(s && s.test);
  if (lookLikeTest(!!(s && s.test)) && channels.length) { buildLegend(); dirty = true; }
  $("#pill-test").classList.toggle("hidden", !(s && s.test));
  $("#tiles-title").textContent = s ? (s.test ? "TEST · " : "") + skuName(s.sku) : "Kept picks";
  if (s) {
    const mins = (s.end - s.start) / 60, words = [`${fromTo(s)}`,
      `${s.picks.toLocaleString()} picks`];
    if (s.picks > 5 && mins > 0.2) words.push(`${((s.picks - 1) / mins).toFixed(1)} a minute`);
    if (s.best_vac !== null && s.best_vac !== undefined) words.push(`best vacuum ${Math.round(s.best_vac)}%`, `weak under ${Math.round(s.limit_vac)}%`);
    if (s.plugged_channels.length) words.push(`suspected capped, not counted: ${s.plugged_channels.join(", ")}`);
    if ((s.open_channels || []).length) words.push(`OPEN, not counted (cap it or check its hose): ${s.open_channels.join(", ")}`);
    if ((s.unlatched_channels || []).length) words.push(`CONSISTENT LATCH FAILURE (check its cup and hose): ${s.unlatched_channels.join(", ")}`);
    for (const name of s.unreliable_channels || []) words.push(sensorWords(s, name));
    const m = s.middle;
    if (m && m.applied && s.kinds[s.channels.indexOf(m.channel)] === "noncritical" && (s.set_kinds || [])[s.channels.indexOf(m.channel)] === "auto")
      words.push(`suspected secondary, not counted: ${m.channel} (middle cups: ${m.why})`);
    else if (m && !m.applied) words.push(`${m.channel} may be the middle cups (${m.why})`);
    for (const [kind, text] of [["noncritical", "secondary, not counted"], ["ignore", "ignored"]]) {
      const names = s.channels.filter((c, i) => s.kinds[i] === kind && !(m && m.applied && c === m.channel && (s.set_kinds || [])[i] === "auto"));
      if (names.length) words.push(`${text}: ${names.join(", ")}`);
    }
    $("#tiles-info").textContent = words.join(" · ");
  } else $("#tiles-info").textContent = "Each has a CSV of its own, which clean-up never deletes.";
  drawMeasured(s);
  $("#run-zip").classList.toggle("hidden", !s);
  if (s) $("#run-zip").href = `/api/history/run.zip?t=${s.start}${srcParam}`;

  const counts = { all: openSet.items.length };
  for (const i of openSet.items) for (const k of [i.colour, weakKey(i)]) counts[k] = (counts[k] || 0) + 1;
  if (!counts[filter]) filter = "all";
  const seg = $("#label-seg");
  seg.innerHTML = "";
  for (const k of ["all", "g", "a", "r", "p", "n", "1", "2", "3"]) {
    if (!counts[k]) continue;
    const b = document.createElement("button");
    b.type = "button";
    b.classList.toggle("on", k === filter);
    b.textContent = `${k === "all" ? "All" : colours[k] ? colours[k].text : WEAK_WORDS[+k]} ${counts[k].toLocaleString()}`;
    if (colours[k]) b.style.boxShadow = `inset 0 -3px ${colours[k].color}`;
    b.onclick = () => { filter = k; $("#tiles").scrollTop = 0; arrange(); };
    seg.appendChild(b);
  }
  order = filter === "all" ? openSet.items.slice() : openSet.items.filter((i) => matches(i, filter));
  if (sortBy === "new") order.reverse();
  if (sortBy === "weak") order.sort((a, b) => weakest(a) - weakest(b) || a.t - b.t);
  clearTiles();
  layoutTiles();
}

// Where Previous and Next should go while the tiles are narrowed down, or undefined if they
// should simply go through every pick in time
function stepInTiles(from, dir) {
  if (!openSet || (filter === "all" && sortBy !== "weak" && openSet.kind === "run")) return undefined;
  const at = order.findIndex((i) => Math.abs(i.t - from) < 0.005);
  if (sortBy === "weak") return at < 0 ? order[0] : order[at + (dir === "next" ? 1 : -1)] || null;
  const later = order.filter((i) => (dir === "next" ? i.t > from + 0.005 : i.t < from - 0.005));
  return later.length ? later.reduce((a, b) => (Math.abs(a.t - from) < Math.abs(b.t - from) ? a : b)) : null;
}

// ---------------------------------------------------------------- photos of placements
let advanced = false;           // Advanced mode: photos are only shown when it's on
let tileView = "trace", photoDelay = null, photoDelays = [];
const photos = new Map();       // pick start -> [{delay, took, jpg}], or "wait"
let photosFor;                  // the pick whose photos are under the chart

const photoUrl = (s) => `data:image/jpeg;base64,${s.jpg}`;
const secs = (s) => `${+s.toFixed(1)} s`;

// Photos are offered once a camera is set up, or if this run turns out to have some
function photoSetup(st) {
  photoDelays = (st.photos && st.photo_delays) || [];
  if (advanced !== st.photos.advanced) {
    advanced = st.photos.advanced;
    photosFor = undefined;
    dirty = true;
    if (!advanced) {
      $("#tile-view").classList.add("hidden");
      $("#photo-delay").classList.add("hidden");
      $("#photos").classList.add("hidden");
      if (openSet) { clearTiles(); layoutTiles(); }
    }
  }
  if (st.photos.on && !source) offerPhotos();
}
const photoTiles = () => advanced && tileView === "photo" && !source;
function offerPhotos() {
  $("#tile-view").classList.remove("hidden");
  const sel = $("#photo-delay");
  if (photoDelays.length > 1 && sel.options.length !== photoDelays.length) {
    sel.innerHTML = "";
    for (const d of photoDelays) sel.add(new Option(`${d} s after`, d));
  }
  photoDelay = photoDelays.length > 1 ? +sel.value : null;
  showTileView();
}
function showTileView() {
  document.querySelectorAll("#tile-view button").forEach((b) => b.classList.toggle("on", b.dataset.v === tileView));
  $("#photo-delay").classList.toggle("hidden", tileView !== "photo" || photoDelays.length < 2);
}
document.querySelectorAll("#tile-view button").forEach((b) => {
  b.onclick = () => { tileView = b.dataset.v; savePref("tileView", tileView); showTileView(); clearTiles(); layoutTiles(); };
});
$("#photo-delay").onchange = () => { photoDelay = +$("#photo-delay").value; clearTiles(); layoutTiles(); };
tileView = pref("tileView", "trace");

async function fetchPhotos(ts) {
  const want = ts.filter((t) => !photos.has(t));
  if (!want.length || source) return;
  for (const t of want) photos.set(t, "wait");
  try {
    const d = await post("/api/history/photos", { t: want });
    for (const p of d.photos) photos.set(p.t, p.shots);
  } finally {
    for (const t of want) if (photos.get(t) === "wait") photos.delete(t);
    if (photos.size > 1500) for (const t of [...photos.keys()].slice(0, 700)) photos.delete(t);
  }
}
const shotsOf = (t) => { const s = photos.get(t); return s && s !== "wait" ? s : []; };
const nearestShot = (shots) => (!shots.length ? null : photoDelay === null ? shots[0]
  : shots.reduce((a, b) => (Math.abs(a.delay - photoDelay) <= Math.abs(b.delay - photoDelay) ? a : b)));

function drawPhoto(el, item) {
  const shot = nearestShot(shotsOf(item.t));
  let img = el.querySelector("img, .nophoto");
  if (!img || (img.tagName === "IMG") !== !!shot) {
    if (img) img.remove();
    img = document.createElement(shot ? "img" : "span");
    if (!shot) { img.className = "nophoto"; img.textContent = photos.has(item.t) && photos.get(item.t) !== "wait" ? "no photo" : ""; }
    el.prepend(img);
  }
  if (shot) { img.alt = ""; img.src = photoUrl(shot); }
  else if (photos.get(item.t) !== "wait" && photos.has(item.t)) img.textContent = "no photo";
}

// Under the chart: the crates after the pick before, then every photo of this one
async function showPhotos(p) {
  if (p === photosFor) return;
  photosFor = p;
  const box = $("#photos");
  if (p === null || source || !advanced) { box.classList.add("hidden"); return; }
  const items = runSet ? runSet.items : [];
  const i = items.findIndex((x) => Math.abs(x.t - p) < 0.005), before = i > 0 ? items[i - 1].t : null;
  await fetchPhotos(before === null ? [p] : [p, before]);
  for (let n = 0; n < 20 && [p, before].some((t) => photos.get(t) === "wait"); n++) await new Promise((r) => setTimeout(r, 150));
  if (photosFor !== p || !advanced) return;
  const shots = shotsOf(p);
  box.classList.toggle("hidden", !shots.length);
  if (!shots.length) {
    // It may only just have happened, or the run may not have been read yet
    if (Date.now() / 1000 - p < 120) setTimeout(() => { if (photosFor === p) { photosFor = null; photos.delete(p); dirty = true; } }, 5000);
    return;
  }
  offerPhotos();
  box.innerHTML = "";
  const add = (shot, text, old) => {
    const f = document.createElement("figure"), img = new Image(), cap = document.createElement("figcaption");
    img.src = photoUrl(shot); img.alt = text; cap.textContent = text;
    f.title = shot.took ? `The camera took ${secs(shot.took)} to answer, so it's from some moment in that time.`
      : "From the camera's stream, which runs slightly behind, so it shows a moment a little earlier.";
    f.classList.toggle("before", !!old);
    f.append(img, cap);
    box.appendChild(f);
  };
  const last = before !== null && shotsOf(before).slice(-1)[0];
  if (last) add(last, "after the pick before", true);
  for (const s of shots) add(s, `${secs(s.delay)} after release`);
}

// ---------------------------------------------------------------- tiles: only those in view exist
let cols = 1, tileW = 0, tileH = 0;
const live = new Map();         // position in order -> element

function clearTiles() {
  for (const el of live.values()) el.remove();
  live.clear();
}

function layoutTiles() {
  const box = $("#tiles"), W = box.clientWidth - 4;
  if (W <= 0) return;
  const c = Math.max(2, Math.floor((W + TILE_GAP) / (TILE_MIN_W + TILE_GAP)));
  const w = (W - TILE_GAP * (c - 1)) / c;
  if (c !== cols || w !== tileW) clearTiles();
  cols = c; tileW = w; tileH = Math.round(w * 0.92);
  $("#tiles-space").style.height = `${Math.ceil(order.length / cols) * (tileH + TILE_GAP)}px`;
  $("#tiles-empty").classList.toggle("hidden", order.length > 0);
  fillTiles();
}

function fillTiles() {
  const box = $("#tiles"), row = tileH + TILE_GAP;
  if (!tileH) return;
  const first = Math.max(0, Math.floor(box.scrollTop / row) - 1) * cols;
  const last = Math.min(order.length, (Math.ceil((box.scrollTop + box.clientHeight) / row) + 1) * cols);
  for (const [i, el] of live) if (i < first || i >= last) { el.remove(); live.delete(i); }
  for (let i = first; i < last; i++) if (!live.has(i)) live.set(i, makeTile(i));
  clearTimeout(fillTiles.timer);
  fillTiles.timer = setTimeout(fetchTraces, 80);   // not for every tile that flies past
}

function makeTile(i) {
  const item = order[i], label = coloursOf(item.test)[item.colour], el = document.createElement("button");
  el.type = "button";
  el.className = "tile";
  el.style.cssText = `left:${(i % cols) * (tileW + TILE_GAP)}px;top:${Math.floor(i / cols) * (tileH + TILE_GAP)}px;` +
    `width:${tileW}px;height:${tileH}px;border-color:${label.color}`;
  el.innerHTML = `<canvas></canvas><span class="cap"></span><span class="badge"></span>`;
  el.querySelector(".cap").textContent = (openSet.kind === "kept" ? `${dayName(item.t)} ` : "") +
    (openSet.kind === "kept" ? clock(item.t) : fmtStamp(item.t).slice(11));
  const badge = el.querySelector(".badge");
  badge.textContent = badgeOf(item);
  badge.style.background = label.color;
  const weak = item.channels.filter((_, c) => item.weak >> c & 1);
  el.title = `${wordsOf(item)}${weak.length ? `: ${weak.join(", ")}` : ""}`;
  el.onclick = (e) => clickTile(i, e);
  styleTile(el, item);
  $("#tiles-space").appendChild(el);
  if (photoTiles()) { el.classList.add("photo"); drawPhoto(el, item); return el; }
  const trace = traces.get(item.t);
  if (trace && trace !== "wait") drawTile(el, item, trace);
  return el;
}

function styleTile(el, item) {
  el.classList.toggle("current", pos !== null && Math.abs((currentPick() ?? 0) - item.t) < 0.005);
  el.classList.toggle("picked", selected.has(item.t));
  el.classList.toggle("star", openSet.kind !== "kept" && isKept(item.t));
}
const restyle = () => { for (const [i, el] of live) styleTile(el, order[i]); };

async function fetchTraces() {
  if (photoTiles()) {
    try { await fetchPhotos([...live.keys()].map((i) => order[i].t).slice(0, 60)); } catch (e) { say(`Could not load photos: ${e.message}`); return; }
    for (const [i, el] of live) if (el.classList.contains("photo")) drawPhoto(el, order[i]);
    if ([...live.keys()].some((i) => !photos.has(order[i].t))) fillTiles();
    return;
  }
  const want = [...live.keys()].map((i) => order[i].t).filter((t) => !traces.has(t)).slice(0, 60);
  if (!want.length) return;
  for (const t of want) traces.set(t, "wait");
  try {
    const d = await post("/api/history/tiles", { t: want, length: viewCfg.sweep_s, file: source });
    for (const tile of d.tiles) traces.set(tile.t, tile);
    for (const [i, el] of live) {
      const trace = traces.get(order[i].t);
      if (want.includes(order[i].t) && trace !== "wait") drawTile(el, order[i], trace);
    }
  } catch (e) { say(`Could not load tiles: ${e.message}`); }
  for (const t of want) if (traces.get(t) === "wait") traces.delete(t);
  if (traces.size > 3000) for (const t of [...traces.keys()].slice(0, 1500)) traces.delete(t);
  if ([...live.keys()].some((i) => !traces.has(order[i].t))) fillTiles();
}

function drawTile(el, item, trace) {
  const cv = el.querySelector("canvas"), dpr = window.devicePixelRatio || 1;
  const W = cv.clientWidth, H = cv.clientHeight;
  cv.width = Math.round(W * dpr);
  cv.height = Math.round(H * dpr);
  const c = cv.getContext("2d");
  c.scale(dpr, dpr);
  const x = (ms) => ((ms + 300) / (viewCfg.sweep_s * 1000 + 300)) * W;
  const y = (p) => H - 2 - ((Math.min(125, Math.max(20, p)) - 20) / 105) * (H - 4);
  if (openSet.summary && openSet.summary.limit_kpa !== null) {
    c.strokeStyle = testLook ? "rgba(11,47,107,.45)" : "rgba(198,40,40,.45)";
    c.setLineDash([3, 3]);
    c.beginPath(); c.moveTo(0, y(openSet.summary.limit_kpa)); c.lineTo(W, y(openSet.summary.limit_kpa)); c.stroke();
    c.setLineDash([]);
  }
  c.lineJoin = "round";
  // Capped and open channels first, so the real ones are on top. Open ones are dashed
  const off = item.plugged | (item.open || 0);
  const seq = trace.y.map((_, k) => k).sort((a, b) => (off >> b & 1) - (off >> a & 1));
  for (const k of seq) {
    const plug = (item.open || 0) >> k & 1, capped = item.plugged >> k & 1;
    c.setLineDash(plug ? [4, 3] : []);
    const spare = capped || openSet.kind === "run" && isSpare(item.channels[k]) && !(item.very >> k & 1);
    c.strokeStyle = plug ? PLUG_GREY : spare ? NONCRITICAL : COLORS[k % COLORS.length];
    c.lineWidth = plug ? 1 : item.weak >> k & 1 && !spare ? 2.2 : 1.3;
    c.beginPath();
    trace.y[k].forEach((p, j) => (j ? c.lineTo(x(trace.x[j]), y(p)) : c.moveTo(x(trace.x[j]), y(p))));
    c.stroke();
  }
  c.setLineDash([]);
}

function clickTile(i, e) {
  const item = order[i];
  if (!selecting) {
    showPick(item.t, true);
    if ($("#chart").getBoundingClientRect().top < 0) $("#viewer").scrollIntoView({ behavior: "smooth" });
    return;
  }
  const on = !selected.has(item.t);
  const from = e.shiftKey && anchorTile !== null ? Math.min(anchorTile, i) : i, to = e.shiftKey && anchorTile !== null ? Math.max(anchorTile, i) : i;
  for (let k = from; k <= to; k++) if (on) selected.add(order[k].t); else selected.delete(order[k].t);
  anchorTile = i;
  showSelection();
}

// Show which tile is open, and bring it into view
function markTile(p) {
  restyle();
  const i = order.findIndex((x) => Math.abs(x.t - p) < 0.005), box = $("#tiles");
  if (i < 0 || !tileH) return;
  const top = Math.floor(i / cols) * (tileH + TILE_GAP);
  if (top < box.scrollTop) box.scrollTop = top;
  else if (top + tileH > box.scrollTop + box.clientHeight) box.scrollTop = top + tileH - box.clientHeight + 4;
}

// ---------------------------------------------------------------- choosing several
function setSelecting(on) {
  selecting = on;
  anchorTile = null;
  if (!on) selected.clear();
  $("#select").textContent = on ? "Done" : "Select";
  $("#select-bar").classList.toggle("hidden", !on);
  showSelection();
}
function showSelection() {
  const n = selected.size;
  $("#select-count").textContent = n > MAX_PICKED ? `${n.toLocaleString()} chosen: at most ${MAX_PICKED.toLocaleString()} at a time`
    : n ? `${n.toLocaleString()} chosen` : "Click tiles to choose them. Shift-click for a range.";
  $("#select-keep").disabled = $("#select-zip").disabled = !n || n > MAX_PICKED;
  $("#select-keep").classList.toggle("hidden", !!source);
  $("#select-keep").textContent = openSet && openSet.kind === "kept" ? "Stop keeping" : "Keep";
  if (openSet) restyle();
}
$("#select").onclick = () => setSelecting(!selecting);
$("#select-all").onclick = () => { for (const i of order) selected.add(i.t); showSelection(); };
$("#select-none").onclick = () => { selected.clear(); showSelection(); };

async function keepPicks(ts, keep) {
  if (!keep && !confirm(`Stop keeping ${ts.length === 1 ? "this pick" : `these ${ts.length} picks`}? ` +
      "The saved CSV is deleted. If the recording it came from has been cleaned up, the pick is gone for good.")) return false;
  const { changed } = await post("/api/history/keep", { t: ts, keep });
  await loadKept();
  if (openSet) restyle();
  say(`${changed} pick${changed === 1 ? "" : "s"} ${keep ? "kept. Clean-up will never delete them." : "no longer kept."}`);
  return true;
}
$("#select-keep").onclick = async () => {
  try {
    if (await keepPicks([...selected], openSet.kind !== "kept")) setSelecting(false);
  } catch (e) { say(e.message); }
};
$("#select-zip").onclick = async () => {
  const b = $("#select-zip");
  b.disabled = true;
  b.textContent = "Preparing…";
  try {
    const res = await fetch("/api/history/zip", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ t: [...selected], file: source }) });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || res.statusText);
    const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await res.blob());
    a.download = name ? name[1] : "picks.zip";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 60000);
  } catch (e) { say(e.message); }
  b.textContent = "Download";
  showSelection();
};

// ---------------------------------------------------------------- controls
$("#tiles").addEventListener("scroll", fillTiles, { passive: true });
new ResizeObserver(() => { if (openSet) layoutTiles(); }).observe($("#tiles"));
$("#sku-filter").onchange = drawRuns;
$("#tile-sort").value = sortBy;
$("#tile-sort").onchange = () => { sortBy = $("#tile-sort").value; savePref("tileSort", sortBy); $("#tiles").scrollTop = 0; arrange(); };

// Keep up with picking that is still going on, and with older files being read
async function refreshTiles() {
  photoSetup(await getJSON("/api/status"));
  const waiting = await loadRuns();
  const s = runSet && runSet.summary, now = s && runs.find((r) => Math.abs(r.start - s.start) < 0.01);
  if (now && (now.picks !== s.picks || now.colours.n !== s.colours.n || now.rules !== s.rules || now.test !== s.test)) {
    const set = await fetchRun(s.start);
    if (set && runSet && runSet.summary.start === set.summary.start) {
      const shown = openSet === runSet, box = $("#tiles"), top = box.scrollTop;
      const rows = Math.ceil(order.length / cols);
      for (const i of runSet.items.slice(-3)) { traces.delete(i.t); photos.delete(i.t); }   // they may have been drawn half done
      runSet = set;
      if (shown) {
        openSet = set;
        arrange();
        // Newest first: stay on the same tiles as new ones push in above, unless at the top
        if (top > 5) box.scrollTop = top + (sortBy === "new" ? (Math.ceil(order.length / cols) - rows) * (tileH + TILE_GAP) : 0);
      }
      dirty = true;
    }
  }
  return waiting;
}
(async function keepUp() {
  let wait = 20000;
  try { if (runs.length || openSet) wait = (await refreshTiles()) ? 4000 : 20000; else wait = 4000; } catch (e) { /* next time */ }
  setTimeout(keepUp, wait);
})();
