import os
import unittest
from unittest import mock

from llama_xui import entry, paths as paths_mod
from tests.helpers import TmpCase


class Entry(TmpCase):
    def test_idle_flag_gives_router_mode_without_a_model(self):
        self.touch(self.paths.start_idle)
        cmd = entry.build_command(self.paths)
        self.assertEqual(cmd[:2], ["/opt/llama/bin", "server"])
        self.assertIn("--no-models-autoload", cmd)
        self.assertEqual(cmd[cmd.index("--models-dir") + 1], self.models)
        self.assertEqual(cmd[cmd.index("--host") + 1], "0.0.0.0")
        self.assertEqual(cmd[cmd.index("--port") + 1], "8080")
        self.assertNotIn("-m", cmd)

    def test_without_flag_runs_launch_args_verbatim(self):
        self.touch(self.paths.launch_args, "/bin/llama\nserver\n-m\n/m/a b.gguf\n")
        self.assertEqual(entry.build_command(self.paths), ["/bin/llama", "server", "-m", "/m/a b.gguf"])

    def test_missing_launch_args_is_a_clear_error(self):
        with self.assertRaises(SystemExit) as c:
            entry.build_command(self.paths)
        self.assertIn("launch.args", str(c.exception))

    def test_flag_wins_over_launch_args(self):
        self.touch(self.paths.launch_args, "/bin/llama\n-m\nx\n")
        self.touch(self.paths.start_idle)
        self.assertIn("--no-models-autoload", entry.build_command(self.paths))

    def test_cgroup_check(self):
        f = self.touch(os.path.join(self.root, "cg"), "0::/system.slice/llama-server.service\n")
        self.assertTrue(entry.in_service_cgroup("llama-server", f))
        g = self.touch(os.path.join(self.root, "cg2"), "0::/user.slice/user-1000.slice/session-2.scope\n")
        self.assertFalse(entry.in_service_cgroup("llama-server", g))
        self.assertFalse(entry.in_service_cgroup("llama-server", os.path.join(self.root, "missing")))

    def test_refuses_when_run_by_hand(self):
        env = {"HOME": self.root, "LLAMA_XUI_CONFIG_DIR": self.paths.config_dir, "LLAMA_XUI_STATE_DIR": self.paths.state_dir}
        with self.assertRaises(SystemExit) as c:
            entry.main(execv=lambda *a: self.fail("must not exec"), env=env)
        self.assertIn("systemd entry point", str(c.exception))

    def test_a_server_that_cannot_run_is_explained(self):
        self.touch(self.paths.launch_args, "/home/x/llama\n")
        env = {"HOME": self.root, "LLAMA_XUI_CONFIG_DIR": self.paths.config_dir, "LLAMA_XUI_STATE_DIR": self.paths.state_dir}

        def run(err):
            def execv(*_a):
                raise err
            with mock.patch.object(entry, "in_service_cgroup", lambda s: True), self.assertRaises(SystemExit) as c:
                entry.main(execv=execv, env=env)
            return str(c.exception)
        self.assertIn("full path", run(FileNotFoundError(2, "No such file or directory")))
        self.assertIn("cannot run /home/x/llama: Permission denied", run(PermissionError(13, "Permission denied")))
        self.assertIn("SELinux", entry._hint(PermissionError(13, "x"), selinux=self.root))
        self.assertEqual(entry._hint(PermissionError(13, "x"), selinux="/nonexistent"), "")

    def test_boot_environment_reads_what_the_gui_wrote(self):
        """Service started by systemd (HOME + the drop-in's Environment= only) sees the same files as the GUI."""
        gui = paths_mod.resolve({"HOME": self.root, "LLAMA_XUI_CONFIG_DIR": self.paths.config_dir, "LLAMA_XUI_STATE_DIR": self.paths.state_dir})
        self.touch(gui.launch_args, "/bin/x\n--y\n")
        boot = paths_mod.resolve({"HOME": self.root, "LLAMA_XUI_CONFIG_DIR": gui.config_dir, "LLAMA_XUI_STATE_DIR": gui.state_dir})
        self.assertEqual(entry.build_command(boot), ["/bin/x", "--y"])


if __name__ == "__main__":
    unittest.main()
