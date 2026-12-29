"""Install llama-server for people who do not have it: an official llama.cpp build from GitHub Releases.

The Vulkan build is used on every computer. One small download covers AMD, Intel and NVIDIA cards, and it runs on the
processor when there is no usable GPU. It is checked against the SHA-256 GitHub publishes, unpacked into the app's own
state folder without root, and must run here before it is put in place.
"""
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile

from . import updater

REPO = "ggml-org/llama.cpp"
API = "https://api.github.com/repos/%s/releases?per_page=10" % REPO
ARCH = {"x86_64": "x64", "aarch64": "arm64"}
MAX_SIZE = 400 * 1024 * 1024      # about 30 MB today


def folder(paths):
    return os.path.join(paths.state_dir, "llama.cpp")


def pick(releases, machine):
    """The newest release that has our build with a published checksum, or None (a build is uploaded in steps)."""
    for rel in releases:
        tag = rel.get("tag_name") or ""
        if rel.get("draft") or not re.fullmatch(r"b\d{1,9}", tag):
            continue
        name = "llama-%s-bin-ubuntu-vulkan-%s.tar.gz" % (tag, ARCH[machine])
        url = "https://github.com/%s/releases/download/%s/%s" % (REPO, tag, name)
        for a in rel.get("assets") or []:
            digest = re.fullmatch(r"sha256:([0-9a-f]{64})", a.get("digest") or "")
            if a.get("name") == name and a.get("browser_download_url") == url and digest:
                return {"version": tag, "name": name, "url": url, "sha256": digest.group(1)}
    return None


def unpack(archive, dest):
    """Extract, refusing anything that would land or point outside dest."""
    root = os.path.realpath(dest)

    def inside(*parts):
        return os.path.normpath(os.path.join(root, *parts)).startswith(root + os.sep)
    with tarfile.open(archive, "r:gz") as t:
        members = t.getmembers()
        for m in members:
            link = (os.path.dirname(m.name), m.linkname) if m.issym() else (m.linkname,)
            if not (m.isfile() or m.isdir() or m.issym() or m.islnk()) or os.path.isabs(m.name) \
                    or (os.path.normpath(m.name) != "." and not inside(m.name)) or ((m.issym() or m.islnk()) and not inside(*link)):
                raise OSError("the archive contains an unsafe entry: %s" % m.name)
        if hasattr(tarfile, "data_filter"):
            t.extractall(root, members, filter="data")
        else:
            t.extractall(root, members)


def _program(top):
    for d, _dirs, files in os.walk(top):
        if "llama-server" in files:
            return os.path.join(d, "llama-server")
    raise OSError("the download does not contain llama-server")


def install(paths, progress=lambda percent: None, runner=subprocess.run, machine=None):
    """Download and unpack the newest build. Returns the full path of its llama-server; raises OSError with a reason."""
    machine = machine or platform.machine()
    if machine not in ARCH:
        raise OSError("there is no ready-made llama.cpp build for this processor (%s)" % machine)
    with updater._open(API) as r:
        pkg = pick(json.loads(r.read(32 * 1024 * 1024)), machine)
    if not pkg:
        raise OSError("no llama.cpp build was found on GitHub")
    home = folder(paths)
    final, new = os.path.join(home, pkg["version"]), os.path.join(home, "new")
    try:
        archive = updater.download(pkg, os.path.join(home, "download"), MAX_SIZE, progress)
        shutil.rmtree(new, ignore_errors=True)
        os.makedirs(new)
        unpack(archive, new)
        exe = _program(new)
        r = runner([exe, "--version"], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise OSError("llama-server does not run on this computer: " + ((r.stderr or r.stdout).strip()[-300:] or "exit code %d" % r.returncode))
        shutil.rmtree(final, ignore_errors=True)
        os.rename(new, final)
        return os.path.join(final, os.path.relpath(exe, new))
    except (subprocess.SubprocessError, tarfile.TarError) as e:
        raise OSError(str(e))
    finally:
        shutil.rmtree(os.path.join(home, "download"), ignore_errors=True)
        shutil.rmtree(new, ignore_errors=True)
