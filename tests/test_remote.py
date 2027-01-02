import http.client
import json
import os
import stat
import unittest
from unittest import mock

from llama_xui import backend, network, remote
from tests.helpers import TmpCase

PW = "correct horse"


class Remote(TmpCase):
    def setUp(self):
        super().setUp()
        for name, value in (("interfaces", lambda *a: []), ("local_name", lambda *a: None), ("firewall", lambda *a, **k: {"tool": None, "state": "none", "ours": False})):
            p = mock.patch.object(network, name, value)
            p.start()
            self.addCleanup(p.stop)
        backend._NETS.clear()
        backend.CFG["remote_port"] = 0
        self.addCleanup(backend.remote_stop)

    def enable(self):
        r = backend.remote_set({"password": PW, "enabled": True})
        self.assertTrue(r["listening"], r)
        self.port = r["port"]

    def req(self, method, path, body=None, cookie=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        if cookie:
            headers["Cookie"] = cookie
        if method == "POST":
            headers.setdefault("X-XUI", "1")
        c.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data, r.getheader("Set-Cookie")

    def sign_in(self):
        st, _, cookie = self.req("POST", "/login", {"password": PW})
        self.assertEqual(st, 200)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        return cookie.split(";")[0]

    def test_off_by_default_and_needs_a_password(self):
        self.assertFalse(backend.remote_get()["listening"])
        with self.assertRaises(ValueError):
            backend.remote_set({"enabled": True})
        with self.assertRaises(ValueError):
            backend.remote_set({"password": "short"})
        self.assertFalse(backend.remote_get()["has_password"])

    def test_password_is_stored_hashed_and_private(self):
        self.enable()
        with open(self.paths.gui_password) as f:
            self.assertNotIn(PW, f.read())
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.gui_password).st_mode), 0o600)

    def test_nothing_without_signing_in(self):
        self.enable()
        st, body, _ = self.req("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(b'id="pw"', body)
        self.assertNotIn(b"swRemote", body)
        for path in ("/api/status", "/api/logs", "/api/remote", "/api/launch"):
            self.assertEqual(self.req("GET", path)[0], 401, path)
        with mock.patch.object(backend, "control", side_effect=AssertionError):
            self.assertEqual(self.req("POST", "/api/service/stop", {})[0], 401)
        self.assertEqual(self.req("POST", "/api/network/key", {}, cookie="xui_session=guess")[0], 401)

    def test_signed_in_gets_the_page_and_can_sign_out(self):
        self.enable()
        cookie = self.sign_in()
        st, body, _ = self.req("GET", "/", cookie=cookie)
        self.assertIn(b"<body data-remote", body)
        self.assertNotIn(b"<body data-remote", backend.static_file("index.html"))
        with mock.patch.object(backend, "control", lambda *a, **k: {"ok": True, "message": "did"}):
            self.assertEqual(self.req("POST", "/api/service/stop", {}, cookie=cookie)[0], 200)
        self.assertEqual(self.req("POST", "/api/service/stop", {}, cookie=cookie, **{"X-XUI": "0"})[0], 403)
        self.assertEqual(self.req("POST", "/logout", {}, cookie=cookie)[0], 200)
        self.assertEqual(self.req("GET", "/api/launch", cookie=cookie)[0], 401)

    def test_local_only_actions_are_refused(self):
        self.enable()
        cookie = self.sign_in()
        for path in ("/api/open", "/api/app/restart", "/api/update/install", "/api/setup", "/api/network/firewall",
                     "/api/remote", "/api/remote/firewall", "/api/something-new"):
            self.assertEqual(self.req("POST", path, {"enabled": False}, cookie=cookie)[0], 403, path)
        self.assertTrue(backend.remote_get()["listening"])

    def test_command_running_settings_stay_local(self):
        self.enable()
        cookie = self.sign_in()
        values = {k: str(v) for k, v in backend.launch_get()["defaults"].items()}
        for change in ({"extra": "--tools all"}, {"slot_save_path": "/tmp"}):
            body = self.req("POST", "/api/launch", {"scope": "", "values": dict(values, **change)}, cookie=cookie)[1]
            self.assertFalse(json.loads(body)["ok"], change)
        body = self.req("POST", "/api/launch", {"scope": "", "values": dict(values, ctx="4096")}, cookie=cookie)[1]
        self.assertTrue(json.loads(body)["ok"], body)
        self.assertNotIn("extra", backend.load_lc()["defaults"].get("extra", ""))

    def test_port_in_use_is_reported_and_recovers(self):
        import socket
        with socket.socket() as s:
            s.bind(("0.0.0.0", 0))
            s.listen()
            backend.CFG["remote_port"] = s.getsockname()[1]
            r = backend.remote_set({"password": PW, "enabled": True})
            self.assertFalse(r["listening"])
            self.assertIn("cannot be used", r["error"])
        backend.remote_sync()
        self.assertTrue(backend.remote_get()["listening"])

    def test_wrong_password_and_lockout(self):
        self.enable()
        for _ in range(remote.TRIES):
            self.assertEqual(self.req("POST", "/login", {"password": "nope nope"})[0], 403)
        self.assertEqual(self.req("POST", "/login", {"password": PW})[0], 429)
        with mock.patch.object(backend.AUTH, "clock", lambda c=backend.AUTH.clock: c() + remote.LOCK_SECONDS + 1):
            self.sign_in()

    def test_bad_requests(self):
        self.enable()
        self.assertEqual(self.req("GET", "/", Host="evil.example.com")[0], 403)
        self.assertEqual(self.req("POST", "/login", {"nope": 1})[0], 400)
        self.assertEqual(self.req("POST", "/login", {"password": "x" * 5000})[0], 400)

    def test_new_password_and_turning_off_sign_everyone_out(self):
        self.enable()
        cookie = self.sign_in()
        backend.remote_set({"password": "another password"})
        self.assertEqual(self.req("GET", "/api/launch", cookie=cookie)[0], 401)
        backend.remote_set({"enabled": False})
        with self.assertRaises(OSError):
            self.req("GET", "/")

    def test_only_private_addresses_and_local_names(self):
        for a in ("192.168.1.5", "10.0.0.2", "127.0.0.1", "169.254.1.1"):
            self.assertTrue(remote.local_client(a), a)
        self.assertFalse(remote.local_client("8.8.8.8"))
        for h in ("192.168.1.5:27284", "my-pc.local:27284", "mypc", "[::1]:1"):
            self.assertTrue(remote.local_host_header(h), h)
        for h in ("", "evil.com", "192.168.1.5.evil.com"):
            self.assertFalse(remote.local_host_header(h), h)

    def test_chat_link_points_at_the_server_computer(self):
        ep = {"chat": "http://127.0.0.1:8080/", "lan": "http://192.168.1.2:8080/v1"}
        self.assertEqual(backend.remote_endpoints(ep, "my-pc.local:27284")["chat"], "http://my-pc.local:8080/")
        self.assertIsNone(backend.remote_endpoints(dict(ep, lan=None), "my-pc.local:27284")["chat"])


if __name__ == "__main__":
    unittest.main()
