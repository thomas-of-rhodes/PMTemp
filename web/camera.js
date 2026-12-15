"use strict";
// Live page: setting up the camera that takes a tiny photo of each placement.
// The corners are fractions of the picture: top left, top right, bottom right, bottom left.

const CORNER_NAMES = ["1", "2", "3", "4"];
let camRegion = [[0.2236, 0.5908], [0.3736, 0.4711], [0.5502, 0.6653], [0.37, 0.835]];   // the middle crate on PP6
let camPicture = null, camDrag = -1, camLoaded = false;

const camSay = (text, bad) => { const el = $("#cam-msg"); el.textContent = text; el.classList.toggle("danger-text", !!bad); };

function fillCamera(s) {        // called with the settings, by app.js
  if (camLoaded) return;        // don't overwrite what is being typed
  camLoaded = true;
  $("#cam-on").checked = s.photos;
  $("#cam-source").value = s.photo_source;
  $("#feed-url").value = s.feed_url;
  showSource();
  $("#cam-url").value = s.camera_url;
  $("#cam-user").value = s.camera_user;
  $("#cam-password").placeholder = s.camera_password_set ? "saved, leave blank to keep" : "";
  $("#cam-delays").value = s.photo_delays.join(", ");
  if (s.photo_region) camRegion = s.photo_region;
}

function showCamera(p) {        // called with the status, by app.js
  $("#camera-card").classList.toggle("hidden", !p.advanced);
  let text = "Off";
  if (!p.tool) text = "This Pi has no tool to crop pictures (Python's Pillow), so photos can't be taken.";
  else if (p.error) text = `Not working: ${p.error}`;
  else if (p.on && p.last) {
    text = `On: ${p.taken.toLocaleString()} taken since start-up` + (p.missed ? `, ${p.missed.toLocaleString()} missed` : "") +
      `. The last ${p.last.took ? `took the camera ${p.last.took.toFixed(1)} s and ` : ""}is ${(p.last.bytes / 1000).toFixed(1)} KB.`;
  } else if (p.on) text = "On: waiting for a placement.";
  else if (!p.camera) text = "Off: no camera set up.";
  $("#cam-status").textContent = text;
}

const isFeed = () => $("#cam-source").value === "feed";

function showSource() {         // the feed needs no login and no region
  document.querySelectorAll(".for-feed").forEach((el) => el.classList.toggle("hidden", !isFeed()));
  document.querySelectorAll(".for-camera").forEach((el) => el.classList.toggle("hidden", isFeed()));
  $("#cam-connect").textContent = isFeed() ? "Save and take photos" : "Save and show the picture";
  $("#cam-region").classList.add("hidden");
  $("#feed-shot").replaceChildren();
}
$("#cam-source").onchange = () => { showSource(); camSay("Not saved yet."); };

async function saveCamera(extra) {
  const patch = { photos: $("#cam-on").checked, photo_source: $("#cam-source").value,
    feed_url: $("#feed-url").value.trim(), camera_url: $("#cam-url").value.trim(), camera_user: $("#cam-user").value.trim(),
    photo_delays: $("#cam-delays").value, ...extra };
  if ($("#cam-password").value) patch.camera_password = $("#cam-password").value;
  const s = await post("/api/settings", patch);
  $("#cam-password").value = "";
  camLoaded = false;
  fillCamera(s);
  return s;
}

async function fetchPicture(url, body) {
  const res = await fetch(url, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || res.statusText);
  const img = new Image();
  img.src = URL.createObjectURL(await res.blob());
  await img.decode();
  return img;
}

// Runs fn with the button greyed out, and says what went wrong
async function camBusy(button, text, fn) {
  button.disabled = true;
  camSay(text);
  try { await fn(); } catch (e) { camSay(e.message, true); }
  button.disabled = false;
}

$("#cam-form").onsubmit = (e) => {
  e.preventDefault();
  camBusy($("#cam-connect"), "Asking for a picture…", async () => {
    if (isFeed()) {
      await saveCamera({ photos: true });
      $("#feed-shot").replaceChildren(await fetchPicture("/api/camera/preview"));
      camSay("Saved. This is the QC Camera Feed right now. A photo will be taken after each placement.");
      pollStatus();
      return;
    }
    await saveCamera({});
    camPicture = await fetchPicture("/api/camera/preview");
    $("#cam-region").classList.remove("hidden");
    drawRegion();
    camSay("Drag the numbered corners onto the crates: 1 top left, 2 top right, 3 bottom right, 4 bottom left.");
  });
};

$("#cam-try").onclick = () => camBusy($("#cam-try"), "Taking a photo…", async () => {
  const img = await fetchPicture("/api/camera/try", { region: camRegion });
  $("#cam-result").replaceChildren(img);
  camSay("This is what each pick's photo will look like.");
});

$("#cam-save").onclick = () => camBusy($("#cam-save"), "Saving…", async () => {
  $("#cam-on").checked = true;
  await saveCamera({ photo_region: camRegion, photos: true });
  $("#cam-region").classList.remove("hidden");
  camSay("Saved. A photo will be taken after each placement.");
  pollStatus();
});

$("#cam-on").onchange = () => camBusy($("#cam-on"), "Saving…", async () => {
  const on = $("#cam-on").checked;
  const s = await post("/api/settings", { photos: on });
  camSay(on && s.photo_source === "camera" && !s.photo_region ? "Now set up the camera below." : "");
  pollStatus();
});

// ---------------------------------------------------------------- drawing the region
const camCanvas = $("#cam-canvas");

function drawRegion() {
  if (!camPicture) return;
  const c = camCanvas.getContext("2d"), W = camCanvas.width = camPicture.naturalWidth, H = camCanvas.height = camPicture.naturalHeight;
  const pts = camRegion.map(([x, y]) => [x * W, y * H]), r = W / 55;
  c.drawImage(camPicture, 0, 0);
  c.fillStyle = "rgba(0, 0, 0, .45)";      // darken what isn't kept
  c.beginPath();
  c.rect(0, 0, W, H);
  pts.forEach(([x, y], i) => (i ? c.lineTo(x, y) : c.moveTo(x, y)));
  c.closePath();
  c.fill("evenodd");
  c.strokeStyle = "#ff6a00";
  c.lineWidth = W / 300;
  c.beginPath();
  pts.forEach(([x, y], i) => (i ? c.lineTo(x, y) : c.moveTo(x, y)));
  c.closePath();
  c.stroke();
  c.font = `bold ${r * 1.3}px system-ui, sans-serif`;
  c.textAlign = "center";
  c.textBaseline = "middle";
  pts.forEach(([x, y], i) => {
    c.fillStyle = "#ff6a00";
    c.beginPath(); c.arc(x, y, r, 0, 7); c.fill();
    c.fillStyle = "#fff";
    c.fillText(CORNER_NAMES[i], x, y);
  });
}

function camPoint(e) {
  const b = camCanvas.getBoundingClientRect();
  return [(e.clientX - b.left) / b.width, (e.clientY - b.top) / b.height].map((v) => Math.min(1, Math.max(0, v)));
}
camCanvas.onpointerdown = (e) => {
  const [x, y] = camPoint(e), shape = camCanvas.height / camCanvas.width;
  const far = camRegion.map(([a, b]) => Math.hypot(a - x, (b - y) * shape));
  camDrag = far.indexOf(Math.min(...far));
  camCanvas.setPointerCapture(e.pointerId);
  camCanvas.onpointermove(e);
};
camCanvas.onpointermove = (e) => {
  if (camDrag < 0) return;
  camRegion = camRegion.map((p, i) => (i === camDrag ? camPoint(e).map((v) => Math.round(v * 1e4) / 1e4) : p));
  drawRegion();
};
camCanvas.onpointerup = camCanvas.onpointercancel = () => { camDrag = -1; };
