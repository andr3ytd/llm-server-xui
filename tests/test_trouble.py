import os
import socket
from unittest import mock

from llama_xui import backend, entry, startup, svc, trouble
from tests.helpers import TmpCase

BIND = "0.00.036.130 E srv         start: couldn't bind HTTP server socket, hostname: 0.0.0.0, port: 8080"
VRAM = "0.05.1 E ggml_backend_buft_alloc_buffer_n_default: failed to allocate ROCm0 buffer of size 123456"


def journal(*errors):
    out = []
    for i, e in enumerate(errors):
        t = "2026-12-29T12:%02d:00+0200 pc " % i
        out += [t + "systemd[1]: Started llama-server.service.", t + "llama-xui[5]: llama-xui service-run: /x/llama --alias M",
                t + "llama[5]: " + e, t + "systemd[1]: llama-server.service: Main process exited, code=exited, status=1/FAILURE"]
    return out


class Counting(TmpCase):
    def run_entry(self, rc=0):
        calls = []
        entry.give_up(self.paths, "llama-server", lambda cmd: (calls.append(cmd), (rc, "no"))[1])
        return calls

    def test_stops_after_ten_failures_in_a_row(self):
        for _ in range(trouble.LIMIT):
            self.assertEqual(self.run_entry(), [])
        calls = self.run_entry()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][-3:], ["/usr/bin/systemctl", "stop", "llama-server"])
        self.assertEqual({k: trouble.read(self.paths)[k] for k in ("count", "stopped")}, {"count": 10, "stopped": True})
        self.assertEqual(self.run_entry(), [])                              # a later start by hand counts from zero
        self.assertEqual(trouble.read(self.paths)["count"], 0)

    def test_keeps_trying_when_it_may_not_stop_the_service(self):
        for _ in range(trouble.LIMIT + 1):
            calls = self.run_entry(rc=1)
        self.assertEqual(len(calls), 1)
        self.assertFalse(trouble.read(self.paths)["stopped"])

    def test_a_long_run_or_a_reboot_starts_over(self):
        trouble.write(self.paths, 7, trouble.now() - trouble.SHORT - 1)
        self.assertEqual(trouble.note_start(self.paths), 0)
        trouble.write(self.paths, 7, trouble.now())
        self.assertIsNone(trouble.read(self.paths, boot="another"))
        self.touch(self.paths.failures, "garbage")
        self.assertEqual(trouble.note_start(self.paths), 0)

    def test_user_actions_clear_the_count_unless_they_fail(self):
        trouble.write(self.paths, 10, 5.0, True)
        svc.control("start", "llama-server", self.paths, runner=lambda c: (1, "denied"))
        self.assertTrue(trouble.read(self.paths)["stopped"])
        for action in ("start", "restart", "stop"):
            trouble.write(self.paths, 10, 5.0, True)
            svc.control(action, "llama-server", self.paths, runner=lambda c: (0, ""))
            self.assertIsNone(trouble.read(self.paths))

    def test_opening_the_app_does_not_start_it_again(self):
        m = self.make_model()
        backend.select_model(m); backend.CFG[startup.KEY] = True
        started = []
        with mock.patch.object(backend, "service_info", lambda: {"wrapper": True, "active": "inactive"}), \
                mock.patch.object(backend, "control", lambda *a, **k: started.append(a)):
            trouble.write(self.paths, 10, trouble.now(), True)
            backend.load_at_open()
            self.assertEqual(started, [])
            trouble.clear(self.paths)
            backend.load_at_open()
        self.assertEqual(len(started), 1)


class Explaining(TmpCase):
    def why(self, *errors):
        return [e for e in backend.parse_events(journal(*errors)) if e["kind"] == "crash"][-1]

    def say(self, crash, count=10, stopped=True, failed=False, owner="Steam", users=()):
        return trouble.explain({"count": count, "stopped": stopped}, failed, crash, 8080, lambda p: owner, lambda: list(users))

    def test_causes_come_from_the_journal(self):
        self.assertEqual(self.why(BIND)["why"], "port")
        self.assertEqual(self.why(VRAM)["why"], "vram")
        self.assertEqual(self.why("HSA exception: MemoryRegion::BlockAllocator::alloc failed.")["why"], "vram")
        self.assertEqual(self.why("error: invalid argument: --nope")["why"], "arg")
        self.assertIsNone(self.why("something else")["why"])
        ev = backend.parse_events(journal(BIND, BIND) + ["2026-12-29T12:09:00+0200 pc llama-xui[9]: llama-xui service-run: gave up after 10 failed starts in a row"])
        self.assertEqual((ev[-1]["title"], ev[-1]["detail"]), ("Stopped retrying", "gave up after 10 failed starts in a row"))
        self.assertEqual([e.get("count") for e in ev if e["kind"] == "crash"], [2])

    def test_messages(self):
        self.assertIn("Steam is using the port", self.say(self.why(BIND))["text"])
        self.assertIn("Another program uses", self.say(self.why(BIND), owner="")["text"])
        self.assertIn("free now", self.say(self.why(BIND), owner=None)["text"])
        t = self.say(self.why(VRAM), users=[("Game.exe", 10 << 30)])
        self.assertEqual(t["title"], "Not enough GPU memory")
        self.assertIn("Game.exe (10.0 GB)", t["text"])
        self.assertIn("--nope", self.say(self.why("error: invalid argument: --nope"))["text"])
        self.assertEqual(self.say(None)["title"], "The model server keeps failing")
        self.assertIn("Trying again", self.say(None, 4, False)["note"])
        self.assertTrue(self.say(None, 4, False, failed=True)["stopped"])

    def test_when_it_is_shown(self):
        with mock.patch.object(backend, "last_crash", lambda s: self.why(VRAM)), mock.patch.object(trouble, "gpu_users", lambda: []):
            for count, stopped, state, shown in ((2, False, "loading", False), (3, False, "loading", True), (3, False, "running", False),
                                                 (10, True, "stopped", True), (1, False, "failed", True)):
                trouble.write(self.paths, count, trouble.now(), stopped)
                backend._TR.clear()
                self.assertEqual(bool(backend.get_trouble(state)), shown, (count, state))
            trouble.clear(self.paths)
            self.assertIsNone(backend.get_trouble("failed"))

    def test_gpu_users(self):
        def proc(pid, name, *clients):
            self.touch("%s/%s/comm" % (self.root, pid), name + "\n")
            for i, (c, kib) in enumerate(clients):
                self.touch("%s/%s/fdinfo/%d" % (self.root, pid, i), "drm-driver:\tamdgpu\ndrm-client-id:\t%s\ndrm-memory-vram:\t%d KiB\n" % (c, kib))
        proc(11, "Game.exe", (1, 8 << 20), (1, 8 << 20), (2, 1 << 20))      # client 1 has two files: counted once
        proc(12, "gnome-shell", (3, 2 << 20))
        proc(13, "small", (4, 1024))
        self.assertEqual(trouble.gpu_users(self.root), [("Game.exe", 9 << 30)])

    def test_port_owner(self):
        with socket.socket() as k:
            k.bind(("127.0.0.1", 0)); k.listen()
            with open("/proc/self/comm") as f:
                self.assertEqual(trouble.port_owner(k.getsockname()[1]), f.read().strip())
            p = k.getsockname()[1]
        self.assertIsNone(trouble.port_owner(p))

    def test_use_another_port(self):
        with socket.socket() as k:
            k.bind(("0.0.0.0", 0)); k.listen()
            busy = k.getsockname()[1]
            lc = backend.load_lc(); lc["defaults"]["port"] = busy - 1; backend.save_lc(lc)
            with mock.patch.object(backend, "control", lambda *a, **kw: {"ok": True, "message": ""}):
                r = backend.trouble_post({"do": "port"})
        port = backend.load_lc()["defaults"]["port"]
        self.assertGreater(port, busy)
        self.assertIn(str(port), r["message"])
        with self.assertRaises(ValueError):
            backend.trouble_post({})
