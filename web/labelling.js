"use strict";
// The Labelling page. `rules` is being edited, `saved` is what the robot has. For a SKU, only
// what differs from the defaults is stored, so a field is either inherited or its own.

const $ = (sel) => document.querySelector(sel);
const KIND_WORDS = { auto: "Automatic", critical: "Critical channel", noncritical: "Secondary channel", ignore: "Ignored" };
let rules = null, saved = null, skus = {}, channels = [], sku = "", stats = {};

const copyOf = (x) => JSON.parse(JSON.stringify(x));
async function ask(url, body) {
  const res = await fetch(url, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

// ---------------------------------------------------------------- reading and changing a rule
function read(set, path) {
  return path.split(".").reduce((o, k) => (o === undefined || o === null ? undefined : o[k]), set);
}
const own = (path) => (sku ? read(rules.skus[sku], path) : undefined);
const value = (path) => { const v = own(path); return v === undefined ? read(rules.default, path) : v; };

function write(path, v) {
  if (sku && !rules.skus[sku]) rules.skus[sku] = {};
  let o = sku ? rules.skus[sku] : rules.default;
  const keys = path.split("."), last = keys.pop();
  for (const k of keys) o = o[k] = o[k] || {};
  if (sku && v === read(rules.default, path)) delete o[last]; else o[last] = v;
  tidy();
}
function forget(path) {
  const keys = path.split("."), last = keys.pop();
  const o = keys.reduce((x, k) => x && x[k], rules.skus[sku]);
  if (o) delete o[last];
  tidy();
}
function tidy() {    // no empty leftovers, so that an unchanged SKU counts as having no rules
  for (const [name, r] of Object.entries(rules.skus)) {
    for (const k of ["channels", "tile"]) if (r[k] && !Object.keys(r[k]).length) delete r[k];
    if (!Object.keys(r).length) delete rules.skus[name];
  }
}
// Channel names may hold anything, so they don't go through write()
const kindOf = (c) => (sku && rules.skus[sku] && rules.skus[sku].channels && rules.skus[sku].channels[c]) || rules.default.channels[c] || "auto";
function setKind(c, kind) {
  if (sku && !rules.skus[sku]) rules.skus[sku] = {};
  const o = sku ? rules.skus[sku] : rules.default;
  o.channels = o.channels || {};
  if (kind === (sku ? rules.default.channels[c] || "auto" : "auto")) delete o.channels[c]; else o.channels[c] = kind;
  tidy();
  changed();
}

// ---------------------------------------------------------------- showing it
function drawSkus() {
  const sel = $("#sku");
  sel.innerHTML = "";
  sel.add(new Option("All SKUs (the defaults)", ""));
  const names = [...new Set([...Object.keys(skus), ...Object.keys(rules.skus)])].filter((s) => s !== "unknown").sort();
  for (const s of names) sel.add(new Option(`${s.replace(/_/g, " ")}${rules.skus[s] ? "  (own rules)" : ""}`, s));
  sel.value = sku;
}

function draw() {
  drawSkus();
  for (const el of document.querySelectorAll("#rules [name]")) {
    const v = value(el.name);
    if (el !== document.activeElement) el.value = v === null ? "" : String(v);
  }
  for (const row of document.querySelectorAll("#rules [data-f]")) {
    const mine = own(row.dataset.f) !== undefined;
    row.classList.toggle("own", mine);
    let b = row.querySelector(".back");
    if (mine && !b) {
      b = document.createElement("button");
      b.type = "button"; b.className = "link back"; b.textContent = "use default";
      b.onclick = (e) => { e.preventDefault(); forget(row.dataset.f); changed(); };
      row.appendChild(b);
    } else if (!mine && b) b.remove();
  }
  const fixed = value("unit") === "vac";
  document.querySelectorAll(".u-pct").forEach((e) => e.classList.toggle("hidden", fixed));
  document.querySelectorAll(".u-vac").forEach((e) => e.classList.toggle("hidden", !fixed));
  $("#about").textContent = !sku ? "These apply to every SKU that has no rules of its own."
    : rules.skus[sku] ? "Marked fields are this SKU's own. Everything else follows the defaults."
      : "This SKU follows the defaults. Change anything below to give it rules of its own.";
  $("#reset").classList.toggle("hidden", !sku || !rules.skus[sku]);
  drawCircuits();
  const dirty = JSON.stringify(rules) !== JSON.stringify(saved);
  $("#save").disabled = $("#undo").disabled = !dirty;
  if (dirty) $("#msg").textContent = "Not saved yet.";
}

function drawCircuits() {
  const tb = $("#circuits tbody");
  tb.innerHTML = "";
  for (const c of channels) {
    const tr = document.createElement("tr"), st = stats[c];
    tr.innerHTML = `<td></td><td><select></select></td><td class="num"></td><td></td>`;
    tr.children[0].textContent = c;
    const sel = tr.querySelector("select");
    for (const [k, w] of Object.entries(KIND_WORDS)) sel.add(new Option(w, k));
    sel.value = kindOf(c);
    sel.setAttribute("aria-label", `Treat ${c} as`);
    sel.onchange = () => setKind(c, sel.value);
    tr.children[2].textContent = st && st.weak_pct !== null ? `${st.weak_pct}%` : "–";
    if (st && st.suggest && (sel.value === "critical" || sel.value === "auto")) {
      const b = document.createElement("button");
      b.type = "button"; b.className = "ghost small"; b.textContent = "Usually weak: mark as secondary?";
      b.onclick = () => setKind(c, "noncritical");
      tr.children[3].appendChild(b);
    }
    tb.appendChild(tr);
  }
}

// ---------------------------------------------------------------- past runs
const BAR = { g: "green", a: "amber", r: "red", p: "grey", n: "grey" };
const stamp = (t) => new Date(t * 1000).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
let previewTimer = null, previewNo = 0;

function verdictText(v) {
  if (!v.level) return "no colour: too few picks";
  return v.level + (v.reasons.length ? `: ${v.reasons.map((r) => r.text).join(", ")}` : "");
}
function previewSoon() { clearTimeout(previewTimer); previewTimer = setTimeout(preview, 350); }
async function preview() {
  const no = ++previewNo, note = $("#preview-note");
  let d;
  try { d = await ask("/api/labelling/preview", { sku: sku || null, rules }); } catch (e) {
    if (no === previewNo) note.textContent = e.message;
    return;
  }
  if (no !== previewNo) return;
  stats = Object.fromEntries(d.channels.map((c) => [c.name, c]));
  drawCircuits();
  note.textContent = d.runs.length ? `The newest ${d.runs.length === 1 ? "run" : `${d.runs.length} runs`}, with the tile as it would be at the end of each.`
    : "No runs of this SKU in the recordings yet.";
  const box = $("#preview");
  box.innerHTML = "";
  for (const r of d.runs) {
    const el = document.createElement("div");
    el.className = "lab-run";
    el.innerHTML = `<b></b><span class="muted small"></span><div class="lab-bar"></div><div class="small counts"></div>
      <div class="lab-verdict"><i class="dot"></i><span></span></div><div class="small muted was"></div>`;
    el.querySelector("b").textContent = (r.sku || "Unknown SKU").replace(/_/g, " ");
    el.querySelector("span").textContent = `${stamp(r.start)} · ${r.picks.toLocaleString()} picks`;
    const c = r.new.colours;
    for (const k of "garpn") if (c[k]) {
      const i = document.createElement("i");
      i.className = BAR[k]; i.style.width = `${(100 * c[k]) / r.picks}%`;
      el.querySelector(".lab-bar").appendChild(i);
    }
    el.querySelector(".counts").textContent = `${c.g} green, ${c.a} amber, ${c.r} red${c.p + c.n ? `, ${c.p + c.n} not counted` : ""}`;
    el.querySelector(".lab-verdict i").className = `dot ${r.new.tile.level || "grey"}`;
    el.querySelector(".lab-verdict span").textContent = `Tile ${verdictText(r.new.tile)}`;
    const was = r.saved, same = JSON.stringify(was) === JSON.stringify(r.new);
    el.querySelector(".was").textContent = same ? "" : `With the saved rules: ${was.colours.g} green, ${was.colours.a} amber, ${was.colours.r} red. Tile ${verdictText(was.tile)}`;
    box.appendChild(el);
  }
}

function changed() { draw(); previewSoon(); }

// ---------------------------------------------------------------- controls
$("#rules").addEventListener("input", (e) => {
  const el = e.target;
  if (!el.name) return;
  if (el.tagName === "SELECT") write(el.name, el.value);
  else if (el.value === "" && el.name.startsWith("tile.best_")) write(el.name, null);
  else if (el.value !== "" && Number.isFinite(+el.value)) write(el.name, +el.value);
  else return;      // half typed
  changed();
});
$("#rules").addEventListener("focusout", () => setTimeout(draw, 0));
$("#sku").onchange = () => { sku = $("#sku").value; stats = {}; changed(); };
$("#reset").onclick = () => { delete rules.skus[sku]; changed(); };
$("#undo").onclick = () => { rules = copyOf(saved); $("#msg").textContent = ""; changed(); };

function take(d) {
  rules = d.rules; saved = copyOf(rules); skus = d.skus; channels = d.channels;
  $("#pikpak").textContent = d.pikpak;
  document.title = `PMTemp · ${d.pikpak} · Labelling`;
  for (const [id, list] of [["#fixed-list", d.fixed], ["#undetected-list", d.undetected]]) {
    const box = $(id);
    box.innerHTML = "";
    for (const s of list || []) {
      const dt = document.createElement("dt"), dd = document.createElement("dd");
      dt.textContent = s.name; dd.textContent = s.rule;
      box.append(dt, dd);
    }
  }
}
$("#rules").onsubmit = async (e) => {
  e.preventDefault();
  try {
    take(await ask("/api/labelling", { rules }));
    changed();
    $("#msg").textContent = "Saved. Emperor picks it up within a few seconds.";
  } catch (err) { $("#msg").textContent = `Not saved: ${err.message}`; }
};

$("#copy").onclick = () => {
  const box = $("#transfer");
  box.value = JSON.stringify(saved);
  box.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (e) { /* select is enough */ }   // the clipboard API needs https
  $("#transfer-msg").textContent = ok ? "Copied." : "Selected: press Ctrl+C.";
};
$("#paste").onclick = () => {
  try {
    const d = JSON.parse($("#transfer").value);
    if (!d.default || !d.skus) throw new Error();
    rules = { default: { ...copyOf(saved.default), ...d.default }, skus: d.skus };
    $("#transfer-msg").textContent = "Filled in. Check them, then press Save rules.";
    changed();
  } catch (e) { $("#transfer-msg").textContent = "That isn't a copy of another robot's rules."; }
};
window.addEventListener("beforeunload", (e) => { if (rules && JSON.stringify(rules) !== JSON.stringify(saved)) e.preventDefault(); });

ask("/api/labelling").then((d) => { take(d); changed(); }).catch((e) => { $("#about").textContent = `Could not load the rules: ${e.message}`; });
