import os
import tempfile
import unittest

from llama_xui import paths as P
from tests.helpers import TmpCase


class Resolve(unittest.TestCase):
    def test_defaults_under_home(self):
        p = P.resolve({"HOME": "/h/u"})
        self.assertEqual((p.config_dir, p.state_dir), ("/h/u/.config/llama-xui", "/h/u/.local/state/llama-xui"))

    def test_xdg(self):
        p = P.resolve({"HOME": "/h/u", "XDG_CONFIG_HOME": "/x/c", "XDG_STATE_HOME": "/x/s"})
        self.assertEqual((p.config_dir, p.state_dir), ("/x/c/llama-xui", "/x/s/llama-xui"))

    def test_relative_xdg_is_ignored(self):
        p = P.resolve({"HOME": "/h/u", "XDG_CONFIG_HOME": "rel", "XDG_STATE_HOME": ""})
        self.assertEqual((p.config_dir, p.state_dir), ("/h/u/.config/llama-xui", "/h/u/.local/state/llama-xui"))

    def test_explicit_override_wins(self):
        p = P.resolve({"HOME": "/h/u", "XDG_CONFIG_HOME": "/x/c", "LLAMA_XUI_CONFIG_DIR": "/o/c", "LLAMA_XUI_STATE_DIR": "/o/s"})
        self.assertEqual((p.config_dir, p.state_dir), ("/o/c", "/o/s"))

    def test_file_names(self):
        p = P.Paths("/c", "/s")
        self.assertEqual((p.config_json, p.launch_config), ("/c/config.json", "/c/launch-config.json"))
        self.assertEqual((p.model_sel, p.launch_args, p.start_idle, p.speed_file),
                         ("/s/model.sel", "/s/launch.args", "/s/start-idle", "/s/speed-history.json"))

    def test_boot_environment_agrees_with_session(self):
        """systemd has HOME but no XDG_*; the drop-in's Environment= lines must make both sides agree."""
        session = P.resolve({"HOME": "/h/u", "XDG_CONFIG_HOME": "/custom/c", "XDG_STATE_HOME": "/custom/s"})
        boot_without_help = P.resolve({"HOME": "/h/u"})
        self.assertNotEqual(session.state_dir, boot_without_help.state_dir)   # the hazard
        boot = P.resolve({"HOME": "/h/u", "LLAMA_XUI_CONFIG_DIR": session.config_dir, "LLAMA_XUI_STATE_DIR": session.state_dir})
        self.assertEqual((boot.config_dir, boot.state_dir), (session.config_dir, session.state_dir))


class Legacy(TmpCase):
    def make_legacy(self):
        d = os.path.join(self.root, "old")
        for n, t in (("config.json", '{"service":"x"}'), ("launch-config.json", "{}"), ("model.sel", "file\n/m.gguf\n"),
                     ("launch.args", "a\nb\n"), ("start-idle", ""), ("speed-history.json", "{}"), ("run-llama.sh", "#!/bin/sh")):
            self.touch(os.path.join(d, n), t)
        return d

    def test_find_from_execstart(self):
        d = self.make_legacy()
        line = "ExecStart={ path=%s/run-llama.sh ; argv[]=%s/run-llama.sh ; ignore_errors=no }" % (d, d)
        self.assertEqual(P.legacy_from_execstart(line), d)
        self.assertIsNone(P.legacy_from_execstart("ExecStart={ path=/usr/bin/llama-xui ; argv[]=/usr/bin/llama-xui service-run }"))
        self.assertIsNone(P.legacy_from_execstart("ExecStart={ path=/nowhere/run-llama.sh }"))  # folder must exist

    def test_find_explicit_and_env(self):
        d = self.make_legacy()
        boom = lambda *a, **k: self.fail("systemctl must not be consulted")
        self.assertEqual(P.find_legacy_dir(explicit=d, run=boom), d)
        self.assertEqual(P.find_legacy_dir(env={"LLAMA_XUI_LEGACY_DIR": d}, run=boom), d)
        self.assertIsNone(P.find_legacy_dir(explicit=os.path.join(self.root, "nope"), run=boom))

    def test_find_via_systemctl(self):
        d = self.make_legacy()

        class R:
            stdout = "ExecStart={ path=%s/run-llama.sh ; argv[]=x }\n" % d
        self.assertEqual(P.find_legacy_dir("llama-server", env={}, run=lambda *a, **k: R), d)

    def test_migrate_copies_and_keeps_originals(self):
        d = self.make_legacy()
        new = P.Paths(os.path.join(self.root, "nc"), os.path.join(self.root, "ns"))
        copied = P.migrate(new, d)
        self.assertEqual(sorted(copied), sorted(["config.json", "launch-config.json", "model.sel", "launch.args", "start-idle", "speed-history.json"]))
        for n in P.CONFIG_FILES + P.STATE_FILES:
            self.assertTrue(os.path.exists(os.path.join(d, n)), n + " must stay in the old folder")
        self.assertTrue(os.path.exists(new.start_idle))
        self.assertTrue(os.path.exists(os.path.join(new.state_dir, P.MARKER)))

    def test_migrate_never_overwrites(self):
        d = self.make_legacy()
        new = P.Paths(os.path.join(self.root, "nc"), os.path.join(self.root, "ns"))
        new.makedirs()
        self.touch(new.model_sel, "file\n/newer.gguf\n")
        P.migrate(new, d)
        self.assertEqual(open(new.model_sel).read(), "file\n/newer.gguf\n")

    def test_migrate_runs_once_so_a_cleared_flag_stays_cleared(self):
        d = self.make_legacy()
        new = P.Paths(os.path.join(self.root, "nc"), os.path.join(self.root, "ns"))
        P.migrate(new, d)
        os.remove(new.start_idle)               # an explicit Start clears it
        self.assertEqual(P.migrate(new, d), [])
        self.assertFalse(os.path.exists(new.start_idle))
        self.assertIn("start-idle", P.migrate(new, d, force=True))   # only on explicit request

    def test_no_legacy_creates_defaults(self):
        new = P.Paths(os.path.join(self.root, "nc"), os.path.join(self.root, "ns"))
        r = P.first_run(new, legacy_explicit=None, env={"LLAMA_XUI_LEGACY_DIR": ""}, service="no-such-unit-xyz")
        self.assertIsNone(r["legacy"])
        self.assertEqual(sorted(r["defaults"]), ["config.json", "launch-config.json"])
        import json
        cfg = json.load(open(new.config_json))
        self.assertNotIn("/home/", open(new.config_json).read() + open(new.launch_config).read())
        self.assertIn("model_dirs", cfg)


if __name__ == "__main__":
    unittest.main()
