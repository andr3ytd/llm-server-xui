import contextlib
import io
import os
import shutil
import subprocess
import unittest
from unittest import mock

from llama_xui import setup, svc
from tests.helpers import TmpCase


class Plan(TmpCase):
    def test_dropin_points_at_entry_and_pins_dirs(self):
        p = setup.plan("llama-server", "alice", "/usr/bin/llama-xui", self.paths)
        self.assertIn("ExecStart=\nExecStart=/usr/bin/llama-xui service-run\n", p["dropin"])
        self.assertIn("Environment=LLAMA_XUI_CONFIG_DIR=" + self.paths.config_dir, p["dropin"])
        self.assertIn("Environment=LLAMA_XUI_STATE_DIR=" + self.paths.state_dir, p["dropin"])
        self.assertEqual(p["dropin_path"], "/etc/systemd/system/llama-server.service.d/xui.conf")
        self.assertEqual(p["rule"], svc.sudoers_rule("alice", "llama-server"))

    def test_unsafe_names_refused(self):
        for bad in ("a b", "x;rm", "../x", "-x", "", "a\nb", "a'b"):
            with self.assertRaises(SystemExit):
                setup.check_identifier(bad, "service")

    def test_scripts_are_valid_sh(self):
        p = setup.plan("llama-server", "alice", "/usr/bin/llama-xui", self.paths)
        for s in (setup.install_script(p), setup.undo_script(p)):
            self.assertEqual(subprocess.run(["sh", "-n"], input=s, text=True).returncode, 0)

    def test_scripts_never_touch_the_service_state(self):
        p = setup.plan("llama-server", "alice", "/usr/bin/llama-xui", self.paths)
        for s in (setup.install_script(p), setup.undo_script(p)):
            self.assertNotRegex(s, r"(?m)^\s*systemctl\s+(start|stop|restart)")
            self.assertIn("daemon-reload", s)


class Gui(TmpCase):
    def apply(self, rc, err=""):
        seen = []

        def runner(cmd, **k):
            seen.append((cmd, k["input"]))
            return subprocess.CompletedProcess(cmd, rc, "", err)
        with mock.patch.object(setup.os, "access", lambda *a: True), mock.patch.object(setup.shutil, "which", lambda n: "/usr/bin/" + n):
            return setup.gui_apply("llama-server", self.paths, runner), seen

    def test_uses_pkexec_with_the_same_script(self):
        r, seen = self.apply(0)
        self.assertTrue(r["ok"])
        self.assertEqual(seen, [(["pkexec", "/bin/sh", "-s"], setup.install_script(setup.gui_plan("llama-server", self.paths)))])

    def test_failures_are_explained(self):
        self.assertIn("cancelled", self.apply(126)[0]["message"])
        self.assertIn("not granted", self.apply(127)[0]["message"])
        self.assertIn("boom", self.apply(1, "boom")[0]["message"])

    def test_state(self):
        for d, want in (({"LoadState": "loaded", "ExecStart": "path=/x/run-llama.sh"}, "needed"), ({"LoadState": "not-found"}, "no-service"),
                        ({}, "unknown"), ({"LoadState": "loaded", "ExecStart": "/usr/bin/llama-xui service-run"}, "done")):
            self.assertEqual(svc.setup_state(d), want)


@unittest.skipUnless(shutil.which("visudo"), "visudo not available")
class RunUnderPrefix(TmpCase):
    """Executes the generated privileged script as the current user against a temp prefix."""

    def setUp(self):
        super().setUp()
        self.prefix = os.path.join(self.root, "fakeroot")
        self.legacy = os.path.join(self.root, "old")
        self.touch(os.path.join(self.legacy, "config.json"), '{"service":"llama-server"}')
        self.touch(os.path.join(self.legacy, "launch-config.json"), "{}")
        self.dropin = os.path.join(self.prefix, "etc/systemd/system/llama-server.service.d/xui.conf")
        self.sudoers = os.path.join(self.prefix, "etc/sudoers.d/llama-xui")

    def run_setup(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = setup.main(["--root", self.prefix, "--yes", "--from", self.legacy, "--entry", "/usr/bin/llama-xui", *extra], self.paths)
        return rc, out.getvalue()

    def test_install_then_undo_restores_previous_dropin(self):
        self.touch(self.dropin, "[Service]\nExecStart=\nExecStart=/old/run-llama.sh\n")
        rc, out = self.run_setup()
        self.assertEqual(rc, 0, out)
        self.assertIn("service-run", open(self.dropin).read())
        self.assertIn("NOPASSWD", open(self.sudoers).read())
        self.assertEqual(oct(os.stat(self.sudoers).st_mode & 0o777), "0o440")
        self.assertTrue(os.path.exists(self.dropin + ".pre-llama-xui"))
        rc, out = self.run_setup()                      # idempotent; backup must keep the ORIGINAL
        self.assertEqual(rc, 0, out)
        self.assertIn("/old/run-llama.sh", open(self.dropin + ".pre-llama-xui").read())
        rc, out = self.run_setup("--undo")
        self.assertEqual(rc, 0, out)
        self.assertEqual(open(self.dropin).read(), "[Service]\nExecStart=\nExecStart=/old/run-llama.sh\n")
        self.assertFalse(os.path.exists(self.sudoers))

    def test_existing_rule_is_not_duplicated(self):
        self.touch(os.path.join(self.prefix, "etc/sudoers.d/llama-ctl"), svc.sudoers_rule(__import__("getpass").getuser(), "llama-server") + "\n")
        rc, out = self.run_setup()
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(self.sudoers))

    def test_bad_sudoers_is_rejected_and_nothing_installed(self):
        with mock.patch.object(svc, "sudoers_rule", lambda u, s: "this is not valid sudoers syntax !!!"):
            rc, out = self.run_setup()
        self.assertNotEqual(rc, 0)
        self.assertFalse(os.path.exists(self.sudoers))
        self.assertFalse(os.path.exists(self.dropin))     # sudoers goes first: a failure leaves the unit untouched

    def test_undo_without_backup_removes_dropin(self):
        self.run_setup()
        os.remove(self.dropin + ".pre-llama-xui") if os.path.exists(self.dropin + ".pre-llama-xui") else None
        rc, _ = self.run_setup("--undo")
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(self.dropin))

    def test_undo_leaves_a_dropin_we_did_not_write(self):
        old = "[Service]\nExecStart=\nExecStart=/old/run-llama.sh\n"
        self.touch(self.dropin, old)
        self.run_setup("--undo")                         # setup was never run
        self.assertEqual(open(self.dropin).read(), old)
        self.run_setup(); self.run_setup("--undo"); self.run_setup("--undo")
        self.assertEqual(open(self.dropin).read(), old)

    def test_setup_twice_without_previous_dropin_can_be_undone(self):
        self.run_setup(); self.run_setup()
        self.assertFalse(os.path.exists(self.dropin + ".pre-llama-xui"))
        self.run_setup("--undo")
        self.assertFalse(os.path.exists(self.dropin))

    def test_dry_run_changes_nothing(self):
        rc, out = self.run_setup("--dry-run")
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(self.dropin))
        self.assertFalse(os.path.exists(os.path.join(self.paths.state_dir, ".migrated-from")))   # a dry run copies nothing
        self.assertIn("service-run", out)

    def test_install_migrates_settings(self):
        rc, _ = self.run_setup()
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(self.paths.config_json))
        self.assertTrue(os.path.exists(self.paths.launch_config))


if __name__ == "__main__":
    unittest.main()
