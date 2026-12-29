"""Does the server come up with the last model loaded, or with none? Shared by the app and the systemd entry point.

* `load_on_start` in config.json is the lasting preference (Settings > Startup).
* `session` in the state dir says what the server is doing during THIS boot: "<boot id> model" or "<boot id> idle".
  Loading a model by hand writes "model" there, so a crash brings that model back, and the next boot, having another
  boot id, follows the preference again.
* `start-idle` is the flag older versions used. The app turns it into the preference once and removes it; until then
  (package updated, app not opened yet) the entry point still honours it.

Stdlib only, no GTK.
"""
import json
import os

KEY = "load_on_start"
IDLE_FLAG = "--no-models-autoload"   # only the no-model command has it, so it also identifies a running idle server


def boot_id(path="/proc/sys/kernel/random/boot_id"):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def read_session(paths, boot=None):
    """"model", "idle", or None when nothing was recorded during this boot."""
    boot = boot_id() if boot is None else boot
    try:
        with open(paths.session) as f:
            b, mode = f.read().split()
    except (OSError, ValueError):
        return None
    return mode if boot and b == boot and mode in ("model", "idle") else None


def write_session(paths, mode, boot=None):
    """mode None forgets the record."""
    if mode is None:
        try:
            os.remove(paths.session)
        except FileNotFoundError:
            pass
        return
    tmp = paths.session + ".tmp"
    with open(tmp, "w") as f:
        f.write("%s %s\n" % (boot_id() if boot is None else boot, mode))
    os.replace(tmp, paths.session)


def decide(cfg, paths, boot=None):
    """What a starting service should do: "model" or "idle"."""
    s = read_session(paths, boot)
    if s:
        return s
    if KEY in cfg:
        return "model" if cfg[KEY] is True else "idle"
    return "idle" if os.path.exists(paths.start_idle) else "model"


def save_config_key(paths, key, value):
    """Change one key of config.json and keep the rest of the user's file as it is."""
    with open(paths.config_json) as f:
        cfg = json.load(f)
    cfg[key] = value
    tmp = paths.config_json + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    os.replace(tmp, paths.config_json)
