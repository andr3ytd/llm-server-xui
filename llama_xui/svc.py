"""systemd control of the llama-server unit, replacing llama-ctl.sh.

The privileged commands use exactly the form the sudoers rule allows:
    sudo -n /usr/bin/systemctl start|stop|restart <service>
"""
import os
import subprocess

from . import startup, trouble

SYSTEMCTL = "/usr/bin/systemctl"   # absolute: sudoers matches the full command line
SUDO = "sudo"
ACTIONS = ("start", "stop", "restart")


def sudoers_rule(user, service):
    cmds = ", ".join("%s %s %s" % (SYSTEMCTL, a, service) for a in ACTIONS)
    return "%s ALL=(root) NOPASSWD: %s" % (user, cmds)


def priv_cmd(action, service, interactive=False, uid=None):
    """Command list that runs systemctl <action> <service> with privileges."""
    uid = os.geteuid() if uid is None else uid
    base = [SYSTEMCTL, action, service]
    if uid == 0:
        return base
    return [SUDO] + ([] if interactive else ["-n"]) + base


def run(cmd, timeout=60):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except Exception as e:
        return 1, str(e)


def _explain(rc, out, action, service):
    if "password is required" in out or "a terminal is required" in out or "not allowed" in out:
        return ("Not allowed to %s %s without a password. Run once in a terminal: llama-xui setup" % (action, service))
    return out or ("systemctl %s exited with %d" % (action, rc))


def control(action, service, paths, idle=False, interactive=False, runner=run, mode="model"):
    """Start / stop / restart. An explicit start or restart means "load the model":

    * That is recorded first (startup.py), because the entry point reads the record when the unit starts.
    * `idle`: the service is already up without a model, so a plain "start" would be a no-op: restart instead.
    * `mode="idle"` restarts without loading a model (new network settings for a server that has none loaded).
    * If systemctl then fails, the record is put back.
    """
    if action not in ACTIONS:
        return {"ok": False, "message": "bad action"}
    act = action
    failures = trouble.read(paths)
    trouble.clear(paths)          # the user stepped in: count from zero
    if action != "stop":
        before = startup.read_session(paths)
        if idle:
            act = "restart"
        try:
            startup.write_session(paths, mode)
        except OSError as e:
            return {"ok": False, "message": "Cannot write %s: %s" % (paths.session, e)}
    rc, out = runner(priv_cmd(act, service, interactive))
    if rc != 0:
        if action != "stop":
            try:
                startup.write_session(paths, before)
            except OSError:
                pass
        if failures:
            trouble.write(paths, **failures)
        return {"ok": False, "message": _explain(rc, out, act, service)}
    return {"ok": True, "message": "%s: %s ok" % (service, action)}


def show(service, props="LoadState,ActiveState,SubState,MainPID,ActiveEnterTimestampMonotonic,FragmentPath,ExecStart", runner=run):
    rc, out = runner(["systemctl", "show", service, "-p", props], 10)
    return dict(l.split("=", 1) for l in out.splitlines() if "=" in l)


def is_ours(exec_start):
    """True when the unit's ExecStart is this app's entry point (llama-xui service-run)."""
    return "service-run" in exec_start


def setup_state(d):
    """From show(): "done", "needed" (unit exists but runs something else), "no-service", or "unknown" (systemctl failed)."""
    if is_ours(d.get("ExecStart", "")):
        return "done"
    load = d.get("LoadState")
    return "needed" if load == "loaded" else "no-service" if load == "not-found" else "unknown"


def stop_on_quit_enabled(dev, env):
    """Quit stops the server, except in the development copy (it would stop the REAL service).
    LLAMA_XUI_STOP_ON_QUIT=0|1 overrides either way (tests, special setups)."""
    v = env.get("LLAMA_XUI_STOP_ON_QUIT")
    if v in ("0", "1"):
        return v == "1"
    return not dev


def stop_for_quit(service, paths, runner=run, show_fn=None):
    """Stop the service because the user quit. Returns {"result": "already"|"stopped"|"failed", "message": str}.
    Already inactive/failed means nothing to stop."""
    d = (show_fn or show)(service, "ActiveState")
    if d.get("ActiveState") in ("inactive", "failed"):
        return {"result": "already", "message": "%s is already stopped" % service}
    res = control("stop", service, paths, runner=runner)
    return {"result": "stopped" if res["ok"] else "failed", "message": res["message"]}
