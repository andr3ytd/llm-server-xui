import http.client
import json
import threading
import unittest
from unittest import mock

from llama_xui import backend, svc, updater
from tests.helpers import TmpCase


class Http(TmpCase):
    def setUp(self):
        super().setUp()
        self.srv = backend.make_server(0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def req(self, method, path, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def test_binds_loopback_only(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")

    def test_page_served(self):
        st, body = self.req("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(b"<html", body)
        self.assertNotIn(b"/home/", body)         # no hardcoded personal path in the shipped page
        self.assertEqual(self.req("GET", "/favicon.svg")[0], 200)

    def test_host_check_blocks_dns_rebinding(self):
        self.assertEqual(self.req("GET", "/", {"Host": "evil.example:8000"})[0], 403)
        self.assertEqual(self.req("GET", "/api/launch", {"Host": "127.0.0.1.evil.com"})[0], 403)
        self.assertEqual(self.req("GET", "/api/launch", {"Host": "localhost:1"})[0], 200)
        self.assertEqual(self.req("GET", "/api/launch", {"Host": "[::1]:1"})[0], 200)

    def test_post_needs_xui_header(self):
        called = []
        with mock.patch.object(backend, "control", lambda *a, **k: called.append(a) or {"ok": True, "message": ""}):
            self.assertEqual(self.req("POST", "/api/service/stop")[0], 403)
            self.assertEqual(self.req("POST", "/api/service/stop", {"X-XUI": "0"})[0], 403)
            self.assertEqual(called, [])
            st, body = self.req("POST", "/api/service/stop", {"X-XUI": "1", "Content-Type": "application/json"}, b"{}")
        self.assertEqual(st, 200)
        self.assertEqual(called, [("stop", None)])

    def test_post_with_bad_host_forbidden_even_with_header(self):
        self.assertEqual(self.req("POST", "/api/service/stop", {"X-XUI": "1", "Host": "evil.com"})[0], 403)

    def test_delete_endpoint_refuses_outside_model_dirs(self):
        st, body = self.req("POST", "/api/models/delete", {"X-XUI": "1"}, json.dumps({"path": "/etc/passwd"}).encode())
        self.assertFalse(json.loads(body)["ok"])

    def test_service_failure_is_reported_to_the_page(self):
        with mock.patch.object(svc, "show", lambda *a, **k: {"ExecStart": "service-run", "ActiveState": "inactive"}), \
                mock.patch.object(svc, "run", lambda cmd, timeout=60: (1, "sudo: a password is required")):
            st, body = self.req("POST", "/api/service/restart", {"X-XUI": "1"}, b"{}")
        r = json.loads(body)
        self.assertFalse(r["ok"])
        self.assertIn("llama-xui setup", r["message"])

    def test_config_reports_new_settings_path(self):
        with mock.patch.object(svc, "show", lambda *a, **k: {}), mock.patch.object(backend, "run", lambda *a, **k: (1, "")):
            st, body = self.req("GET", "/api/config")
        self.assertEqual(json.loads(body)["gui_config_path"], self.paths.config_json)

    def test_setup_endpoint(self):
        import time
        from llama_xui import setup
        calls = []
        self.addCleanup(backend._SETUP.update, state="idle", message="")
        other = {"LoadState": "loaded", "ExecStart": "path=/x/run-llama.sh"}
        with mock.patch.object(setup, "gui_apply", lambda *a, **k: calls.append(a) or {"ok": False, "message": "cancelled"}), \
                mock.patch.object(svc, "show", lambda *a, **k: other), mock.patch.object(setup, "find_binary", lambda *a, **k: ["/x/llama-server"]):
            self.assertEqual(self.req("POST", "/api/setup")[0], 403)
            self.assertEqual(calls, [])
            self.assertTrue(json.loads(self.req("POST", "/api/setup", {"X-XUI": "1"})[1])["ok"])
            for _ in range(50):
                r = json.loads(self.req("GET", "/api/setup")[1])
                if r["state"] != "running":
                    break
                time.sleep(0.02)
        self.assertEqual((r["state"], r["message"], len(calls)), ("error", "cancelled", 1))
        self.assertIn("service-run", r["details"])
        with mock.patch.dict(backend.MODE, dev=True), mock.patch.object(setup, "gui_apply", side_effect=AssertionError):
            self.assertFalse(json.loads(self.req("POST", "/api/setup", {"X-XUI": "1"})[1])["ok"])

    def test_update_is_detected_and_page_stays_matched(self):
        import os
        f = self.touch(os.path.join(self.root, "init.py"), '__version__ = "99.0"\n')
        self.assertEqual(backend.update_available(f, settle=0), "99.0")
        self.assertIsNone(backend.update_available(f, settle=60))      # still being unpacked
        self.assertIsNone(backend.update_available(settle=0))          # same version
        self.assertIsNone(backend.update_available("/nonexistent"))    # package removed
        old = self.req("GET", "/")[1]
        with mock.patch.object(backend, "STATIC", self.root):          # a new page on disk is not served by old code
            self.touch(os.path.join(self.root, "index.html"), "<html>new")
            self.assertEqual(self.req("GET", "/")[1], old)

    def test_update_endpoints(self):
        self.assertFalse(json.loads(self.req("GET", "/api/update")[1])["supported"])
        for p in ("/api/update/check", "/api/update/install"):
            self.assertEqual(self.req("POST", p)[0], 403)
        with mock.patch.object(updater, "_open", side_effect=AssertionError("a checkout must not check")):
            self.assertEqual(json.loads(self.req("POST", "/api/update/check", {"X-XUI": "1"})[1])["state"], "idle")
        self.assertFalse(json.loads(self.req("POST", "/api/update/install", {"X-XUI": "1"})[1])["ok"])

    def test_update_setting(self):
        with mock.patch.object(updater, "supported", lambda: True):
            self.assertTrue(backend.settings_get()["check_updates"])   # on by default
            self.assertFalse(backend.settings_set({"check_updates": False})["check_updates"])
            with open(self.paths.config_json) as f:
                self.assertIs(json.load(f)["check_updates"], False)
        self.assertIsNone(backend.settings_get()["check_updates"])
        self.assertFalse(backend.check_updates_on())

    def test_restart_endpoint(self):
        calls = []
        with mock.patch.object(backend, "RESTART_HOOK", lambda: calls.append(1)):
            self.assertEqual(self.req("POST", "/api/app/restart")[0], 403)
            with mock.patch.dict(backend._SETUP, state="running"):
                self.assertFalse(json.loads(self.req("POST", "/api/app/restart", {"X-XUI": "1"})[1])["ok"])
            self.assertEqual(calls, [])
            self.assertTrue(json.loads(self.req("POST", "/api/app/restart", {"X-XUI": "1"})[1])["ok"])
        self.assertEqual(calls, [1])

    def test_port_in_use_raises(self):
        with self.assertRaises(OSError):
            backend.make_server(self.port)


if __name__ == "__main__":
    unittest.main()
