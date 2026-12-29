"""Setup on a computer without a service, or without llama-server."""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import tarfile
import unittest
from unittest import mock

from llama_xui import backend, llamacpp, setup, svc, updater
from tests.helpers import TmpCase, fake_exe

NONE = {"LoadState": "not-found", "ActiveState": "inactive"}
OURS = {"LoadState": "loaded", "ExecStart": "/usr/bin/llama-xui service-run"}


def archive(entries):
    """A .tar.gz from (name, text) files, and (name, "->", target) links."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, *rest in entries:
            m = tarfile.TarInfo(name)
            if rest[0] == "->":
                m.type, m.linkname = tarfile.SYMTYPE, rest[1]
                t.addfile(m)
            else:
                m.size, m.mode = len(rest[0]), 0o755
                t.addfile(m, io.BytesIO(rest[0].encode()))
    return buf.getvalue()


def release(tag, data, arch="x64", **k):
    name = "llama-%s-bin-ubuntu-vulkan-%s.tar.gz" % (tag, arch)
    return {"tag_name": tag, "prerelease": True, "assets": [{"name": name, "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
            "browser_download_url": "https://github.com/ggml-org/llama.cpp/releases/download/%s/%s" % (tag, name), **k}]}


class Reply(io.BytesIO):
    headers = {}


GOOD = [("llama-b2/llama-server", "#!/bin/sh\necho version\n"), ("llama-b2/libx.so.1", "x"), ("llama-b2/libx.so", "->", "libx.so.1")]


class Install(TmpCase):
    def install(self, data, releases=None, machine="x86_64"):
        body = json.dumps(releases if releases is not None else [release("b2", data)]).encode()
        with mock.patch.object(updater, "_open", lambda url: Reply(body if url == llamacpp.API else data)):
            return llamacpp.install(self.paths, machine=machine)

    def left(self):
        return sorted(os.listdir(llamacpp.folder(self.paths))) if os.path.isdir(llamacpp.folder(self.paths)) else []

    def test_installs_a_program_that_runs(self):
        exe = self.install(archive(GOOD))
        self.assertEqual(exe, os.path.join(self.paths.state_dir, "llama.cpp/b2/llama-b2/llama-server"))
        self.assertTrue(os.access(exe, os.X_OK))
        self.assertEqual(self.left(), ["b2"])

    def test_failures_leave_nothing_behind(self):
        good = archive(GOOD)
        for data, rels, why in ((b"tampered", [release("b2", good)], "checksum"),
                                (archive([("a/llama-server", "#!/bin/sh\necho no libgomp >&2; exit 127\n")]), None, "no libgomp"),
                                (archive([("a/readme", "x")]), None, "does not contain"), (good, [], "no llama.cpp build")):
            with self.assertRaisesRegex(OSError, why):
                self.install(data, rels)
            self.assertEqual(self.left(), [])
        with self.assertRaisesRegex(OSError, "riscv64"):
            self.install(good, machine="riscv64")

    def test_archive_cannot_write_outside(self):
        for bad in ([("../evil", "x")], [("/tmp/evil", "x")], [("a/l", "->", "../../..")], [("l", "->", "/etc"), ("l/evil", "x")]):
            with self.assertRaisesRegex(OSError, "unsafe"):
                self.install(archive(bad))

    def test_pick_skips_incomplete_releases(self):
        new = release("b3", b"")
        new["assets"] = []
        self.assertEqual(llamacpp.pick([new, release("b2", b"")], "x86_64")["version"], "b2")
        self.assertIsNone(llamacpp.pick([release("b2", b"", digest=None)], "x86_64"))
        self.assertIsNone(llamacpp.pick([release("b2", b"", browser_download_url="https://example.com/x")], "x86_64"))
        self.assertEqual(llamacpp.pick([release("b2", b"", "arm64")], "aarch64")["version"], "b2")


class Binary(TmpCase):
    def test_lookup(self):
        home = os.path.join(self.root, "home")
        for d in (".llama-app", ".local/bin"):
            os.makedirs(os.path.join(home, d))
        no = lambda _n: None
        self.assertIsNone(setup.find_binary(["llama-server"], home, no) if not os.path.exists("/usr/local/bin/llama-server") else None)
        app = fake_exe(home + "/.llama-app", "llama", "")
        own = fake_exe(home + "/.local/bin", "llama-server", "")
        self.assertEqual(setup.find_binary(["llama-server"], home, no), [own])
        self.assertEqual(setup.find_binary([app, "server"], home, no), [app, "server"])
        self.assertIsNone(setup.find_binary(["/nowhere/llama-server"], home, no))

    def test_the_existing_service_says_where_it_is(self):
        exe = fake_exe(self.root, "llama", "")
        self.assertEqual(setup.binary(self.paths, "{ path=%s ; argv[]=%s server ; }" % (exe, exe)), [exe, "server"])

    def test_missing_program_is_installed_and_saved(self):
        with mock.patch.object(svc, "show", lambda *_a: NONE), mock.patch.object(llamacpp, "install", lambda *_a: "/x/llama-server"):
            setup.provide_binary(self.paths, "llama-server")
        lc = json.load(open(self.paths.launch_config))
        self.assertEqual((lc["binary"], lc["default_hf"]), (["/x/llama-server"], "org/repo:Q4"))


class NewService(TmpCase):
    def setUp(self):
        super().setUp()
        self.prefix = os.path.join(self.root, "r")
        self.p = setup.plan("llama-server", "alice", "/usr/bin/llama-xui", self.paths, self.prefix, create=True)
        self.touch(self.prefix + "/etc/sudoers.d/existing", self.p["rule"] + "\n")   # so visudo is not needed

    def sh(self, script):
        r = subprocess.run(["sh", "-s"], input=script, text=True, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_created_and_undone(self):
        self.sh(setup.install_script(self.p))
        text = open(self.p["unit_path"]).read()
        self.assertIn("User=alice\n", text)
        self.assertIn("ExecStart=/usr/bin/llama-xui service-run\n", text)
        self.sh(setup.undo_script(self.p))
        self.assertFalse(os.path.exists(self.p["unit_path"]))
        self.assertFalse(os.path.exists(self.p["dropin_path"]))

    def test_a_unit_of_the_user_is_never_replaced_or_removed(self):
        self.touch(self.p["unit_path"], "[Service]\nExecStart=/mine\n")
        self.sh(setup.install_script(self.p))
        self.sh(setup.undo_script(self.p))
        self.assertEqual(open(self.p["unit_path"]).read(), "[Service]\nExecStart=/mine\n")

    def test_enabled_but_not_started(self):
        p = setup.plan("llama-server", "alice", "/usr/bin/llama-xui", self.paths, create=True)
        s = setup.install_script(p)
        self.assertIn("systemctl enable llama-server.service", s)
        self.assertNotRegex(s, r"(?m)^\s*systemctl\s+(start|stop|restart)|--now")
        for script in (s, setup.undo_script(p)):
            self.assertEqual(subprocess.run(["sh", "-n"], input=script, text=True).returncode, 0)


class Page(TmpCase):
    def run_setup(self, unit, apply=None):
        class Now:
            def __init__(self, target, **_k): self.start = target
        with mock.patch.object(svc, "show", lambda *_a: unit), mock.patch.object(llamacpp, "install", lambda *_a: "/x/llama-server"), \
                mock.patch.object(setup, "gui_apply", apply or mock.Mock(return_value={"ok": True, "message": ""})) as g, \
                mock.patch.object(backend.threading, "Thread", Now), mock.patch.object(setup, "find_binary", lambda *_a: None):
            before = backend.setup_get()
            self.assertTrue(backend.setup_start()["ok"])
        self.addCleanup(backend._SETUP.update, state="idle", message="", percent=None)
        return before, g

    def test_nothing_there(self):
        before, g = self.run_setup(NONE)
        self.assertTrue(before["create"] and before["download"] and before["password"])
        self.assertIn("Will create /etc/systemd/system/llama-server.service", before["details"])
        g.assert_called_once()
        self.assertEqual(backend._SETUP["state"], "done")
        self.assertTrue(open(self.paths.launch_args).read().startswith("/x/llama-server\n"))

    def test_only_the_program_is_missing(self):
        before, g = self.run_setup(OURS)
        self.assertFalse(before["create"] or before["password"])
        g.assert_not_called()

    def test_start_without_a_service_asks_for_setup(self):
        with mock.patch.object(svc, "show", lambda *_a: NONE):
            r = backend.control("start")
        self.assertFalse(r["ok"])
        self.assertTrue(r["setup"])


class Cli(TmpCase):
    def test_dry_run_downloads_nothing(self):
        out = io.StringIO()
        with mock.patch.object(svc, "show", lambda *_a: NONE), mock.patch.object(setup, "find_binary", lambda *_a: None), \
                mock.patch.object(llamacpp, "install", side_effect=AssertionError), contextlib.redirect_stdout(out):
            self.assertEqual(setup.main(["--dry-run"], self.paths), 0)
        self.assertIn("Will download llama.cpp", out.getvalue())
        self.assertIn("Will create", out.getvalue())


if __name__ == "__main__":
    unittest.main()
