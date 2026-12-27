"use strict";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const FIELD = {
  url: { label: "URL", type: "url", placeholder: "http://192.168.1.10:7878" },
  apiKey: { label: "API key", type: "password", placeholder: "Paste the API key" },
  username: { label: "Username", type: "text", placeholder: "admin" },
  password: { label: "Password", type: "password", placeholder: "WebUI password" },
};
const HELP = {
  qbittorrent: "WebUI login. If qBittorrent runs behind gluetun, use gluetun's address (e.g. http://gluetun:8080). Leave empty if this container's subnet is whitelisted in qBittorrent (Options → Web UI → Bypass authentication).",
  gluetun: "Optional. gluetun's control server (port 8000) shows VPN IP, location and forwarded port. Recent versions need an API key set in HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE; without it the dashboard uses qBittorrent's data instead.",
  seerr: "Overseerr / Jellyseerr / Seerr: API key in Settings → General.",
};
let state = null;
let dirty = false;

async function api(path, body) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const res = await fetch(path, { cache: "no-store", ...opt });
  let data = {};
  try { data = await res.json(); } catch (e) { /* empty */ }
  return { status: res.status, data };
}

// ---------------------------------------------------------------- auth
async function boot() {
  const { data } = await api("/api/auth");
  const toDashboard = new URLSearchParams(location.search).has("dashboard");
  if (data.authenticated) return loadSettings();
  const form = $("auth-form");
  form.classList.remove("hidden");
  if (data.setup) {
    $("auth-title").textContent = "Welcome";
    $("auth-sub").textContent = "Choose a password to protect the settings page. You can also require it for the dashboard, in Settings.";
    $("pw2-wrap").classList.remove("hidden");
    $("pw").autocomplete = "new-password";
    $("auth-btn").textContent = "Set password";
  }
  $("pw").focus();
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const msg = $("auth-msg");
    msg.className = "form-msg"; msg.textContent = "";
    if (data.setup && $("pw").value !== $("pw2").value) { msg.className = "form-msg err"; msg.textContent = "Passwords don't match."; return; }
    $("auth-btn").disabled = true;
    const r = await api(data.setup ? "/api/setup" : "/api/login", { password: $("pw").value });
    $("auth-btn").disabled = false;
    if (r.status !== 200) { msg.className = "form-msg err"; msg.textContent = r.data.error || "Something went wrong."; return; }
    if (toDashboard && !data.setup) { location.href = "/"; return; }
    form.classList.add("hidden");
    loadSettings();
  };
}

$("logout").onclick = async () => { await api("/api/logout", {}); location.reload(); };

// ---------------------------------------------------------------- settings
async function loadSettings() {
  const { status, data } = await api("/api/settings");
  if (status === 401) return location.reload();
  state = data.services;
  $("settings").classList.remove("hidden");
  $("logout").classList.remove("hidden");
  $("version").textContent = `Couchtarr web v${data.version}`;
  $("require-login").checked = data.requireLogin;
  $("require-login").disabled = data.requireLoginLocked;
  if (data.requireLoginLocked) $("require-login-help").textContent = "Set by the REQUIRE_LOGIN environment variable.";
  renderForm();
  Object.keys(state).forEach((name) => { if (state[name].enabled && state[name].url) test(name, true); });
}
$("require-login").addEventListener("change", () => markDirty());

function renderForm() {
  $("services-form").innerHTML = Object.entries(state).map(([name, s]) => {
    const inputs = s.fields.map((f) => {
      const meta = FIELD[f];
      const isSecret = meta.type === "password";
      const set = s[`${f}Set`];
      const ph = isSecret && set ? `${s[`${f}Hint`]}  (saved — type to replace)` : meta.placeholder;
      return `<div class="field"><label for="${name}-${f}">${meta.label}</label>
        <input id="${name}-${f}" data-svc="${name}" data-f="${f}" type="${isSecret ? "password" : meta.type === "url" ? "url" : "text"}"
          value="${isSecret ? "" : esc(s[f])}" placeholder="${esc(ph)}" autocomplete="off" spellcheck="false"></div>`;
    }).join("");
    return `<section class="card svc-card ${s.enabled ? "" : "disabled"}" id="card-${name}">
      <div class="card-head"><span class="dot off" id="dot-${name}"></span><h2>${esc(s.label)}</h2>${s.optional ? `<span class="badge">optional</span>` : ""}
        <label class="switch"><input type="checkbox" data-svc="${name}" data-f="enabled" ${s.enabled ? "checked" : ""}><span></span>Enabled</label></div>
      ${HELP[name] ? `<p class="help">${esc(HELP[name])}</p>` : ""}
      <div class="fields ${s.fields.length === 3 ? "three" : ""}">${inputs}</div>
      <div class="actions"><button class="btn" type="button" data-test="${name}">Test connection</button>
        <div class="result" id="res-${name}"><span></span></div></div>
    </section>`;
  }).join("");

  document.querySelectorAll("#services-form input").forEach((el) => {
    el.addEventListener("input", () => markDirty());
    el.addEventListener("change", () => {
      if (el.dataset.f === "enabled") $(`card-${el.dataset.svc}`).classList.toggle("disabled", !el.checked);
      markDirty();
    });
  });
  document.querySelectorAll("[data-test]").forEach((b) => b.addEventListener("click", () => test(b.dataset.test)));
}

function collect(name) {
  const out = {};
  document.querySelectorAll(`#services-form input[data-svc="${name}"]`).forEach((el) => {
    out[el.dataset.f] = el.type === "checkbox" ? el.checked : el.value;
  });
  return out;
}

function markDirty() {
  dirty = true;
  const m = $("save-msg");
  m.className = "msg"; m.textContent = "You have unsaved changes.";
}

async function test(name, quiet) {
  const res = $(`res-${name}`), dot = $(`dot-${name}`);
  res.className = "result"; res.innerHTML = `<span>${quiet ? "Checking…" : "Testing…"}</span>`;
  const r = await api(`/api/test/${name}`, collect(name));
  if (r.status === 401) return location.reload();
  const ok = r.status === 200 && r.data.ok;
  dot.className = `dot ${ok ? "ok" : "err"}`;
  res.className = `result ${ok ? "ok" : "err"}`;
  const detail = r.data.detail ? (ok && !String(r.data.detail).startsWith("public") ? `Connected · v${String(r.data.detail).replace(/^v/, "")}` : (ok ? `Connected · ${r.data.detail}` : r.data.detail)) : (r.data.error || "Failed");
  res.innerHTML = `<span>${esc(detail)}</span>`;
  res.title = detail;
}

$("save").onclick = async () => {
  const services = {};
  Object.keys(state).forEach((n) => { services[n] = collect(n); });
  $("save").disabled = true;
  const r = await api("/api/settings", { services, requireLogin: $("require-login").checked });
  $("save").disabled = false;
  const m = $("save-msg");
  if (r.status === 401) return location.reload();
  if (r.status !== 200) { m.className = "msg err"; m.textContent = r.data.error || "Could not save."; return; }
  state = r.data.services;
  dirty = false;
  renderForm();
  m.className = "msg ok"; m.textContent = "Saved. The dashboard uses the new settings right away.";
  Object.keys(state).forEach((name) => { if (state[name].enabled && state[name].url) test(name, true); });
};

$("pw-form").onsubmit = async (ev) => {
  ev.preventDefault();
  const m = $("pw-msg");
  const r = await api("/api/password", { current: $("pw-cur").value, new: $("pw-new").value });
  if (r.status === 200) { m.className = "form-msg ok"; m.textContent = "Password changed."; $("pw-form").reset(); }
  else { m.className = "form-msg err"; m.textContent = r.data.error || "Could not change the password."; }
};

window.addEventListener("beforeunload", (e) => { if (dirty) { e.preventDefault(); e.returnValue = ""; } });
boot();
