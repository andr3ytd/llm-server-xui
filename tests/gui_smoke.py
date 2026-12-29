"""Manual GUI smoke test (needs a display; not part of `make test`).

Runs the real App with a FAKE tray indicator, so the hide-to-tray / reopen / quit logic and the web view policies
can be exercised on a machine that has no AyatanaAppIndicator typelib. It never starts or stops llama-server.

    make smoke

Do not wrap it in dbus-run-session on a desktop, as CI does in its containers: see private_bus_on_desktop().
"""
import json
import os
import sys


def private_bus_on_desktop():
    """A private session bus starts a second accessibility service, which wants the socket that the desktop's own one uses.
    It can abort, which Ubuntu reports as an internal error, and the test can crash with it."""
    run, bus = os.environ.get("XDG_RUNTIME_DIR", ""), os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    return bool(run and bus) and run not in bus and os.path.exists(os.path.join(run, "at-spi", "bus"))


if private_bus_on_desktop():
    sys.exit("Do not run this under dbus-run-session on a desktop. Use: make smoke")

from llama_xui import app as A, backend  # noqa: E402  (selects GTK 3 before anything imports Gtk)
from gi.repository import GLib, Gtk  # noqa: E402


class FakeIndicator:
    class IndicatorCategory:
        APPLICATION_STATUS = 0

    class IndicatorStatus:
        ACTIVE = 1
        PASSIVE = 0

    @classmethod
    def new(cls, *a):
        return cls()

    def __getattr__(self, name):  # set_menu, set_title, set_icon_theme_path, ...
        return lambda *a, **k: None


class FakeLib:
    Indicator = FakeIndicator
    IndicatorCategory = FakeIndicator.IndicatorCategory
    IndicatorStatus = FakeIndicator.IndicatorStatus


from llama_xui import svc  # noqa: E402
stop_calls = []
svc.stop_for_quit = lambda *a, **k: (stop_calls.append(a), {'result': os.environ.get('SMOKE_STOP', 'stopped'), 'message': 'stub'})[1]  # never the real service
# a stopped server that is set up, whatever the real one on this computer is doing
svc.show = lambda *a, **k: {"LoadState": "loaded", "ActiveState": "inactive", "MainPID": "0", "ExecStart": "llama-xui service-run"}
A.AppIndicator = FakeLib
A.tray_watcher_present = lambda: True
opened = []
A.open_external = lambda uri: opened.append(uri)

results = []


def check(name, ok, extra=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (" " + str(extra) if extra else ""), flush=True)


control_calls = []
backend.control = lambda action, model=None, runner=None: (control_calls.append((action, model)), {"ok": True, "message": ""})[1]
cfg_dir = os.environ["LLAMA_XUI_CONFIG_DIR"]   # required: this test writes settings
MODEL = os.path.join(cfg_dir, "models", "org", "repo", "Test-Q4_0.gguf")
os.makedirs(os.path.dirname(MODEL), exist_ok=True)
open(MODEL, "w").close()
with open(os.path.join(cfg_dir, "config.json"), "w") as f:
    json.dump({"model_dirs": [os.path.join(cfg_dir, "models")]}, f)

app = A.App()
steps = []


def js(code, cb):
    app.webview.run_javascript("JSON.stringify(%s)" % code, None, lambda v, r: cb(json.loads(v.run_javascript_finish(r).get_js_value().to_string())))


def step(delay, fn):
    steps.append((delay, fn))


def run_steps():
    if not steps:
        return False
    d, fn = steps.pop(0)
    GLib.timeout_add(d, lambda: (fn(), run_steps(), False)[2])
    return False


def s_loaded():
    js("[document.title, document.hidden, location.href]", lambda v: check("page loaded in webview", "llama" in v[0].lower() or v[2].startswith("http://127.0.0.1"), v))


def s_tabs():
    js("(document.querySelector('#nav [data-t=settings]').focus(), document.activeElement.click(), [document.activeElement.dataset.t, document.querySelectorAll('section:not(.hide)').length, document.querySelector('section:not(.hide)').id, document.querySelector('#nav [aria-current]').dataset.t])",
       lambda v: check("sidebar is focusable and switches pages", v == ["settings", 1, "t-settings", "settings"], v))


def s_settings():
    js("(swLoad.click(), document.querySelector('#theme [data-v=dark]').click(), [swLoad.checked, swLogin.disabled, dfForm.children.length > 5, document.documentElement.dataset.theme])",
       lambda v: check("settings page works", v == [True, True, True, "dark"], v))


def s_settings_check():
    check("startup setting is saved", json.load(open(app.paths.config_json)).get("load_on_start") is True)
    js("(document.querySelector('#theme [data-v=\"\"]').click(), [localStorage.getItem('xui-theme'), document.documentElement.dataset.theme || ''])", lambda v: check("theme System clears the choice", v == [None, ""], v))


def saved():
    return json.load(open(app.paths.launch_config))["models"]


def s_configure():
    app.webview.run_javascript("gsShow(null); go('models'); setTimeout(() => document.querySelector('[data-cfg]').click(), 500)", None, None)


def s_configure_edit():
    js("(document.querySelector('#cfForm [data-k=ctx]').value='4096', cfForm.dispatchEvent(new Event('input')), [cfgDlg.open, cfTitle.textContent, cfSave.disabled, cfReset.disabled])",
       lambda v: check("Configure opens for the model and notices edits", v == [True, "Test-Q4_0.gguf", False, False], v))


def s_configure_save():
    js("[cfCmd.textContent.includes('-c 4096'), cfSave.click()][0]", lambda v: check("resulting command follows the edit", v is True, v))


def s_configure_saved():
    check("model settings are saved", saved() == {MODEL: {"ctx": 4096}}, saved())
    js("[cfgDlg.open, modelGroups.textContent.includes('Customised')]", lambda v: check("dialog closes and the model is tagged", v == [False, True], v))


def s_folder_tips():
    def checked(v):
        check("folder heading tooltips open below the buttons", v == [["Copy path", True], ["Open in Files", True]], v)
        app.webview.run_javascript("document.querySelector('[data-cfg]').click()", None, None)
    js("[...document.querySelectorAll('.grp h2 .ib')].map(b => { const s = getComputedStyle(b, '::after'); return [b.dataset.tip, parseFloat(s.top) >= b.getBoundingClientRect().height]; })", checked)


def s_configure_reset():
    app.webview.run_javascript("cfReset.click(); cfSaveLoad.click()", None, None)


def s_configure_reset_check():
    check("reset, then Save and load", saved() == {} and [c[1] for c in control_calls] == [MODEL], (saved(), control_calls))
    app.webview.run_javascript("go('settings')", None, None)


def s_network():
    app.webview.run_javascript("gsShow(null); go('network'); setTimeout(() => swShare.click(), 600)", None, None)


def s_network_on():
    host = json.load(open(app.paths.launch_config))["defaults"]["host"]
    js("(keyShow.click(), [swShare.checked, ntOn.hidden, swKey.checked, keyVal.textContent.length, ntTitle.textContent, ntApi.textContent.includes(keyVal.textContent)])",
       lambda v: check("sharing turns on, with a key", host == "0.0.0.0" and v == [True, False, True, 23, "Ready", True], (host, v[:3], v[4:])))
    app.webview.run_javascript("setTimeout(() => swShare.click(), 100)", None, None)


def s_network_off():
    host = json.load(open(app.paths.launch_config))["defaults"]["host"]
    js("[swShare.checked, ntOn.hidden]", lambda v: check("sharing turns off again", host == "127.0.0.1" and v == [False, True], (host, v)))
    app.webview.run_javascript("go('settings')", None, None)


def s_trouble():
    sent, app.send_notification = [], lambda i, n: sent.append(i)
    t = {"why": "port", "title": "Port 8080 is already in use", "text": "Steam is using it.", "note": "", "stopped": False, "count": 3, "port": 8080}
    for trouble in (t, {**t, "stopped": True}, {**t, "stopped": True}):
        app._apply_status("inactive", trouble=trouble)
    check("one notification when the server gives up", sent == ["trouble"], sent)
    app._apply_status("running")
    del app.send_notification
    js("(paintTrouble(%s), [tr.hidden, trTitle.textContent, trRetry.hidden, trPort.hidden, trCfg.hidden, trStop.hidden, (paintTrouble(null), tr.hidden)])" % json.dumps({**t, "stopped": True}),
       lambda v: check("failure message offers the right ways out", v == [False, t["title"], False, False, True, True, True], v))


def s_storage():
    js("(localStorage.setItem('xui-theme','dark'), localStorage.getItem('xui-theme'))", lambda v: check("localStorage works", v == "dark", v))


def s_external():
    app.webview.run_javascript("window.open('https://example.com/a'); var a=document.createElement('a'); a.href='https://huggingface.co/x'; a.target='_blank'; document.body.append(a); a.click(); location.href='https://example.org/nav'", None, None)


def s_external_check():
    check("external links go to default browser", opened == ["https://example.com/a", "https://huggingface.co/x", "https://example.org/nav"], opened)
    js("location.href", lambda v: check("view stayed on local page", v.startswith("http://127.0.0.1:%d/" % backend.GUI_PORT), v))


def s_chat():
    opened.clear()
    js("(chatUrl = 'http://127.0.0.1:8080/', $('bChat').click(), 1)", lambda v: None)


def s_chat_check():
    check("chat page opens in the default browser", opened == ["http://127.0.0.1:8080/"], opened)


def s_confirm():
    app.webview.run_javascript("window._c = confirm('Delete?')", None, None)

    def answer():
        for w in Gtk.Window.list_toplevels():
            if isinstance(w, Gtk.MessageDialog):
                check("confirm() shows a dialog", True)
                w.response(Gtk.ResponseType.OK)
                return False
        return True
    GLib.timeout_add(200, answer)


def s_confirm_check():
    js("window._c", lambda v: check("confirm() returned true after OK", v is True, v))


def s_hide():
    ok = app._on_delete(app.window, None)
    check("close (X) is intercepted", ok is True)
    check("window hidden to tray", not app.window.get_visible())


def s_hidden_state():
    js("document.hidden", lambda v: check("page sees document.hidden while hidden (polling pauses)", v is True, v))


def s_reopen():
    app.show_window()
    check("reopen shows the window", app.window.get_visible())
    app.raise_window()
    check("tray Open keeps the window visible", app.window.get_visible())


def s_web_crash():
    app.webview.terminate_web_process()


def s_web_crash_check():
    js("[location.href, tab]", lambda v: check("page reloads after its web process dies, on the same page", v[0].startswith("http://127.0.0.1:%d/" % backend.GUI_PORT) and v[1] == "settings", v))


def s_menu():
    items = app.items
    check("tray menu built", all(k in items for k in ("status", "open", "start", "restart", "stop", "login", "quit")))
    check("login checkbox off by default (dev: disabled)", not items["login"].get_active())
    app._apply_status("running")
    check("status line updates", items["status"].get_label() == "Server: running" and not items["start"].get_sensitive())
    app._apply_status("running", "9.9")
    check("tray offers the update", items["update"].get_visible() and "9.9" in items["update"].get_label())
    app._apply_status("running", None, "9.9.1")
    check("tray offers the published release", items["update"].get_visible() and items["update"].get_label() == "Update to 9.9.1…")
    app._apply_status("idle")
    check("update item hidden when current", not items["update"].get_visible())
    check("idle offers to load the model", items["start"].get_sensitive() and items["start"].get_label() == "Load selected model")
    app._apply_status("inactive")
    check("start enabled when stopped", items["start"].get_sensitive() and not items["stop"].get_sensitive())


def s_close_without_tray():
    A.tray_watcher_present = lambda: False
    stop, app.stop_on_quit, app.server_up = app.stop_on_quit, True, True
    seen = []

    def answer():
        for w in Gtk.Window.list_toplevels():
            if isinstance(w, Gtk.MessageDialog):
                seen.append(w.get_property("text"))
                w.response(Gtk.ResponseType.CANCEL)
                return False
        return True
    GLib.timeout_add(200, answer)
    app._on_delete(app.window, None)     # returns once the question is answered
    check("closing without a tray asks about the server, and Cancel stays open",
          seen == ["Keep the model server running?"] and not app.quitting and not app.stopping and not stop_calls, seen)
    app.stop_on_quit = stop
    A.tray_watcher_present = lambda: True


def s_quit():
    items = app.items
    items["quit"].emit("activate")


step(2500, s_loaded)
step(300, s_tabs)
step(700, s_settings)
step(700, s_settings_check)
step(300, s_configure)
step(1200, s_configure_edit)
step(700, s_configure_save)
step(900, s_configure_saved)
step(300, s_folder_tips)
step(700, s_configure_reset)
step(900, s_configure_reset_check)
step(300, s_network)
step(2000, s_network_on)
step(1500, s_network_off)
step(500, s_trouble)
step(500, s_storage)
step(300, s_external)
step(1500, s_external_check)
step(300, s_chat)
step(800, s_chat_check)
step(300, s_confirm)
step(1200, s_confirm_check)
step(300, s_hide)
step(800, s_hidden_state)
step(300, s_reopen)
step(300, s_web_crash)
step(2500, s_web_crash_check)
step(300, s_menu)
step(300, s_close_without_tray)
step(300, s_quit)
GLib.idle_add(run_steps)
rc = app.run([sys.argv[0]])
print("app.run returned", rc, flush=True)
check("app exited via quit", app.quitting)
check("quit: stop called iff enabled (%s)" % app.stop_on_quit, len(stop_calls) == (1 if app.stop_on_quit else 0), stop_calls)
check("quit label", ("stop server" in app.items["quit"].get_label()) == app.stop_on_quit, app.items["quit"].get_label())
print("RESULT %d/%d passed" % (sum(results), len(results)), flush=True)
sys.exit(0 if results and all(results) else 1)
