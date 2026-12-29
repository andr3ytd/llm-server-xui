import os
import unittest
from unittest import mock

from llama_xui import backend
from tests.helpers import TmpCase


class BuildArgs(TmpCase):
    def test_defaults_and_model(self):
        m = self.make_model()
        a = backend.build_args(m)
        self.assertEqual(a[:2], ["/opt/llama/bin", "server"])
        for pair in (["-c", "8192"], ["-ngl", "97"], ["-fa", "on"], ["-ctk", "q8_0"], ["--host", "0.0.0.0"], ["--port", "8080"],
                     ["--device", "ROCm0"], ["--cache-reuse", "256"]):
            i = a.index(pair[0])
            self.assertEqual(a[i + 1], pair[1])
        self.assertEqual(a[-2:], ["-m", m])
        self.assertEqual(a[a.index("--alias") + 1], "model-Q4")      # file name without .gguf

    def test_per_model_override_and_extra(self):
        m = self.make_model()
        cfg = backend.load_lc()
        cfg["models"][m] = {"ctx": 4096, "alias": "short", "extra": "--no-kv-offload --presence-penalty 1.0"}
        a = backend.build_args(m, cfg=cfg)
        self.assertEqual(a[a.index("-c") + 1], "4096")
        self.assertEqual(a[a.index("--alias") + 1], "short")
        self.assertIn("--no-kv-offload", a)
        self.assertEqual(a[a.index("--presence-penalty") + 1], "1.0")

    def test_blank_values_are_not_passed(self):
        cfg = backend.load_lc()
        cfg["defaults"]["device"] = ""
        a = backend.build_args(self.make_model(), cfg=cfg)
        self.assertNotIn("--device", a)

    def test_mmproj_sibling_added(self):
        m = self.make_model("org/v/model.gguf")
        mm = self.make_model("org/v/mmproj-F16.gguf")
        a = backend.build_args(m)
        self.assertEqual(a[a.index("--mmproj") + 1], mm)

    def test_no_model_uses_hf_default(self):
        a = backend.build_args(None)
        self.assertEqual(a[-2:], ["-hf", "org/repo:Q4"])
        self.assertNotIn("--alias", a)

    def test_clean_values_validates(self):
        self.assertEqual(backend.clean_values({"ctx": " 4096 ", "fa": "off"}, False), {"ctx": 4096, "fa": "off"})
        with self.assertRaises(ValueError):
            backend.clean_values({"ctx": "12x"}, False)
        with self.assertRaises(ValueError):
            backend.clean_values({"fa": "maybe"}, False)
        with self.assertRaises(ValueError):
            backend.clean_values({"extra": "--a\n--b"}, False)
        with self.assertRaises(ValueError):
            backend.clean_values({"extra": "'unterminated"}, False)
        self.assertEqual(backend.clean_values({"host": "0.0.0.0"}, True), {})      # global fields are not per-model
        self.assertEqual(backend.clean_values({"alias": "x"}, False), {})          # model-only field in defaults

    def test_write_launch_one_arg_per_line_in_state_dir(self):
        m = self.make_model()
        self.assertIsNone(backend.select_model(m))
        lines = open(self.paths.launch_args).read().split("\n")
        self.assertEqual(lines[-1], "")
        self.assertEqual(lines[-3:-1], ["-m", m])
        self.assertTrue(self.paths.launch_args.startswith(self.paths.state_dir))
        self.assertEqual(open(self.paths.model_sel).read(), "file\n%s\n" % m)

    def test_select_model_rejects_outside_model_dirs(self):
        outside = self.touch(os.path.join(self.root, "elsewhere", "x.gguf"), "GGUF")
        self.assertIn("inside a configured model folder", backend.select_model(outside))
        self.assertFalse(os.path.exists(self.paths.model_sel))

    def test_preview_does_not_write(self):
        m = self.make_model()
        r = backend.launch_preview(m, {"ctx": "1024"})
        self.assertIn("-c 1024", r["cmd"])
        self.assertFalse(os.path.exists(self.paths.launch_args))


class ChatPage(TmpCase):
    def test_address(self):
        run = ["llama", "server", "--port", "8081"]
        self.assertEqual(backend.endpoints(run, 8081, None)["chat"], "http://127.0.0.1:8081/")
        self.assertEqual(backend.chat_url(run + ["--api-prefix", "/llm"], 8081), "http://127.0.0.1:8081/llm/")
        for flag in ("--no-webui", "--no-ui"):              # started without the page: nothing to open
            self.assertIsNone(backend.chat_url(run + [flag], 8081))


class PairArgs(unittest.TestCase):
    def test_pairs(self):
        self.assertEqual(backend.pair_args(["-c", "10", "--no-x", "-t", "-1", "pos"]),
                         [{"flag": "-c", "value": "10"}, {"flag": "--no-x", "value": ""}, {"flag": "-t", "value": "-1"},
                          {"flag": "", "value": "pos"}])


class SecurityChecks(TmpCase):
    def test_delete_refuses_outside_model_dirs(self):
        outside = self.touch(os.path.join(self.root, "x.gguf"), "GGUF")
        r = backend.delete_model(outside)
        self.assertFalse(r["ok"])
        self.assertTrue(os.path.exists(outside))

    def test_delete_refuses_non_gguf(self):
        f = self.touch(os.path.join(self.models, "notes.txt"), "x")
        self.assertFalse(backend.delete_model(f)["ok"])
        self.assertTrue(os.path.exists(f))

    def test_open_folder_refuses_outside(self):
        self.assertFalse(backend.open_folder("/etc")["ok"])
        self.assertFalse(backend.open_folder(self.models + "/../")["ok"])

    def test_delete_inside_removes_file(self):   # on a temp file only, never a real model
        f = self.make_model("a/b/c.gguf")
        with mock.patch.object(backend, "get_status", lambda: {"props": None}):
            r = backend.delete_model(f)
        self.assertTrue(r["ok"], r)
        self.assertFalse(os.path.exists(f))


if __name__ == "__main__":
    unittest.main()
