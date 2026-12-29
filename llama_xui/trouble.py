"""When the model server keeps failing: stop retrying after a while, and say why and what to do.

systemd restarts a crashed server forever (Restart=always). The entry point (entry.py) calls note_start() each time, which
counts runs that ended soon after they started. After LIMIT in a row it stops the service with the same sudo rule the app's
buttons use, so this also works with the app closed. Anything the user does (start, load, restart, stop) clears the count.

Stdlib only, no GTK: the systemd entry point uses it.
"""
import glob
import json
import os
import re
import time

from . import startup

LIMIT = 10          # failed runs in a row before giving up
SHOW = 3            # from here on the app says something is wrong, while systemd still retries
SHORT = 300         # seconds: a run that lasted longer was a working server, so counting starts over
DESKTOP = ("gnome-shell", "kwin_wayland", "kwin_x11", "plasmashell", "Xorg", "Xwayland", "cosmic-comp", "sway", "Hyprland")


def now():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def read(paths, boot=None):
    """{"count", "last", "stopped"} of this boot, or None."""
    try:
        with open(paths.failures) as f:
            r = json.load(f)
        if r["boot"] == (startup.boot_id() if boot is None else boot) and r["boot"]:
            return {"count": int(r["count"]), "last": float(r["last"]), "stopped": r.get("stopped") is True}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def write(paths, count, last, stopped=False):
    tmp = paths.failures + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"boot": startup.boot_id(), "count": count, "last": last, "stopped": stopped}, f)
    os.replace(tmp, paths.failures)


def clear(paths):
    try:
        os.remove(paths.failures)
    except OSError:
        pass


def note_start(paths):
    """The service is starting: how many runs just before this one failed? Records this start."""
    r, t = read(paths), now()
    count = r["count"] + 1 if r and not r["stopped"] and t - r["last"] < SHORT else 0
    write(paths, count, t)
    return count


# ---------- why ----------
def port_owner(port, proc="/proc"):
    """Name of the program listening on this port: "" when it belongs to another user, None when nobody listens."""
    inodes = set()
    for f in ("/net/tcp", "/net/tcp6"):
        try:
            with open(proc + f) as h:
                rows = [l.split() for l in h.readlines()[1:]]
        except OSError:
            continue
        inodes |= {"socket:[%s]" % r[9] for r in rows if r[3] == "0A" and int(r[1].rsplit(":", 1)[1], 16) == port}   # 0A: listening
    if not inodes:
        return None
    for fd in glob.glob(proc + "/[0-9]*/fd/*"):
        try:
            if os.readlink(fd) in inodes:
                with open("%s/%s/comm" % (proc, fd.split("/")[-3])) as h:
                    return h.read().strip()
        except OSError:
            continue
    return ""


def gpu_users(proc="/proc", least=500 << 20):
    """[(name, bytes)] of the user's programs with the most GPU memory, from what the graphics driver reports per open file."""
    use = {}
    for f in glob.glob(proc + "/[0-9]*/fdinfo/*"):
        try:
            with open(f) as h:
                text = h.read()
        except OSError:
            continue
        v, c = re.search(r"^drm-memory-vram:\s*(\d+) KiB", text, re.M), re.search(r"^drm-client-id:\s*(\d+)", text, re.M)
        if v and c:
            use.setdefault(f.split("/")[-3], {})[c.group(1)] = int(v.group(1)) << 10   # one client can have several files
    out = []
    for pid, clients in use.items():
        try:
            with open("%s/%s/comm" % (proc, pid)) as h:
                name = h.read().strip()
        except OSError:
            continue
        if sum(clients.values()) >= least and name not in DESKTOP and int(pid) != os.getpid() and not name.startswith("WebKit"):
            out.append((name, sum(clients.values())))
    return sorted(out, key=lambda x: -x[1])[:3]


def explain(rec, failed, crash, port, owner=port_owner, users=gpu_users):
    """What the app shows. `failed`: systemd itself gave up. `crash`: the last crash event (backend.parse_events), or None."""
    why, detail = (crash or {}).get("why"), (crash or {}).get("detail") or ""
    stopped = rec["stopped"] or failed
    if why == "port":
        who = owner(port)
        title = "Port %d is already in use" % port
        text = ("%s is using the port that the model server needs. Close it and try again, or let the model server use another port." % who if who
                else "Another program uses the port that the model server needs. Close it and try again, or use another port." if who is not None
                else "Another program was using the port that the model server needs. It is free now, so you can try again.")
    elif why == "vram":
        top = ", ".join("%s (%.1f GB)" % (n, b / (1 << 30)) for n, b in users())
        title = "Not enough GPU memory"
        text = ("The model did not fit in the free GPU memory. %sClose games or other programs that use the graphics card and try again, "
                "or lower the context size or GPU layers in the model's settings." % ("Using it now: %s. " % top if top else ""))
    elif why == "ram":
        title, text = "Not enough memory", "The computer ran out of memory (RAM). Close some programs and try again, or choose a smaller model."
    elif why == "arg":
        title, text = "A model setting is not accepted", "llama-server refused to start: %s. Correct it in the model's settings." % detail
    else:
        title = "The model server keeps failing"
        text = (detail + ". " if detail else "") + "The log on the Activity page may say more. Changing the model's settings or loading another model can help."
    n = rec["count"]
    note = "It failed %d times in a row, so the app stopped trying." % n if rec["stopped"] else "It stopped after failing repeatedly." if failed \
        else "It failed %d times in a row. Trying again, up to %d times." % (n, LIMIT)
    return {"why": why, "title": title, "text": text, "note": note, "stopped": stopped, "count": n, "port": port}
