import os
import tempfile
import unittest

from llama_xui import autostart


class Autostart(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(autostart.is_enabled("x.App", d))          # off by default
            autostart.set_enabled("x.App", d, True)
            p = os.path.join(d, "autostart", "x.App.desktop")
            self.assertTrue(os.path.isfile(p))
            self.assertTrue(autostart.is_enabled("x.App", d))
            text = open(p).read()
            self.assertIn("Exec=/usr/bin/llama-xui --hidden", text)
            self.assertIn("Type=Application", text)
            autostart.set_enabled("x.App", d, False)
            self.assertFalse(os.path.exists(p))
            autostart.set_enabled("x.App", d, False)                    # removing twice is fine


if __name__ == "__main__":
    unittest.main()
