"""`llama-xui setup [--undo]`: point the llama-server unit at this app and make sure the sudoers rule exists.

The unprivileged part migrates the old settings and prints the plan. The privileged part is one POSIX sh
script, fed to `sudo sh` (or pkexec) on stdin, which validates the sudoers file with visudo before installing
it and never restarts the server. Undo restores the previous drop-in and removes the sudoers file we added.

When the computer has no such service at all, setup also creates and enables the unit (never over an existing file);
undo removes it again. When there is no llama-server either, it downloads one first (llamacpp.py).
"""
import getpass
import grp
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

from . import llamacpp
from . import paths as paths_mod
from . import svc

DROPIN_NAME = "xui.conf"              # same file the legacy install-wrapper used, so we replace it in place
BACKUP_SUFFIX = ".pre-llama-xui"      # a copy of the previous drop-in, restored by --undo
OURS = " service-run$"        # marks a drop-in we wrote: never back it up, and never delete one without it
ENTRY = "/usr/bin/llama-xui"
SUDOERS_NAME = "llama-xui"            # ours; the legacy /etc/sudoers.d/llama-ctl is left alone


CREATED = "# Created by llama-xui setup"     # marks a unit we wrote: --undo removes only that one

OWN_BINARY = "If you already have llama-server, say where it is: llama-xui setup --binary /full/path/to/llama-server"


def find_binary(configured, home=None, which=shutil.which):
    """The llama-server command with a full path, or None. systemd's PATH is shorter than the user's, so a bare name
    that works in a terminal may not work in the service."""
    def program(path):
        return os.path.isfile(path) and os.access(path, os.X_OK)
    home = home or os.path.expanduser("~")
    first, rest = (configured or ["llama-server"])[0], list((configured or [])[1:])
    if os.sep in first:
        return [first] + rest if os.path.isabs(first) and program(first) else None
    found = which(first)
    if found:
        return [os.path.abspath(found)] + rest
    for d in (home + "/.local/bin", "/usr/local/bin", home + "/llama.cpp/build/bin", home + "/llama.cpp", "/opt/llama.cpp/build/bin",
              "/opt/llama.cpp/bin", "/opt/llama.cpp", "/home/linuxbrew/.linuxbrew/bin"):
        if program(os.path.join(d, first)):
            return [os.path.join(d, first)] + rest
    app = home + "/.llama-app/llama"      # llama.cpp's own installer: one program with subcommands
    return [app, "server"] if first == "llama-server" and program(app) else None


def binary(paths, exec_start=""):
    """The command from launch-config.json, else the llama-server the existing service runs, else None.
    Raises OSError or ValueError when the settings cannot be read: that is not the same as having no llama-server."""
    with open(paths.launch_config) as f:
        found = find_binary(json.load(f).get("binary"))
    m = None if found else re.search(r"path=(/\S+/(llama-server|llama))\s", exec_start)
    return found or (find_binary([m.group(1)] + (["server"] if m.group(2) == "llama" else [])) if m else None)


def provide_binary(paths, service, progress=lambda percent: None):
    """Make sure launch-config.json names a llama-server that exists, downloading one if there is none."""
    argv = binary(paths, svc.show(service).get("ExecStart", ""))
    if not argv:
        try:
            argv = [llamacpp.install(paths, progress)]
        except OSError as e:
            raise OSError("llama-server could not be installed: %s. %s" % (str(e).rstrip("."), OWN_BINARY))
    save_binary(paths, argv)
    return argv


def describe_download(paths):
    return ("Will download llama.cpp from github.com/%s (about 30 MB, checked against its published SHA-256) to:\n    %s\n"
            % (llamacpp.REPO, llamacpp.folder(paths)))


def save_binary(paths, argv):
    with open(paths.launch_config) as f:
        lc = json.load(f)
    if lc.get("binary") == argv:
        return
    lc["binary"] = argv
    with open(paths.launch_config + ".tmp", "w") as f:
        json.dump(lc, f, indent=2)
    os.replace(paths.launch_config + ".tmp", paths.launch_config)


def is_missing(service):
    """True when systemd knows no such service, so setup has to create it."""
    return svc.setup_state(svc.show(service)) == "no-service"


def _gpu_groups():
    """Groups that own the GPU devices. A desktop login gets access without them, a service started at boot does not."""
    out = []
    for g in ("render", "video"):
        try:
            out.append(grp.getgrnam(g).gr_name)
        except KeyError:
            pass
    return out


def unit_text(user, entry):
    groups = _gpu_groups()
    return (
        CREATED + "\n"
        "[Unit]\n"
        "Description=llama.cpp model server\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n\n"
        "[Service]\n"
        "User=%s\n%s"
        "ExecStart=%s service-run\n"
        "Restart=on-failure\n"
        "RestartSec=5\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n" % (user, "SupplementaryGroups=%s\n" % " ".join(groups) if groups else "", entry))


def plan(service, user, entry, paths, root="", create=False):
    unit_dir = "%s/etc/systemd/system/%s.service.d" % (root, service)
    dropin = (
        "[Service]\n"
        "Environment=LLAMA_XUI_CONFIG_DIR=%s\n"
        "Environment=LLAMA_XUI_STATE_DIR=%s\n"
        "ExecStart=\n"
        "ExecStart=%s service-run\n" % (paths.config_dir, paths.state_dir, entry))
    return {"unit_dir": unit_dir, "dropin_path": "%s/%s" % (unit_dir, DROPIN_NAME), "dropin": dropin,
            "sudoers_path": "%s/etc/sudoers.d/%s" % (root, SUDOERS_NAME), "rule": svc.sudoers_rule(user, service),
            "service": service, "root": root, "unit_path": "%s/etc/systemd/system/%s.service" % (root, service),
            "unit": unit_text(user, entry) if create else None}


def check_identifier(name, what):
    if not name or any(c in name for c in "\n\r\0 /\\'\"$`;&|<>*?") or name.startswith("-"):
        raise SystemExit("refusing unsafe %s: %r" % (what, name))


def install_script(p):
    q = shlex.quote
    return f"""set -eu
UNIT_DIR={q(p['unit_dir'])}
DROPIN={q(p['dropin_path'])}
SUDOERS={q(p['sudoers_path'])}
RULE={q(p['rule'])}
umask 022
mkdir -p "$UNIT_DIR"
# 1. sudoers: ensure the rule exists somewhere in /etc/sudoers.d (the legacy llama-ctl file counts)
if grep -qsxF -- "$RULE" {q(p['root'] + '/etc/sudoers.d')}/* 2>/dev/null; then
  echo "sudoers: rule already present, nothing to do"
else
  mkdir -p "$(dirname "$SUDOERS")"
  TMP="$SUDOERS.new"
  printf '%s\\n' "$RULE" > "$TMP"
  chmod 440 "$TMP"
  if ! visudo -cf "$TMP" >/dev/null; then rm -f "$TMP"; echo "sudoers validation failed; nothing changed" >&2; exit 1; fi
  mv "$TMP" "$SUDOERS"
  echo "sudoers: installed $SUDOERS"
fi
# 2. drop-in: keep the previous one so --undo can restore it
if [ -f "$DROPIN" ] && [ ! -e "$DROPIN{BACKUP_SUFFIX}" ] && ! grep -q "{OURS}" "$DROPIN"; then cp -p "$DROPIN" "$DROPIN{BACKUP_SUFFIX}"; fi
cat > "$DROPIN.new" <<'LLAMA_XUI_EOF'
{p['dropin']}LLAMA_XUI_EOF
mv "$DROPIN.new" "$DROPIN"
echo "drop-in: wrote $DROPIN"
{_create_unit(p)}{_reload(p)}
{_enable(p)}echo "The running server was not touched. The new entry point applies at its next start or restart."
"""


def _create_unit(p):
    if not p["unit"]:
        return ""
    return f"""# 3. the service itself, only when there is none
UNIT={shlex.quote(p['unit_path'])}
if [ -e "$UNIT" ]; then echo "service: $UNIT already exists, left alone"
else
  cat > "$UNIT.new" <<'LLAMA_XUI_EOF'
{p['unit']}LLAMA_XUI_EOF
  mv "$UNIT.new" "$UNIT"
  echo "service: created $UNIT"
fi
"""


def _enable(p):
    return "systemctl enable %s\n" % shlex.quote(p["service"] + ".service") if p["unit"] and not p["root"] else ""


def undo_script(p):
    q = shlex.quote
    return f"""set -eu
DROPIN={q(p['dropin_path'])}
SUDOERS={q(p['sudoers_path'])}
if [ -f "$DROPIN{BACKUP_SUFFIX}" ]; then mv "$DROPIN{BACKUP_SUFFIX}" "$DROPIN"; echo "drop-in: restored the previous one"
elif [ -f "$DROPIN" ] && ! grep -q "{OURS}" "$DROPIN"; then echo "drop-in: $DROPIN is not ours, left alone"
else rm -f "$DROPIN"; echo "drop-in: removed (no previous drop-in was saved)"; fi
rm -f "$SUDOERS" && echo "sudoers: removed $SUDOERS (the legacy llama-ctl file, if any, is untouched)"
UNIT={q(p['unit_path'])}
AFTER="The previous entry point applies at its next start or restart."
if [ -f "$UNIT" ] && [ "$(head -n 1 "$UNIT")" = {q(CREATED)} ]; then
  {"" if p["root"] else "systemctl disable " + q(p["service"] + ".service")}
  rm -f "$UNIT"
  echo "service: removed $UNIT, which setup had created"
  AFTER={q("If it is still running, stop it with: sudo systemctl stop " + p["service"])}
fi
{_reload(p)}
echo "The running server was not touched. $AFTER"
"""


def _reload(p):
    return "" if p["root"] else "systemctl daemon-reload && echo 'systemd: daemon-reload done'"


def describe(p, undo):
    out = ["Service:  %s" % p["service"]]
    if undo:
        out += ["Will restore the previous drop-in (from %s%s) or remove %s if this app wrote it," % (p["dropin_path"], BACKUP_SUFFIX, p["dropin_path"]),
                "remove %s, and run systemctl daemon-reload." % p["sudoers_path"],
                "If setup created %s, that is disabled and removed too." % p["unit_path"]]
    else:
        if p["unit"]:
            out += ["Will create %s:" % p["unit_path"], ""] + ["    " + l for l in p["unit"].splitlines()] + [
                "", "Will enable it, so it starts with the computer.", ""]
        out += ["Will write %s:" % p["dropin_path"], ""] + ["    " + l for l in p["dropin"].splitlines()] + [
            "", "Will add %s (if the rule is not already in /etc/sudoers.d) after validating it with visudo:" % p["sudoers_path"],
            "    " + p["rule"], "", "Will run systemctl daemon-reload."]
    out.append("It does NOT start, stop or restart %s." % p["service"])
    return "\n".join(out)


def run_privileged(script, method="auto"):
    if method == "auto":
        method = "sudo" if sys.stdin.isatty() or not shutil.which("pkexec") else "pkexec"
    cmd = ["sudo", "/bin/sh", "-s"] if method == "sudo" else ["pkexec", "/bin/sh", "-s"]
    return subprocess.run(cmd, input=script, text=True).returncode


def gui_plan(service, paths, create=None):
    user = getpass.getuser()
    check_identifier(service, "service name")
    check_identifier(user, "user name")
    return plan(service, user, ENTRY, paths, create=is_missing(service) if create is None else create)


def gui_apply(service, paths, runner=subprocess.run):
    """Setup from the app window: same script as the command line, with the desktop's password prompt (pkexec)."""
    if not os.access(ENTRY, os.X_OK):
        return {"ok": False, "message": ENTRY + " is not installed. Install the package first."}
    if not shutil.which("pkexec"):
        return {"ok": False, "message": "pkexec is not installed. Run this in a terminal instead: llama-xui setup"}
    try:
        script = install_script(gui_plan(service, paths))
    except SystemExit as e:
        return {"ok": False, "message": str(e)}
    try:
        r = runner(["pkexec", "/bin/sh", "-s"], input=script, text=True, capture_output=True)
    except OSError as e:
        return {"ok": False, "message": "Setup could not start: %s" % e}
    if r.returncode == 0:
        return {"ok": True, "message": ""}
    if r.returncode == 126:
        return {"ok": False, "message": "Setup was cancelled. Nothing was changed."}
    if r.returncode == 127:
        return {"ok": False, "message": "Permission was not granted, so nothing was changed. You can also run this in a terminal: llama-xui setup"}
    return {"ok": False, "message": "Setup failed: " + ((r.stderr or r.stdout).strip()[-400:] or "exit code %d" % r.returncode)}


def _configured_service(paths):
    try:
        with open(paths.config_json) as f:
            return json.load(f).get("service") or "llama-server"
    except Exception:
        return "llama-server"


def _refresh_launch(paths):
    """The service runs launch.args, so it has to name the program that was just saved."""
    from . import backend
    backend.init(paths)
    backend.write_launch()


def main(args, paths=None):
    import argparse
    ap = argparse.ArgumentParser(prog="llama-xui setup", description=__doc__.split("\n\n")[0])
    ap.add_argument("--undo", action="store_true", help="restore the previous entry point and remove our sudoers file")
    ap.add_argument("--dry-run", action="store_true", help="only show what would change")
    ap.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    ap.add_argument("--from", dest="legacy", metavar="DIR", help="old llm-server-xui folder to copy settings from "
                    "(default: found from the service's current ExecStart)")
    ap.add_argument("--service", help="systemd unit name (default: from config.json, else llama-server)")
    ap.add_argument("--binary", metavar="FILE", help="full path of llama-server (default: looked up)")
    ap.add_argument("--entry", default=ENTRY, help="path of the installed launcher (default: %(default)s)")
    ap.add_argument("--use", choices=("auto", "sudo", "pkexec"), default="auto", help="how to get root")
    ap.add_argument("--root", default="", help=argparse.SUPPRESS)   # tests: act under a prefix, no daemon-reload
    a = ap.parse_args(args)
    paths = paths or paths_mod.resolve()
    service = a.service or _configured_service(paths)
    user = getpass.getuser()
    check_identifier(service, "service name")
    check_identifier(user, "user name")
    if not a.undo and not (a.root or a.dry_run or os.access(a.entry, os.X_OK)):
        raise SystemExit("%s is not installed. Install the package first, or pass --entry." % a.entry)
    if not a.undo and a.dry_run:
        legacy = paths_mod.find_legacy_dir(service, a.legacy)
        print("Settings: config %s, state %s" % (paths.config_dir, paths.state_dir))
        print("Would copy missing settings from the old folder: %s" % (legacy or "none found; defaults would be created"))
    elif not a.undo:
        r = paths_mod.first_run(paths, service, a.legacy)
        print("Settings: config %s, state %s" % (paths.config_dir, paths.state_dir))
        if r["legacy"]:
            print("Old folder: %s (copied missing files only: %s)" % (r["legacy"], ", ".join(r["copied"]) or "nothing new"))
        if r["defaults"]:
            print("Created default settings: " + ", ".join(r["defaults"]))
    create = not a.undo and not a.root and is_missing(service)
    found, download = None, False
    if a.binary and not a.undo:
        path = os.path.abspath(os.path.expanduser(a.binary))
        found = find_binary([path] + (["server"] if os.path.basename(path) == "llama" else []))
        if not found:
            raise SystemExit("%s is not a program that can be run." % path)
    elif not a.undo and not a.root:
        try:
            download = not binary(paths, svc.show(service).get("ExecStart", ""))
        except (OSError, ValueError):   # a dry run before the settings exist
            download = not find_binary(None)
    if found:
        print("Model server program: " + " ".join(found))
    if download:
        print(describe_download(paths))
    p = plan(service, user, a.entry, paths, a.root, create)
    print(describe(p, a.undo))
    if a.dry_run:
        return 0
    if not a.yes and sys.stdin.isatty():
        if input("\nProceed? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return 1
    if not a.undo and not a.root:
        try:
            if found:
                save_binary(paths, found)
            else:
                if download:
                    print("Downloading llama.cpp...", flush=True)
                provide_binary(paths, service)
            _refresh_launch(paths)
        except (OSError, ValueError) as e:
            raise SystemExit(str(e))
    script = undo_script(p) if a.undo else install_script(p)
    if a.root:
        return subprocess.run(["/bin/sh", "-s"], input=script, text=True).returncode
    return run_privileged(script, a.use)
