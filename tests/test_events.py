import unittest

from llama_xui import backend


def L(ts, proc, msg):
    return "%s host %s: %s" % (ts, proc, msg)


class Events(unittest.TestCase):
    def test_start_chat_loaded(self):
        ev = backend.parse_events([
            L("2026-12-01T10:00:00+0200", "systemd[1]", "Started llama-server.service - llama."),
            L("2026-12-01T10:00:01+0200", "run-llama.sh[12]", "run-llama: /bin/llama server -m /m/Foo-Q4.gguf --alias Foo"),
            L("2026-12-01T10:00:09+0200", "llama[12]", "main: model loaded"),
            L("2026-12-01T10:01:00+0200", "llama[12]", "print_timing: id  0 | task 7 |        total time =    2500.00 ms /  1234 tokens"),
        ])
        self.assertEqual([e["kind"] for e in ev], ["start", "loaded", "chat"])
        self.assertEqual(ev[1]["detail"], "Foo")
        self.assertEqual(ev[2]["detail"], "1,234 tokens in 2.5 s")

    def test_model_name_from_new_entry_point(self):
        """The prefix the installed entry point really prints, not a copy of it."""
        import contextlib, io
        from unittest import mock
        from llama_xui import entry
        P = mock.Mock(start_idle="/nonexistent", launch_args=self.id())
        mode = mock.patch.multiple("llama_xui.startup", decide=lambda *a: "model", write_session=lambda *a: None)
        err = io.StringIO()
        with mock.patch("builtins.open", mock.mock_open(read_data="/bin/llama\nserver\n--alias\nFoo\n-m\n/m/Foo.gguf\n")), \
                contextlib.redirect_stderr(err), mode:
            entry.build_command(P)
        ev = backend.parse_events([L("t1", "llama-xui[12]", err.getvalue().strip()), L("t2", "llama[12]", "main: model loaded")])
        self.assertEqual(ev[0]["detail"], "Foo")
        self.assertRegex(err.getvalue(), backend.EV_GREP)

    def test_crash_has_cause_from_log(self):
        ev = backend.parse_events([
            L("t1", "systemd[1]", "Started llama-server.service"),
            L("t2", "llama[5]", "ggml_cuda: out of memory"),
            L("t3", "systemd[1]", "llama-server.service: Main process exited, code=exited, status=1/FAILURE"),
        ])
        self.assertEqual(ev[-1]["kind"], "crash")
        self.assertEqual(ev[-1]["title"], "Crashed (exit 1/FAILURE)")
        self.assertIn("out of memory", ev[-1]["detail"])

    def test_invalid_argument_beats_oom_text(self):
        ev = backend.parse_events([
            L("t1", "llama[5]", "error: invalid argument: --bogus"),
            L("t2", "llama[5]", "failed to allocate buffer"),
            L("t3", "systemd[1]", "Main process exited, code=exited, status=1/FAILURE"),
        ])
        self.assertEqual(ev[0]["detail"], "invalid argument: --bogus")

    def test_oom_killer(self):
        ev = backend.parse_events([L("t1", "systemd[1]", "llama-server.service: A process of this unit has been killed by the OOM killer."),
                                   L("t2", "systemd[1]", "llama-server.service: Main process exited, code=killed, status=9/KILL")])
        self.assertEqual(ev[0]["title"], "Killed (9/KILL)")
        self.assertIn("OOM", ev[0]["detail"])

    def test_crash_loop_collapses(self):
        lines = []
        for i in range(3):
            lines += [L("t%da" % i, "llama[5]", "ggml: out of memory"),
                      L("t%db" % i, "systemd[1]", "Main process exited, code=exited, status=1/FAILURE"),
                      L("t%dc" % i, "systemd[1]", "llama-server.service: Scheduled restart job, restart counter is at %d." % (i + 1)),
                      L("t%dd" % i, "systemd[1]", "Started llama-server.service")]
        ev = backend.parse_events(lines)
        crashes = [e for e in ev if e["kind"] == "crash"]
        self.assertEqual(len(crashes), 1)
        self.assertEqual(crashes[0]["count"], 3)

    def test_unparseable_lines_ignored(self):
        self.assertEqual(backend.parse_events(["garbage", "", "-- Journal begins --"]), [])


class Requests(unittest.TestCase):
    def test_timing_regex(self):
        m = backend.RX.match("2026-12-01T10:00:00+0200 host llama[1]: slot print_timing: id  0 | task 12 | prompt eval time =     100.00 ms /   500 tokens (    0.20 ms per token,  5000.00 tokens per second)")
        ts, task, kind, ms, toks, tps = m.groups()
        self.assertEqual((task, kind, toks, tps), ("12", "prompt eval", "500", "5000.00"))
        m = backend.RX.match("2026-12-01T10:00:01+0200 host llama[1]: slot print_timing: id  0 | task 12 |       total time =     300.00 ms /   520 tokens")
        self.assertEqual(m.group(3), "total")

    def test_speed_avgs_weighted(self):
        db = {"/m": [{"k": "a", "pt": 1000, "ptps": 1000.0, "gt": 100, "gtps": 50.0},
                     {"k": "b", "pt": 10, "ptps": 10.0, "gt": 100, "gtps": 25.0}]}
        r = backend.speed_avgs(db, "/m")
        self.assertEqual(r["runs"], 2)
        self.assertAlmostEqual(r["gen"], 33.3, places=1)      # 200 tokens / (2 s + 4 s)
        self.assertIsNone(backend.speed_avgs(db, "/other"))


class Meta(unittest.TestCase):
    def test_quant_and_ctx_helpers(self):
        self.assertEqual(backend.quant_from_name("Qwen3-27B-UD-Q4_K_S.gguf"), "UD-Q4_K_S")
        self.assertEqual(backend.human_ctx(131072), "128K")
        self.assertEqual(backend.human_ctx(200000), "200K")
        self.assertIsNone(backend.human_ctx(0))

    def test_not_a_gguf(self):
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".gguf") as f:
            f.write(b"not gguf at all")
            f.flush()
            self.assertEqual(backend.parse_gguf_meta(f.name), {})


if __name__ == "__main__":
    unittest.main()
