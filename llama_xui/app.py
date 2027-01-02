"""The Llama Server desktop app: a GTK window around the local web UI, plus a tray icon.

GTK 3 + WebKit2 4.1 + (optional) AyatanaAppIndicator3. The HTTP backend runs in this process on 127.0.0.1.
llama-server is started only by an explicit Start/Restart/Load, or on opening the app when the user turned on
"Load the last model at startup".
"""
import errno
import os
import signal
import subprocess
import sys
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, Gio, GLib, Gtk, WebKit2  # noqa: E402

try:  # the tray is optional: without it the app still works, closing the window just quits
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator  # noqa: E402
except (ValueError, ImportError):
    AppIndicator = None

from . import autostart, backend, paths as paths_mod, setup, svc, updater  # noqa: E402

APP_ID = "dev.llamaxui.LlamaServer"
TITLE = "Llama Server"
NO_LOAD = "LLAMA_XUI_NO_LOAD"
EXTERNAL_SCHEMES = ("http://", "https://", "mailto:")
WATCHER = "org.kde.StatusNotifierWatcher"


def tray_watcher_present():
    """Is something on the session bus hosting status-notifier icons (GNOME: the appindicators extension)?"""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        r = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                          GLib.Variant("(s)", (WATCHER,)), GLib.VariantType("(b)"), Gio.DBusCallFlags.NONE, 1000, None)
        return bool(r.unpack()[0])
    except Exception:
        return False


def log(msg):
    print("llama-xui: " + msg, file=sys.stderr, flush=True)


def open_external(uri):
    if uri and uri.startswith(EXTERNAL_SCHEMES):
        log("opening in default browser: " + uri)
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except Exception as e:
            print("cannot open %s: %s" % (uri, e), file=sys.stderr)


class App(Gtk.Application):
    def __init__(self):
        self.app_id = os.environ.get("LLAMA_XUI_APP_ID", APP_ID)
        self.dev = os.environ.get("LLAMA_XUI_DEV") == "1"
        super().__init__(application_id=self.app_id, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.add_main_option("hidden", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             "Start minimised to the tray (no window)", None)
        self.window = self.webview = self.server = self.indicator = None
        self.booted = False
        self.quitting = False
        self.stopping = False
        self.restart_args = None  # set when quitting only to start the updated app
        self.stop_on_quit = svc.stop_on_quit_enabled(self.dev, os.environ)
        self.no_load = os.environ.pop(NO_LOAD, None) == "1"  # restarted for an update: leave the server as it is
        self.items = {}
        self.status_text = "Server: checking…"

    # ---------- startup ----------
    def do_command_line(self, cl):
        hidden = cl.get_options_dict().contains("hidden")
        if not self.booted:
            self.booted = True
            try:
                ok = self._boot()
            except Exception as e:  # e.g. a hand-edited config.json: say so instead of vanishing
                self._fatal("%s\n\nSettings folder: %s" % (e, self.paths.config_dir))
                self.quit()  # _boot may already hold the app open
                ok = False
            if not ok:
                return 1
            self._show_initial(hidden)
        elif not hidden:
            self.show_window()
        return 0

    def _fatal(self, text):
        print(text, file=sys.stderr)
        d = Gtk.MessageDialog(message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.CLOSE, text=TITLE + " cannot start")
        d.format_secondary_text(text)
        d.run()
        d.destroy()

    def _boot(self):
        self.paths = paths_mod.resolve()
        report = paths_mod.first_run(self.paths, os.environ.get("LLAMA_XUI_SERVICE", "llama-server"))
        if report["copied"] or report["defaults"]:
            print("first run:", report)
        backend.init(self.paths, gui_port=os.environ.get("LLAMA_XUI_PORT"), dev=self.dev)
        port = backend.GUI_PORT
        try:
            self.server = backend.make_server(port)
        except OSError as e:
            why = "is already in use by another program" if e.errno == errno.EADDRINUSE else "cannot be used (%s)" % e.strerror
            self._fatal("Port %d on 127.0.0.1 %s.\n\nIf the old dashboard (xui.py) is still running, close it: killing just the xui.py "
                        "process leaves llama-server running. Otherwise set another gui_port in:\n%s"
                        % (port, why, self.paths.config_json))
            return False
        threading.Thread(target=self.server.serve_forever, daemon=True, name="http").start()
        try:
            backend.remote_sync()
        except Exception as e:  # network access is extra: the app opens without it
            print("network access not started:", e, file=sys.stderr)
        try:
            backend.write_launch()
        except Exception as e:  # e.g. launch-config missing: the page shows the problem; do not block the app
            print("launch.args not written:", e, file=sys.stderr)
        try:
            backend.prepare_startup()
        except Exception as e:  # e.g. a read-only settings folder: startup choice falls back, the app still opens
            print("startup setting not saved:", e, file=sys.stderr)
        if not self.dev:
            backend.LOGIN_HOOK = (self._login_get, self._login_set)
        backend.RESTART_HOOK = lambda: GLib.idle_add(self.request_restart)
        self.base = "http://127.0.0.1:%d/" % port
        if updater.supported():
            threading.Thread(target=updater.watch, args=(backend.check_updates_on,), daemon=True, name="update-check").start()
        self.hold()  # stay alive with the window hidden
        act = Gio.SimpleAction.new("quit", None)
        act.connect("activate", lambda *_: self.request_quit())
        self.add_action(act)
        self.set_accels_for_action("app.quit", ["<Primary>q"])
        self._build_window()
        self._build_tray()
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self._on_signal)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, self._on_signal)
        GLib.timeout_add_seconds(5, self._tick)
        self._tick()
        if not self.dev and not self.no_load:
            threading.Thread(target=self._load_at_open, daemon=True).start()
        return True

    def _load_at_open(self):
        res = backend.load_at_open()
        if res and not res["ok"]:
            GLib.idle_add(lambda: (self._error("The last model could not be loaded: " + res["message"]), False)[1])

    def _show_initial(self, hidden):
        if not hidden:
            self.show_window()
        elif self.indicator is None:
            self.show_window()  # no tray library: never leave the app invisible
        elif not tray_watcher_present():
            # at login the shell may not host tray icons yet: wait a little, then show the window instead
            self._waited = 0

            def poll():
                self._waited += 1
                if tray_watcher_present():
                    return False
                if self._waited >= 15:
                    self.show_window()
                    return False
                return True
            GLib.timeout_add_seconds(1, poll)

    # ---------- window ----------
    def _build_window(self):
        GLib.set_prgname(self.app_id)
        GLib.set_application_name(TITLE)
        Gdk.set_program_class(self.app_id)
        w = Gtk.ApplicationWindow(application=self, title=TITLE + (" (dev)" if self.dev else ""))
        w.set_default_size(1280, 860)
        theme = Gtk.IconTheme.get_default()
        if theme.has_icon(self.app_id):
            w.set_icon_name(self.app_id)
        else:
            try:
                w.set_icon_from_file(os.path.join(backend.STATIC, "favicon.svg"))
            except Exception:
                pass
        w.connect("delete-event", self._on_delete)
        self.window = w

        wd = self.paths.webkit_dir  # persistent localStorage (theme) lives in the state dir, per app copy
        os.makedirs(wd, mode=0o700, exist_ok=True)
        mgr = WebKit2.WebsiteDataManager(base_data_directory=os.path.join(wd, "data"), base_cache_directory=os.path.join(wd, "cache"))
        ctx = WebKit2.WebContext.new_with_website_data_manager(mgr)
        wv = WebKit2.WebView.new_with_context(ctx)
        s = wv.get_settings()
        s.set_property("javascript-can-access-clipboard", True)   # copy buttons' execCommand fallback
        s.set_property("enable-developer-extras", self.dev)
        s.set_property("enable-back-forward-navigation-gestures", False)
        wv.connect("decide-policy", self._on_policy)
        wv.connect("create", self._on_create)
        wv.connect("script-dialog", self._on_script_dialog)
        wv.connect("web-process-terminated", self._on_web_crash)
        wv.connect("permission-request", lambda v, r: (r.deny(), True)[1])
        w.add(wv)
        wv.load_uri(self.base)
        self.webview = wv
        wv.show()

    def show_window(self):
        if self.window:
            self.window.show_all()
            self.window.present()
            log("window shown")

    def raise_window(self):
        """Open from the tray. GNOME on Wayland will not raise or un-minimise a window for an app without an
        activation token (it only says "is ready"), but it does show a newly mapped one: so map it again."""
        if self.window and self.window.get_visible() and not self.window.is_active():
            self.window.hide()
        self.show_window()

    def _on_web_crash(self, wv, reason):
        log("web process ended (%s), reloading the page" % reason.value_nick)
        now = time.monotonic()
        if now - self._last_crash > 10:  # do not loop if it dies at once
            wv.load_uri(self.base)
        self._last_crash = now

    _last_crash = -60

    def _tray_live(self):
        return self.indicator is not None and tray_watcher_present()

    def _on_delete(self, win, ev):
        if self.quitting:
            return False
        if self._tray_live():
            win.hide()  # keep running: downloads and the backend continue
            log("window hidden to tray")
        else:
            self.request_quit(closing=True)
        return True

    # ---------- web view policy ----------
    def _is_local(self, uri):
        return bool(uri) and (uri == self.base.rstrip("/") or uri.startswith(self.base) or uri.startswith("about:blank"))

    def _on_policy(self, wv, decision, dtype):
        if dtype in (WebKit2.PolicyDecisionType.NAVIGATION_ACTION, WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION):
            uri = decision.get_navigation_action().get_request().get_uri()
            if not self._is_local(uri):
                open_external(uri)
                decision.ignore()
                return True
            if dtype == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
                decision.ignore()
                wv.load_uri(uri)
                return True
        return False

    def _on_create(self, wv, nav):
        uri = nav.get_request().get_uri()
        if self._is_local(uri):
            wv.load_uri(uri)
        else:
            open_external(uri)
        return None

    def _on_script_dialog(self, wv, dlg):
        t = dlg.get_dialog_type()
        D = WebKit2.ScriptDialogType
        parent = self.window
        if t == D.ALERT:
            m = Gtk.MessageDialog(transient_for=parent, modal=True, message_type=Gtk.MessageType.INFO,
                                  buttons=Gtk.ButtonsType.OK, text=dlg.get_message())
            m.run(); m.destroy()
        elif t == D.CONFIRM:
            m = Gtk.MessageDialog(transient_for=parent, modal=True, message_type=Gtk.MessageType.QUESTION,
                                  buttons=Gtk.ButtonsType.OK_CANCEL, text=dlg.get_message())
            dlg.confirm_set_confirmed(m.run() == Gtk.ResponseType.OK)
            m.destroy()
        elif t == D.PROMPT:
            m = Gtk.MessageDialog(transient_for=parent, modal=True, message_type=Gtk.MessageType.QUESTION,
                                  buttons=Gtk.ButtonsType.OK_CANCEL, text=dlg.get_message())
            e = Gtk.Entry(text=dlg.prompt_get_default_text() or "", activates_default=True)
            m.get_content_area().add(e); e.show()
            dlg.prompt_set_text(e.get_text() if m.run() == Gtk.ResponseType.OK else None)
            m.destroy()
        else:
            return False
        return True

    # ---------- tray ----------
    def _build_tray(self):
        if AppIndicator is None:
            print("tray disabled: the AyatanaAppIndicator3 library is not installed", file=sys.stderr)
            return
        icon = self.app_id
        theme_dir = None
        if not Gtk.IconTheme.get_default().has_icon(icon):  # development copy: no installed icon, ship one beside the state
            theme_dir = os.path.join(self.paths.state_dir, "icons")
            os.makedirs(theme_dir, exist_ok=True)
            import shutil
            shutil.copyfile(os.path.join(backend.STATIC, "favicon.svg"), os.path.join(theme_dir, icon + ".svg"))
        ind = AppIndicator.Indicator.new(self.app_id, icon, AppIndicator.IndicatorCategory.APPLICATION_STATUS)
        if theme_dir:
            ind.set_icon_theme_path(theme_dir)
        ind.set_title(TITLE)
        menu = self.menu = Gtk.Menu()

        def add(key, label, cb=None, check=False):
            it = Gtk.CheckMenuItem.new_with_label(label) if check else Gtk.MenuItem.new_with_label(label)
            if cb:
                it.connect("toggled" if check else "activate", cb)
            menu.append(it)
            self.items[key] = it
            return it
        add("status", self.status_text).set_sensitive(False)
        menu.append(Gtk.SeparatorMenuItem())
        add("open", "Open", lambda _i: self.raise_window())
        add("update", "Restart to update", lambda _i: self._on_update_item())
        menu.append(Gtk.SeparatorMenuItem())
        add("start", "Start server", lambda _i: self._ctl("start"))
        add("restart", "Restart server", lambda _i: self._ctl("restart"))
        add("stop", "Stop server", lambda _i: self._ctl("stop"))
        menu.append(Gtk.SeparatorMenuItem())
        add("login", "Start at login", self._on_login_toggled, check=True)
        if self.dev:
            self.items["login"].set_sensitive(False)
            self.items["login"].set_label("Start at login (not in dev copy)")
        else:
            self._sync_login()
        menu.append(Gtk.SeparatorMenuItem())
        add("quit", "Quit and stop server" if self.stop_on_quit else "Quit (server keeps running)", lambda _i: self.request_quit())
        menu.show_all()
        self.items["update"].hide()
        ind.set_menu(menu)
        ind.set_secondary_activate_target(self.items["open"])
        ind.set_status(AppIndicator.IndicatorStatus.ACTIVE)
        self.indicator = ind

    def _on_update_item(self):
        """Already installed: restart into it. Only published: show the notes, where the user can install it."""
        if self._release:
            self.raise_window()
            self.webview.run_javascript("relOpen()", None, None)
        else:
            self.request_restart()

    _release = _notified = None
    _told = False       # the user knows that the server gave up
    server_up = False

    def _login_get(self):
        return autostart.is_enabled(self.app_id, GLib.get_user_config_dir())

    def _login_set(self, on):
        """From the Settings page (HTTP thread)."""
        autostart.set_enabled(self.app_id, GLib.get_user_config_dir(), on)
        GLib.idle_add(self._sync_login)

    def _sync_login(self):
        if "login" in self.items:
            self._login_guard = True
            self.items["login"].set_active(self._login_get())
            self._login_guard = False
        return False

    def _on_login_toggled(self, item):
        if getattr(self, "_login_guard", False):
            return
        try:
            autostart.set_enabled(self.app_id, GLib.get_user_config_dir(), item.get_active())
        except OSError as e:
            self._error("Cannot change the autostart entry: %s" % e)

    def _tick(self):
        """Refresh the tray status line off the main loop (systemctl and HTTP can block)."""
        if self.quitting or self._probing:
            return not self.quitting
        self._probing = True

        def work():
            try:
                si = backend.service_info()
                state = si["active"]
                if state == "active":
                    argv = backend.cmdline(si["pid"])
                    code, _ = backend.http_json("/health", port=backend.running_port(argv))
                    state = "loading" if code != 200 else "idle" if backend.is_idle(argv) else "running"
                trouble = backend.get_trouble(state)
            except Exception:
                state, trouble = "unknown", None
            GLib.idle_add(self._apply_status, state, backend.update_available(), updater.available(), trouble)
        threading.Thread(target=work, daemon=True).start()
        return True

    _probing = False

    def _apply_status(self, state, update=None, release=None, trouble=None):
        self._probing = False
        gave_up = bool(trouble and trouble["stopped"])
        if gave_up and not self._told:      # also with the window open: a full-screen game hides it
            n = Gio.Notification.new("Model server stopped: " + trouble["title"])
            n.set_body(trouble["text"])
            n.set_priority(Gio.NotificationPriority.HIGH)
            self.send_notification("trouble", n)
        elif self._told and not gave_up:
            self.withdraw_notification("trouble")
        self._told = gave_up
        self.server_up = state in ("running", "idle", "loading", "activating")
        self._release = release = None if update else release
        if release and release != self._notified:
            self._notified = release
            if not (self.window and self.window.is_active()):
                n = Gio.Notification.new(TITLE)
                n.set_body("Version %s is available. Open the app to see what changed." % release)
                self.send_notification("release", n)
        text = {"running": "Server: running", "idle": "Server: running, no model loaded", "loading": "Server: loading…",
                "inactive": "Server: stopped", "failed": "Server: failed", "activating": "Server: starting…",
                "deactivating": "Server: stopping…"}.get(state, "Server: " + state)
        self.status_text = text
        if self.items:
            self.items["status"].set_label(text)
            self.items["update"].set_label("Update to %s…" % release if release else "Restart to update to %s" % update if update else "Restart to update")
            self.items["update"].set_visible(bool(update or release))
            up = state in ("running", "idle", "loading", "activating")
            self.items["start"].set_label("Load selected model" if state == "idle" else "Start server")
            self.items["start"].set_sensitive(not up or state == "idle")  # idle: control() turns start into a restart
            self.items["restart"].set_sensitive(up or state == "failed")
            self.items["stop"].set_sensitive(up)
        return False

    def _ctl(self, action):
        def work():
            res = backend.control(action)
            GLib.idle_add(self._ctl_done, action, res)
        if action == "stop" and not self._confirm("Stop llama-server?", "Anything using it will lose its connection."):
            return
        threading.Thread(target=work, daemon=True).start()

    def _ctl_done(self, action, res):
        if res["ok"]:
            n = Gio.Notification.new(TITLE)
            n.set_body("Server %s requested." % action)
            self.send_notification("ctl", n)
        elif res.get("setup") and self.window and self.webview:
            self.raise_window()
            self.webview.run_javascript("gsOpen()", None, None)
        else:
            self._error(res["message"])
        self._tick()
        return False

    # ---------- dialogs ----------
    def _confirm(self, text, secondary):
        parent = self.window if self.window and self.window.get_visible() else None
        d = Gtk.MessageDialog(transient_for=parent, modal=True, message_type=Gtk.MessageType.QUESTION,
                              buttons=Gtk.ButtonsType.OK_CANCEL, text=text)
        d.format_secondary_text(secondary)
        ok = d.run() == Gtk.ResponseType.OK
        d.destroy()
        return ok

    def _error(self, msg):
        parent = self.window if self.window and self.window.get_visible() else None
        d = Gtk.MessageDialog(transient_for=parent, modal=True, message_type=Gtk.MessageType.ERROR,
                              buttons=Gtk.ButtonsType.CLOSE, text="Llama Server")
        d.format_secondary_text(msg)
        d.run()
        d.destroy()

    # ---------- quit ----------
    def request_quit(self, closing=False):
        """Explicit quit (tray, Ctrl+Q): stop the server first when enabled. Closing the window where there is no tray
        to hide in also quits, but there the user has not said anything about the server: ask."""
        if self.quitting or self.stopping:
            return
        self.stopping = True  # also while a dialog is open: a second Quit must not stack another one
        active = backend.downloads_active()
        if active:
            names = ", ".join(d["name"] for d in active[:3])
            tail = "\nThe server will be stopped too." if self.stop_on_quit else "\nThe llama-server itself keeps running."
            if not self._confirm("Quit with %d download%s running?" % (len(active), "" if len(active) == 1 else "s"),
                                 "%s will stop. You can resume later from where it stopped, on the Find models page.%s" % (names, tail)):
                self.stopping = False
                return
        if not self.stop_on_quit:
            return self.quit_now()
        if closing and self.server_up:
            r = self._ask_server()
            if r == Gtk.ResponseType.NO:
                return self.quit_now()
            if r != Gtk.ResponseType.YES:
                self.stopping = False
                return
        d = Gtk.MessageDialog(transient_for=self.window if self.window and self.window.get_visible() else None,
                              message_type=Gtk.MessageType.INFO, buttons=Gtk.ButtonsType.NONE, text="Stopping server…")
        d.format_secondary_text("Quitting Llama Server.")
        d.show()
        self._stop_dialog = d

        def work():
            r = svc.stop_for_quit(backend.SERVICE, self.paths)
            GLib.idle_add(self._stop_done, r)
        threading.Thread(target=work, daemon=True).start()

    def _ask_server(self):
        d = Gtk.MessageDialog(transient_for=self.window, modal=True, message_type=Gtk.MessageType.QUESTION,
                              text="Keep the model server running?")
        d.format_secondary_text("This desktop shows no tray icon, so closing the window quits the app.")
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button("Stop server", Gtk.ResponseType.YES)
        d.add_button("Keep running", Gtk.ResponseType.NO)
        d.set_default_response(Gtk.ResponseType.NO)
        r = d.run()
        d.destroy()
        return r

    def request_restart(self):
        """Replace this process with the newly installed version. The model server is not touched."""
        if self.quitting or self.stopping:
            return False
        self.stopping = True
        active = backend.downloads_active()
        if active and not self._confirm("Restart with %d download%s running?" % (len(active), "" if len(active) == 1 else "s"),
                                        "Downloads stop. You can resume them on the Find models page."):
            self.stopping = False
            return False
        self.restart_args = [] if self.window and self.window.get_visible() else ["--hidden"]
        self.quit_now()
        return False

    def _stop_done(self, r):
        self._stop_dialog.destroy()
        if r["result"] != "failed":
            self.quit_now()
            return False
        d = Gtk.MessageDialog(transient_for=self.window if self.window and self.window.get_visible() else None,
                              modal=True, message_type=Gtk.MessageType.ERROR, text="Could not stop the server")
        d.format_secondary_text(r["message"])
        d.add_button("Stay open", Gtk.ResponseType.CANCEL)
        d.add_button("Quit anyway", Gtk.ResponseType.OK)
        ok = d.run() == Gtk.ResponseType.OK
        d.destroy()
        self.stopping = False
        if ok:
            self.quit_now()
        return False

    def _on_signal(self):
        self.quit_now()
        return False

    def quit_now(self):
        if self.quitting:
            return
        self.quitting = True
        log("exiting")
        if self.indicator is not None:
            self.indicator.set_status(AppIndicator.IndicatorStatus.PASSIVE)
        if self.server:
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            backend.remote_stop()
        if self.window:
            self.window.destroy()
        self.release()
        self.quit()   # SIGTERM / logout / crash paths come here directly and never stop the server


def relaunch_cmd(here=backend.HERE):
    """The installed launcher; from a checkout, this interpreter (the launcher already set PYTHONPATH)."""
    if here.startswith("/usr/lib/llama-xui/"):
        return [setup.ENTRY]
    return [sys.executable, "-P", "-m", "llama_xui"]


def main(argv):
    app = App()
    rc = app.run([sys.argv[0]] + list(argv))
    if app.restart_args is not None:
        app.server.server_close()  # free the port first; the application id was released when run() returned
        subprocess.Popen(relaunch_cmd() + app.restart_args, start_new_session=True, cwd=os.path.expanduser("~"),
                         env={**os.environ, NO_LOAD: "1"})
    return rc
