"""The startup setting, end to end: preference, this boot's record, the old flag, and opening the app."""
import json
import os
import unittest
from unittest import mock

from llama_xui import backend, entry, startup, svc
from tests.helpers import TmpCase

IDLE = "--no-models-autoload"


class Startup(TmpCase):
    def setUp(self):
        super().setUp()
        self.touch(self.paths.launch_args, "/bin/llama\n-m\n/m/a.gguf\n")
        self.boot("boot-1")

    def boot(self, name):
        p = mock.patch.object(startup, "boot_id", lambda: name)
        p.start()
        self.addCleanup(p.stop)

    def service_start(self):
        return "idle" if IDLE in entry.build_command(self.paths) else "model"

    def by_hand(self, action="restart", rc=0):
        with mock.patch.object(svc, "priv_cmd", lambda *a, **k: ["x"]):
            return svc.control(action, "s", self.paths, runner=lambda *a, **k: (rc, ""))

    def test_preference_decides_at_boot(self):
        backend.set_load_on_start(False)
        self.assertEqual(self.service_start(), "idle")
        self.boot("boot-2")
        backend.set_load_on_start(True)
        self.assertEqual(self.service_start(), "model")

    def test_loading_by_hand_survives_a_crash_but_not_a_reboot(self):
        backend.set_load_on_start(False)
        self.assertEqual(self.service_start(), "idle")
        self.by_hand()
        self.assertEqual(self.service_start(), "model")
        self.assertEqual(self.service_start(), "model")   # Restart=always after a crash
        self.assertFalse(backend.settings_get()["load_on_start"])
        self.boot("boot-2")
        self.assertEqual(self.service_start(), "idle")

    def test_changing_the_setting_does_not_change_a_crash_restart(self):
        backend.set_load_on_start(True)
        self.assertEqual(self.service_start(), "model")
        backend.set_load_on_start(False)
        self.assertEqual(self.service_start(), "model")
        self.boot("boot-2")
        self.assertEqual(self.service_start(), "idle")

    def test_old_flag_before_the_app_was_opened(self):
        self.assertEqual(self.service_start(), "model")   # as before the update
        self.boot("boot-2")
        self.touch(self.paths.start_idle)
        self.assertEqual(self.service_start(), "idle")

    def test_unwritable_state_dir_still_starts(self):
        with mock.patch.object(startup, "write_session", side_effect=OSError("read-only")):
            self.assertEqual(self.service_start(), "model")

    def test_damaged_record_is_ignored(self):
        backend.set_load_on_start(False)
        for text in ("", "boot-1", "boot-1 nonsense", "a b c"):
            self.touch(self.paths.session, text)
            self.assertEqual(startup.decide(backend.CFG, self.paths), "idle")

    def prepare(self, argv):
        with mock.patch.object(backend, "service_info", lambda: {"pid": 5 if argv else 0}), mock.patch.object(backend, "cmdline", lambda pid: argv):
            backend.prepare_startup()

    def test_first_open_settles_the_setting_and_keeps_config(self):
        self.touch(self.paths.start_idle)
        self.prepare([])
        self.assertFalse(os.path.exists(self.paths.start_idle))
        cfg = json.load(open(self.paths.config_json))
        self.assertEqual(cfg, {"service": "llama-server", "model_dirs": [self.models], "download_dir": self.models, "load_on_start": False})
        self.assertIsNone(startup.read_session(self.paths))
        backend.set_load_on_start(True)
        self.prepare([])
        self.assertTrue(backend.settings_get()["load_on_start"])   # an existing choice is kept

    def test_first_open_records_what_is_running(self):
        self.prepare(["llama", "-m", "x"])
        self.assertEqual(self.service_start(), "model")            # a crash after the update keeps the model
        startup.write_session(self.paths, None)
        self.prepare(["llama", IDLE])
        self.assertEqual(startup.read_session(self.paths), "idle")

    def open_app(self, active="inactive", ours=True, model=True):
        if model:
            backend.select_model(self.make_model())
        calls = []
        info = {"active": active, "wrapper": ours, "pid": 0}
        with mock.patch.object(backend, "service_info", lambda: info), mock.patch.object(svc, "priv_cmd", lambda a, *r, **k: [a]):
            backend.load_at_open(runner=lambda cmd, timeout=60: (calls.append(cmd[0]), (0, ""))[1])
        return calls

    def test_opening_the_app(self):
        self.assertEqual(self.open_app(), [])                      # never chosen
        backend.set_load_on_start(False)
        self.assertEqual(self.open_app(), [])
        backend.set_load_on_start(True)
        self.assertEqual(self.open_app(), ["start"])
        for state in ("active", "activating", "failed"):
            self.assertEqual(self.open_app(state), [])
        self.assertEqual(self.open_app(ours=False), [])

    def test_opening_the_app_without_a_model_never_downloads_one(self):
        backend.set_load_on_start(True)
        self.assertEqual(self.open_app(model=False), [])
        path = self.make_model()
        backend.select_model(path)
        os.remove(path)
        self.assertEqual(self.open_app(model=False), [])

    def test_settings_validation(self):
        for bad in ({"x": True}, {"load_on_start": "yes"}, {"start_at_login": True}):   # no login hook here
            with self.assertRaises(ValueError):
                backend.settings_set(bad)
        seen = []
        with mock.patch.object(backend, "LOGIN_HOOK", (lambda: bool(seen), seen.append)):
            self.assertEqual(backend.settings_set({"start_at_login": True}), {"ok": True, "load_on_start": False, "start_at_login": True, "check_updates": None})
        self.assertEqual(seen, [True])

    def test_idle_server_is_reported_without_a_model(self):
        asked = []
        info = {"active": "active", "pid": 5}
        with mock.patch.object(backend, "service_info", lambda: info), mock.patch.object(backend, "cmdline", lambda p: ["llama", IDLE]), \
                mock.patch.object(backend, "http_json", lambda path, **k: (asked.append(path), (200, {}))[1]), mock.patch.object(backend, "get_requests", lambda: []):
            st = backend.get_status()
        self.assertEqual((st["state"], st["props"], st["slots"], asked), ("idle", None, None, ["/health"]))


if __name__ == "__main__":
    unittest.main()
