import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
import fake_stack  # noqa: E402
import server  # noqa: E402

PW = "correct horse"


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {k: v for k, v in os.environ.items() if not k.startswith("COUCHTARR_") and k != "REQUIRE_LOGIN"}
        for p in (mock.patch.object(server, "DATA_DIR", self.tmp.name),
                  mock.patch.object(server, "CONFIG_PATH", os.path.join(self.tmp.name, "config.json")),
                  mock.patch.object(server.time, "sleep"),
                  mock.patch.dict(os.environ, env, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        server.clear_cache()
        server.drop_all_sessions()
        self.web = self.start(ThreadingHTTPServer(("127.0.0.1", 0), server.Handler))
        self.stack = self.start(fake_stack.serve())

    def start(self, httpd):
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return "http://127.0.0.1:%d" % httpd.server_port

    def call(self, path, body=None, cookie=None, headers=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        if cookie:
            h["Cookie"] = cookie
        data = None if body is None else json.dumps(body).encode()
        try:
            r = urllib.request.urlopen(urllib.request.Request(self.web + path, data=data, headers=h), timeout=10)
        except urllib.error.HTTPError as e:
            r = e
        with r:
            raw = r.read()
            self.cookie = (r.headers.get("Set-Cookie") or "").split(";")[0]
            return r.status, json.loads(raw) if "json" in r.headers["Content-Type"] else raw

    def setup_password(self):
        self.assertEqual(self.call("/api/setup", {"password": PW})[0], 200)
        return self.cookie

    def configure(self, cookie, **extra):
        services = {n: {"url": "%s/%s" % (self.stack, n), "apiKey": "0123456789abcdef"}
                    for n in ("radarr", "sonarr", "prowlarr", "seerr")}
        services["qbittorrent"] = {"url": self.stack + "/qbittorrent", "username": "admin", "password": "demo"}
        return self.call("/api/settings", {"services": services, **extra}, cookie)

    def test_dashboard_collects_every_service(self):
        self.assertEqual(self.configure(self.setup_password())[0], 200)
        status, data = self.call("/api/dashboard")
        self.assertEqual(status, 200)
        for name in ("radarr", "sonarr", "prowlarr", "qbittorrent", "seerr"):
            self.assertTrue(data["services"][name]["ok"], (name, data["services"][name]))
            self.assertEqual(data["services"][name]["errors"], [])

    def test_secrets_never_leave_the_server(self):
        cookie = self.setup_password()
        self.configure(cookie)
        for path in ("/api/settings", "/api/dashboard"):
            self.assertNotIn("0123456789abcdef", json.dumps(self.call(path, cookie=cookie)[1]))

    def test_settings_need_login(self):
        self.setup_password()
        self.assertEqual(self.call("/api/settings")[0], 401)
        self.assertEqual(self.call("/api/settings", {"requireLogin": False})[0], 401)
        self.assertEqual(self.call("/api/test/radarr", {})[0], 401)
        self.assertEqual(self.call("/api/login", {"password": "wrong"})[0], 401)
        self.assertEqual(self.call("/api/login", {"password": PW})[0], 200)

    def test_require_login_setting(self):
        cookie = self.setup_password()
        self.assertEqual(self.call("/api/dashboard")[0], 200)
        self.configure(cookie, requireLogin=True)
        self.assertEqual(self.call("/api/dashboard")[0], 401)
        self.assertEqual(self.call("/api/dashboard", cookie=cookie)[0], 200)

    def test_require_login_env_wins_and_covers_first_run(self):
        os.environ["REQUIRE_LOGIN"] = "true"
        self.assertEqual(self.call("/api/dashboard")[0], 401)
        cookie = self.setup_password()
        self.configure(cookie, requireLogin=False)
        self.assertEqual(self.call("/api/dashboard")[0], 401)
        self.assertTrue(self.call("/api/settings", cookie=cookie)[1]["requireLoginLocked"])

    def test_env_password_closes_setup_and_never_replaces(self):
        os.environ["COUCHTARR_PASSWORD"] = PW
        server.seed_password()
        self.assertEqual(self.call("/api/setup", {"password": "intruder"})[0], 409)
        os.environ["COUCHTARR_PASSWORD"] = "another one"
        server.seed_password()
        self.assertEqual(self.call("/api/login", {"password": PW})[0], 200)

    def test_env_password_file_and_bad_values(self):
        path = os.path.join(self.tmp.name, "secret")
        os.environ["COUCHTARR_PASSWORD_FILE"] = path
        with self.assertRaises(SystemExit):
            server.seed_password()
        for content, ok in (("abc\n", False), (PW + "\n", True)):
            with open(path, "w") as fh:
                fh.write(content)
            if ok:
                server.seed_password()
                self.assertEqual(self.call("/api/login", {"password": PW})[0], 200)
            else:
                with self.assertRaises(SystemExit):
                    server.seed_password()

    def test_password_change_signs_out_other_sessions(self):
        old = self.setup_password()
        self.assertEqual(self.call("/api/password", {"current": "nope", "new": "new password"}, old)[0], 403)
        self.assertEqual(self.call("/api/password", {"current": PW, "new": "new password"}, old)[0], 200)
        new = self.cookie
        self.assertEqual(self.call("/api/settings", cookie=old)[0], 401)
        self.assertEqual(self.call("/api/settings", cookie=new)[0], 200)

    def test_config_from_1_0_0_with_gluetun_still_loads(self):
        cookie = self.setup_password()
        self.configure(cookie)
        with open(server.CONFIG_PATH) as fh:
            old = json.load(fh)
        old["services"]["gluetun"] = {"enabled": True, "url": self.stack, "apiKey": "k"}
        with open(server.CONFIG_PATH, "w") as fh:
            json.dump(old, fh)
        status, data = self.call("/api/dashboard")
        self.assertEqual(status, 200)
        self.assertNotIn("gluetun", data["services"])
        self.assertTrue(data["services"]["radarr"]["ok"])

    def test_reset_password_keeps_services(self):
        self.configure(self.setup_password())
        with mock.patch("builtins.print"):
            server.cli(["reset-password"])
        self.assertTrue(self.call("/api/auth")[1]["setup"])
        self.assertEqual(self.call("/api/setup", {"password": "a new password"})[0], 200)
        self.assertTrue(self.call("/api/dashboard")[1]["services"]["radarr"]["ok"])

    def test_rejects_other_origins_and_bad_input(self):
        self.assertEqual(self.call("/api/setup", {"password": PW}, headers={"Origin": "http://evil.example"})[0], 403)
        for bad in (None, 123456, ["a"] * 8, "short"):
            self.assertEqual(self.call("/api/setup", {"password": bad})[0], 400)
        self.assertEqual(self.call("/../server.py")[0], 404)


if __name__ == "__main__":
    unittest.main()
