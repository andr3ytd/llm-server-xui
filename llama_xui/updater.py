"""Find, download and install a newer version published on GitHub Releases.

The check is one request to the GitHub API; nothing is downloaded or installed until the user asks. The package is
checked against the SHA-256 GitHub publishes for it, first after the download and again by the privileged script on a
root-owned copy, so nothing can swap the file while the password prompt is open. Installing uses apt or dnf, like a
manual install; the model server is not touched. Copies from other sources (pacman, "make install") only announce the
new version, and a source checkout does not check at all.
"""
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
import urllib.request

from . import __version__

REPO = "andr3ytd/llm-server-xui"
API = "https://api.github.com/repos/%s/releases?per_page=30" % REPO
PAGE = "https://github.com/%s/releases" % REPO
KEY = "check_updates"            # in config.json; on unless the user turned it off
INSTALLED = "/usr/lib/llama-xui/"
TYPE_FILE = INSTALLED + "package-type"      # written by "make install"
ASSETS = {"deb": "llama-xui_%s_all.deb", "rpm": "llama-xui-%s-1.noarch.rpm"}   # what the app can install itself
TOOLS = {"deb": "apt-get", "rpm": "dnf"}
HOW = {"arch": "Update it with pacman or your AUR helper."}
EVERY = 24 * 3600
MAX_SIZE = 50 * 1024 * 1024      # the package is well under 1 MB

_LOCK = threading.Lock()
# state: idle | checking | downloading | installing | installed | error
_S = {"state": "idle", "message": "", "progress": 0, "checked": None, "latest": None, "changes": []}


def parse_version(text):
    """(1, 5, 0) for "1.5.0" or "v1.5.0"; None for anything else, so odd tags are never offered."""
    m = re.fullmatch(r"v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})", text or "")
    return tuple(int(x) for x in m.groups()) if m else None


def supported(here=os.path.abspath(__file__)):
    return here.startswith(INSTALLED)


def kind(path=None):
    """The package format this copy can install by itself ("deb", "rpm"), else None."""
    try:
        with open(path or TYPE_FILE) as f:
            k = f.read().strip()
    except OSError:
        return None
    return k if k in TOOLS and shutil.which(TOOLS[k]) and shutil.which("pkexec") else None


def _how():
    try:
        with open(TYPE_FILE) as f:
            return HOW.get(f.read().strip(), "") or "Download the new version from GitHub to install it."
    except OSError:
        return ""


def _package(rel, k):
    """What to install from this release: its package in our format, with a published checksum. None if it has none
    (yet). Without a format of our own, just the version."""
    v = ".".join(map(str, parse_version(rel["tag_name"])))
    if k is None:
        return {"version": v}
    name = ASSETS[k] % v
    for a in rel.get("assets") or []:
        digest = re.fullmatch(r"sha256:([0-9a-f]{64})", a.get("digest") or "")
        url = a.get("browser_download_url") or ""
        if a.get("name") == name and digest and url == "https://github.com/%s/releases/download/%s/%s" % (REPO, rel["tag_name"], name):
            return {"version": v, "kind": k, "name": name, "url": url, "sha256": digest.group(1)}
    return None


def newer(releases, k, current=__version__):
    """(package to install or None, notes of every version after the current one up to it, newest first)."""
    rels = [r for r in releases if not r.get("draft") and not r.get("prerelease")
            and (parse_version(r.get("tag_name")) or ()) > parse_version(current)]
    rels.sort(key=lambda r: parse_version(r["tag_name"]), reverse=True)
    while rels and not _package(rels[0], k):   # e.g. the release exists but its package is still being uploaded
        rels.pop(0)
    if not rels:
        return None, []
    return _package(rels[0], k), [{"version": r["tag_name"].lstrip("v"), "date": (r.get("published_at") or "")[:10],
                                "notes": (r.get("body") or "").replace("\r\n", "\n").strip()[:20000]} for r in rels]


def _open(url):
    r = urllib.request.urlopen(urllib.request.Request(url, headers={
        "User-Agent": "llama-xui", "Accept": "application/vnd.github+json" if url == API else "*/*"}), timeout=20)
    if not r.geturl().startswith("https://"):
        r.close()
        raise OSError("refusing a download that is not HTTPS")
    return r


def get():
    with _LOCK:
        s = dict(_S)
    p = s.pop("latest")
    return {**s, "supported": supported(), "version": p["version"] if p else None, "current": __version__, "page": PAGE,
            "can_install": bool(p and p.get("url")), "how": _how()}


def available():
    """Version on offer, or None. Cheap: reads what the last check found."""
    p = _S["latest"]
    return p["version"] if p else None


def _begin(state):
    """Only one check or install at a time."""
    with _LOCK:
        if _S["state"] in ("checking", "downloading", "installing", "installed"):
            return False
        _S.update(state=state, message="", progress=0)
        return True


def check():
    if not _begin("checking"):
        return get()
    try:
        with _open(API) as r:
            latest, changes = newer(json.loads(r.read(8 * 1024 * 1024)), kind())
        with _LOCK:
            _S.update(state="idle", latest=latest, changes=changes, checked=time.time())
    except Exception as e:
        with _LOCK:
            _S.update(state="error", message="Could not check for updates: %s" % e)
    return get()


def download(pkg, folder, max_size=None, progress=lambda percent: _S.update(progress=percent)):
    """Fetch the package into folder and verify it. Returns its path. Also used by llamacpp.py."""
    shutil.rmtree(folder, ignore_errors=True)   # ours alone: leftovers of an earlier update
    os.makedirs(folder, mode=0o700)
    path, h, done = os.path.join(folder, pkg["name"]), hashlib.sha256(), 0
    with _open(pkg["url"]) as r, open(path, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        while chunk := r.read(65536):
            done += len(chunk)
            if done > (max_size or MAX_SIZE):
                raise OSError("the download is unexpectedly large")
            h.update(chunk)
            f.write(chunk)
            progress(min(100, done * 100 // total) if total else 0)
    if h.hexdigest() != pkg["sha256"]:
        raise OSError("the downloaded file does not match its published checksum")
    return path


def install_script(path, pkg):
    q, v = shlex.quote, shlex.quote(pkg["version"])
    if pkg["kind"] == "deb":
        ident = "$(dpkg-deb -f \"$F\" Package) $(dpkg-deb -f \"$F\" Version)"
        now = "dpkg-query -W -f '${Version}' llama-xui"
        inst = "DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=60 install -y --no-remove"
    else:   # dnf checks signatures of anything it fetches; our own file was checked against its checksum above
        ident = "$(rpm -qp --qf '%{NAME} %{VERSION}' \"$F\")"
        now = "rpm -q --qf '%{VERSION}' llama-xui"
        inst = "dnf install -y"
    return f"""set -eu
umask 022
D=$(mktemp -d /var/tmp/llama-xui-update.XXXXXX)
trap 'rm -rf "$D"' EXIT
chmod 755 "$D"
F="$D"/{q(pkg['name'])}
cp -- {q(path)} "$F"
echo {q(pkg['sha256'])}"  $F" | sha256sum -c --status || {{ echo "the package changed after it was downloaded" >&2; exit 1; }}
[ "{ident}" = "llama-xui "{v} ] || {{ echo "this is not the expected package" >&2; exit 1; }}
NOW=$({now})
[ "$NOW" != {v} ] && [ "$(printf '%s\n' "$NOW" {v} | sort -V | tail -n 1)" = {v} ] || {{ echo "this version or a newer one is already installed" >&2; exit 1; }}
{inst} "$F" </dev/null
"""


def install(folder, on_done=None, runner=subprocess.run):
    """Download, ask for the password (pkexec), install. Blocks; start() runs it in a thread."""
    pkg = _S["latest"]
    try:
        path = download(pkg, folder)
        with _LOCK:
            _S.update(state="installing")
        r = runner(["pkexec", "/bin/sh", "-s"], input=install_script(path, pkg), text=True, capture_output=True)
        err = {0: "", 126: "Update cancelled. Nothing was changed.",
               127: "Permission was not granted, so nothing was changed."}.get(r.returncode)
        if err is None:
            err = "Update failed: " + ((r.stderr or r.stdout or "").strip()[-400:] or "exit code %d" % r.returncode)
    except Exception as e:
        err = "Update failed: %s" % e
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if err:
        with _LOCK:
            _S.update(state="error", message=err)
        return False
    with _LOCK:
        _S.update(state="installed")
    if on_done:
        on_done()
    return True


def start(folder, on_done=None):
    if not supported():
        return {"ok": False, "message": "Only the installed app can update itself."}
    if not _S["latest"]:
        return {"ok": False, "message": "There is no update to install."}
    if not _S["latest"].get("url"):
        return {"ok": False, "message": _how()}
    if not _begin("downloading"):
        return {"ok": False, "message": "An update is already in progress."}
    threading.Thread(target=install, args=(folder, on_done), daemon=True, name="update").start()
    return {"ok": True, "message": ""}


def watch(enabled, first=15, poll=600):
    """Background loop: check soon after the app opens, then once a day while enabled() is true. A failed check
    (say, no network yet at login) is tried again at the next poll."""
    time.sleep(first)
    last = None
    while True:
        if enabled() and (last is None or time.time() - last >= EVERY):
            if check()["state"] != "error":
                last = time.time()
        time.sleep(poll)
