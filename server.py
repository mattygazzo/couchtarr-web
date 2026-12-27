#!/usr/bin/env python3
"""Couchtarr Web - a tiny self-hosted dashboard for the *arr stack.

The browser never talks to the services directly: this server keeps the URLs and
API keys, queries Radarr / Sonarr / Prowlarr / qBittorrent / Seerr / gluetun and
returns one aggregated JSON document to the dashboard page.

Only the Python standard library is used.

CLI (handy for `docker exec`):
    python server.py                       run the server
    python server.py set <service> k=v ... set fields of a service (url, apiKey, username, password, enabled)
    python server.py reset-password        remove the password (restart the container afterwards)

Environment:
    COUCHTARR_PASSWORD        initial password, used only while none is set (min. 6 characters)
    COUCHTARR_PASSWORD_FILE   same, read from a file (Docker secrets)
    REQUIRE_LOGIN             true/false: ask for the password on the dashboard too (overrides the setting)
    PORT, DATA_DIR, SERVICE_TIMEOUT, ACCESS_LOG
"""
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.0.0"
DATA_DIR = os.environ.get("DATA_DIR", "/data")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
PORT = int(os.environ.get("PORT", "8090"))
TIMEOUT = float(os.environ.get("SERVICE_TIMEOUT", "6"))
SESSION_DAYS = 7
MIN_PASSWORD = 6

SERVICES = {
    "radarr": {"label": "Radarr", "fields": ["url", "apiKey"], "url": "http://radarr:7878"},
    "sonarr": {"label": "Sonarr", "fields": ["url", "apiKey"], "url": "http://sonarr:8989"},
    "prowlarr": {"label": "Prowlarr", "fields": ["url", "apiKey"], "url": "http://prowlarr:9696"},
    "qbittorrent": {"label": "qBittorrent", "fields": ["url", "username", "password"], "url": "http://qbittorrent:8080"},
    "seerr": {"label": "Seerr", "fields": ["url", "apiKey"], "url": "http://seerr:5055"},
    "gluetun": {"label": "gluetun", "fields": ["url", "apiKey"], "url": "http://gluetun:8000", "optional": True},
}
SECRET_FIELDS = {"apiKey", "password"}

_config_lock = threading.Lock()
_update_lock = threading.Lock()  # held across load + change + save
_sessions = {}  # token -> expiry (epoch seconds)
_sessions_lock = threading.Lock()


# --------------------------------------------------------------------------- config

def _default_config():
    return {
        "services": {
            name: {"enabled": not meta.get("optional"), "url": meta["url"],
                   **{f: "" for f in meta["fields"] if f != "url"}}
            for name, meta in SERVICES.items()
        },
        "auth": None,
        "requireLogin": False,
    }


def load_config():
    with _config_lock:
        cfg = _default_config()
        try:
            with open(CONFIG_PATH) as fh:
                saved = json.load(fh)
        except FileNotFoundError:
            return cfg
        for name, svc in (saved.get("services") or {}).items():
            if name in cfg["services"]:
                cfg["services"][name].update(svc)
        cfg["auth"] = saved.get("auth")
        cfg["requireLogin"] = bool(saved.get("requireLogin"))
        return cfg


def save_config(cfg):
    with _config_lock:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = CONFIG_PATH + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(cfg, fh, indent=2)
        os.replace(tmp, CONFIG_PATH)


def service_cfg(name):
    svc = load_config()["services"][name]
    if not svc.get("enabled") or not svc.get("url"):
        return None
    return svc


# --------------------------------------------------------------------------- auth

def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()
    return {"salt": salt, "hash": digest}


def check_password(password, auth):
    if not auth:
        return False
    return hmac.compare_digest(hash_password(password, auth["salt"])["hash"], auth["hash"])


def valid_password(password):
    return isinstance(password, str) and len(password) >= MIN_PASSWORD


def env_require_login():
    """True / False when REQUIRE_LOGIN is set, None when it is not. Unknown values mean True."""
    val = os.environ.get("REQUIRE_LOGIN", "").strip().lower()
    return None if not val else val not in ("0", "false", "no", "off")


def login_required(cfg):
    forced = env_require_login()
    return cfg["requireLogin"] if forced is None else forced


def seed_password():
    """Set the initial password from the environment; an existing one is never replaced."""
    path = os.environ.get("COUCHTARR_PASSWORD_FILE")
    if path:
        try:
            with open(path) as fh:
                password = fh.read().strip()
        except OSError as e:
            sys.exit("COUCHTARR_PASSWORD_FILE cannot be read: %s" % e)
    else:
        password = os.environ.get("COUCHTARR_PASSWORD", "")
        if not password:
            return
    cfg = load_config()
    if cfg["auth"] is not None:
        return
    if not valid_password(password):
        sys.exit("The initial password must have at least %d characters" % MIN_PASSWORD)
    cfg["auth"] = hash_password(password)
    save_config(cfg)
    print("Initial password set from the environment", flush=True)


def new_session():
    token = secrets.token_urlsafe(32)
    with _sessions_lock:
        now = time.time()
        for t in [t for t, exp in _sessions.items() if exp < now]:
            del _sessions[t]
        _sessions[token] = now + SESSION_DAYS * 86400
    return token


def valid_session(token):
    if not token:
        return False
    with _sessions_lock:
        exp = _sessions.get(token)
        return bool(exp and exp > time.time())


def drop_all_sessions():
    with _sessions_lock:
        _sessions.clear()


def drop_session(token):
    with _sessions_lock:
        _sessions.pop(token, None)


# --------------------------------------------------------------------------- http client

class ServiceError(Exception):
    pass


def http_request(method, url, headers=None, data=None, timeout=TIMEOUT):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise ServiceError("authentication failed (HTTP %d)" % e.code)
        raise ServiceError("HTTP %d" % e.code)
    except urllib.error.URLError as e:
        raise ServiceError("unreachable (%s)" % getattr(e, "reason", e))
    except (TimeoutError, OSError) as e:
        raise ServiceError("unreachable (%s)" % e)


def get_json(url, headers=None):
    _, raw, _ = http_request("GET", url, headers={"Accept": "application/json", **(headers or {})})
    try:
        return json.loads(raw or b"null")
    except ValueError:
        raise ServiceError("unexpected response (not JSON)")


def arr_get(svc, api, path, params=None):
    url = svc["url"].rstrip("/") + "/api/%s/%s" % (api, path)
    if params:
        url += "?" + urllib.parse.urlencode(params)
    return get_json(url, {"X-Api-Key": svc.get("apiKey", "")})


class QBit:
    """qBittorrent WebUI client that keeps its SID cookie between calls."""
    _lock = threading.Lock()
    _sid = {}  # (url, user, password) -> SID

    @classmethod
    def _key(cls, svc):
        return (svc["url"].rstrip("/"), svc.get("username", ""), svc.get("password", ""))

    @classmethod
    def _login(cls, svc):
        base = svc["url"].rstrip("/")
        data = urllib.parse.urlencode({"username": svc.get("username", ""), "password": svc.get("password", "")}).encode()
        _, raw, headers = http_request("POST", base + "/api/v2/auth/login", data=data, headers={
            "Referer": base, "Origin": base, "Content-Type": "application/x-www-form-urlencoded"})
        if raw.strip() != b"Ok.":
            raise ServiceError("login failed (wrong username or password)")
        sid = None
        for cookie in headers.get_all("Set-Cookie") or []:
            part = cookie.split(";", 1)[0]
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip() in ("SID", "QBT_SID") or k.strip().startswith("QBT_SID"):
                    sid = "%s=%s" % (k.strip(), v.strip())
        with cls._lock:
            cls._sid[cls._key(svc)] = sid
        return sid

    @classmethod
    def get(cls, svc, path, as_json=True):
        base = svc["url"].rstrip("/")
        key = cls._key(svc)
        for attempt in range(2):
            with cls._lock:
                sid = cls._sid.get(key)
            if sid is None and svc.get("username") and attempt == 0:
                sid = cls._login(svc)
            headers = {"Referer": base}
            if sid:
                headers["Cookie"] = sid
            try:
                _, raw, _ = http_request("GET", base + path, headers=headers)
            except ServiceError as e:
                if "authentication" in str(e) and attempt == 0 and svc.get("username"):
                    cls._login(svc)
                    continue
                if "authentication" in str(e) and not svc.get("username"):
                    raise ServiceError("authentication required: set username and password "
                                       "(or whitelist this container's subnet in qBittorrent)")
                raise
            if not as_json:
                return raw.decode(errors="replace").strip()
            try:
                return json.loads(raw)
            except ValueError:
                raise ServiceError("unexpected response (not JSON)")
        raise ServiceError("login failed")


# --------------------------------------------------------------------------- cache

_cache = {}
_cache_lock = threading.Lock()


def cached(key, ttl, fn):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = fn()
    with _cache_lock:
        _cache[key] = (now, value)
    return value


def clear_cache():
    with _cache_lock:
        _cache.clear()


def safe(fn, default=None):
    """Run a sub-fetch; on failure return (default, error message)."""
    try:
        return fn(), None
    except ServiceError as e:
        return default, str(e)
    except Exception as e:  # never let one widget break the dashboard
        return default, "error: %s" % e


# --------------------------------------------------------------------------- collectors

def _iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def _health(svc, api, name):
    items = cached(name + ":health", 60, lambda: arr_get(svc, api, "health"))
    return [{"source": SERVICES[name]["label"], "type": h.get("type"), "message": h.get("message"),
             "wiki": h.get("wikiUrl")} for h in items or []]


def _queue_item(rec, kind):
    if kind == "radarr":
        m = rec.get("movie") or {}
        title = "%s (%s)" % (m.get("title") or rec.get("title"), m.get("year") or "?") if m else rec.get("title")
    else:
        s, e = rec.get("series") or {}, rec.get("episode") or {}
        if s:
            title = "%s S%02dE%02d" % (s.get("title"), e.get("seasonNumber") or 0, e.get("episodeNumber") or 0)
        else:
            title = rec.get("title")
    msgs = []
    for sm in rec.get("statusMessages") or []:
        msgs.extend(sm.get("messages") or [])
    if rec.get("errorMessage"):
        msgs.append(rec["errorMessage"])
    size = rec.get("size") or 0
    left = rec.get("sizeleft") or 0
    return {
        "source": kind, "title": title, "release": rec.get("title"),
        "status": rec.get("status"), "trackedStatus": rec.get("trackedDownloadStatus"),
        "trackedState": rec.get("trackedDownloadState"), "messages": msgs[:3],
        "progress": (1 - left / size) if size else 0, "size": size, "timeleft": rec.get("timeleft"),
        "client": rec.get("downloadClient"), "protocol": rec.get("protocol"),
    }


def collect_radarr():
    svc = service_cfg("radarr")
    if not svc:
        return {"configured": False}
    status, err = safe(lambda: cached("radarr:status", 300, lambda: arr_get(svc, "v3", "system/status")))
    if err:
        return {"configured": True, "ok": False, "error": err}
    out = {"configured": True, "ok": True, "version": status.get("version"), "errors": []}
    out["health"], e = safe(lambda: _health(svc, "v3", "radarr"), [])
    e and out["errors"].append(e)

    q, e = safe(lambda: cached("radarr:queue", 5, lambda: arr_get(
        svc, "v3", "queue", {"pageSize": 100, "includeMovie": "true"})), {})
    out["queue"] = [_queue_item(r, "radarr") for r in (q or {}).get("records", [])]
    out["queueTotal"] = (q or {}).get("totalRecords", len(out["queue"]))
    e and out["errors"].append(e)

    now = datetime.now(timezone.utc)
    cal, e = safe(lambda: cached("radarr:calendar", 300, lambda: arr_get(svc, "v3", "calendar", {
        "start": _iso(now - timedelta(days=1)), "end": _iso(now + timedelta(days=30)), "unmonitored": "false"})), [])
    upcoming = []
    for m in cal or []:
        dates = [(k, m.get(k)) for k in ("digitalRelease", "physicalRelease", "inCinemas") if m.get(k)]
        future = sorted([(v, k) for k, v in dates if v >= _iso(now - timedelta(days=1))])
        if not future:
            continue
        upcoming.append({"kind": "movie", "title": m.get("title"), "year": m.get("year"), "date": future[0][0],
                         "release": future[0][1], "hasFile": m.get("hasFile")})
    out["calendar"] = upcoming
    e and out["errors"].append(e)

    out["disks"], e = safe(lambda: cached("radarr:disk", 300, lambda: arr_get(svc, "v3", "diskspace")), [])
    e and out["errors"].append(e)
    movies, e = safe(lambda: cached("radarr:movies", 600, lambda: arr_get(svc, "v3", "movie")), [])
    if movies:
        out["library"] = {"total": len(movies), "withFile": sum(1 for m in movies if m.get("hasFile")),
                          "monitoredMissing": sum(1 for m in movies if m.get("monitored") and not m.get("hasFile"))}
    return out


def collect_sonarr():
    svc = service_cfg("sonarr")
    if not svc:
        return {"configured": False}
    status, err = safe(lambda: cached("sonarr:status", 300, lambda: arr_get(svc, "v3", "system/status")))
    if err:
        return {"configured": True, "ok": False, "error": err}
    out = {"configured": True, "ok": True, "version": status.get("version"), "errors": []}
    out["health"], e = safe(lambda: _health(svc, "v3", "sonarr"), [])
    e and out["errors"].append(e)

    q, e = safe(lambda: cached("sonarr:queue", 5, lambda: arr_get(
        svc, "v3", "queue", {"pageSize": 100, "includeSeries": "true", "includeEpisode": "true"})), {})
    out["queue"] = [_queue_item(r, "sonarr") for r in (q or {}).get("records", [])]
    out["queueTotal"] = (q or {}).get("totalRecords", len(out["queue"]))
    e and out["errors"].append(e)

    now = datetime.now(timezone.utc)
    cal, e = safe(lambda: cached("sonarr:calendar", 300, lambda: arr_get(svc, "v3", "calendar", {
        "start": _iso(now - timedelta(hours=12)), "end": _iso(now + timedelta(days=14)),
        "includeSeries": "true", "unmonitored": "false"})), [])
    out["calendar"] = [{
        "kind": "episode", "title": (ep.get("series") or {}).get("title") or "?",
        "episode": "S%02dE%02d" % (ep.get("seasonNumber") or 0, ep.get("episodeNumber") or 0),
        "episodeTitle": ep.get("title"), "date": ep.get("airDateUtc"), "hasFile": ep.get("hasFile"),
    } for ep in cal or [] if ep.get("airDateUtc")]
    e and out["errors"].append(e)

    out["disks"], e = safe(lambda: cached("sonarr:disk", 300, lambda: arr_get(svc, "v3", "diskspace")), [])
    e and out["errors"].append(e)
    series, e = safe(lambda: cached("sonarr:series", 600, lambda: arr_get(svc, "v3", "series")), [])
    if series:
        stats = [s.get("statistics") or {} for s in series]
        out["library"] = {"total": len(series),
                          "episodes": sum(s.get("episodeFileCount", 0) for s in stats),
                          "episodesTotal": sum(s.get("episodeCount", 0) for s in stats)}
    return out


def collect_prowlarr():
    svc = service_cfg("prowlarr")
    if not svc:
        return {"configured": False}
    status, err = safe(lambda: cached("prowlarr:status", 300, lambda: arr_get(svc, "v1", "system/status")))
    if err:
        return {"configured": True, "ok": False, "error": err}
    out = {"configured": True, "ok": True, "version": status.get("version"), "errors": []}
    out["health"], e = safe(lambda: _health(svc, "v1", "prowlarr"), [])
    e and out["errors"].append(e)
    idx, e = safe(lambda: cached("prowlarr:indexers", 120, lambda: arr_get(svc, "v1", "indexer")), [])
    e and out["errors"].append(e)
    st, e = safe(lambda: cached("prowlarr:indexerstatus", 60, lambda: arr_get(svc, "v1", "indexerstatus")), [])
    e and out["errors"].append(e)
    now = _iso(datetime.now(timezone.utc))
    failing = {s.get("indexerId"): s for s in st or [] if (s.get("disabledTill") or "") > now}
    out["indexers"] = [{
        "name": i.get("name"), "enabled": i.get("enable"), "protocol": i.get("protocol"),
        "failing": i.get("id") in failing, "disabledTill": (failing.get(i.get("id")) or {}).get("disabledTill"),
    } for i in idx or []]
    return out


def collect_qbittorrent():
    svc = service_cfg("qbittorrent")
    if not svc:
        return {"configured": False}
    version, err = safe(lambda: cached("qbit:version", 300, lambda: QBit.get(svc, "/api/v2/app/version", as_json=False)))
    if err:
        return {"configured": True, "ok": False, "error": err}
    out = {"configured": True, "ok": True, "version": version, "errors": []}
    out["transfer"], e = safe(lambda: cached("qbit:transfer", 3, lambda: QBit.get(svc, "/api/v2/transfer/info")), {})
    e and out["errors"].append(e)
    prefs, e = safe(lambda: cached("qbit:prefs", 60, lambda: QBit.get(svc, "/api/v2/app/preferences")), {})
    e and out["errors"].append(e)
    out["listenPort"] = (prefs or {}).get("listen_port")
    torrents, e = safe(lambda: cached("qbit:torrents", 3, lambda: QBit.get(svc, "/api/v2/torrents/info")), [])
    e and out["errors"].append(e)
    keep = ("name", "hash", "state", "progress", "dlspeed", "upspeed", "eta", "size", "num_seeds", "num_leechs",
            "num_complete", "num_incomplete", "category", "added_on", "ratio", "availability")
    out["torrents"] = [{k: t.get(k) for k in keep} for t in torrents or []]
    return out


def collect_seerr():
    svc = service_cfg("seerr")
    if not svc:
        return {"configured": False}
    base = svc["url"].rstrip("/")
    hdr = {"X-Api-Key": svc.get("apiKey", "")}
    status, err = safe(lambda: cached("seerr:status", 300, lambda: get_json(base + "/api/v1/status", hdr)))
    if err:
        return {"configured": True, "ok": False, "error": err}
    out = {"configured": True, "ok": True, "version": status.get("version"), "errors": []}
    out["requests"], e = safe(lambda: cached("seerr:count", 60, lambda: get_json(base + "/api/v1/request/count", hdr)), {})
    e and out["errors"].append(e)
    return out


def collect_gluetun():
    svc = service_cfg("gluetun")
    if not svc:
        return {"configured": False}
    base = svc["url"].rstrip("/")
    hdr = {"X-API-Key": svc.get("apiKey", "")} if svc.get("apiKey") else {}
    ip, err = safe(lambda: cached("gluetun:ip", 30, lambda: get_json(base + "/v1/publicip/ip", hdr)))
    if err:
        return {"configured": True, "ok": False, "error": err}
    out = {"configured": True, "ok": True, "publicIp": ip, "errors": []}
    vpn, e = safe(lambda: cached("gluetun:vpn", 15, lambda: get_json(base + "/v1/vpn/status", hdr)), {})
    out["vpnStatus"] = (vpn or {}).get("status")
    pf, e2 = safe(lambda: cached("gluetun:pf", 30, lambda: get_json(base + "/v1/portforward", hdr)), {})
    if e2:
        pf, e2 = safe(lambda: cached("gluetun:pf-old", 30, lambda: get_json(base + "/v1/openvpn/portforwarded", hdr)), {})
    out["forwardedPort"] = (pf or {}).get("port")
    return out


COLLECTORS = {
    "radarr": collect_radarr, "sonarr": collect_sonarr, "prowlarr": collect_prowlarr,
    "qbittorrent": collect_qbittorrent, "seerr": collect_seerr, "gluetun": collect_gluetun,
}
_pool = ThreadPoolExecutor(max_workers=12)


def dashboard():
    futures = {name: _pool.submit(fn) for name, fn in COLLECTORS.items()}
    services = {}
    for name, fut in futures.items():
        try:
            services[name] = fut.result(timeout=TIMEOUT * 3)
        except Exception as e:
            services[name] = {"configured": True, "ok": False, "error": "timeout (%s)" % e.__class__.__name__}
        services[name]["label"] = SERVICES[name]["label"]
    return {"generatedAt": _iso(datetime.now(timezone.utc)), "services": services}


def test_service(name, svc):
    """Quick connectivity/auth probe used by the settings page."""
    if not svc.get("url"):
        raise ServiceError("URL missing")
    if name in ("radarr", "sonarr"):
        v = arr_get(svc, "v3", "system/status").get("version")
    elif name == "prowlarr":
        v = arr_get(svc, "v1", "system/status").get("version")
    elif name == "qbittorrent":
        QBit._sid.pop(QBit._key(svc), None)
        v = QBit.get(svc, "/api/v2/app/version", as_json=False)
        QBit.get(svc, "/api/v2/transfer/info")
    elif name == "seerr":
        base, hdr = svc["url"].rstrip("/"), {"X-Api-Key": svc.get("apiKey", "")}
        v = get_json(base + "/api/v1/status", hdr).get("version")
        get_json(base + "/api/v1/request/count", hdr)  # this one needs a valid key
    elif name == "gluetun":
        hdr = {"X-API-Key": svc["apiKey"]} if svc.get("apiKey") else {}
        ip = get_json(svc["url"].rstrip("/") + "/v1/publicip/ip", hdr)
        v = "public IP %s" % (ip or {}).get("public_ip", "?")
    else:
        raise ServiceError("unknown service")
    return v


# --------------------------------------------------------------------------- settings helpers

def mask(value):
    if not value:
        return ""
    return "•" * 8 + (value[-4:] if len(value) > 8 else "")


def public_settings(cfg):
    out = {}
    for name, meta in SERVICES.items():
        svc = cfg["services"][name]
        out[name] = {"label": meta["label"], "fields": meta["fields"], "optional": bool(meta.get("optional")),
                     "enabled": svc.get("enabled", False)}
        for f in meta["fields"]:
            if f in SECRET_FIELDS:
                out[name][f] = ""
                out[name][f + "Set"] = bool(svc.get(f))
                out[name][f + "Hint"] = mask(svc.get(f))
            else:
                out[name][f] = svc.get(f, "")
    return out


def merged_service(cfg, name, incoming):
    """Combine posted fields with stored ones; blank secret = keep stored value."""
    svc = dict(cfg["services"][name])
    for f in SERVICES[name]["fields"]:
        if f not in incoming:
            continue
        val = incoming[f]
        if not isinstance(val, str):
            continue
        val = val.strip()
        if f in SECRET_FIELDS and val == "":
            continue
        if f == "url":
            val = val.rstrip("/")
            if val and not val.startswith(("http://", "https://")):
                val = "http://" + val
        svc[f] = val
    if isinstance(incoming.get("clear"), list):
        for f in incoming["clear"]:
            if f in SECRET_FIELDS:
                svc[f] = ""
    if "enabled" in incoming:
        svc["enabled"] = bool(incoming["enabled"])
    return svc


# --------------------------------------------------------------------------- HTTP server

CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".ttf": "font/ttf",
                 ".png": "image/png", ".ico": "image/x-icon", ".webmanifest": "application/manifest+json"}
PAGES = {"/": "index.html", "/settings": "settings.html"}


class Handler(BaseHTTPRequestHandler):
    server_version = "CouchtarrWeb/" + VERSION
    sys_version = ""

    def log_message(self, fmt, *args):
        if os.environ.get("ACCESS_LOG"):
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    # ---- helpers
    def _headers(self, code, ctype, length, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _json(self, code, obj, extra=None):
        body = json.dumps(obj).encode()
        self._headers(code, "application/json", len(body), {"Cache-Control": "no-store", **(extra or {})})
        self.wfile.write(body)

    def _cookie(self, name):
        for part in (self.headers.get("Cookie") or "").split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                if k == name:
                    return v
        return None

    def _authed(self):
        return valid_session(self._cookie("ctw_session"))

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n < 0 or n > 64 * 1024:
            raise ValueError("body too large")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw or b"{}")

    def _same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        return urllib.parse.urlparse(origin).netloc == self.headers.get("Host")

    # ---- routes
    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/dashboard":
            if login_required(load_config()) and not self._authed():
                return self._json(401, {"error": "login required"})
            return self._json(200, dashboard())
        if path == "/api/auth":
            cfg = load_config()
            return self._json(200, {"setup": cfg["auth"] is None, "authenticated": self._authed()})
        if path == "/api/settings":
            if not self._authed():
                return self._json(401, {"error": "login required"})
            cfg = load_config()
            return self._json(200, {"services": public_settings(cfg), "version": VERSION,
                                    "requireLogin": login_required(cfg),
                                    "requireLoginLocked": env_require_login() is not None})
        if path == "/healthz":
            return self._json(200, {"ok": True})
        return self._static(path)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if not self._same_origin() or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._json(403, {"error": "forbidden"})
        try:
            body = self._body()
        except ValueError:
            return self._json(400, {"error": "invalid JSON"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "invalid JSON"})

        cookie_flags = "Path=/; HttpOnly; SameSite=Strict; Max-Age=%d" % (SESSION_DAYS * 86400)
        if path == "/api/setup":
            pw = body.get("password")
            with _update_lock:
                cfg = load_config()
                if cfg["auth"] is not None:
                    return self._json(409, {"error": "password already set"})
                if not valid_password(pw):
                    return self._json(400, {"error": "use at least %d characters" % MIN_PASSWORD})
                cfg["auth"] = hash_password(pw)
                save_config(cfg)
            return self._json(200, {"ok": True}, {"Set-Cookie": "ctw_session=%s; %s" % (new_session(), cookie_flags)})
        if path == "/api/login":
            if not check_password(str(body.get("password") or ""), load_config()["auth"]):
                time.sleep(1.0)
                return self._json(401, {"error": "wrong password"})
            return self._json(200, {"ok": True}, {"Set-Cookie": "ctw_session=%s; %s" % (new_session(), cookie_flags)})
        if path == "/api/logout":
            drop_session(self._cookie("ctw_session"))
            return self._json(200, {"ok": True}, {"Set-Cookie": "ctw_session=; Path=/; Max-Age=0; SameSite=Strict"})

        if not self._authed():
            return self._json(401, {"error": "login required"})

        if path == "/api/settings":
            services = body.get("services") or {}
            if not isinstance(services, dict):
                return self._json(400, {"error": "invalid settings"})
            with _update_lock:
                cfg = load_config()
                for name, incoming in services.items():
                    if name in SERVICES and isinstance(incoming, dict):
                        cfg["services"][name] = merged_service(cfg, name, incoming)
                if isinstance(body.get("requireLogin"), bool) and env_require_login() is None:
                    cfg["requireLogin"] = body["requireLogin"]
                save_config(cfg)
            clear_cache()
            with QBit._lock:
                QBit._sid.clear()
            return self._json(200, {"ok": True, "services": public_settings(cfg)})
        if path.startswith("/api/test/"):
            name = path.rsplit("/", 1)[-1]
            if name not in SERVICES:
                return self._json(404, {"error": "unknown service"})
            svc = merged_service(load_config(), name, body)
            try:
                return self._json(200, {"ok": True, "detail": test_service(name, svc)})
            except ServiceError as e:
                return self._json(200, {"ok": False, "detail": str(e)})
        if path == "/api/password":
            if not check_password(str(body.get("current") or ""), load_config()["auth"]):
                time.sleep(1.0)
                return self._json(403, {"error": "current password is wrong"})
            if not valid_password(body.get("new")):
                return self._json(400, {"error": "use at least %d characters" % MIN_PASSWORD})
            with _update_lock:
                cfg = load_config()
                cfg["auth"] = hash_password(body["new"])
                save_config(cfg)
            drop_all_sessions()  # sign out every other browser, keep this one
            return self._json(200, {"ok": True}, {"Set-Cookie": "ctw_session=%s; %s" % (new_session(), cookie_flags)})
        return self._json(404, {"error": "not found"})

    def _static(self, path):
        rel = PAGES.get(path, path.lstrip("/"))
        full = os.path.realpath(os.path.join(STATIC_DIR, rel))
        if not full.startswith(os.path.realpath(STATIC_DIR) + os.sep) or not os.path.isfile(full):
            body = b"Not found"
            self._headers(404, "text/plain", len(body))
            return self.wfile.write(body)
        with open(full, "rb") as fh:
            data = fh.read()
        ext = os.path.splitext(full)[1]
        cache = "public, max-age=604800" if ext == ".ttf" else "no-cache"
        self._headers(200, CONTENT_TYPES.get(ext, "application/octet-stream"), len(data), {"Cache-Control": cache})
        self.wfile.write(data)


def cli(argv):
    if argv[0] == "set" and len(argv) >= 2 and argv[1] in SERVICES:
        cfg = load_config()
        incoming = {}
        for kv in argv[2:]:
            k, _, v = kv.partition("=")
            incoming[k] = v.lower() in ("1", "true", "yes", "on") if k == "enabled" else v
        cfg["services"][argv[1]] = merged_service(cfg, argv[1], incoming)
        save_config(cfg)
        print("updated %s" % argv[1])
    elif argv[0] == "reset-password":
        cfg = load_config()
        cfg["auth"] = None
        save_config(cfg)
        print("password removed: restart the container, then open the settings page to choose a new one")
    else:
        print(__doc__)
        sys.exit(1)


def main():
    if len(sys.argv) > 1:
        return cli(sys.argv[1:])
    seed_password()
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    httpd.daemon_threads = True
    print("Couchtarr Web %s listening on :%d (data in %s)" % (VERSION, PORT, DATA_DIR), flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
