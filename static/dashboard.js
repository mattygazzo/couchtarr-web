"use strict";

const REFRESH_MS = 5000;
const HISTORY = 60;
const ORDER = ["radarr", "sonarr", "prowlarr", "qbittorrent", "seerr", "gluetun"];
const STUCK = new Set(["stalledDL", "metaDL", "forcedMetaDL", "error", "missingFiles"]);
const SEEDING = new Set(["uploading", "stalledUP", "forcedUP", "queuedUP"]);
const DOWNLOADING = new Set(["downloading", "forcedDL", "metaDL", "forcedMetaDL", "stalledDL", "queuedDL", "checkingDL", "allocating", "moving", "checkingResumeData"]);

const $ = (id) => document.getElementById(id);
const hist = { dl: [], ul: [] };
let filter = "active";
let last = null;
let lastOk = 0;
let timer = null;

// ---------------------------------------------------------------- formatting
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function bytes(n, digits = 1) {
  if (n == null || isNaN(n)) return "–";
  const u = ["B", "KB", "MB", "GB", "TB", "PB"];
  let i = 0;
  while (Math.abs(n) >= 1000 && i < u.length - 1) { n /= 1000; i++; }
  return `${n.toFixed(i === 0 ? 0 : (n >= 100 ? 0 : digits))} ${u[i]}`;
}
function speedParts(n) {
  const [v, unit] = bytes(n || 0).split(" ");
  return { v, unit: unit + "/s" };
}
function eta(sec) {
  if (sec == null || sec < 0 || sec >= 8640000) return "∞";
  if (sec < 60) return `${sec}s`;
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  return `${m}m`;
}
function timeleftFromArr(t) { // "01:02:03" or "1.02:03:04"
  if (!t) return null;
  const m = String(t).match(/^(?:(\d+)\.)?(\d+):(\d+):(\d+)/);
  if (!m) return null;
  return (+(m[1] || 0)) * 86400 + (+m[2]) * 3600 + (+m[3]) * 60 + (+m[4]);
}
function ago(ts) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - ts));
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
function sameDay(a, b) { return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate(); }

const STATE_LABEL = {
  downloading: ["Downloading", "info"], forcedDL: ["Downloading", "info"], metaDL: ["Fetching metadata", "warn"],
  forcedMetaDL: ["Fetching metadata", "warn"], stalledDL: ["Stalled", "warn"], queuedDL: ["Queued", ""],
  pausedDL: ["Paused", ""], stoppedDL: ["Stopped", ""], checkingDL: ["Checking", ""], allocating: ["Allocating", ""],
  uploading: ["Seeding", "ok"], stalledUP: ["Seeding", "ok"], forcedUP: ["Seeding", "ok"], queuedUP: ["Queued", ""],
  pausedUP: ["Completed", "ok"], stoppedUP: ["Completed", "ok"], checkingUP: ["Checking", ""], error: ["Error", "err"],
  missingFiles: ["Missing files", "err"], moving: ["Moving", "info"], checkingResumeData: ["Checking", ""],
};

// ---------------------------------------------------------------- widgets
function sparkline(values, color) {
  const w = 240, h = 34, max = Math.max(...values, 1);
  if (values.length < 2) return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true"></svg>`;
  const step = w / (HISTORY - 1);
  const off = (HISTORY - values.length) * step;
  const pts = values.map((v, i) => [off + i * step, h - 2 - (v / max) * (h - 6)]);
  const line = pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join("");
  const area = `${line}L${pts[pts.length - 1][0].toFixed(1)},${h}L${pts[0][0].toFixed(1)},${h}Z`;
  return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">
    <path class="area" d="${area}" fill="${color}"></path><path class="line" d="${line}" stroke="${color}"></path></svg>`;
}

function tile(el, { label, value, unit = "", sub = "", tone = "", extra = "" }) {
  el.className = `tile span-3 ${tone}`;
  el.innerHTML = `<div class="tile-label">${label}</div>
    <div class="tile-value">${esc(value)}${unit ? `<span class="unit">${esc(unit)}</span>` : ""}</div>
    <div class="tile-sub">${sub}</div>${extra}`;
}

function setBars(root) {
  root.querySelectorAll("[data-w]").forEach((el) => { el.style.width = `${Math.max(0, Math.min(100, +el.dataset.w))}%`; });
}

// ---------------------------------------------------------------- render
function renderServices(s) {
  $("services").innerHTML = ORDER.map((k) => {
    const v = s[k] || {};
    let dot = "off", sub = "Not configured";
    if (v.configured) {
      if (v.ok) { dot = (v.errors && v.errors.length) ? "warn" : "ok"; sub = v.version ? `v${String(v.version).replace(/^v/, "")}` : "Online"; }
      else { dot = "err"; sub = v.error || "Offline"; }
    }
    return `<div class="svc" title="${esc(sub)}"><span class="dot ${dot}"></span><div><div class="svc-name">${esc(v.label || k)}</div><div class="svc-sub">${esc(sub)}</div></div></div>`;
  }).join("");
}

function renderTiles(s) {
  const q = s.qbittorrent || {};
  const t = q.transfer || {};
  const live = q.configured && q.ok;
  hist.dl.push(live ? t.dl_info_speed || 0 : 0); hist.ul.push(live ? t.up_info_speed || 0 : 0);
  if (hist.dl.length > HISTORY) { hist.dl.shift(); hist.ul.shift(); }

  const dl = speedParts(t.dl_info_speed), ul = speedParts(t.up_info_speed);
  tile($("t-dl"), { label: "↓ Download", value: live ? dl.v : "–", unit: live ? dl.unit : "",
    sub: live ? `${bytes(t.dl_info_data)} this session${t.dl_rate_limit ? ` · limit ${speedParts(t.dl_rate_limit).v} ${speedParts(t.dl_rate_limit).unit}` : ""}` : "qBittorrent offline",
    extra: sparkline(hist.dl, "#8ab4ff") });
  tile($("t-ul"), { label: "↑ Upload", value: live ? ul.v : "–", unit: live ? ul.unit : "",
    sub: live ? `${bytes(t.up_info_data)} this session${t.up_rate_limit ? ` · limit ${speedParts(t.up_rate_limit).v} ${speedParts(t.up_rate_limit).unit}` : ""}` : "qBittorrent offline",
    extra: sparkline(hist.ul, "#c59bff") });

  const tor = q.torrents || [];
  const dlCount = tor.filter((x) => DOWNLOADING.has(x.state)).length;
  const stuck = tor.filter((x) => STUCK.has(x.state)).length;
  tile($("t-tor"), { label: "Torrents", value: live ? dlCount : "–", unit: live ? "downloading" : "",
    sub: live ? `${tor.length} total · ${tor.filter((x) => SEEDING.has(x.state)).length} seeding` : "",
    tone: stuck ? "warn" : "",
    extra: !live ? "" : stuck ? `<div class="tile-sub"><span class="badge warn">${stuck} stuck</span></div>` : `<div class="tile-sub"><span class="badge ok">nothing stuck</span></div>` });

  const g = s.gluetun || {};
  const status = t.connection_status;
  const ip = (g.ok && g.publicIp && g.publicIp.public_ip) || t.last_external_address_v4 || "";
  const where = g.ok && g.publicIp ? [g.publicIp.city, g.publicIp.country].filter(Boolean).join(", ") : "";
  const port = (g.ok && g.forwardedPort) || q.listenPort;
  const tone = !live ? "err" : status === "connected" ? "ok" : status === "firewalled" ? "warn" : "err";
  const label = !live ? "Offline" : status === "connected" ? "Connected" : status === "firewalled" ? "Firewalled" : "Disconnected";
  tile($("t-conn"), { label: "Connection", value: label, tone,
    sub: [ip && `IP ${esc(ip)}`, where && esc(where), port && `port ${esc(port)}`].filter(Boolean).join(" · ") || "–",
    extra: live ? `<div class="tile-sub">${t.dht_nodes ?? 0} DHT nodes${g.ok && g.vpnStatus ? ` · VPN ${esc(g.vpnStatus)}` : ""}</div>` : "" });
}

function renderTorrents(s) {
  const q = s.qbittorrent || {};
  const box = $("torrents");
  if (!q.configured) { box.innerHTML = `<div class="empty">qBittorrent is not configured. <a href="/settings">Open settings</a></div>`; $("tor-count").textContent = "0"; return; }
  if (!q.ok) { box.innerHTML = `<div class="empty">qBittorrent unreachable: ${esc(q.error)}</div>`; return; }
  const all = (q.torrents || []).slice();
  const pick = {
    active: (x) => DOWNLOADING.has(x.state) || x.dlspeed > 0 || x.upspeed > 0,
    stalled: (x) => STUCK.has(x.state),
    seeding: (x) => SEEDING.has(x.state) || x.state === "pausedUP" || x.state === "stoppedUP",
    all: () => true,
  }[filter];
  const list = all.filter(pick).sort((a, b) => {
    const r = (x) => (STUCK.has(x.state) ? 1 : DOWNLOADING.has(x.state) ? 0 : 2);
    return r(a) - r(b) || (b.dlspeed - a.dlspeed) || (b.added_on - a.added_on);
  });
  $("tor-count").textContent = String(list.length);
  if (!list.length) {
    const msg = { active: "Nothing downloading right now.", stalled: "No stuck torrents.", seeding: "Nothing seeding.", all: "No torrents." }[filter];
    box.innerHTML = `<div class="empty">${msg}</div>`; return;
  }
  const shown = list.slice(0, 25);
  box.innerHTML = shown.map((x) => {
    const [lbl, tone] = STATE_LABEL[x.state] || [x.state, ""];
    const pct = Math.round((x.progress || 0) * 1000) / 10;
    const barTone = tone === "warn" ? "warn" : tone === "err" ? "err" : x.progress >= 1 ? "ok" : (x.dlspeed > 0 ? "" : "idle");
    const isDl = x.progress < 1;
    const right = isDl
      ? `<div>${x.dlspeed > 0 ? `↓ ${bytes(x.dlspeed)}/s` : "—"}</div><div class="eta">${x.dlspeed > 0 ? `ETA ${eta(x.eta)}` : `${pct}%`}</div>`
      : `<div>${x.upspeed > 0 ? `↑ ${bytes(x.upspeed)}/s` : "—"}</div><div class="eta">ratio ${(x.ratio || 0).toFixed(2)}</div>`;
    const swarm = `seeds ${x.num_seeds}${x.num_complete >= 0 ? ` (${x.num_complete})` : ""} · peers ${x.num_leechs}${x.num_incomplete >= 0 ? ` (${x.num_incomplete})` : ""}`;
    return `<div class="tor">
      <div class="tor-name" title="${esc(x.name)}">${esc(x.name)}</div>
      <div class="tor-right">${right}</div>
      <div class="tor-meta"><span class="badge ${tone}">${esc(lbl)}</span>${x.category ? `<span class="badge">${esc(x.category)}</span>` : ""}
        <span>${pct}% of ${bytes(x.size)}</span><span>${swarm}</span><span>added ${ago(x.added_on)}</span></div>
      <div class="bar ${barTone}"><span data-w="${pct}"></span></div>
    </div>`;
  }).join("") + (list.length > shown.length ? `<div class="empty more">+ ${list.length - shown.length} more</div>` : "");
  setBars(box);
}

function renderHealth(s) {
  const items = [];
  for (const k of ["radarr", "sonarr", "prowlarr"]) {
    const v = s[k] || {};
    if (v.configured && v.ok) (v.health || []).forEach((h) => items.push(h));
  }
  for (const k of ORDER) {
    const v = s[k] || {};
    if (v.configured && !v.ok) items.unshift({ source: v.label, type: "error", message: v.error || "Unreachable" });
  }
  $("health-count").textContent = String(items.length);
  if (!items.length) { $("health").innerHTML = `<div class="health-ok"><span class="dot ok"></span>All systems healthy</div>`; return; }
  $("health").innerHTML = items.slice(0, 8).map((h) => {
    const tone = h.type === "error" ? "err" : h.type === "warning" ? "warn" : "info";
    const msg = esc(h.message);
    return `<div class="row"><div class="icon-k ${tone}">${tone === "info" ? "i" : "!"}</div>
      <div class="row-main"><div class="row-sub">${esc(h.source)}</div><div>${h.wiki ? `<a href="${esc(h.wiki)}" target="_blank" rel="noopener noreferrer">${msg}</a>` : msg}</div></div></div>`;
  }).join("") + (items.length > 8 ? `<div class="empty more">+ ${items.length - 8} more</div>` : "");
}

function renderIndexers(s) {
  const p = s.prowlarr || {};
  const box = $("indexers");
  if (!p.configured) { box.innerHTML = `<div class="empty">Prowlarr not configured.</div>`; $("idx-sum").textContent = ""; return; }
  if (!p.ok) { box.innerHTML = `<div class="empty">Prowlarr unreachable.</div>`; $("idx-sum").textContent = ""; return; }
  const idx = p.indexers || [];
  const en = idx.filter((i) => i.enabled), failing = en.filter((i) => i.failing);
  $("idx-sum").textContent = `${en.length - failing.length}/${en.length} working`;
  if (!idx.length) { box.innerHTML = `<div class="empty">No indexers.</div>`; return; }
  box.innerHTML = `<div class="idx">${idx.slice().sort((a, b) => (b.failing - a.failing) || (b.enabled - a.enabled) || a.name.localeCompare(b.name)).map((i) => {
    const tone = !i.enabled ? "" : i.failing ? "err" : "ok";
    const title = i.failing && i.disabledTill ? `Disabled until ${new Date(i.disabledTill).toLocaleString()}` : (i.enabled ? "Working" : "Disabled");
    return `<span class="badge ${tone}" title="${esc(title)}">${esc(i.name)}</span>`;
  }).join("")}</div>`;
}

function renderQueue(s) {
  const items = [];
  let configured = false;
  for (const k of ["radarr", "sonarr"]) {
    const v = s[k] || {};
    if (v.configured) configured = true;
    if (v.configured && v.ok) (v.queue || []).forEach((q) => items.push(q));
  }
  $("queue-count").textContent = String(items.length);
  const box = $("queue");
  if (!configured) { box.innerHTML = `<div class="empty">Radarr / Sonarr not configured.</div>`; return; }
  if (!items.length) { box.innerHTML = `<div class="empty">Queue is empty.</div>`; return; }
  const rank = (q) => (q.trackedStatus === "warning" || q.trackedStatus === "error" ? 0 : q.trackedState === "importPending" || q.trackedState === "importBlocked" ? 1 : 2);
  items.sort((a, b) => rank(a) - rank(b));
  box.innerHTML = items.slice(0, 10).map((q) => {
    let tone = "info", lbl = q.status || "";
    if (q.trackedStatus === "warning") { tone = "warn"; lbl = "Warning"; }
    if (q.trackedStatus === "error" || q.status === "failed") { tone = "err"; lbl = "Failed"; }
    if (q.trackedState === "importPending") { tone = "purple"; lbl = "Import pending"; }
    if (q.trackedState === "importBlocked") { tone = "warn"; lbl = "Import blocked"; }
    if (q.trackedState === "importing") { tone = "ok"; lbl = "Importing"; }
    if (tone === "info") lbl = ({ downloading: "Downloading", queued: "Queued", paused: "Paused", completed: "Completed", delay: "Delayed" }[q.status] || lbl);
    const left = timeleftFromArr(q.timeleft);
    return `<div class="row">
      <span class="badge ${q.source === "radarr" ? "warn" : "info"}">${q.source === "radarr" ? "Movie" : "TV"}</span>
      <div class="row-main"><div class="row-title" title="${esc(q.release)}">${esc(q.title)}</div>
        <div class="row-sub">${Math.round(q.progress * 100)}% of ${bytes(q.size)}${left != null ? ` · ${eta(left)} left` : ""}${q.client ? ` · ${esc(q.client)}` : ""}</div>
        ${q.messages && q.messages.length ? `<div class="row-msg">${esc(q.messages[0])}</div>` : ""}</div>
      <span class="badge ${tone}">${esc(lbl)}</span></div>`;
  }).join("") + (items.length > 10 ? `<div class="empty more">+ ${items.length - 10} more</div>` : "");
}

function renderUpcoming(s) {
  const items = [];
  let configured = false;
  for (const k of ["radarr", "sonarr"]) {
    const v = s[k] || {};
    if (v.configured) configured = true;
    if (v.configured && v.ok) (v.calendar || []).forEach((c) => items.push(c));
  }
  const box = $("upcoming");
  if (!configured) { box.innerHTML = `<div class="empty">Radarr / Sonarr not configured.</div>`; return; }
  const limit = Date.now() + 14 * 86400000, floor = Date.now() - 18 * 3600000;
  const list = items.filter((c) => { const t = Date.parse(c.date); return t >= floor && t <= limit; })
    .sort((a, b) => Date.parse(a.date) - Date.parse(b.date)).slice(0, 10);
  if (!list.length) { box.innerHTML = `<div class="empty">Nothing coming up.</div>`; return; }
  const today = new Date();
  const REL = { digitalRelease: "Digital release", physicalRelease: "Blu-ray release", inCinemas: "In cinemas" };
  box.innerHTML = list.map((c) => {
    const d = new Date(c.date);
    const isMovie = c.kind === "movie";
    const sub = isMovie ? `${REL[c.release] || "Release"}${c.year ? ` · ${c.year}` : ""}`
      : `${esc(c.episode)}${c.episodeTitle ? ` · ${esc(c.episodeTitle)}` : ""}`;
    const time = isMovie ? DAYS[d.getDay()] : `${DAYS[d.getDay()]} ${d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
    return `<div class="row"><div class="date-box ${sameDay(d, today) ? "today" : ""}"><div class="d">${d.getDate()}</div><div class="m">${MONTHS[d.getMonth()]}</div></div>
      <div class="row-main"><div class="row-title">${esc(c.title)}</div><div class="row-sub">${sub}</div></div>
      <div class="row-right">${time}<br>${c.hasFile ? `<span class="badge ok">downloaded</span>` : `<span class="badge">${isMovie ? "Movie" : "TV"}</span>`}</div></div>`;
  }).join("");
}

function renderLibrary(s) {
  const r = s.radarr || {}, so = s.sonarr || {}, se = s.seerr || {};
  const cells = [];
  if (r.ok && r.library) cells.push(["Movies", r.library.withFile, `/ ${r.library.total}`], ["Movies missing", r.library.monitoredMissing, "monitored"]);
  if (so.ok && so.library) cells.push(["Series", so.library.total, ""], ["Episodes", so.library.episodes, `/ ${so.library.episodesTotal}`]);
  if (se.ok && se.requests) {
    const q = se.requests;
    cells.push(["Requests", q.total ?? 0, `${q.pending ?? 0} pending`], ["Processing", q.processing ?? 0, `${q.available ?? 0} available`]);
  }
  $("library").innerHTML = cells.length
    ? cells.map(([k, v, sub]) => `<div><div class="k">${esc(k)}</div><div class="v">${esc(v ?? "–")} <small>${esc(sub)}</small></div></div>`).join("")
    : `<div class="empty">No data yet.</div>`;
}

function renderStorage(s) {
  const seen = new Map();
  for (const k of ["radarr", "sonarr"]) {
    const v = s[k] || {};
    if (!(v.ok && v.disks)) continue;
    for (const d of v.disks) {
      if (!d.totalSpace) continue;
      const key = `${d.totalSpace}:${Math.round(d.freeSpace / 1e9)}`;
      if (!seen.has(key)) seen.set(key, { ...d, paths: [d.path] });
      else if (!seen.get(key).paths.includes(d.path)) seen.get(key).paths.push(d.path);
    }
  }
  const disks = [...seen.values()].filter((d) => !/^\/(etc|proc|sys|dev)/.test(d.path)).sort((a, b) => b.totalSpace - a.totalSpace).slice(0, 6);
  if (!disks.length) { $("storage").innerHTML = `<div class="empty">No disk data.</div>`; return; }
  $("storage").innerHTML = disks.map((d) => {
    const used = 1 - d.freeSpace / d.totalSpace;
    const tone = used > 0.92 ? "err" : used > 0.8 ? "warn" : "ok";
    return `<div class="disk"><div class="disk-top"><span class="path" title="${esc(d.paths.join(", "))}">${esc(d.paths.join(" · "))}</span>
      <span class="free">${bytes(d.freeSpace)} free of ${bytes(d.totalSpace)}</span></div>
      <div class="bar ${tone}"><span data-w="${(used * 100).toFixed(1)}"></span></div></div>`;
  }).join("");
  setBars($("storage"));
}

function renderBanner(s) {
  const any = ORDER.some((k) => (s[k] || {}).configured);
  $("banner").innerHTML = any ? "" : `<div class="banner"><div><strong>Welcome!</strong> Add your services' URLs and API keys to start monitoring.</div><a class="btn primary" href="/settings">Open settings</a></div>`;
}

function render(data) {
  const s = data.services || {};
  renderBanner(s); renderServices(s); renderTiles(s); renderTorrents(s);
  renderHealth(s); renderIndexers(s); renderQueue(s); renderUpcoming(s); renderLibrary(s); renderStorage(s);
}

// ---------------------------------------------------------------- loop
function setStatus() {
  const pulse = $("pulse"), label = $("updated");
  if (!lastOk) { pulse.className = "pulse down"; label.textContent = "Server unreachable"; return; }
  const age = Math.round((Date.now() - lastOk) / 1000);
  pulse.className = age > 20 ? "pulse stale" : "pulse";
  label.textContent = age < 3 ? "Live" : `Updated ${age}s ago`;
}

async function tick() {
  clearTimeout(timer);
  try {
    const res = await fetch("/api/dashboard", { cache: "no-store" });
    if (res.status === 401) { location.href = "/settings?dashboard"; return; }
    if (!res.ok) throw new Error(res.status);
    last = await res.json();
    lastOk = Date.now();
    render(last);
  } catch (e) {
    if (!last) lastOk = 0;
  }
  setStatus();
  if (!document.hidden) timer = setTimeout(tick, REFRESH_MS);
}

document.querySelectorAll(".chip[data-f]").forEach((b) => b.addEventListener("click", () => {
  filter = b.dataset.f;
  document.querySelectorAll(".chip[data-f]").forEach((x) => x.classList.toggle("on", x === b));
  if (last) renderTorrents(last.services || {});
}));
document.addEventListener("visibilitychange", () => { if (!document.hidden) tick(); });
setInterval(setStatus, 1000);
tick();
