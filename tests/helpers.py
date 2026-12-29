import json
import os
import stat
import tempfile
import unittest

from llama_xui import backend, paths as paths_mod, svc

LC = {
    "binary": ["/opt/llama/bin", "server"],
    "default_hf": "org/repo:Q4",
    "defaults": {"device": "ROCm0", "ngl": 97, "ctx": 8192, "fa": "on", "ctk": "q8_0", "ctv": "q8_0", "batch": 2048,
                 "ubatch": 512, "parallel": 1, "cache_reuse": 256, "host": "0.0.0.0", "port": 8080, "extra": ""},
    "models": {},
}


class TmpCase(unittest.TestCase):
    """A temp config/state dir pair, with the backend bound to it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.paths = paths_mod.Paths(os.path.join(self.root, "config"), os.path.join(self.root, "state"))
        self.paths.makedirs()
        self.models = os.path.join(self.root, "models")
        os.makedirs(self.models)
        self.write_json(self.paths.config_json, {"service": "llama-server", "model_dirs": [self.models], "download_dir": self.models})
        self.write_json(self.paths.launch_config, LC)
        backend.init(self.paths, gui_port=8999)
        self.addCleanup(backend.init, paths_mod.Paths("/nonexistent/c", "/nonexistent/s"))

    @staticmethod
    def write_json(path, data):
        with open(path, "w") as f:
            json.dump(data, f)

    def touch(self, path, text=""):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    def make_model(self, rel="org/m/model-Q4.gguf"):
        return self.touch(os.path.join(self.models, rel), "GGUF")


def fake_exe(directory, name, body):
    p = os.path.join(directory, name)
    with open(p, "w") as f:
        f.write("#!/bin/sh\n" + body)
    os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)
    return p
