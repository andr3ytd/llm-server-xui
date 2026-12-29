import hashlib
import io
import json
import os
import re
import subprocess
import unittest
from unittest import mock

from llama_xui import __version__, updater
from tests.helpers import TmpCase, fake_exe

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEB = b"pretend package"
SHA = hashlib.sha256(DEB).hexdigest()


def rel(v, digest="sha256:" + SHA, **kw):
    name = "llama-xui_%s_all.deb" % v
    r = {"tag_name": "v" + v, "body": "notes " + v, "published_at": "2027-01-02T03:04:05Z", "assets": [
        {"name": name, "digest": digest, "browser_download_url": "https://github.com/%s/releases/download/v%s/%s" % (updater.REPO, v, name)}]}
    return {**r, **kw}


class Resp(io.BytesIO):
    headers = {"Content-Length": str(len(DEB))}


class Updater(TmpCase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(updater._S, state="idle", message="", progress=0, checked=None, latest=None, changes=[])
        p.start()
        self.addCleanup(p.stop)
        self.folder = os.path.join(self.paths.state_dir, "update")

    def offer(self, v="99.0.0", **kw):
        updater._S["latest"] = updater.newer([rel(v, **kw)], "deb")[0]
        return updater._S["latest"]

    def test_picks_the_newest_and_collects_the_notes_in_between(self):
        pkg, ch = updater.newer([rel("1.9.0"), rel("1.10.0"), rel("1.5.0"), rel("1.4.0")], "deb", "1.5.0")
        self.assertEqual(pkg["version"], "1.10.0")            # numeric, not alphabetical
        self.assertEqual([c["version"] for c in ch], ["1.10.0", "1.9.0"])
        self.assertEqual((ch[0]["notes"], ch[0]["date"]), ("notes 1.10.0", "2027-01-02"))

    def test_nothing_offered(self):
        evil = rel("2.0.0")
        evil["assets"][0]["browser_download_url"] = "https://example.com/llama-xui_2.0.0_all.deb"
        for r in (rel("1.5.0"), rel("1.4.9"), rel("2.0.0", draft=True), rel("2.0.0", prerelease=True), rel("2.0.0", assets=[]),
                  rel("2.0.0", digest=None), rel("2.0.0", digest="md5:1"), rel("2.0.0", tag_name="nightly"), evil):
            self.assertEqual(updater.newer([r], "deb", "1.5.0"), (None, []))
        self.assertEqual(updater.newer([rel("2.1.0", assets=[]), rel("2.0.0")], "deb", "1.5.0")[0]["version"], "2.0.0")

    def test_check_reports_result_and_failure(self):
        with mock.patch.object(updater, "kind", lambda: "deb"), mock.patch.object(updater, "_open", lambda u: Resp(json.dumps([rel("99.0.0")]).encode())):
            r = updater.check()
        self.assertEqual((r["state"], r["version"], r["changes"][0]["notes"]), ("idle", "99.0.0", "notes 99.0.0"))
        with mock.patch.object(updater, "_open", side_effect=OSError("no network")):
            r = updater.check()
        self.assertEqual((r["state"], r["version"]), ("error", "99.0.0"))   # keeps what it knew
        self.assertIn("no network", r["message"])

    def run_install(self, data=DEB, rc=0, err=""):
        calls, done = [], []

        def runner(cmd, input, **k):
            calls.append((cmd, input))
            return subprocess.CompletedProcess(cmd, rc, "", err)
        with mock.patch.object(updater, "_open", lambda u: Resp(data)):
            ok = updater.install(self.folder, lambda: done.append(1), runner)
        self.assertFalse(os.path.exists(self.folder))         # the download is always cleaned up
        return ok, calls, done

    def test_install_then_restart(self):
        self.offer()
        ok, calls, done = self.run_install()
        self.assertTrue(ok)
        self.assertEqual((calls[0][0], done, updater._S["state"]), (["pkexec", "/bin/sh", "-s"], [1], "installed"))
        self.assertIn(SHA, calls[0][1])

    def test_a_bad_download_never_reaches_the_password_prompt(self):
        self.offer()
        ok, calls, done = self.run_install(b"tampered")
        self.assertEqual((ok, calls, done), (False, [], []))
        self.assertIn("checksum", updater._S["message"])
        with mock.patch.object(updater, "MAX_SIZE", 3):
            self.assertEqual(self.run_install()[:2], (False, []))

    def test_cancel_and_failure_are_reported(self):
        self.offer()
        for rc, text in ((126, "cancelled"), (127, "Permission"), (1, "no space")):
            ok, _, done = self.run_install(rc=rc, err="no space")
            self.assertEqual((ok, done, updater._S["state"]), (False, [], "error"))
            self.assertIn(text, updater._S["message"])

    def test_start_refuses(self):
        self.assertFalse(updater.start(self.folder)["ok"])    # a checkout, not the installed app
        with mock.patch.object(updater, "supported", lambda: True):
            self.assertFalse(updater.start(self.folder)["ok"])   # nothing on offer
            self.offer()
            updater._S["state"] = "installing"
            self.assertFalse(updater.start(self.folder)["ok"])

    def script(self, k="deb", installed="1.0.0", package="llama-xui", version="99.0.0", swap=False):
        """Run the real privileged script, unprivileged, with fake package tools."""
        pkg = os.path.join(self.root, "it's a package")       # a quote in the path must be harmless
        self.touch(pkg, "contents")
        with open(pkg, "rb") as f:
            sha = hashlib.sha256(f.read()).hexdigest()
        if swap:
            self.touch(pkg, "other contents")
        bin_, log = os.path.join(self.root, "bin"), os.path.join(self.root, "install.log")
        os.makedirs(bin_, exist_ok=True)
        fake_exe(bin_, "dpkg-deb", 'case $3 in Package) echo %s;; Version) echo %s;; esac\n' % (package, version))
        fake_exe(bin_, "dpkg-query", "printf %s\n" % installed)
        fake_exe(bin_, "rpm", 'case $1 in -qp) printf "%s %s";; -q) printf %s;; esac\n' % (package, version, installed))
        for tool in ("apt-get", "dnf"):
            fake_exe(bin_, tool, 'echo %s "$@" > "%s"\n' % (tool, log))
        name = updater.ASSETS[k] % "99.0.0"
        r = subprocess.run(["/bin/sh", "-s"], input=updater.install_script(pkg, {"kind": k, "name": name, "version": "99.0.0", "sha256": sha}),
                           text=True, capture_output=True, env={**os.environ, "PATH": bin_ + ":" + os.environ["PATH"]})
        args = ""
        if os.path.exists(log):
            with open(log) as f:
                args = f.read()
            self.assertIn(name, args)
            self.assertFalse(os.path.exists(args.split()[-1]))   # the root-owned copy is removed
        return r.returncode, args.split(" ")[0], r.stderr

    def test_privileged_script(self):
        self.assertEqual(self.script("deb"), (0, "apt-get", ""))
        self.assertEqual(self.script("rpm", installed="9.10.0"), (0, "dnf", ""))

    def test_privileged_script_refuses(self):
        for k in ("deb", "rpm"):
            for kw, why in (({"swap": True}, "changed"), ({"package": "other"}, "expected"), ({"version": "98.0.0"}, "expected"),
                            ({"installed": "99.0.0"}, "already"), ({"installed": "99.1.0"}, "already"), ({"installed": "100.0.0"}, "already")):
                rc, ran, err = self.script(k, **kw)
                self.assertEqual((rc, ran), (1, ""), (k, kw))
                self.assertIn(why, err)

    def test_other_formats_only_announce(self):
        f = self.touch(os.path.join(self.root, "package-type"), "arch\n")
        self.assertIsNone(updater.kind(f))
        self.assertEqual(updater.newer([rel("2.0.0", assets=[])], None, "1.5.0")[0], {"version": "2.0.0"})
        updater._S["latest"] = {"version": "99.0.0"}
        with mock.patch.object(updater, "TYPE_FILE", f), mock.patch.object(updater, "supported", lambda: True):
            r = updater.get()
            self.assertEqual((r["version"], r["can_install"]), ("99.0.0", False))
            self.assertIn("pacman", r["how"])
            self.assertIn("pacman", updater.start(self.folder)["message"])
            self.assertEqual(updater._S["state"], "idle")

    def test_kind_needs_its_tools(self):
        f = self.touch(os.path.join(self.root, "package-type"), "rpm\n")
        with mock.patch.object(updater.shutil, "which", lambda t: "/usr/bin/" + t):
            self.assertEqual(updater.kind(f), "rpm")
        with mock.patch.object(updater.shutil, "which", lambda t: None if t == "dnf" else t):
            self.assertIsNone(updater.kind(f))                # e.g. openSUSE
        self.assertIsNone(updater.kind("/nonexistent"))

    def test_rpm_release_uses_the_rpm(self):
        r = rel("2.0.0")
        self.assertEqual(updater.newer([r], "rpm", "1.5.0"), (None, []))   # no rpm attached
        n = "llama-xui-2.0.0-1.noarch.rpm"
        r["assets"].append({"name": n, "digest": "sha256:" + SHA, "browser_download_url": "https://github.com/%s/releases/download/v2.0.0/%s" % (updater.REPO, n)})
        self.assertEqual(updater.newer([r], "rpm", "1.5.0")[0]["name"], n)

    def test_changelog_has_notes_for_this_version(self):
        with open(os.path.join(ROOT, "CHANGELOG.md")) as f:
            m = re.search(r"^## %s\n(.*?)(?=^## |\Z)" % re.escape(__version__), f.read(), re.M | re.S)
        self.assertTrue(m and m.group(1).strip())


if __name__ == "__main__":
    unittest.main()
