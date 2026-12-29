"""`llama-xui service-run`: what systemd executes (replaces run-llama.sh).

Stdlib only, no GTK, no desktop session needed. Reads the launch command the app wrote to launch.args, or, when
startup.py says no model should load, starts llama.cpp in router mode (no VRAM used).
"""
import json
import os
import shlex
import sys

from . import network, paths as paths_mod, startup, svc, trouble


def in_service_cgroup(service, cgroup_file="/proc/self/cgroup"):
    """We are the service only if this process lives in the service's cgroup (set by systemd before exec;
    INVOCATION_ID is inherited by desktop-launched terminals so it proves nothing)."""
    try:
        with open(cgroup_file) as f:
            return ("/%s.service" % service) in f.read()
    except OSError:
        return False


def _load(path, what):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception as e:
        raise SystemExit("llama-xui service-run: cannot read %s (%s): %s" % (what, path, e))


def idle_command(paths, cfg=None, lc=None):
    """Router-mode command: no model loaded, models loaded on demand by requests."""
    cfg = cfg if cfg is not None else _load_optional(paths.config_json)
    lc = lc if lc is not None else _load(paths.launch_config, "launch-config.json")
    d = lc.get("defaults", {})
    models_dir = os.path.expanduser(cfg.get("download_dir") or (cfg.get("model_dirs") or ["~/llama-models"])[0])
    argv = list(lc["binary"]) + [startup.IDLE_FLAG, "--models-dir", models_dir,
                                 "--host", str(d.get("host") or "127.0.0.1"), "--port", str(d.get("port", 8080))]
    return argv + network.key_args(cfg, paths.api_key, argv)


def _load_optional(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return {}


def build_command(paths):
    """The argv to exec, or raise SystemExit with a clear message."""
    mode = startup.decide(_load_optional(paths.config_json), paths)
    try:
        startup.write_session(paths, mode)  # so a crash later in this boot comes back the same way
    except OSError as e:
        print("llama-xui service-run: cannot record the session: %s" % e, file=sys.stderr)
    if mode == "idle":
        cmd = idle_command(paths)
        print("llama-xui service-run: router mode, no model loaded (--port %s)" % network.arg(cmd, "--port"), file=sys.stderr)
        return cmd
    try:
        with open(paths.launch_args) as f:
            cmd = [l for l in f.read().split("\n") if l != ""]
    except OSError:
        cmd = []
    if not cmd:
        raise SystemExit("llama-xui service-run: %s is missing or empty; open the Llama Server app once, "
                         "or run `llama-xui setup`" % paths.launch_args)
    print("llama-xui service-run: " + " ".join(shlex.quote(c) for c in cmd), file=sys.stderr)
    return cmd


def give_up(paths, service, run=svc.run):
    """Stop the service when it has failed too often. `systemctl stop` ends this process too; returning means it did not work."""
    try:
        count = trouble.note_start(paths)
        if count < trouble.LIMIT:
            return
        trouble.write(paths, count, trouble.now(), stopped=True)   # before the stop, which kills us
        print("llama-xui service-run: gave up after %d failed starts in a row" % count, file=sys.stderr, flush=True)
        rc, out = run(svc.priv_cmd("stop", service))
        if rc != 0:
            trouble.write(paths, count, trouble.now())
            print("llama-xui service-run: cannot stop the service, so it keeps trying: %s" % out, file=sys.stderr)
    except OSError as e:
        print("llama-xui service-run: cannot count failures: %s" % e, file=sys.stderr)


def main(argv=None, execv=os.execvp, env=None):
    paths = paths_mod.resolve(env)
    service = _load_optional(paths.config_json).get("service", "llama-server")
    if not in_service_cgroup(service):
        raise SystemExit("llama-xui service-run is the systemd entry point and must not be run by hand "
                         "(it would fight the service for the port). Open the app, or use: llama-xui ctl restart")
    give_up(paths, service)
    cmd = build_command(paths)
    try:
        execv(cmd[0], cmd)
    except OSError as e:
        raise SystemExit("llama-xui service-run: cannot run %s: %s%s" % (cmd[0], e.strerror, _hint(e)))


def _hint(e, selinux="/sys/fs/selinux/enforce"):
    if isinstance(e, FileNotFoundError):
        return ". Set the full path of llama-server as \"binary\" in launch-config.json."
    if isinstance(e, PermissionError) and os.path.exists(selinux):
        return ". If the file is executable, SELinux may be blocking it: see \"SELinux\" in the README."
    return ""
