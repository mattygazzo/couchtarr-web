"""Fake Radarr/Sonarr/Prowlarr/qBittorrent/Seerr on one port, with made-up titles.

Used by the tests, and to try the dashboard without a real stack:
    python tests/fake_stack.py [port]
Then use http://127.0.0.1:<port>/<service> as each service's URL, any API key,
and admin / demo for qBittorrent.
"""
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GB = 10 ** 9


def day(n):
    return (datetime.now(timezone.utc) + timedelta(days=n)).strftime("%Y-%m-%dT20:00:00Z")


def torrent(name, state, progress, dl, up, size, category, eta):
    return {"name": name, "hash": name, "state": state, "progress": progress, "dlspeed": dl, "upspeed": up,
            "eta": eta, "size": size, "num_seeds": 24, "num_leechs": 5, "num_complete": 130, "num_incomplete": 18,
            "category": category, "added_on": int(time.time()) - 5400, "ratio": 1.32, "availability": 3}


def movie(title, year, has_file):
    return {"title": title, "year": year, "hasFile": has_file, "monitored": True}


def respond(service, path):
    if path.endswith("/system/status"):
        return {"version": {"radarr": "6.0.4", "sonarr": "4.0.16", "prowlarr": "2.3.0"}[service]}
    disks = [{"path": "/media", "totalSpace": 8000 * GB, "freeSpace": 2900 * GB},
             {"path": "/config", "totalSpace": 500 * GB, "freeSpace": 340 * GB}]
    return {
        ("radarr", "/api/v3/health"): [],
        ("radarr", "/api/v3/queue"): {"totalRecords": 1, "records": [{
            "title": "The.Paper.Lighthouse.2026.1080p", "movie": movie("The Paper Lighthouse", 2026, False),
            "status": "downloading", "trackedDownloadStatus": "ok", "trackedDownloadState": "downloading",
            "size": 9 * GB, "sizeleft": 3 * GB, "timeleft": "00:06:40", "downloadClient": "qBittorrent"}]},
        ("radarr", "/api/v3/calendar"): [
            {**movie("Midnight Orchard", 2026, False), "digitalRelease": day(3)},
            {**movie("A Map of Quiet Places", 2026, False), "inCinemas": day(9)}],
        ("radarr", "/api/v3/diskspace"): disks,
        ("radarr", "/api/v3/movie"): [movie("Movie %d" % i, 2020, i % 20 > 0) for i in range(240)],
        ("sonarr", "/api/v3/health"): [
            {"type": "warning", "message": "A new version of Sonarr is available"}],
        ("sonarr", "/api/v3/queue"): {"totalRecords": 1, "records": [{
            "title": "Harbor.Nine.S02E04.1080p", "series": {"title": "Harbor Nine"},
            "episode": {"seasonNumber": 2, "episodeNumber": 4}, "status": "completed",
            "trackedDownloadStatus": "ok", "trackedDownloadState": "importPending",
            "size": 2 * GB, "sizeleft": 0, "downloadClient": "qBittorrent"}]},
        ("sonarr", "/api/v3/calendar"): [
            {"series": {"title": t}, "seasonNumber": s, "episodeNumber": e, "title": n, "airDateUtc": day(d),
             "hasFile": False} for t, s, e, n, d in (
                 ("Harbor Nine", 2, 5, "Low Tide", 1), ("The Clockmaker's Sister", 1, 7, "Escapement", 4))],
        ("sonarr", "/api/v3/diskspace"): disks,
        ("sonarr", "/api/v3/series"): [{"statistics": {"episodeFileCount": 22, "episodeCount": 24}}] * 38,
        ("prowlarr", "/api/v1/health"): [],
        ("prowlarr", "/api/v1/indexer"): [
            {"id": i, "name": n, "enable": True, "protocol": "torrent"}
            for i, n in enumerate(("Example One", "Example Two", "Example Three"))],
        ("prowlarr", "/api/v1/indexerstatus"): [{"indexerId": 2, "disabledTill": day(1)}],
        ("qbittorrent", "/api/v2/transfer/info"): {
            "dl_info_speed": 18400000, "up_info_speed": 2300000, "dl_info_data": 64 * GB, "up_info_data": 21 * GB,
            "dht_nodes": 372, "connection_status": "connected", "last_external_address_v4": "203.0.113.24"},
        ("qbittorrent", "/api/v2/app/preferences"): {"listen_port": 51413},
        ("qbittorrent", "/api/v2/torrents/info"): [
            torrent("The.Paper.Lighthouse.2026.1080p", "downloading", 0.67, 14200000, 300000, 9 * GB, "radarr", 400),
            torrent("The.Clockmakers.Sister.S01E06.1080p", "downloading", 0.31, 4200000, 100000, 3 * GB, "sonarr", 520),
            torrent("Harbor.Nine.S02E04.1080p", "uploading", 1, 0, 1900000, 2 * GB, "sonarr", 8640000)],
        ("seerr", "/api/v1/status"): {"version": "3.5.2"},
        ("seerr", "/api/v1/request/count"): {"total": 57, "pending": 2, "processing": 3, "available": 52},
    }.get((service, path))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body, ctype="application/json", cookie=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        _, service, rest = self.path.split("?")[0].split("/", 2)
        path = "/" + rest
        if service == "qbittorrent":
            if "SID=demo" not in (self.headers.get("Cookie") or ""):
                return self.reply(403, b"Forbidden")
            if path == "/api/v2/app/version":
                return self.reply(200, b"v5.1.4", "text/plain")
        elif path != "/api/v1/status" and not self.headers.get("X-Api-Key"):
            return self.reply(401, b"{}")
        data = respond(service, path)
        self.reply(404 if data is None else 200, json.dumps(data).encode())

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        good = body == b"username=admin&password=demo"
        self.reply(200, b"Ok." if good else b"Fails.", "text/plain", "SID=demo; path=/" if good else None)


def serve(port=0):
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    httpd = serve(int(sys.argv[1]) if len(sys.argv) > 1 else 9999)
    print("fake stack on http://127.0.0.1:%d" % httpd.server_port, flush=True)
    httpd.serve_forever()
