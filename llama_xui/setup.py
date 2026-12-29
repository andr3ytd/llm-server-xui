"""`llama-xui setup [--undo]`: point the llama-server unit at this app and make sure the sudoers rule exists.

The unprivileged part migrates the old settings and prints the plan. The privileged part is one POSIX sh
script, fed to `sudo sh` (or pkexec) on stdin, which validates the sudoers file with visudo before installing
it and never restarts the server. Undo restores the previous drop-in and removes the sudoers file we added.
"""
import getpass
import os
import shlex
import shutil
import subprocess
import sys

from . import paths as paths_mod
from . import svc

DROPIN_NAME = "xui.conf"              # same file the legacy install-wrapper used, so we replace it in place
BACKUP_SUFFIX = ".pre-llama-xui"      # a copy of the previous drop-in, restored by --undo
OURS = " service-run$"        # marks a drop-in we wrote: never back it up, and never delete one without it
ENTRY = "/usr/bin/llama-xui"
SUDOERS_NAME = "llama-xui"            # ours; the legacy /etc/sudoers.d/llama-ctl is left alone


def plan(service, user, entry, paths, root=""):
    unit_dir = "%s/etc/systemd/system/%s.service.d" % (root, service)
    dropin = (
        "[Service]\n"
        "Environment=LLAMA_XUI_CONFIG_DIR=%s\n"
        "Environment=LLAMA_XUI_STATE_DIR=%s\n"
        "ExecStart=\n"
        "ExecStart=%s service-run\n" % (paths.config_dir, paths.state_dir, entry))
    return {"unit_dir": unit_dir, "dropin_path": "%s/%s" % (unit_dir, DROPIN_NAME), "dropin": dropin,
            "sudoers_path": "%s/etc/sudoers.d/%s" % (root, SUDOERS_NAME), "rule": svc.sudoers_rule(user, service),
            "service": service, "root": root}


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
{_reload(p)}
echo "The running server was not touched. The new entry point applies at its next start or restart."
"""


def undo_script(p):
    q = shlex.quote
    return f"""set -eu
DROPIN={q(p['dropin_path'])}
SUDOERS={q(p['sudoers_path'])}
if [ -f "$DROPIN{BACKUP_SUFFIX}" ]; then mv "$DROPIN{BACKUP_SUFFIX}" "$DROPIN"; echo "drop-in: restored the previous one"
elif [ -f "$DROPIN" ] && ! grep -q "{OURS}" "$DROPIN"; then echo "drop-in: $DROPIN is not ours, left alone"
else rm -f "$DROPIN"; echo "drop-in: removed (no previous drop-in was saved)"; fi
rm -f "$SUDOERS" && echo "sudoers: removed $SUDOERS (the legacy llama-ctl file, if any, is untouched)"
{_reload(p)}
echo "The running server was not touched. The previous entry point applies at its next start or restart."
"""


def _reload(p):
    return "" if p["root"] else "systemctl daemon-reload && echo 'systemd: daemon-reload done'"


def describe(p, undo):
    out = ["Service:  %s" % p["service"]]
    if undo:
        out += ["Will restore the previous drop-in (from %s%s) or remove %s if this app wrote it," % (p["dropin_path"], BACKUP_SUFFIX, p["dropin_path"]),
                "remove %s, and run systemctl daemon-reload." % p["sudoers_path"]]
    else:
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


def gui_plan(service, paths):
    user = getpass.getuser()
    check_identifier(service, "service name")
    check_identifier(user, "user name")
    return plan(service, user, ENTRY, paths)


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
    import json
    try:
        with open(paths.config_json) as f:
            return json.load(f).get("service") or "llama-server"
    except Exception:
        return "llama-server"


def main(args, paths=None):
    import argparse
    ap = argparse.ArgumentParser(prog="llama-xui setup", description=__doc__.split("\n\n")[0])
    ap.add_argument("--undo", action="store_true", help="restore the previous entry point and remove our sudoers file")
    ap.add_argument("--dry-run", action="store_true", help="only show what would change")
    ap.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    ap.add_argument("--from", dest="legacy", metavar="DIR", help="old llm-server-xui folder to copy settings from "
                    "(default: found from the service's current ExecStart)")
    ap.add_argument("--service", help="systemd unit name (default: from config.json, else llama-server)")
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
    p = plan(service, user, a.entry, paths, a.root)
    print(describe(p, a.undo))
    if a.dry_run:
        return 0
    if not a.yes and sys.stdin.isatty():
        if input("\nProceed? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return 1
    script = undo_script(p) if a.undo else install_script(p)
    if a.root:
        return subprocess.run(["/bin/sh", "-s"], input=script, text=True).returncode
    return run_privileged(script, a.use)
