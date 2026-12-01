"use strict";

const $ = (sel) => document.querySelector(sel);
const COLORS = ["#4fc3f7", "#ff8a65", "#81c784", "#ba68c8", "#ffd54f",
                "#4db6ac", "#f06292", "#a1887f", "#90a4ae", "#dce775"];
const Y_MIN = 0, Y_MAX = 160, KEEP_S = 65;

let channels = [];        // channel names currently streamed
let simulated = false;
let rows = [];            // [t, p1..pn, vac, eject]
let latestT = 0;
let paused = false, pausedT = 0;
let lastStatus = null;
let settingsLoaded = false;

// ---------------------------------------------------------------- stream
function connect() {
  const es = new EventSource("/api/stream");
  es.addEventListener("config", (e) => {
    const c = JSON.parse(e.data);
    channels = c.channels;
    simulated = c.simulated;
    rows = [];
    buildLegend();
  });
  es.addEventListener("data", (e) => {
    const d = JSON.parse(e.data);
    const n = channels.length + 3;
    for (const r of d.rows) if (r.length === n) rows.push(r);
    if (rows.length) latestT = rows[rows.length - 1][0];
    const cut = latestT - KEEP_S;
    let i = 0;
    while (i < rows.length && rows[i][0] < cut) i++;
    if (i) rows.splice(0, i);
  });
  es.onerror = () => setPill("#pill-source", "reconnecting…", "bad");
}

// ---------------------------------------------------------------- chart
const canvas = $("#chart");
const ctx = canvas.getContext("2d");
const css = getComputedStyle(document.documentElement);
const cssVar = (n) => css.getPropertyValue(n).trim();

function draw() {
  const dpr = window.devicePixelRatio || 1;
  const W = canvas.clientWidth, H = canvas.clientHeight;
  if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, W, H);

  const padL = 40, padR = 10, padT = 8, padB = 20, solH = 30;
  const plotH = H - padT - padB - solH - 8;
  const plotW = W - padL - padR;
  const y = (p) => padT + plotH * (1 - (p - Y_MIN) / (Y_MAX - Y_MIN));

  const win = +$("#win").value;
  const tEnd = paused ? pausedT : latestT;
  const tStart = tEnd - win;
  const x = (t) => padL + ((t - tStart) / win) * plotW;

  // grid
  ctx.font = "11px system-ui, sans-serif";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  for (let p = Y_MIN; p <= Y_MAX; p += 20) {
    ctx.strokeStyle = cssVar("--grid");
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padL, Math.round(y(p)) + 0.5);
    ctx.lineTo(W - padR, Math.round(y(p)) + 0.5);
    ctx.stroke();
    ctx.fillStyle = cssVar("--grid-label");
    ctx.fillText(String(p), padL - 6, y(p));
  }
  ctx.save();
  ctx.translate(10, padT + plotH / 2);
  ctx.rotate(-Math.PI / 2);
  ctx.textAlign = "center";
  ctx.fillText("kPa", 0, 0);
  ctx.restore();

  // time ticks
  const step = win <= 10 ? 1 : win <= 30 ? 5 : 10;
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  for (let s = 0; s <= win; s += step) {
    const xx = x(tEnd - s);
    ctx.fillStyle = cssVar("--grid-label");
    ctx.fillText(s === 0 ? "now" : `-${s}s`, xx, H - padB + 4);
  }

  // first visible row
  let i0 = 0;
  while (i0 < rows.length && rows[i0][0] < tStart) i0++;
  i0 = Math.max(0, i0 - 1);

  // traces
  ctx.save();
  ctx.beginPath();
  ctx.rect(padL, padT, plotW, plotH);
  ctx.clip();
  ctx.lineWidth = 1.6;
  ctx.lineJoin = "round";
  for (let c = 0; c < channels.length; c++) {
    ctx.strokeStyle = COLORS[c % COLORS.length];
    ctx.beginPath();
    let started = false;
    for (let i = i0; i < rows.length; i++) {
      const r = rows[i];
      if (r[0] > tEnd) break;
      const px = x(r[0]), py = y(r[1 + c]);
      if (!started) { ctx.moveTo(px, py); started = true; } else ctx.lineTo(px, py);
    }
    ctx.stroke();
  }
  ctx.restore();

  // solenoid strip
  const sy = padT + plotH + 8;
  const lane = (solH - 4) / 2;
  const lanes = [
    { idx: channels.length + 1, color: cssVar("--vac"), label: "vac", top: sy },
    { idx: channels.length + 2, color: cssVar("--eject"), label: "blow", top: sy + lane + 4 },
  ];
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  for (const L of lanes) {
    ctx.fillStyle = cssVar("--panel-2");
    ctx.fillRect(padL, L.top, plotW, lane);
    ctx.fillStyle = cssVar("--grid-label");
    ctx.fillText(L.label, padL - 6, L.top + lane / 2);
    ctx.fillStyle = L.color;
    let runStart = null;
    for (let i = i0; i < rows.length; i++) {
      const r = rows[i];
      if (r[0] > tEnd) break;
      const on = r[L.idx] === 1;
      if (on && runStart === null) runStart = r[0];
      if (!on && runStart !== null) {
        ctx.fillRect(Math.max(padL, x(runStart)), L.top, x(r[0]) - Math.max(padL, x(runStart)), lane);
        runStart = null;
      }
    }
    if (runStart !== null) ctx.fillRect(Math.max(padL, x(runStart)), L.top, x(tEnd) - Math.max(padL, x(runStart)), lane);
  }
  const noSol = rows.length && rows[rows.length - 1][channels.length + 1] === null;
  if (noSol) {
    ctx.textAlign = "center";
    ctx.fillStyle = cssVar("--grid-label");
    ctx.fillText("no solenoid data (pressure only)", padL + plotW / 2, sy + solH / 2);
  }

  if (!rows.length) {
    ctx.textAlign = "center";
    ctx.fillStyle = cssVar("--muted");
    ctx.font = "14px system-ui, sans-serif";
    ctx.fillText("waiting for data…", padL + plotW / 2, padT + plotH / 2);
  }
  requestAnimationFrame(draw);
}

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
  if (rows.length) {
    const r = rows[rows.length - 1];
    channels.forEach((_, i) => {
      const el = document.getElementById(`lv${i}`);
      if (el) el.textContent = r[1 + i].toFixed(1);
    });
    const sol = [["lvac", r[channels.length + 1]], ["lej", r[channels.length + 2]]];
    for (const [id, v] of sol) {
      const el = document.getElementById(id);
      if (el) el.style.background = v === 1 ? cssVar(el.dataset.color) : "";
    }
    const cells = document.querySelectorAll("[data-now-ain]");
    cells.forEach((cell) => {
      const idx = channels.indexOf(cell.dataset.nowName);
      cell.textContent = idx >= 0 ? r[1 + idx].toFixed(2) : "–";
    });
  }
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

    const a = st.adc;
    if (a.error) setPill("#pill-source", "ADC error", "bad");
    else if (a.simulated) setPill("#pill-source", "SIMULATED", "warn");
    else setPill("#pill-source", "AD HAT live", "ok");
    setPill("#pill-rate", a.error ? "" : `${a.rate_actual} / ${a.rate_target} Hz`,
            a.rate_actual && a.rate_actual < a.rate_target * 0.9 ? "warn" : "");

    const banner = $("#banner");
    if (a.error) {
      banner.className = "banner bad";
      banner.textContent = `ADC problem: ${a.error} (retrying)`;
    } else if (a.simulated) {
      banner.className = "banner warn";
      banner.textContent = "Simulated data. The AD HAT isn't being read, so these traces are not real.";
    } else banner.className = "banner hidden";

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

    const v = st.version;
    const sys = [
      ["Software", v.commit + (v.date ? ` (${v.date})` : "")],
      ["ADC", a.error ? "error" : a.simulated ? "simulator" : "AD HAT (ADS1263)"],
      ["Channels", a.channels.join(", ") || "none enabled"],
      ["Sample rate", `${a.rate_actual} Hz actual, ${a.rate_target} Hz set` + (a.overruns ? `, ${a.overruns} overruns` : "")],
      ["Solenoids", st.solenoid_source === "none" ? "not connected (pressure only)" : `${st.solenoid_source} (coming soon)`],
      ["Disk free", `${(st.disk.free_mb / 1000).toFixed(1)} GB of ${(st.disk.total_mb / 1000).toFixed(1)} GB`],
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

async function loadRecordings() {
  try {
    const list = await (await fetch("/api/recordings")).json();
    const tb = $("#recs tbody");
    tb.innerHTML = "";
    $("#rec-count").textContent = `${list.length} file${list.length === 1 ? "" : "s"}`;
    if (!list.length) {
      tb.innerHTML = `<tr><td colspan="4" class="muted">No recordings yet</td></tr>`;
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
      const size = document.createElement("td"); size.className = "num"; size.textContent = fmtSize(f.size);
      const when = document.createElement("td"); when.textContent = new Date(f.mtime * 1000).toLocaleString();
      const act = document.createElement("td");
      if (!f.active) {
        const del = document.createElement("button");
        del.className = "link"; del.type = "button"; del.textContent = "Delete";
        del.onclick = async () => {
          if (!confirm(`Delete ${f.name}? This can't be undone.`)) return;
          try { await post("/api/recordings/delete", { name: f.name }); } catch (e) { alert(e.message); }
          loadRecordings();
        };
        act.appendChild(del);
      }
      tr.append(name, size, when, act);
      tb.appendChild(tr);
    }
  } catch (e) { /* status pill already shows connectivity */ }
}

// ---------------------------------------------------------------- settings
let currentSettings = null;

async function loadSettings() {
  try {
    currentSettings = await (await fetch("/api/settings")).json();
  } catch (e) { return; }
  settingsLoaded = true;
  const form = $("#settings-form");
  for (const el of form.querySelectorAll("[name]")) {
    const v = currentSettings[el.name];
    if (v !== undefined) el.value = String(v);
  }
  if (!$("#rec-min").value) $("#rec-min").value = currentSettings.record_minutes;

  const tb = $("#chan-table tbody");
  tb.innerHTML = "";
  for (const ch of currentSettings.channels) {
    const tr = document.createElement("tr");
    tr.className = ch.enabled ? "" : "off";
    tr.innerHTML = `<td>AIN${ch.ain}</td>
      <td><input type="checkbox" data-f="enabled"></td>
      <td><input type="text" data-f="name" maxlength="32"></td>
      <td class="num"><input type="number" step="any" data-f="slope"></td>
      <td class="num"><input type="number" step="any" data-f="intercept"></td>
      <td class="num"><input type="number" step="any" data-f="offset_kpa"></td>
      <td class="num" data-now-ain="${ch.ain}">–</td>`;
    tr.querySelector('[data-f="enabled"]').checked = ch.enabled;
    tr.querySelector('[data-f="enabled"]').onchange = (e) => { tr.className = e.target.checked ? "" : "off"; };
    for (const f of ["name", "slope", "intercept", "offset_kpa"]) tr.querySelector(`[data-f="${f}"]`).value = ch[f];
    tr.querySelector("[data-now-ain]").dataset.nowName = ch.name;
    tr.dataset.ain = ch.ain;
    tb.appendChild(tr);
  }
}

$("#settings-form").onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target;
  const patch = {};
  for (const el of form.querySelectorAll("[name]")) patch[el.name] = el.value;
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

// ---------------------------------------------------------------- misc
$("#pause").onclick = () => {
  paused = !paused;
  pausedT = latestT;
  $("#pause").textContent = paused ? "Resume" : "Pause";
};

connect();
pollStatus();
loadRecordings();
setInterval(pollStatus, 1500);
setInterval(loadRecordings, 10000);
setInterval(updateLegend, 150);
requestAnimationFrame(draw);
