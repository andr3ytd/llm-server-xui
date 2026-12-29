"""Downloads that are paused, cut off or left behind when the app closes. A small server on loopback plays Hugging Face."""
import hashlib
import http.client
import json
import os
import shutil
import threading
import time
import urllib.parse
from collections import namedtuple
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from llama_xui import backend
from tests.helpers import TmpCase

REPO, ONE = "org/tiny-GGUF", "tiny-Q4.gguf"
SET = ["big/big-0000%d-of-00003.gguf" % i for i in (1, 2, 3)]
MB = 1 << 20


def data(seed, size):
    return hashlib.sha256(seed.encode()).digest() * (size // 32)


class Hub:
    """Files, plus ways to misbehave: `cut` closes the connection after so many bytes, `gate` holds the rest back."""

    def __init__(self):
        self.files, self.requests, self.cut, self.gate, self.ranges = {}, [], None, None, True
        hub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_GET(self):
                if "/tree/" in self.path:
                    body = json.dumps([{"type": "file", "path": p, "size": len(b), "lfs": {"oid": hashlib.sha256(b).hexdigest(), "size": len(b)}}
                                       for p, b in hub.files.items()]).encode()
                    self.send_response(200)
                    self.end_headers()
                    return self.wfile.write(body)
                path = urllib.parse.unquote(self.path.split("/resolve/main/")[1])
                rng = self.headers.get("Range")
                hub.requests.append((path, rng))
                start = int(rng[6:-1]) if rng and hub.ranges else 0
                body = hub.files[path][start:]
                self.send_response(206 if start else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                first = MB + 10 if hub.gate else hub.cut if hub.cut is not None else len(body)
                self.wfile.write(body[:first])
                self.wfile.flush()
                if hub.gate:
                    hub.gate.wait(10)
                    try:
                        self.wfile.write(body[first:])
                    except (BrokenPipeError, ConnectionResetError):
                        pass       # the client paused and closed its side
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.srv.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, args=(0.02,), daemon=True).start()


class HubMixin:
    def setUp(self):
        super().setUp()
        self.hub = Hub()
        self.addCleanup(self.hub.srv.server_close)
        self.addCleanup(self.hub.srv.shutdown)
        self.hub.files = {ONE: data("one", 3 * MB), **{p: data(p, 2 * MB) for p in SET}}
        disk = namedtuple("usage", "total used free")(1 << 40, 0, 1 << 40)
        for p in (mock.patch.object(backend, "HF", self.hub.url), mock.patch.object(shutil, "disk_usage", lambda _p: disk),
                  mock.patch.object(backend, "get_gpus", lambda: [])):
            p.start()
            self.addCleanup(p.stop)

    def file(self, path=ONE, root=None):
        return os.path.join(root or self.models, REPO, path)

    def wait(self, test=lambda: not backend.downloads_active()):
        for _ in range(500):
            if test():
                return
            time.sleep(0.01)
        self.fail("timed out: %r" % backend.dl_list())

    def start(self, path=ONE):
        r = backend.dl_start(REPO, path)
        self.assertTrue(r["ok"], r)
        self.wait()
        return r["id"]

    def cut_off(self, path=ONE, at=MB):
        """A download that got `at` bytes of a file before the app was closed; returns its entry after reopening."""
        self.hub.cut = at
        self.start(path)
        self.hub.cut = None
        self.hub.requests.clear()
        return self.reopen()

    def reopen(self):
        backend.init(self.paths, gui_port=8999)
        return self.only()

    def only(self):
        ds = backend.dl_list()
        self.assertEqual(len(ds), 1, ds)
        return ds[0]

    def resume(self, d, **kw):
        r = backend.dl_resume(d["id"], **kw)
        self.wait()
        return r

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def saved(self):
        with open(self.paths.downloads) as f:
            return json.load(f)


class Resume(HubMixin, TmpCase):
    def test_paused_after_reopening_and_resumes_from_there(self):
        d = self.cut_off()
        self.assertEqual((d["state"], d["done"], d["total"], d["repo"], d["name"], d["blocked"]), ("paused", MB, 3 * MB, REPO, ONE, ""))
        time.sleep(0.05)
        self.assertEqual(self.hub.requests, [])             # nothing resumes by itself
        self.assertTrue(self.resume(d)["ok"])
        self.assertEqual(self.hub.requests, [(ONE, "bytes=%d-" % MB)])
        self.assertEqual(self.read(self.file()), self.hub.files[ONE])
        self.assertFalse(os.path.exists(self.file() + ".part"))
        self.assertEqual((self.only()["state"], self.saved()), ("done", []))
        backend.init(self.paths)
        self.assertEqual(backend.dl_list(), [])

    def test_saved_as_soon_as_it_starts(self):              # the app can be killed at any moment
        self.hub.gate = threading.Event()
        self.addCleanup(self.hub.gate.set)
        rid = backend.dl_start(REPO, ONE)["id"]
        self.assertEqual([(s["repo"], s["paths"], s["root"]) for s in self.saved()], [(REPO, [ONE], os.path.realpath(self.models))])
        self.wait(lambda: backend.DOWNLOADS[rid]["done"] >= MB)
        self.assertEqual(backend.dl_start(REPO, ONE)["id"], rid)     # already running: not a second one
        with self.assertRaises(ValueError):
            backend.dl_discard(rid)
        backend.dl_pause({"id": rid})
        self.hub.gate.set()
        self.wait()
        d = self.only()
        self.assertEqual((d["state"], d["error"]), ("paused", ""))
        self.assertGreaterEqual(d["done"], MB)
        self.hub.gate = None
        self.resume(d)
        self.assertEqual(self.read(self.file()), self.hub.files[ONE])

    def test_pause_during_a_stall_ends_paused_and_resumes(self):
        self.hub.gate = threading.Event()
        self.addCleanup(self.hub.gate.set)
        with mock.patch.object(backend, "DL_TIMEOUT", 0.1):
            rid = backend.dl_start(REPO, ONE)["id"]
            self.wait(lambda: backend.DOWNLOADS[rid]["done"] >= MB)
            backend.dl_pause({"id": rid})
            self.assertTrue(self.only()["pausing"])
            self.wait()
        d = self.only()
        self.assertEqual((d["state"], d["error"]), ("paused", ""))
        self.hub.gate.set()
        self.hub.gate = None
        self.resume(d)
        self.assertEqual(self.read(self.file()), self.hub.files[ONE])

    def test_stall_without_pause_still_fails(self):
        self.hub.gate = threading.Event()
        self.addCleanup(self.hub.gate.set)
        with mock.patch.object(backend, "DL_TIMEOUT", 0.1):
            rid = backend.dl_start(REPO, ONE)["id"]
            self.wait(lambda: backend.DOWNLOADS[rid]["done"] >= MB)
            self.wait()
        d = self.only()
        self.assertEqual(d["state"], "error")
        self.assertIn("timed out", d["error"])
        self.assertNotIn("pausing", d)

    def test_damaged_file_is_an_error_even_when_pause_was_requested(self):
        d = self.cut_off()
        with open(self.file() + ".part", "r+b") as f:
            f.write(b"garbage")
        real = backend.dl_check

        def damaged_and_pause(rec, part, want):
            try:
                real(rec, part, want)
            except OSError:
                backend.dl_pause({"id": rec["id"]})
                raise

        with mock.patch.object(backend, "dl_check", damaged_and_pause):
            self.resume(d)
        d = self.only()
        self.assertEqual(d["state"], "error")
        self.assertIn("damaged", d["error"])

    def test_split_model(self):
        self.hub.cut = MB
        self.start(SET[0])
        self.hub.cut = None
        real = backend.dl_fetch

        def second_fails(rec, path, base):
            if path == SET[1]:
                self.hub.cut = MB // 2
            real(rec, path, base)
        with mock.patch.object(backend, "dl_fetch", second_fails):
            self.resume(self.only())
        self.hub.cut = None
        self.hub.requests.clear()
        d = self.reopen()
        self.assertEqual((d["name"], d["done"], d["total"]), ("big (3 parts)", 2 * MB + MB // 2, 6 * MB))
        self.resume(d)
        self.assertEqual(self.hub.requests, [(SET[1], "bytes=%d-" % (MB // 2)), (SET[2], None)])   # part 1 is not fetched again
        for p in SET:
            self.assertEqual(self.read(self.file(p)), self.hub.files[p])

    def test_partial_file_deleted(self):
        d = self.cut_off()
        os.remove(self.file() + ".part")
        self.assertEqual(self.only()["done"], 0)
        self.resume(d)
        self.assertEqual(self.hub.requests, [(ONE, None)])
        self.assertEqual(self.read(self.file()), self.hub.files[ONE])

    def test_partial_file_shorter_or_too_long(self):
        for size, done, rng in ((1000, 1000, "bytes=1000-"), (4 * MB, 0, None)):
            d = self.cut_off()
            os.truncate(self.file() + ".part", size)
            self.assertEqual(self.only()["done"], done)
            self.resume(d)
            self.assertEqual(self.hub.requests, [(ONE, rng)])
            self.assertEqual(self.read(self.file()), self.hub.files[ONE])
            os.remove(self.file())

    def test_partial_file_with_other_content_is_caught(self):
        d = self.cut_off()
        with open(self.file() + ".part", "r+b") as f:
            f.write(b"garbage")
        self.resume(d)
        d = self.only()
        self.assertEqual((d["state"], d["done"]), ("error", 0))
        self.assertIn("damaged", d["error"])
        self.assertFalse(os.path.exists(self.file()))       # never offered as a model
        self.resume(d)
        self.assertEqual(self.read(self.file()), self.hub.files[ONE])

    def test_whole_partial_file_only_needs_its_name(self):
        d = self.cut_off(at=3 * MB - 32)
        with open(self.file() + ".part", "wb") as f:
            f.write(self.hub.files[ONE])
        self.resume(d)
        self.assertEqual(self.hub.requests, [])
        self.assertTrue(os.path.exists(self.file()))

    def test_already_complete_is_not_listed(self):
        self.cut_off()
        os.remove(self.file() + ".part")
        with open(self.file(), "wb") as f:
            f.write(self.hub.files[ONE])
        backend.init(self.paths)
        self.assertEqual(backend.dl_list(), [])

    def test_changed_on_hugging_face_asks_first(self):
        d = self.cut_off()
        self.hub.files[ONE] = data("new", 3 * MB)           # same size, other content
        r = self.resume(d)
        self.assertEqual((r["ok"], r["changed"], r["id"]), (False, True, d["id"]))
        self.assertEqual((self.only()["state"], self.only()["done"], self.hub.requests), ("paused", MB, []))
        self.assertTrue(backend.dl_start(REPO, ONE)["changed"])      # the Download button too
        self.assertTrue(self.resume(d, restart=True)["ok"])
        self.assertEqual(self.hub.requests, [(ONE, None)])
        self.assertEqual(self.read(self.file()), self.hub.files[ONE])

    def test_changed_part_of_a_set_keeps_the_others(self):
        d = self.cut_off(SET[0])
        for p in SET[:2]:
            with open(self.file(p), "wb") as f:
                f.write(self.hub.files[p])
        os.remove(self.file(SET[0]) + ".part")
        self.hub.files[SET[0]] = data("new", 2 * MB)
        self.assertTrue(self.resume(d)["changed"])
        self.resume(d, restart=True)
        self.assertEqual(self.hub.requests, [(SET[0], None), (SET[2], None)])
        self.assertEqual(self.read(self.file(SET[0])), self.hub.files[SET[0]])

    def test_gone_or_offline_keeps_it_paused(self):
        d = self.cut_off()
        del self.hub.files[ONE]
        with self.assertRaisesRegex(ValueError, "not in org/tiny-GGUF any more"):
            backend.dl_resume(d["id"])
        with mock.patch.object(backend, "HF", "http://127.0.0.1:1"), self.assertRaisesRegex(ValueError, "Could not reach"):
            backend.dl_resume(d["id"])
        self.assertEqual((self.only()["state"], self.only()["done"]), ("paused", MB))

    def test_server_that_ignores_range_starts_over(self):
        d = self.cut_off()
        self.hub.ranges = False
        self.resume(d)
        self.assertEqual(self.read(self.file()), self.hub.files[ONE])

    def test_download_button_goes_on_with_a_paused_one(self):
        d = self.cut_off()
        self.assertEqual(self.start(), d["id"])
        self.assertEqual(self.hub.requests, [(ONE, "bytes=%d-" % MB)])
        self.only()


class Folder(HubMixin, TmpCase):
    def move_downloads(self, model_dirs):
        new = os.path.join(self.root, "new")
        os.makedirs(new, exist_ok=True)
        self.write_json(self.paths.config_json, {"model_dirs": [new] + model_dirs, "download_dir": new})
        return new

    def test_old_folder_still_a_model_folder(self):
        self.cut_off()
        new = self.move_downloads([self.models])
        self.resume(self.reopen())
        self.assertTrue(os.path.exists(self.file()))        # finished where it began
        self.assertEqual(os.listdir(new), [])

    def test_old_folder_not_ours_any_more(self):
        self.cut_off()
        new = self.move_downloads([])
        d = self.reopen()
        self.assertIn("no longer one of your model folders", d["blocked"])
        with self.assertRaises(ValueError):
            backend.dl_resume(d["id"])
        self.start()                                        # downloading it again uses the new folder
        self.assertTrue(os.path.exists(self.file(root=new)))
        backend.dl_discard(d["id"])
        self.assertTrue(os.path.exists(self.file() + ".part"))       # not touched
        self.assertEqual(self.saved(), [])

    def test_drive_not_connected(self):
        self.cut_off()
        os.rename(self.models, self.models + ".away")
        d = self.reopen()
        self.assertIn("was not found", d["blocked"])
        with self.assertRaises(ValueError):
            backend.dl_resume(d["id"])
        self.assertFalse(os.path.exists(self.models))
        os.rename(self.models + ".away", self.models)
        self.assertEqual((self.only()["blocked"], self.only()["done"]), ("", MB))


class Discard(HubMixin, TmpCase):
    def test_deletes_the_partial_file_and_empty_folders(self):
        d = self.cut_off()
        backend.dl_discard(d["id"])
        self.assertEqual((backend.dl_list(), self.saved(), os.listdir(self.models)), ([], [], []))
        backend.dl_discard(d["id"])                         # twice does no harm

    def test_deletes_finished_parts_of_an_unfinished_set_only(self):
        other = self.make_model(REPO + "/other-Q4.gguf")
        d = self.cut_off(SET[0])
        with open(self.file(SET[1]), "wb") as f:
            f.write(self.hub.files[SET[1]])
        backend.dl_discard(d["id"])
        self.assertEqual(os.listdir(os.path.dirname(other)), ["other-Q4.gguf"])

    def test_never_deletes_a_complete_model(self):
        d = self.cut_off()
        with open(self.file(), "wb") as f:
            f.write(self.hub.files[ONE])
        backend.dl_discard(d["id"])
        self.assertTrue(os.path.exists(self.file()))


class Saved(HubMixin, TmpCase):
    def test_partial_file_from_an_older_version(self):
        """No record of it: not listed, and Download goes on from it as before."""
        self.touch(self.file() + ".part")
        with open(self.file() + ".part", "wb") as f:
            f.write(self.hub.files[ONE][:MB])
        backend.init(self.paths)
        self.assertEqual(backend.dl_list(), [])
        self.start()
        self.assertEqual(self.hub.requests, [(ONE, "bytes=%d-" % MB)])
        self.assertEqual(self.read(self.file()), self.hub.files[ONE])

    def test_unusable_records_are_ignored(self):
        self.cut_off()
        good = self.saved()[0]
        bad = [None, 3, {}, {**good, "repo": "../x"}, {**good, "repo": 1}, {**good, "paths": []}, {**good, "paths": ["a.txt"]}, {**good, "sizes": {}},
               {**good, "total": "x"}, {**good, "root": "models"}, {**good, "hashes": None}]
        self.write_json(self.paths.downloads, bad + [good])
        self.reopen()
        for text in ("", "{", "{}", "null"):
            self.touch(self.paths.downloads, text)
            backend.init(self.paths)
            self.assertEqual(backend.dl_list(), [])

    def test_record_that_points_outside_deletes_nothing(self):
        self.cut_off()
        s = self.saved()[0]
        victim = self.touch(os.path.join(self.root, "victim.gguf.part"), "x")
        p = "../../../victim.gguf"
        self.write_json(self.paths.downloads, [{**s, "paths": [p], "sizes": {p: 1}, "hashes": {p: ""}, "total": 1}])
        d = self.reopen()
        with self.assertRaises(ValueError):
            backend.dl_discard(d["id"])
        self.assertTrue(os.path.exists(victim))

    def test_download_works_when_the_list_cannot_be_saved(self):
        os.mkdir(self.paths.downloads)
        with mock.patch("sys.stderr"):
            self.start()
        self.assertTrue(os.path.exists(self.file()))


class Endpoints(HubMixin, TmpCase):
    def setUp(self):
        super().setUp()
        self.srv = backend.make_server(0)
        threading.Thread(target=self.srv.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def req(self, method, path, headers={}, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        c.request(method, path, body=body, headers=headers)
        r = c.getresponse()
        out = r.status, r.read()
        c.close()
        return out

    def post(self, path, body, headers={"X-XUI": "1"}):
        st, b = self.req("POST", path, headers, json.dumps(body).encode())
        return st, json.loads(b)

    def test_list_resume_discard(self):
        d = self.cut_off()
        for p in ("download", "pause", "resume", "discard"):
            self.assertEqual(self.post("/api/hf/" + p, {"id": d["id"]}, {})[0], 403)
        self.assertEqual(json.loads(self.req("GET", "/api/hf/downloads")[1])["downloads"], [d])
        self.assertFalse(self.post("/api/hf/resume", {"id": 999})[1]["ok"])
        self.assertFalse(self.post("/api/hf/discard", {"id": self.file()})[1]["ok"])     # a number, never a path
        self.assertTrue(self.post("/api/hf/resume", {"id": d["id"]})[1]["ok"])
        self.wait()
        self.assertTrue(os.path.exists(self.file()))
        self.hub.cut = MB
        rid = self.post("/api/hf/download", {"repo": REPO, "path": SET[0]})[1]["id"]
        self.wait()
        self.assertEqual(self.post("/api/hf/discard", {"id": rid})[1], {"ok": True})
        self.assertFalse(os.path.exists(self.file("big")))
