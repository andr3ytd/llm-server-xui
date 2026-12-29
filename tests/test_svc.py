import os
import unittest
from unittest import mock

from llama_xui import backend, startup, svc
from tests.helpers import TmpCase, fake_exe


class Recorder:
    def __init__(self, rc=0, out=""):
        self.calls, self.rc, self.out = [], rc, out

    def __call__(self, cmd, timeout=60):
        self.calls.append(cmd)
        return self.rc, self.out


class PrivCmd(unittest.TestCase):
    def test_sudo_form_matches_sudoers_rule(self):
        self.assertEqual(svc.priv_cmd("restart", "llama-server", uid=1000), ["sudo", "-n", "/usr/bin/systemctl", "restart", "llama-server"])
        self.assertEqual(svc.priv_cmd("stop", "llama-server", uid=0), ["/usr/bin/systemctl", "stop", "llama-server"])
        self.assertEqual(svc.priv_cmd("start", "u", interactive=True, uid=1000), ["sudo", "/usr/bin/systemctl", "start", "u"])

    def test_rule_lists_exactly_three_commands(self):
        r = svc.sudoers_rule("alice", "llama-server")
        self.assertEqual(r, "alice ALL=(root) NOPASSWD: /usr/bin/systemctl start llama-server, "
                            "/usr/bin/systemctl stop llama-server, /usr/bin/systemctl restart llama-server")


class LoadSemantics(TmpCase):
    def ctl(self, action, rec=None, idle=False):
        rec = rec or Recorder()
        with mock.patch.object(svc, "priv_cmd", lambda a, s, i=False, uid=None: ["SYSTEMCTL", a, s]):
            return svc.control(action, "llama-server", self.paths, idle=idle, runner=rec), rec

    def test_start_is_start_and_means_load(self):
        res, rec = self.ctl("start")
        self.assertTrue(res["ok"])
        self.assertEqual(rec.calls, [["SYSTEMCTL", "start", "llama-server"]])
        self.assertEqual(startup.read_session(self.paths), "model")

    def test_start_while_idle_becomes_restart(self):
        startup.write_session(self.paths, "idle")
        _, rec = self.ctl("start", idle=True)
        self.assertEqual(rec.calls, [["SYSTEMCTL", "restart", "llama-server"]])
        self.assertEqual(startup.read_session(self.paths), "model")

    def test_recorded_before_systemctl_runs(self):
        seen = []
        self.ctl("restart", lambda cmd, timeout=60: (seen.append(startup.read_session(self.paths)), (0, ""))[1])
        self.assertEqual(seen, ["model"])     # the entry point reads it when the unit starts

    def test_stop_records_nothing(self):
        startup.write_session(self.paths, "idle")
        _, rec = self.ctl("stop", idle=True)
        self.assertEqual(rec.calls, [["SYSTEMCTL", "stop", "llama-server"]])
        self.assertEqual(startup.read_session(self.paths), "idle")

    def test_failure_puts_the_record_back(self):
        for before in ("idle", None):
            startup.write_session(self.paths, before)
            res, _ = self.ctl("start", Recorder(1, "sudo: a password is required"))
            self.assertFalse(res["ok"])
            self.assertIn("llama-xui setup", res["message"])
            self.assertEqual(startup.read_session(self.paths), before)

    def test_bad_action(self):
        res, rec = self.ctl("reload")
        self.assertFalse(res["ok"])
        self.assertEqual(rec.calls, [])


class FakeSystemctlEndToEnd(TmpCase):
    """Run the real subprocess path against stub `sudo` and `systemctl` scripts."""

    def test_argv_reaches_systemctl_exactly(self):
        log = os.path.join(self.root, "calls.log")
        bindir = os.path.join(self.root, "bin")
        os.makedirs(bindir)
        sysctl = fake_exe(bindir, "systemctl", 'echo "systemctl $*" >> "%s"\n' % log)
        sudo = fake_exe(bindir, "sudo", 'echo "sudo $*" >> "%s"\n[ "$1" = -n ] && shift\nexec "$@"\n' % log)
        with mock.patch.object(svc, "SYSTEMCTL", sysctl), mock.patch.object(svc, "SUDO", sudo), \
                mock.patch.object(svc.os, "geteuid", lambda: 1000):
            res = svc.control("start", "llama-server", self.paths, idle=True)
        self.assertTrue(res["ok"], res)
        lines = open(log).read().splitlines()
        self.assertEqual(lines, ["sudo -n %s restart llama-server" % sysctl, "systemctl restart llama-server"])


class QuitStopsServer(TmpCase):
    def stop(self, state, rec):
        with mock.patch.object(svc, "priv_cmd", lambda a, s, i=False, uid=None: ["SYSTEMCTL", a, s]):
            return svc.stop_for_quit("llama-server", self.paths, runner=rec, show_fn=lambda s, p: {"ActiveState": state})

    def test_running_server_is_stopped(self):
        rec = Recorder()
        r = self.stop("active", rec)
        self.assertEqual(r["result"], "stopped")
        self.assertEqual(rec.calls, [["SYSTEMCTL", "stop", "llama-server"]])

    def test_stop_failure_is_reported(self):
        r = self.stop("active", Recorder(1, "sudo: a password is required"))
        self.assertEqual(r["result"], "failed")
        self.assertIn("llama-xui setup", r["message"])

    def test_already_stopped_runs_nothing(self):
        for st in ("inactive", "failed"):
            rec = Recorder()
            self.assertEqual(self.stop(st, rec)["result"], "already")
            self.assertEqual(rec.calls, [])

    def test_dev_copy_does_not_stop_on_quit(self):
        self.assertFalse(svc.stop_on_quit_enabled(True, {}))
        self.assertTrue(svc.stop_on_quit_enabled(False, {}))
        self.assertTrue(svc.stop_on_quit_enabled(True, {"LLAMA_XUI_STOP_ON_QUIT": "1"}))
        self.assertFalse(svc.stop_on_quit_enabled(False, {"LLAMA_XUI_STOP_ON_QUIT": "0"}))


class BackendControlGate(TmpCase):
    def test_start_refused_until_service_uses_our_entry(self):
        with mock.patch.object(svc, "show", lambda s, *a, **k: {"ActiveState": "active", "ExecStart": "{ path=/old/run-llama.sh }"}):
            rec = Recorder()
            res = backend.control("restart", runner=rec)
        self.assertFalse(res["ok"])
        self.assertIn("llama-xui setup", res["message"])
        self.assertEqual(rec.calls, [])

    def test_stop_allowed_anytime(self):
        with mock.patch.object(svc, "show", lambda s, *a, **k: {"ActiveState": "active", "ExecStart": "{ path=/old/run-llama.sh }"}):
            rec = Recorder()
            res = backend.control("stop", runner=rec)
        self.assertTrue(res["ok"])
        self.assertEqual(rec.calls[0][-2:], ["stop", "llama-server"])

    def test_start_with_model_writes_selection_then_runs(self):
        m = self.make_model()
        with mock.patch.object(svc, "show", lambda s, *a, **k: {"ActiveState": "inactive", "ExecStart": "{ path=/usr/bin/llama-xui ; argv[]=/usr/bin/llama-xui service-run }"}):
            rec = Recorder()
            res = backend.control("start", model=m, runner=rec)
        self.assertTrue(res["ok"], res)
        self.assertTrue(open(self.paths.launch_args).read().rstrip().endswith(m))
        self.assertEqual(len(rec.calls), 1)

    def test_bad_model_not_started(self):
        with mock.patch.object(svc, "show", lambda s, *a, **k: {"ExecStart": "service-run"}):
            rec = Recorder()
            res = backend.control("start", model="/etc/passwd", runner=rec)
        self.assertFalse(res["ok"])
        self.assertEqual(rec.calls, [])


if __name__ == "__main__":
    unittest.main()
