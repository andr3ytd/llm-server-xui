"""Where the app keeps things, and the one-time copy from the legacy in-folder layout.

Code lives in /usr/lib/llama-xui. Settings live in the config dir, state in the state dir:

    config dir  ${XDG_CONFIG_HOME:-~/.config}/llama-xui   config.json, launch-config.json
    state dir   ${XDG_STATE_HOME:-~/.local/state}/llama-xui   model.sel, launch.args, session, speed-history.json,
                                                      downloads.json, webkit/

The GUI and the systemd entry point must resolve the same directories, but systemd starts the service
without a desktop session environment (no XDG_* variables). So LLAMA_XUI_CONFIG_DIR / LLAMA_XUI_STATE_DIR
override everything, and `llama-xui setup` writes the directories it resolved into the service drop-in.
"""
import os
import re
import shutil
import subprocess

APP_DIR = "llama-xui"
CONFIG_FILES = ("config.json", "launch-config.json")
STATE_FILES = ("model.sel", "launch.args", "start-idle", "speed-history.json")
MARKER = ".migrated-from"          # in the state dir: the legacy copy happens once, never again
LEGACY_MARKERS = ("config.json", "launch-config.json", "llama-ctl.sh", "run-llama.sh")


def _abs_env(env, name):
    v = env.get(name, "")
    return v if v and os.path.isabs(v) else None  # XDG spec: relative values are invalid


class Paths:
    def __init__(self, config_dir, state_dir):
        self.config_dir = config_dir
        self.state_dir = state_dir

    config_json = property(lambda s: os.path.join(s.config_dir, "config.json"))
    launch_config = property(lambda s: os.path.join(s.config_dir, "launch-config.json"))
    api_key = property(lambda s: os.path.join(s.config_dir, "api-key"))          # network.py; readable by the user only
    firewall = property(lambda s: os.path.join(s.state_dir, "firewall.json"))    # the firewall rule this app added
    gui_password = property(lambda s: os.path.join(s.config_dir, "gui-password"))  # remote.py; a hash, readable by the user only
    gui_firewall = property(lambda s: os.path.join(s.state_dir, "firewall-gui.json"))
    failures = property(lambda s: os.path.join(s.state_dir, "failures.json"))    # trouble.py
    model_sel = property(lambda s: os.path.join(s.state_dir, "model.sel"))
    launch_args = property(lambda s: os.path.join(s.state_dir, "launch.args"))
    start_idle = property(lambda s: os.path.join(s.state_dir, "start-idle"))
    session = property(lambda s: os.path.join(s.state_dir, "session"))
    speed_file = property(lambda s: os.path.join(s.state_dir, "speed-history.json"))
    downloads = property(lambda s: os.path.join(s.state_dir, "downloads.json"))  # unfinished ones, to resume later
    webkit_dir = property(lambda s: os.path.join(s.state_dir, "webkit"))

    def makedirs(self):
        os.makedirs(self.config_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)

    def __repr__(self):
        return "Paths(config=%r, state=%r)" % (self.config_dir, self.state_dir)


def resolve(env=None, home=None):
    """Pick the directories. Explicit LLAMA_XUI_*_DIR first, then XDG, then ~/.config and ~/.local/state."""
    env = os.environ if env is None else env
    home = home or env.get("HOME") or os.path.expanduser("~")
    cfg = _abs_env(env, "LLAMA_XUI_CONFIG_DIR") or os.path.join(_abs_env(env, "XDG_CONFIG_HOME") or os.path.join(home, ".config"), APP_DIR)
    st = _abs_env(env, "LLAMA_XUI_STATE_DIR") or os.path.join(_abs_env(env, "XDG_STATE_HOME") or os.path.join(home, ".local", "state"), APP_DIR)
    return Paths(cfg, st)


def legacy_paths(folder):
    """The old layout kept everything in one folder."""
    return Paths(folder, folder)


# ---------- finding the old folder ----------
def looks_like_legacy(folder):
    return bool(folder) and os.path.isdir(folder) and any(os.path.exists(os.path.join(folder, n)) for n in LEGACY_MARKERS)


def legacy_from_execstart(text):
    """Old folder from a `systemctl show -p ExecStart` line: ExecStart={ path=/dir/run-llama.sh ; ...}"""
    for m in re.finditer(r"path=(\S+/run-llama\.sh)\b", text or ""):
        d = os.path.dirname(m.group(1))
        if looks_like_legacy(d):
            return d
    return None


def find_legacy_dir(service="llama-server", explicit=None, env=None, run=subprocess.run):
    """Explicit option / LLAMA_XUI_LEGACY_DIR first; otherwise whatever the service's ExecStart currently runs.
    That is the only place a legacy install reliably announces itself, and it needs no hardcoded home."""
    env = os.environ if env is None else env
    for cand in (explicit, env.get("LLAMA_XUI_LEGACY_DIR")):
        if cand:
            cand = os.path.abspath(os.path.expanduser(cand))
            return cand if looks_like_legacy(cand) else None
    try:
        r = run(["systemctl", "show", service, "-p", "ExecStart"], capture_output=True, text=True, timeout=5)
        return legacy_from_execstart(r.stdout)
    except Exception:
        return None


# ---------- migration ----------
def _copy_missing(src_dir, dst_dir, names):
    copied = []
    for n in names:
        s, d = os.path.join(src_dir, n), os.path.join(dst_dir, n)
        if os.path.isfile(s) and not os.path.lexists(d):  # never overwrite
            tmp = d + ".tmp"
            shutil.copy2(s, tmp)
            os.replace(tmp, d)
            copied.append(n)
    return copied


def migrate(paths, legacy_dir, force=False):
    """Copy (never move) legacy files that are missing in the new dirs. Runs once per state dir unless forced,
    so a flag the app deliberately cleared (start-idle) is not resurrected on the next launch."""
    paths.makedirs()
    marker = os.path.join(paths.state_dir, MARKER)
    if not legacy_dir or (os.path.exists(marker) and not force):
        return []
    copied = _copy_missing(legacy_dir, paths.config_dir, CONFIG_FILES) + _copy_missing(legacy_dir, paths.state_dir, STATE_FILES)
    with open(marker, "w") as f:
        f.write(legacy_dir + "\n")
    return copied


def ensure_defaults(paths):
    """Create generic config files if still missing (fresh install, or no old folder)."""
    paths.makedirs()
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "defaults")
    made = []
    for n in CONFIG_FILES:
        d = os.path.join(paths.config_dir, n)
        if not os.path.exists(d):
            shutil.copyfile(os.path.join(here, n), d)
            made.append(n)
    return made


def first_run(paths, service="llama-server", legacy_explicit=None, env=None):
    """Migrate from the old folder if there is one, then fill gaps with defaults. Returns a short report."""
    legacy = None
    marker = os.path.join(paths.state_dir, MARKER)
    if legacy_explicit or not os.path.exists(marker):
        legacy = find_legacy_dir(service, legacy_explicit, env)
    # a service name stored in the legacy config, if the caller used the default
    copied = migrate(paths, legacy, force=bool(legacy_explicit))
    made = ensure_defaults(paths)
    return {"legacy": legacy, "copied": copied, "defaults": made}
