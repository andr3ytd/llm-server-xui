"""Screenshots of every page from WebKitGTK, the engine the app really uses (Chromium renders form controls differently).

    make shots                      # -> build/shots/<theme>-<view>.png
    make shots ARGS="--width 760"

Opens a window that closes itself. Reads your settings, models and journal, but works on a temp copy of the settings, and
systemctl, pkexec and service control are faked: it cannot start, stop or restart llama-server.
"""
import argparse
import ctypes
import os
import sys
import tempfile
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, Gtk, WebKit2  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from llama_xui import backend, paths, setup, svc  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--width", type=int, default=1180)
ap.add_argument("--height", type=int, default=900)
ap.add_argument("--out", default=os.path.join(ROOT, "build", "shots"))
a = ap.parse_args()
os.makedirs(a.out, exist_ok=True)

tmp = tempfile.TemporaryDirectory()
P = paths.Paths(tmp.name + "/c", tmp.name + "/s")
real = paths.resolve()
paths.migrate(P, ROOT)
if os.path.exists(real.config_json):
    paths._copy_missing(real.config_dir, P.config_dir, paths.CONFIG_FILES)
paths.ensure_defaults(P)
backend.init(P)
unit = {"LoadState": "loaded", "ActiveState": "active", "SubState": "running", "ExecStart": "/usr/bin/llama-xui service-run"}
svc.show = lambda *_a, **_k: dict(unit)
svc.control = lambda *_a, **_k: {"ok": True, "message": "faked"}
setup.gui_apply = lambda *_a, **_k: {"ok": False, "message": "Setup was cancelled. Nothing was changed."}
srv = backend.make_server(0)
threading.Thread(target=srv.serve_forever, daemon=True).start()

# python3-gi-cairo is not a dependency, so take the snapshot through the C API.
wk, cairo = ctypes.CDLL("libwebkit2gtk-4.1.so.0"), ctypes.CDLL("libcairo.so.2")
CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
wk.webkit_web_view_get_snapshot.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, CB, ctypes.c_void_p]
wk.webkit_web_view_get_snapshot_finish.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
wk.webkit_web_view_get_snapshot_finish.restype = ctypes.c_void_p
cairo.cairo_surface_write_to_png.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
cairo.cairo_surface_destroy.argtypes = [ctypes.c_void_p]

win = Gtk.Window(title="Llama Server screenshots (closes itself)")
win.set_default_size(a.width, a.height)
view = WebKit2.WebView()
win.add(view)
win.show_all()

PAGE = "go('%s');"
STEPS = []
for theme in ("light", "dark"):
    t = "document.documentElement.dataset.theme='%s';" % theme
    STEPS += [(theme + "-activity", t + PAGE % "activity" + "$('jr').open=false"), (theme + "-activity-end", "$('jr').open=true; setTimeout(() => scrollTo(0,1e6), 700)"),
              (theme + "-models", PAGE % "models"), (theme + "-configure", "document.querySelector('[data-cfg]').click()"),
              (theme + "-find", "$('cfgDlg').close();" + PAGE % "find"), (theme + "-settings", "paintTheme();" + PAGE % "settings"),
              (theme + "-settings-end", "document.querySelectorAll('#t-settings details').forEach(d => d.open = true); scrollTo(0,1e6)")]
STEPS += [("light-setup", "document.documentElement.dataset.theme='light'; gsUpdate=()=>{}; gsShow('setup','llama-server')")]
STEPS += [("light-setup-update", ""), ("light-update", "gsShow(null); go('activity')")]
STEPS += [("light-idle", "")]
STEPS += [("light-dialog", "$('ldOld').textContent='Model A'; $('ldNew').textContent='Model B'; $('loadDlg').showModal()")]
keep = []
unit_idle, real_status = [False], backend.get_status
backend.get_status = lambda: {**real_status(), **({"state": "idle"} if unit_idle[0] else {})}


def shoot(name):
    def done(_o, res, _d):
        s = wk.webkit_web_view_get_snapshot_finish(hash(view), res, None)
        if s:
            cairo.cairo_surface_write_to_png(s, os.path.join(a.out, name + ".png").encode())
            cairo.cairo_surface_destroy(s)
        print(("ok   " if s else "FAIL ") + name, flush=True)
        GLib.idle_add(step)
    keep.append(CB(done))
    wk.webkit_web_view_get_snapshot(hash(view), 0, 0, None, keep[-1], None)  # visible region
    return False


def step():
    if not STEPS:
        Gtk.main_quit()
        return False
    name, js = STEPS.pop(0)
    unit_idle[0] = "idle" in name
    backend.update_available = lambda *_a, **_k: "9.9.0" if "update" in name else None
    view.run_javascript(js + ";0", None, None)
    GLib.timeout_add(3000 if "update" in name or "idle" in name else 1500, shoot, name)  # the page polls every 2 s
    return False


view.load_uri("http://127.0.0.1:%d/" % srv.server_address[1])
GLib.timeout_add(3000, step)
GLib.timeout_add_seconds(90, Gtk.main_quit)
Gtk.main()
sys.stdout.flush()
tmp.cleanup()
os._exit(0)  # skip interpreter teardown: it once crashed freeing WebKit objects after every shot was saved
