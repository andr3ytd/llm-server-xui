"""Screenshots of every page from WebKitGTK, the engine the app really uses (Chromium renders form controls differently).

    make shots                      # -> build/shots/<theme>-<view>.png
    make shots ARGS="--width 760"

Opens a window that closes itself. Reads your settings, models and journal, but works on a temp copy of the settings, and
systemctl, pkexec and service control are faked: it cannot start, stop or restart llama-server.
"""
import argparse
import ctypes
import json
import os
import re
import sys
import tempfile
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, Gtk, WebKit2  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from llama_xui import backend, network, paths, setup, svc, trouble, updater  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--width", type=int, default=1180)
ap.add_argument("--height", type=int, default=900)
ap.add_argument("--out", default=os.path.join(ROOT, "build", "shots"))
ap.add_argument("--only", default="", metavar="REGEX", help="run only the steps whose name matches; for groups that set up their own page, such as release")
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
STEPS += [("light-setup", "document.documentElement.dataset.theme='light'; gsUpdate=()=>{}; gsShow('setup')")]
STEPS += [("light-setup-update", ""), ("light-update", "gsShow(null); go('activity')")]
STEPS += [("light-idle", "")]
STEPS += [("light-dialog", "$('ldOld').textContent='Model A'; $('ldNew').textContent='Model B'; $('loadDlg').showModal()")]
NOTES = """### Added

- Search now remembers your **last query**, and long lines in the notes
  wrap like this one.
- `--flash-attn` can be set per model.

### Fixed

- <b>Markup</b> in notes is shown as text."""
updater.supported = lambda *_a: True
updater._open = None   # never touch the network from here
updater._S.update(latest={"version": "9.9.0", "url": "x"}, checked=1, changes=[
    {"version": "9.9.0", "date": "2027-02-01", "notes": NOTES}, {"version": "9.8.0", "date": "2027-01-15", "notes": "Small fixes."}])
updater.start = lambda *_a: (updater._S.update(state="error", message="Update cancelled. Nothing was changed."), {"ok": True, "message": ""})[1]
STEPS += [("light-release", "$('loadDlg').close(); document.documentElement.dataset.theme='light'; go('settings')"), ("light-release-notes", "relOpen()"),
          ("light-release-cancelled", "$('relGo').click()"),
          ("dark-release-notes", "document.documentElement.dataset.theme='dark'"),
          ("dark-release-manual", "")]
# the Network page, with sample addresses; one step per state worth looking at
network.interfaces = lambda *_a: [{"dev": "eth0", "ip": "192.168.1.20", "subnet": "192.168.1.0/24", "public": False}]
network.local_name = lambda *_a: "my-pc.local"
FW = {"tool": "ufw", "state": "unknown", "ours": False}
network.firewall = lambda *_a: dict(FW)
NETRUN = []


def net_state(name):
    """Settings and the running command for this step."""
    c = backend.load_lc()
    c["defaults"].update(host="127.0.0.1" if name.endswith("-off") else "0.0.0.0", port=8080, extra="")
    backend.save_lc(c)
    backend.CFG[network.KEY] = not name.endswith("-nokey")
    network.ensure_key(P.api_key)
    FW.update(state="open", ours=True) if name.endswith("-ready") else FW.update(state="unknown", ours=False)
    backend._FW.clear()
    NETRUN[:] = ["llama-server", "--host", "127.0.0.1" if name.endswith("-pending") or name.endswith("-off") else "0.0.0.0", "--port", "8080"]
    if name.endswith("-ready"):
        NETRUN[:] += ["--api-key-file", P.api_key]


if a.only.startswith("net"):
    unit["MainPID"] = "4242"
    backend.cmdline = lambda _pid: list(NETRUN)
    for theme in ("light", "dark"):
        STEPS += [("net-%s-%s" % (theme, s), "ntModel='gemma-3-4b-it-Q4_K_M'; document.documentElement.dataset.theme='%s'; go('network')" % theme)
                  for s in ("off", "pending", "ready", "nokey")]
if a.only.startswith("trouble"):
    vram = trouble.explain({"count": 10, "stopped": True}, False, {"why": "vram"}, 8080, None, lambda: [("Game.exe", 11 << 30), ("blender", 1 << 30)])
    port = trouble.explain({"count": 4, "stopped": False}, False, {"why": "port"}, 8080, lambda _p: "steamwebhelper")
    for theme, t in (("light", vram), ("dark", port)):
        STEPS += [("trouble-" + theme, "document.documentElement.dataset.theme='%s'; go('activity'); window._pt ??= paintTrouble; paintTrouble = () => _pt(%s); refresh()" % (theme, json.dumps(t)))]
if a.only == "readme":   # docs/screenshot.webp: sample data only, nothing from this computer
    import datetime
    STEPS = [("readme", "document.documentElement.dataset.theme='light'; go('activity')")]
    demo = "/home/you/llama-models/gemma-3-4b-it-Q4_K_M.gguf"

    def ts(minutes):
        return (datetime.datetime.now().astimezone() - datetime.timedelta(minutes=minutes)).isoformat(timespec="seconds")
    reqs = [{"ts": ts(m), "prompt_tokens": p, "prompt_tps": ps, "gen_tokens": g, "gen_tps": gs, "total_tokens": p + g} for m, p, ps, g, gs in (
        (52, 412, 1480.0, 236, 88.4), (47, 1268, 1615.0, 402, 86.9), (41, 96, 1120.0, 148, 90.2), (33, 2210, 1690.0, 517, 84.1),
        (26, 318, 1395.0, 274, 88.8), (18, 1744, 1660.0, 365, 85.7), (9, 640, 1540.0, 191, 87.9), (3, 2875, 1705.0, 612, 83.6))]
    status = {"service": {"name": "llama-server", "active": "active", "setup": "done", "uptime": 11520, "pid": 4242, "wrapper": True}, "state": "running",
              "props": {"model_alias": "gemma-3-4b-it-Q4_K_M", "model_ftype": "Q4_K - Medium", "modalities": {"vision": True}, "model_path": demo},
              "slots": [{"is_processing": False, "n_ctx": 32768}], "requests": reqs, "selected": {"kind": "file", "value": demo},
              "memory": {"total": 128 << 30, "used": 61 << 30, "process": 2 << 30, "gpu": 52 << 30},
              "gpus": [{"card": "card1", "vram_total": 16 << 30, "vram_used": int(5.2 * (1 << 30)), "gtt_used": 0, "busy": 12, "temp": 46.0,
                        "power": 38.0, "power_cap": 220.0, "sclk": 940.0}],
              "endpoints": {"chat": "http://127.0.0.1:8080/", "local": "http://127.0.0.1:8080/v1", "lan": None, "model": "gemma-3-4b-it-Q4_K_M", "api_key": False},
              "dev": False, "version": backend.__version__, "update": None, "release": None}
    backend.get_status = lambda: status
    backend.get_models = lambda: {"groups": [{"files": [{"path": demo, "name": os.path.basename(demo), "size": 2489757856, "mmproj": False}]}], "loaded_path": demo}
    backend.get_events = lambda: {"events": [], "total": 0, "days": 7}
    backend.journal_lines = lambda n: []
if a.only.startswith("fresh"):   # a computer with neither a service nor llama-server
    unit = {"LoadState": "not-found", "ActiveState": "inactive"}
    setup.find_binary = lambda *_a, **_k: None
    STEPS = [("fresh-setup", "document.documentElement.dataset.theme='light'"), ("fresh-setup-dark", "document.documentElement.dataset.theme='dark'; document.querySelector('#gsSetup details').open = true"),
             ("fresh-later", "$('gsAnyway').click()"), ("fresh-start", "bStart.click()"),
             ("fresh-progress", "$('gsGo').click()")]
    setup.provide_binary = lambda _p, _s, progress: (progress(42), time.sleep(60))
if a.only.startswith("chat"):   # the chat button next to the status, with its tip
    chat_status = backend.get_status
    backend.get_status = lambda: (lambda s: {**s, "state": "running", "endpoints": {**s["endpoints"], "chat": "http://127.0.0.1:8080/", "api_key": True}})(chat_status())
    STEPS = [("chat-" + t, "document.documentElement.dataset.theme='%s'; go('activity'); setTimeout(() => { $('bChat').focus() }, 900)" % t) for t in ("light", "dark")]
if a.only.startswith("downloads"):   # unfinished downloads, one of each kind
    def dl(i, name, total, done, state, **more):
        return {"id": i, "repo": "example-org/" + name.split("-Q")[0] + "-GGUF", "name": name, "total": int(total * (1 << 30)), "done": int(done * (1 << 30)),
                "speed": 0, "state": state, "error": "", "checking": False, "blocked": "", **more}
    backend.dl_list = lambda: [
        dl(1, "old-model-7b-Q4_K_M.gguf", 4.1, 0, "paused", blocked="It is in /mnt/old/models, which is no longer one of your model folders."),
        dl(2, "coder-14b-Q5_K_M.gguf", 9.8, 6.4, "error", error="The connection ended early."),
        dl(3, "big-model-120b-Q4_K_M (3 parts)", 62.5, 21.3, "paused"), dl(4, "gemma-3-4b-it-Q4_K_M.gguf", 2.32, 1.1, "paused"),
        dl(5, "small-1b-Q8_0.gguf", 1.2, .5, "running", speed=48 << 20),
        dl(6, "pausing-8b-Q4_K_M.gguf", 5.6, 2.1, "running", pausing=True)]
    STEPS = [("downloads-" + t, "document.documentElement.dataset.theme='%s'; go('find')" % t) for t in ("light", "dark")]
STEPS = [s for s in STEPS if re.search(a.only, s[0])]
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
    if name.startswith("net-"):
        net_state(name)
    if name == "dark-release-manual":   # a copy from pacman: the app announces, the user updates
        updater._S.update(state="idle", latest={"version": "9.9.0"})
        updater._how = lambda: updater.HOW["arch"]
        js = "relOpen()"
    updater.available = lambda: "9.9.0" if "release" in name else None
    backend.update_available = lambda *_a, **_k: "9.9.0" if "update" in name else None
    view.run_javascript(js + ";0", None, None)
    GLib.timeout_add(3000 if "update" in name or name in ("light-release", "readme") or "idle" in name else 1500, shoot, name)  # the page polls every 2 s
    return False


view.load_uri("http://127.0.0.1:%d/" % srv.server_address[1])
GLib.timeout_add(3000, step)
GLib.timeout_add_seconds(90, Gtk.main_quit)
Gtk.main()
sys.stdout.flush()
tmp.cleanup()
os._exit(0)  # skip interpreter teardown: it once crashed freeing WebKit objects after every shot was saved
