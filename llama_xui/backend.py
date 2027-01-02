"""llama-server XUI backend: a tiny, dependency-free HTTP API + page for a systemd-managed llama-server.

Runs inside the GTK app process (see app.py) or standalone through the legacy xui.py shim."""
import glob
import hashlib
import http.client
import json
import os
import re
import shutil
import shlex
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, network, remote, startup
from . import paths as paths_mod
from . import svc, trouble, updater

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
CFG_DEFAULTS = {"service": "llama-server", "api_host": "127.0.0.1", "api_port": 8080, "gui_port": 27184,
                "model_dirs": ["~/llama-models", "~/.cache/huggingface/hub"], "download_dir": "~/llama-models"}

# Set by init(); module-level because the request handlers are plain functions.
P = None          # paths_mod.Paths
CFG = dict(CFG_DEFAULTS)
SERVICE = CFG["service"]
GUI_PORT = CFG["gui_port"]
MODE = {"dev": False, "legacy": False}


# ---------- updates: the package can be replaced on disk while the app keeps running in the tray ----------
_STATIC = {}           # page and icon as they were when this process started
RESTART_HOOK = None    # set by the app: restart the window process (never the server)


def static_file(name):
    """Keep serving the page that belongs to the running code, not a newer one from disk. The dev copy re-reads."""
    if MODE["dev"] or name not in _STATIC:
        with open(os.path.join(STATIC, name), "rb") as f:
            _STATIC[name] = f.read()
    return _STATIC[name]


def update_available(init_py=os.path.join(HERE, "__init__.py"), settle=5):
    """Version now installed, if it is not the one running; else None. Waits a moment so dpkg can finish unpacking."""
    try:
        if time.time() - os.stat(init_py).st_ctime < settle:
            return None
        with open(init_py) as f:
            m = re.search(r'^__version__ = "([^"]+)"', f.read(), re.M)
    except OSError:
        return None
    return m.group(1) if m and m.group(1) != __version__ else None


def app_restart():
    if RESTART_HOOK is None:
        return {"ok": False, "message": "Close the app and open it again."}
    if _SETUP["state"] == "running":
        return {"ok": False, "message": "Setup is still running. Try again when it has finished."}
    RESTART_HOOK()
    return {"ok": True, "message": ""}


def app_update():
    """Install the release the last check found, then start the new version."""
    if _SETUP["state"] == "running":
        return {"ok": False, "message": "Setup is still running. Try again when it has finished."}
    return updater.start(os.path.join(P.state_dir, "update"), RESTART_HOOK)


def load_config(paths):
    cfg = dict(CFG_DEFAULTS)
    try:
        with open(paths.config_json) as f:
            cfg.update(json.load(f))
    except FileNotFoundError:
        pass
    return cfg


def init(paths, gui_port=None, dev=False, legacy=False):
    """Bind the backend to a set of directories. Call before serving."""
    global P, CFG, SERVICE, GUI_PORT
    P = paths
    CFG = load_config(paths)
    SERVICE = CFG.get("service", "llama-server")
    GUI_PORT = int(gui_port or CFG.get("gui_port", 27184))
    MODE.update(dev=dev, legacy=legacy)
    _GMETA.clear()
    remote_stop()
    dl_load()
    for name in ("index.html", "login.html", "favicon.svg"):
        static_file(name)


def prepare_startup():
    """Once per app start. Settle the startup preference (off for anyone who never chose) and drop the old flag.
    A server that is already up gets its current mode recorded, so a crash does not change what it is doing."""
    if startup.read_session(P) is None:
        si = service_info()
        argv = cmdline(si["pid"]) if si["pid"] else []
        if argv:
            startup.write_session(P, "idle" if is_idle(argv) else "model")
    if startup.KEY not in CFG:
        set_load_on_start(False)
    try:
        os.remove(P.start_idle)
    except FileNotFoundError:
        pass


def is_idle(argv):
    return startup.IDLE_FLAG in argv


def set_load_on_start(on):
    startup.save_config_key(P, startup.KEY, bool(on))
    CFG[startup.KEY] = bool(on)


def load_at_open(runner=None):
    """Opening the app loads the last model if the user asked for that and the server is stopped.
    Returns None when there is nothing to do, else the result of the start."""
    sel = read_sel()
    if CFG.get(startup.KEY) is not True or not sel or sel["kind"] != "file" or not os.path.isfile(sel["value"]):
        return None
    if (trouble.read(P) or {}).get("stopped"):     # it was stopped because it kept failing: the user decides
        return None
    si = service_info()
    if not si["wrapper"] or si["active"] != "inactive":
        return None
    return control("start", runner=runner)


LOGIN_HOOK = None      # set by the app: (get, set) for the "Start at login" entry; None in the development copy


def check_updates_on():
    return updater.supported() and CFG.get(updater.KEY) is not False


def settings_get():
    return {"load_on_start": CFG.get(startup.KEY) is True, "start_at_login": LOGIN_HOOK[0]() if LOGIN_HOOK else None,
            "check_updates": check_updates_on() if updater.supported() else None}


def settings_set(body):
    """Change the settings that are present in body; returns the settings as they are now."""
    for k, v in body.items():
        if k not in ("load_on_start", "start_at_login", updater.KEY) or not isinstance(v, bool):
            raise ValueError("Unknown setting: %s" % k)
    if "start_at_login" in body:
        if not LOGIN_HOOK:
            raise ValueError("Start at login is not available in this copy")
        LOGIN_HOOK[1](body["start_at_login"])
    if "load_on_start" in body:
        set_load_on_start(body["load_on_start"])
    if updater.KEY in body:
        startup.save_config_key(P, updater.KEY, body[updater.KEY])
        CFG[updater.KEY] = body[updater.KEY]
    return {"ok": True, **settings_get()}


def is_mmproj(name):
    """Vision projector files are named mmproj-*.gguf or *-mmproj.gguf depending on the uploader."""
    return "mmproj" in name.lower()


def run(cmd, timeout=10):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr)
    except Exception as e:
        return 1, str(e)


def http_json(path, timeout=1.5, port=None, key=None):
    url = f"http://{CFG.get('api_host', '127.0.0.1')}:{port or CFG.get('api_port', 8080)}{path}"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + key} if key else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None


# ---------- service / config ----------
def service_info():
    d = svc.show(SERVICE)
    es = d.get("ExecStart", "")
    info = {"active": d.get("ActiveState", "unknown"), "sub": d.get("SubState", ""),
            "pid": int(d.get("MainPID") or 0),
            "wrapper": svc.is_ours(es) or (MODE["legacy"] and "run-llama.sh" in es),
            "unit_file": d.get("FragmentPath", ""), "uptime": None}
    info["name"] = SERVICE
    info["setup"] = "done" if info["wrapper"] else svc.setup_state(d)
    try:
        mono = int(d.get("ActiveEnterTimestampMonotonic") or 0)
        if mono and info["active"] == "active":
            info["uptime"] = int(time.clock_gettime(time.CLOCK_MONOTONIC) - mono / 1e6)
    except Exception:
        pass
    return info


def cmdline(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return [a.decode() for a in f.read().split(b"\0") if a]
    except Exception:
        return []


def pair_args(argv):
    """['--a','1','--b'] -> [{'flag':'--a','value':'1'},{'flag':'--b','value':''}]"""
    out, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("-") and not re.fullmatch(r"-\d+(\.\d+)?", a):
            if i + 1 < len(argv) and (not argv[i + 1].startswith("-") or re.fullmatch(r"-\d+(\.\d+)?", argv[i + 1])):
                out.append({"flag": a, "value": argv[i + 1]}); i += 2; continue
            out.append({"flag": a, "value": ""})
        else:
            out.append({"flag": "", "value": a})
        i += 1
    return out


def running_port(argv):
    for i, a in enumerate(argv):
        if a == "--port" and i + 1 < len(argv):
            return int(argv[i + 1])
    return CFG.get("api_port", 8080)


def get_config():
    si = service_info()
    argv = cmdline(si["pid"]) if si["pid"] else []
    _, unit = run(["systemctl", "cat", SERVICE])
    return {"service": SERVICE, "unit_file": si["unit_file"], "unit_text": unit,
            "running_args": pair_args(argv[1:]) if argv else [],
            "running_cmd": " ".join(argv), "gui_config": CFG, "gui_config_path": P.config_json}


# ---------- models ----------
def human_dir(p):
    return p  # full absolute path, so it can be pasted into a file manager


def open_folder(path):
    """Open a folder in the desktop file manager. Only folders inside the configured model dirs."""
    real = os.path.realpath(path)
    roots = [os.path.realpath(os.path.expanduser(d)) for d in CFG.get("model_dirs", [])]
    if not os.path.isdir(real) or not any(real == r or real.startswith(r + os.sep) for r in roots):
        return {"ok": False, "message": "Not a model folder"}
    try:
        subprocess.Popen(["xdg-open", real], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return {"ok": True, "message": "Opened " + real}
    except Exception as e:
        return {"ok": False, "message": str(e)}


def delete_model(path):
    """Delete a .gguf inside the configured model dirs (and its symlink target, e.g. HF cache blobs). Refuses the loaded model."""
    roots = [os.path.realpath(os.path.expanduser(d)) for d in CFG.get("model_dirs", [])]
    inside = lambda r: any(r.startswith(x + os.sep) for x in roots)
    real = os.path.realpath(path)
    if not path.lower().endswith(".gguf") or not os.path.isfile(real) or not inside(os.path.realpath(os.path.dirname(path))):
        return {"ok": False, "message": "Not a model file inside a model folder"}
    lp = (get_status()["props"] or {}).get("model_path")
    if lp and os.path.realpath(lp) == real:
        return {"ok": False, "message": "Model is loaded; stop the server first"}
    try:
        if os.path.islink(path):
            os.remove(path)
            if inside(real):
                os.remove(real)
        else:
            os.remove(path)
        _GMETA.clear()
        return {"ok": True, "message": "Deleted " + os.path.basename(path)}
    except Exception as e:
        return {"ok": False, "message": str(e)}


# ---------- GGUF metadata header (local model capabilities) ----------
GGUF_FTYPE = {0: "f32", 1: "f16", 2: "q4_0", 3: "q4_1", 4: "q5_0", 5: "q5_1", 6: "q8_0", 7: "q8_1",
              8: "q2_K", 9: "q3_K_S", 10: "q3_K_M", 11: "q3_K_L", 12: "q4_K_S", 13: "q4_K_M",
              14: "q5_K_S", 15: "q5_K_M", 16: "q6_K", 17: "iq2_xxs", 18: "iq2_xs", 19: "iq2_s",
              20: "iq2_m", 21: "iq3_xxs", 22: "iq1_s", 23: "tq1_0", 24: "tq2_0", 25: "iq4_nl",
              26: "iq3_s", 27: "iq2_l", 28: "iq4_xs", 29: "iq4_s", 30: "iq1_m", 31: "bf16",
              32: "iq1_l", 33: "iq3_m", 34: "iq2_m"}
_GGUF_VAL = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 8: "<Q", 9: "<q", 10: "<d"}
_QNAME = re.compile(r"(BF16|F16|F32|(?:UD-)?(?:IQ\d+|TQ\d+|Q\d+)(?:_[A-Z0-9]+)*)", re.I)
_PARAMS = re.compile(r"(?<![A-Za-z0-9])(E\d+B|\d+(?:\.\d+)?B(?:-A\d+(?:\.\d+)?B)?)", re.I)


def parse_gguf_meta(path, cap=1 << 18):
    """Read the GGUF metadata header (first `cap` bytes) without loading the whole file.

    Returns the keys we care about (arch, size label, quant type, context, MoE experts)
    or {} if the file is not a readable GGUF. Never raises."""
    try:
        with open(path, "rb") as f:
            buf = f.read(cap)
        if len(buf) < 24 or buf[:4] != b"GGUF":
            return {}
        ver, = struct.unpack_from("<I", buf, 4)
        if ver not in (2, 3):
            return {}
        kv_count, = struct.unpack_from("<Q", buf, 16)
        off, pad = 24, (4 if ver == 2 else 8)
        align = lambda o: (o + pad - 1) // pad * pad
        meta = {}
        for _ in range(kv_count):
            off = align(off)
            if off + 8 > len(buf):
                break
            klen, = struct.unpack_from("<Q", buf, off)
            if klen > 1 << 20 or off + 8 + klen > len(buf):
                break
            key = buf[off + 8:off + 8 + klen].decode("utf-8", "replace")
            off = align(off + 8 + klen)
            if off + 4 > len(buf):
                break
            vt, = struct.unpack_from("<I", buf, off)
            off += 4
            if vt in _GGUF_VAL:
                fmt = _GGUF_VAL[vt]
                off = align(off)
                if off + struct.calcsize(fmt) > len(buf):
                    break
                (meta[key],) = struct.unpack_from(fmt, buf, off)
                off += struct.calcsize(fmt)
            elif vt == 11:  # string
                off = align(off)
                if off + 8 > len(buf):
                    break
                slen, = struct.unpack_from("<Q", buf, off)
                if slen > 1 << 20 or off + 8 + slen > len(buf):
                    break
                meta[key] = buf[off + 8:off + 8 + slen].decode("utf-8", "replace")
                off += 8 + slen
            elif vt == 12:  # array: skip, we only need scalars and strings
                off = align(off)
                if off + 12 > len(buf):
                    break
                (cnt,) = struct.unpack_from("<Q" if ver == 3 else "<I", buf, off)
                (et,) = struct.unpack_from("<I", buf, off + (8 if ver == 3 else 4))
                off += (8 if ver == 3 else 4) + 4
                if et in _GGUF_VAL:
                    if cnt > 1 << 26:
                        break
                    off = align(off) + cnt * struct.calcsize(_GGUF_VAL[et])
                    if off > len(buf):
                        break
                elif et == 11:
                    for _i in range(min(cnt, 1 << 20)):
                        off = align(off)
                        if off + 8 > len(buf):
                            break
                        slen, = struct.unpack_from("<Q", buf, off)
                        if slen > 1 << 20 or off + 8 + slen > len(buf):
                            break
                        off += 8 + slen
                    if off > len(buf):
                        break
                else:
                    break
            else:
                break
        arch = meta.get("general.architecture")
        out = {"arch": arch, "name": meta.get("general.name"), "size_label": meta.get("general.size_label"),
               "file_type": meta.get("general.file_type"), "ctx": None, "experts": None, "expert_active": None}
        if arch:
            out["ctx"] = meta.get(arch + ".context_length")
            out["experts"] = meta.get(arch + ".expert_count")
            out["expert_active"] = meta.get(arch + ".expert_used_count")
        return out
    except Exception:
        return {}


_GMETA = {}  # (realpath, size, mtime) -> parsed header; /api/models is polled, so keep it cheap


def gguf_meta(path):
    try:
        st = os.stat(path)
        key = (os.path.realpath(path), st.st_size, st.st_mtime)
    except OSError:
        return {}
    hit = _GMETA.get(key)
    if hit is not None:
        return hit
    if len(_GMETA) > 512:
        _GMETA.clear()
    m = parse_gguf_meta(path)
    _GMETA[key] = m
    return m


def quant_from_name(name):
    m = _QNAME.search(name)
    return m.group(1).upper() if m else None


def human_ctx(n):
    if not isinstance(n, int) or n <= 0:
        return None
    if n % 1000000 == 0:
        return str(n // 1000000) + "M"
    if n % 1000 == 0:
        return str(n // 1000) + "K"
    if n % 1024 == 0:
        return str(n // 1024) + "K"
    return str(n)


def model_caps(name, real, sibling_mmproj):
    """Capability data for a local .gguf: header metadata + filename heuristics."""
    meta = gguf_meta(real)
    ft = meta.get("file_type")
    quant = GGUF_FTYPE.get(ft) if isinstance(ft, int) and ft != 0 else None
    if not quant:
        quant = quant_from_name(name)
    params = meta.get("size_label")
    if not params:
        m = _PARAMS.search(name)
        params = m.group(1).upper() if m else None
    toks = re.split(r"[^a-z0-9]+", name.lower())
    caps = []
    if is_mmproj(name) or sibling_mmproj:
        caps.append("vision")
    if any("coder" in t or "coding" in t or "code" in t or "agent" in t for t in toks):
        caps.append("code")
    if any(t == "it" or "instruct" in t or "chat" in t for t in toks):
        caps.append("instruct")
    if (meta.get("experts") or 0) > 1 or re.search(r"(?<![A-Za-z0-9])A\d+(?:\.\d+)?B(?![A-Za-z0-9])", name):
        caps.append("moe")
    return {"quant": quant, "params": params, "ctx": human_ctx(meta.get("ctx")), "caps": caps}


def scan_models(loaded_path):
    seen, groups = set(), []
    loaded_real = os.path.realpath(loaded_path) if loaded_path else None
    spec = machine_specs()
    sdb = _speed_load()
    for d in CFG.get("model_dirs", []):
        root = os.path.expanduser(d)
        g = {"dir": root, "label": human_dir(root), "exists": os.path.isdir(root), "files": [], "total": 0}
        if g["exists"]:
            for cur, dirs, files in os.walk(root, followlinks=True):
                dirs[:] = [x for x in dirs if x not in ("blobs", ".git", ".cache")]
                ggufs = [x for x in files if x.lower().endswith(".gguf")]
                sibling_mm = any(is_mmproj(x) for x in ggufs)
                for f in ggufs:
                    p = os.path.join(cur, f)
                    try:
                        real = os.path.realpath(p)
                        st = os.stat(real)
                    except OSError:
                        continue
                    if real in seen:
                        continue
                    seen.add(real)
                    size = st.st_size
                    g["total"] += size
                    d = {"name": f, "folder": human_dir(cur), "path": p, "size": size,
                         "mmproj": is_mmproj(f),
                         "loaded": loaded_real == real,
                         "mtime": int(st.st_mtime)}
                    d.update(model_caps(f, real, sibling_mm))
                    if not d["mmproj"]:
                        d["fit"] = fit_for(size, spec)
                        d["speed"] = speed_avgs(sdb, real)
                    g["files"].append(d)
            g["files"].sort(key=lambda x: (x["mmproj"], x["name"].lower()))
        groups.append(g)
    return groups


# ---------- GPU (amdgpu sysfs; no rocm-smi needed) ----------
def rd(path, conv=int):
    try:
        with open(path) as f:
            return conv(f.read().strip())
    except Exception:
        return None


def get_gpus():
    gpus = []
    for dev in glob.glob("/sys/class/drm/card[0-9]*/device"):
        total = rd(dev + "/mem_info_vram_total")
        if not total:
            continue
        hw = (glob.glob(dev + "/hwmon/hwmon*") or [None])[0]
        g = {"card": dev.split("/")[4], "vram_total": total, "vram_used": rd(dev + "/mem_info_vram_used"),
             "gtt_used": rd(dev + "/mem_info_gtt_used"), "gtt_total": rd(dev + "/mem_info_gtt_total"),
             "busy": rd(dev + "/gpu_busy_percent"), "temp": None, "power": None, "power_cap": None, "sclk": None}
        if hw:
            t = rd(hw + "/temp1_input"); g["temp"] = t / 1000 if t is not None else None
            p = rd(hw + "/power1_average") or rd(hw + "/power1_input"); g["power"] = p / 1e6 if p else None
            c = rd(hw + "/power1_cap"); g["power_cap"] = c / 1e6 if c else None
            f = rd(hw + "/freq1_input"); g["sclk"] = f / 1e6 if f else None
        g["name"] = rd(dev + "/product_name", str) or rd(dev + "/../../device/product_name", str) or g["card"]
        gpus.append(g)
    gpus.sort(key=lambda x: -x["vram_total"])  # discrete GPU first
    return gpus


# ---------- system RAM (on APUs such as Ryzen AI Max the models live here) ----------
def _kib(text, key):
    m = re.search(r"^%s:\s+(\d+) (KiB|kB|MiB)" % key, text, re.M)
    return int(m.group(1)) << (20 if m.group(2) == "MiB" else 10) if m else 0


def service_pids(pid, proc="/proc", cgroups="/sys/fs/cgroup"):
    """Every process of the service pid belongs to: in router mode each model is a process of its own."""
    m = re.search(r"^0::(/.+\.service)$", rd("%s/%d/cgroup" % (proc, pid), str) or "", re.M)
    members = rd(cgroups + m.group(1) + "/cgroup.procs", str) if m else None
    return [int(p) for p in members.split()] if members else [pid]


def get_memory(pid, proc="/proc", cgroups="/sys/fs/cgroup"):
    """System RAM in bytes. "process" and "gpu" are the model server's own: its private and shared memory, and system RAM the
    GPU holds for it (GTT). Mapped model files are left out: they are cache that "used" does not count either. They are None when the server is not running or not readable."""
    info = rd(proc + "/meminfo", str) or ""
    total = _kib(info, "MemTotal")
    out = {"total": total or None, "used": total - _kib(info, "MemAvailable") if total else None, "process": None, "gpu": None}
    if not pid:
        return out
    clients = {}
    for p in service_pids(pid, proc, cgroups):
        status = rd("%s/%d/status" % (proc, p), str)
        if status:
            out["process"] = (out["process"] or 0) + _kib(status, "RssAnon") + _kib(status, "RssShmem")
        for f in glob.glob("%s/%d/fdinfo/*" % (proc, p)):
            t = rd(f, str)
            cid = t and re.search(r"^drm-client-id:\s+(\d+)", t, re.M)
            if cid:   # the same GPU client can be open on several descriptors
                dev = re.search(r"^drm-pdev:\s+(\S+)", t, re.M)
                clients[(dev and dev.group(1), cid.group(1))] = _kib(t, "drm-memory-gtt")
    if clients:
        out["gpu"] = sum(clients.values())
    return out


# ---------- request timings from journal ----------
_T = {"at": 0, "data": []}
_TL = threading.Lock()
RX = re.compile(r"^(\S+) .*?task (\d+) \|\s+(prompt eval|eval|total) time =\s+([\d.]+) ms /\s+(\d+) tokens"
                r"(?:.*?([\d.]+) tokens per second)?")


def journal_lines(n):
    rc, out = run(["journalctl", "-u", SERVICE, "-n", str(n), "--no-pager", "-o", "short-iso"], timeout=8)
    return out.splitlines() if rc == 0 else []


def get_requests():
    with _TL:
        if time.time() - _T["at"] < 2:
            return _T["data"]
        reqs = {}
        for line in journal_lines(1500):
            m = RX.match(line)
            if not m:
                continue
            ts, task, kind, ms, toks, tps = m.groups()
            r = reqs.setdefault(task, {"task": int(task), "ts": ts})
            r["ts"] = ts
            if kind == "prompt eval":
                r.update(prompt_tokens=int(toks), prompt_tps=float(tps or 0))
            elif kind == "eval":
                r.update(gen_tokens=int(toks), gen_tps=float(tps or 0))
            else:
                r.update(total_ms=float(ms), total_tokens=int(toks))
        data = [r for r in reqs.values() if "total_tokens" in r][-40:]
        _T.update(at=time.time(), data=data)
        return data


# ---------- Per-model speed history (last 50 requests per model, persisted; the journal itself is short-lived) ----------
SPEED_KEEP = 50
_SP = threading.Lock()


def _speed_load():
    try:
        with open(P.speed_file) as f:
            return json.load(f)
    except Exception:
        return {}


def speed_ingest(model_path, reqs):
    if not model_path or not reqs:
        return
    key = os.path.realpath(model_path)
    with _SP:
        db = _speed_load()
        runs = db.setdefault(key, [])
        seen = {r["k"] for r in runs}
        new = False
        for r in reqs:
            k = "%s|%s" % (r["ts"], r["task"])
            if k in seen or not (r.get("prompt_tps") or r.get("gen_tps")):
                continue
            runs.append({"k": k, "pt": r.get("prompt_tokens", 0), "ptps": r.get("prompt_tps", 0),
                         "gt": r.get("gen_tokens", 0), "gtps": r.get("gen_tps", 0)})
            new = True
        if new:
            runs.sort(key=lambda r: r["k"])
            db[key] = runs[-SPEED_KEEP:]
            tmp = P.speed_file + ".tmp"
            with open(tmp, "w") as f:
                json.dump(db, f)
            os.replace(tmp, P.speed_file)


def speed_avgs(db, real):
    # token-weighted: total tokens / total time, so tiny cached prompts do not skew the average
    def avg(tk, tps):
        rs = [(r[tk], r[tps]) for r in db.get(real, []) if r.get(tps) and r.get(tk)]
        t = sum(a / b for a, b in rs)
        return round(sum(a for a, _ in rs) / t, 1) if t else None
    runs = db.get(real, [])
    if not runs:
        return None
    return {"prefill": avg("pt", "ptps"), "gen": avg("gt", "gtps"), "runs": len(runs)}


# ---------- Important events from the journal (crashes, restarts, model loads, finished chats) ----------
EV_GREP = ("Started |Stopped |Main process exited|Scheduled restart|OOM killer|print_timing|model loaded|run-llama: |llama-xui service-run: |"
           "couldn.t bind|invalid argument|out of memory|failed to allocate|BlockAllocator|HSA exception|failed to create|failed to load|SIGSEGV|SIGABRT|Killed")
EV_LAUNCH = ("run-llama: ", "llama-xui service-run: ")  # old and new entry point; both can be in the last 7 days
EV_LINE = re.compile(r"^(\S+) \S+ (\S+?)(?:\[\d+\])?: (.*)$")
EV_DONE = re.compile(r"print_timing: id\s+\d+ \| task (\d+) \|\s+total time =\s*([\d.]+) ms /\s*(\d+) tokens")
EV_EXIT = re.compile(r"Main process exited, code=(\w+), status=(\S+)")
EV_RESTART = re.compile(r"restart counter is at (\d+)")
EV_ERR = [  # (priority, regex, cause shown with a crash, kind for trouble.py); highest priority seen during a run wins
    (3, re.compile(r"error: (invalid argument: \S+|.*unknown.*)"), None, "arg"),
    (3, re.compile(r"couldn.t bind HTTP server socket"), "the port is already in use by another program", "port"),
    (2, re.compile(r"out of memory|HSA exception|failed to allocate"), "GPU out of memory (lower context, KV cache or GPU layers)", "vram"),
    (1, re.compile(r"failed to (?:create_?context|load model)"), "failed to create context / load model", None),
    (1, re.compile(r"SIGSEGV|SIGABRT|Killed"), None, None),
]
_EV = {"at": 0, "data": None}


def model_name(cmd):
    m = re.search(r"--alias (\S+)", cmd) or re.search(r" -m (\S+)", cmd)
    return os.path.basename(m.group(1)) if m else "model"


def parse_events(lines):
    ev, model, err = [], None, (0, "", None)
    for ln in lines:
        m = EV_LINE.match(ln)
        if not m:
            continue
        ts, proc, msg = m.groups()
        if proc == "systemd":
            if msg.startswith("Started "):
                ev.append({"ts": ts, "kind": "start", "level": "info", "title": "Service started", "detail": ""})
            elif msg.startswith("Stopped "):
                ev.append({"ts": ts, "kind": "stop", "level": "info", "title": "Service stopped", "detail": ""})
            elif "Main process exited" in msg:
                x = EV_EXIT.search(msg)
                code, st = (x.group(1), x.group(2)) if x else ("exited", "?")
                title = "Crashed (exit %s)" % st if code == "exited" else "Killed (%s)" % st
                ev.append({"ts": ts, "kind": "crash", "level": "error", "title": title, "detail": err[1], "why": err[2]})
                err = (0, "", None)
            elif "OOM killer" in msg:
                err = (4, "kernel OOM killer: the system ran out of RAM", "ram")  # shown as the cause of the "Killed" row that follows
            elif "Scheduled restart" in msg:
                x = EV_RESTART.search(msg)
                ev.append({"ts": ts, "kind": "restart", "level": "warn", "title": "Auto-restart", "detail": "attempt #" + (x.group(1) if x else "?")})
            continue
        if msg.startswith("llama-xui service-run: gave up"):
            ev.append({"ts": ts, "kind": "gaveup", "level": "error", "title": "Stopped retrying", "detail": msg.split(": ", 1)[1]})
            continue
        if msg.startswith(EV_LAUNCH):
            model = None if "router mode" in msg else model_name(msg)
            err = (0, "", None)
            continue
        x = EV_DONE.search(msg)
        if x:
            sec = float(x.group(2)) / 1000
            ev.append({"ts": ts, "kind": "chat", "level": "ok", "title": "Chat completed",
                       "detail": "%s tokens in %s" % (format(int(x.group(3)), ","), ("%.1f s" % sec) if sec < 120 else "%.1f min" % (sec / 60))})
        elif "model loaded" in msg:
            ev.append({"ts": ts, "kind": "loaded", "level": "ok", "title": "Model ready", "detail": model or ""})
        else:
            for pr, rx, cause, why in EV_ERR:
                y = rx.search(msg)
                if y and pr > err[0]:
                    err = (pr, cause or y.group(1) if y.groups() else cause or msg[-120:], why)
                    break
    # collapse crash loops: crash, [start|restart]*, same crash ... -> one row with a count
    out, pend = [], []
    for e in ev:
        if e["kind"] in ("start", "restart") and out and out[-1]["kind"] == "crash":
            pend.append(e)
            continue
        last = out[-1] if out else None
        if e["kind"] == "crash" and last and last["kind"] == "crash" and last["title"] == e["title"] and last["detail"] == e["detail"]:
            last["count"] = last.get("count", 1) + 1
            last["ts_last"] = e["ts"]
            pend = []
            continue
        out.extend(pend)
        pend = []
        out.append(e)
    out.extend(pend)
    return out


def get_events():
    if _EV["data"] is not None and time.time() - _EV["at"] < 3:
        return _EV["data"]
    rc, text = run(["journalctl", "-u", SERVICE, "--since", "-7d", "--no-pager", "-o", "short-iso", "-g", EV_GREP], timeout=20)
    events = parse_events(text.splitlines()) if rc == 0 else []
    data = {"events": events[::-1][:300], "total": len(events), "days": 7}
    _EV.update(at=time.time(), data=data)
    return data


def lan_ip():
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as k:
            k.connect(("10.255.255.255", 1))  # no packet is sent; just picks the outbound interface
            return k.getsockname()[0]
    except Exception:
        return None


NO_CHAT = ("--no-webui", "--no-ui")     # llama-server without its chat page


def chat_url(argv, port):
    """llama-server's own chat page, or None when it was started without one."""
    if any(f in argv for f in NO_CHAT):
        return None
    prefix = (network.arg(argv, "--api-prefix") or "").strip("/")
    return "http://%s:%d/%s" % (CFG.get("api_host", "127.0.0.1"), port, prefix + "/" if prefix else "")


def endpoints(argv, port, props):
    ip = lan_ip() if network.is_shared(network.arg(argv, "--host")) else None
    out = {"local": f"http://127.0.0.1:{port}/v1", "lan": None, "chat": chat_url(argv, port),
           "model": (props or {}).get("model_alias"), "api_key": bool(network.arg(argv, "--api-key") or network.arg(argv, "--api-key-file"))}
    if ip:
        out["lan"] = f"http://{ip}:{port}/v1"
    return out


# ---------- status ----------
def _has_binary():
    from . import setup
    try:
        return bool(setup.binary(P))
    except (OSError, ValueError):
        return True   # unreadable settings are another problem, with its own message


def get_status():
    si = service_info()
    argv = cmdline(si["pid"]) if si["pid"] else []
    port = running_port(argv)
    if si.get("setup") == "done" and not (MODE["dev"] or MODE["legacy"]) and not _has_binary():
        si["setup"] = "no-binary"
    st = {"service": si, "state": "stopped", "props": None, "slots": None, "gpus": get_gpus(),
          "memory": get_memory(si["pid"]),
          "requests": [], "api": f"http://{CFG.get('api_host', '127.0.0.1')}:{port}"}
    if si["active"] == "active":
        code, _ = http_json("/health", port=port)
        st["state"] = "loading" if code != 200 else "idle" if is_idle(argv) else "running"
        if st["state"] == "running":  # an idle server has no model to describe, and answers /slots with an error
            key = running_key(si["pid"], argv)
            _, props = http_json("/props", timeout=3, port=port, key=key)
            if props:
                props.pop("chat_template", None); props.pop("chat_template_caps", None)
                st["props"] = props
            _, st["slots"] = http_json("/slots", port=port, key=key)
    elif si["active"] in ("activating", "reloading"):
        st["state"] = "loading"
    elif si["active"] == "failed":
        st["state"] = "failed"
    st["requests"] = get_requests()
    if st["props"]:
        speed_ingest(st["props"].get("model_path"), st["requests"])
    st["selected"] = read_sel()
    st["endpoints"] = endpoints(argv, port, st["props"])
    st["trouble"] = get_trouble(st["state"])
    st["dev"] = MODE["dev"]
    st["version"], st["update"] = __version__, update_available()
    st["release"] = None if st["update"] else updater.available()   # already installed: only the restart is left
    return st


def get_models():
    st = get_status()
    lp = (st["props"] or {}).get("model_path")
    return {"groups": scan_models(lp), "loaded_path": lp}


# ---------- Hugging Face: search + download into the model folder ----------
HF = "https://huggingface.co"
DL_TIMEOUT = 30
HF_REPO = re.compile(r"(?!\.)[\w.-]+/(?!\.)[\w.-]+")
SHARD = re.compile(r"^(.*)-(\d{5})-of-(\d{5})\.gguf$", re.I)
DOWNLOADS, DL_LOCK, DL_SEQ = {}, threading.Lock(), [0]


def dest_root():
    return os.path.realpath(os.path.expanduser(CFG.get("download_dir") or CFG["model_dirs"][0]))


def hf_get(path, timeout=20):
    req = urllib.request.Request(HF + path, headers={"User-Agent": "llama-xui"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def hf_search(q, sort):
    sort = sort if sort in ("downloads", "likes", "lastModified", "trendingScore") else "downloads"
    qs = urllib.parse.urlencode({"search": q, "filter": "gguf", "sort": sort, "direction": -1, "limit": 30})
    return [{"id": m.get("id"), "downloads": m.get("downloads"), "likes": m.get("likes"),
             "updated": m.get("lastModified") or m.get("createdAt")} for m in hf_get("/api/models?" + qs)]


def machine_specs():
    gpus = get_gpus()
    vram = gpus[0]["vram_total"] if gpus else 0
    ram = 0
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemTotal:"):
                ram = int(line.split()[1]) * 1024
    except OSError:
        pass
    return {"vram": vram, "ram": ram, "gpu": gpus[0]["name"] if gpus else None}


def fit_for(size, spec):
    """Rough 'will it run well' verdict from file size vs VRAM/RAM (KV cache and context not modelled exactly)."""
    G = 1 << 30
    vram, ram = spec["vram"], spec["ram"]
    head = vram - size - 1.0 * G  # ~1 GB for compute buffers / desktop
    if vram and head >= 3 * G:
        return {"level": "good", "label": "Runs well", "note": "Fits fully in VRAM, about %.0f GB left for context" % (head / G)}
    if vram and head >= 0.5 * G:
        return {"level": "tight", "label": "Tight", "note": "Fits in VRAM but only about %.1f GB left for context: use a smaller context or KV cache" % (head / G)}
    if size <= vram + 0.7 * ram:
        return {"level": "partial", "label": "Slow", "note": "Too big for VRAM alone: partial GPU offload, the rest runs from system RAM (much slower)"}
    return {"level": "no", "label": "Too large", "note": "Larger than VRAM plus usable RAM"}


def hf_files(repo):
    """GGUF files of a repo; split sets (-00001-of-0000N) are grouped into one entry."""
    if not HF_REPO.fullmatch(repo):
        raise ValueError("bad repo id")
    tree = hf_get("/api/models/%s/tree/main?recursive=true" % urllib.parse.quote(repo, safe="/"))
    items = [{"path": e["path"], "size": (e.get("lfs") or {}).get("size", e.get("size", 0)),
              "hash": (e.get("lfs") or {}).get("oid", "")}      # the file's SHA-256
             for e in tree if e.get("type") == "file" and e["path"].lower().endswith(".gguf")]
    groups, sets = [], {}
    for it in items:
        m = SHARD.match(it["path"])
        if m:
            sets.setdefault((m.group(1), m.group(3)), []).append(it)
        else:
            groups.append({"name": os.path.basename(it["path"]), "paths": [it["path"]], "size": it["size"],
                           "hashes": {it["path"]: it["hash"]}})
    for (base, n), its in sets.items():
        its.sort(key=lambda x: x["path"])
        groups.append({"name": "%s (%d parts)" % (os.path.basename(base), len(its)), "paths": [i["path"] for i in its],
                       "size": sum(i["size"] for i in its), "sizes": {i["path"]: i["size"] for i in its},
                       "hashes": {i["path"]: i["hash"] for i in its}})
    root, spec = dest_root(), machine_specs()
    for g in groups:
        g["fit"] = None if is_mmproj(os.path.basename(g["paths"][0])) else fit_for(g["size"], spec)
        g["mmproj"] = is_mmproj(os.path.basename(g["paths"][0]))
        g["have"] = all(os.path.exists(os.path.join(root, repo, p)) for p in g["paths"])
        g.setdefault("sizes", {g["paths"][0]: g["size"]})
    groups.sort(key=lambda g: (g["mmproj"], g["size"]))
    return groups


# Unfinished downloads are kept in P.downloads, so they can be listed and resumed after the app was closed. The bytes
# themselves are in <file>.part; how far a download got is always read from the disk, never from the saved record.
DL_SAVED = ("repo", "name", "paths", "sizes", "hashes", "total", "root")


class DlPaused(Exception):
    pass


class DlNetwork(Exception):
    pass


def dl_save():
    """Write the unfinished downloads. Call with DL_LOCK held. Failing to write must not stop a download."""
    try:
        P.makedirs()
        tmp = P.downloads + ".tmp"
        with open(tmp, "w") as f:
            json.dump([{k: d[k] for k in DL_SAVED} for d in DOWNLOADS.values() if d["state"] != "done"], f)
        os.replace(tmp, P.downloads)
    except OSError as e:
        sys.stderr.write("downloads: %s\n" % e)


def dl_new(saved, state):
    DL_SEQ[0] += 1
    rec = {**saved, "id": DL_SEQ[0], "done": 0, "speed": 0, "state": state, "error": "", "cancel": False, "checking": False}
    DOWNLOADS[rec["id"]] = rec
    return rec


def dl_valid(d):
    try:
        return bool(HF_REPO.fullmatch(d["repo"]) and isinstance(d["name"], str) and os.path.isabs(d["root"]) and d["paths"]
                    and all(p.lower().endswith(".gguf") and type(d["sizes"][p]) is int and isinstance(d["hashes"][p], str) for p in d["paths"])
                    and d["total"] == sum(d["sizes"][p] for p in d["paths"]))
    except (KeyError, TypeError, AttributeError):
        return False


def dl_load():
    """List what an earlier run left unfinished, as paused. Nothing is downloaded until the user resumes it."""
    with DL_LOCK:
        DOWNLOADS.clear()
        try:
            with open(P.downloads) as f:
                saved = json.load(f)
        except (OSError, ValueError):
            return
        for d in saved if isinstance(saved, list) else []:
            if dl_valid(d) and (dl_blocked(d) or not dl_complete(d)):
                dl_new({k: d[k] for k in DL_SAVED}, "paused")


def dl_dest(rec, path):
    dest = os.path.realpath(os.path.join(rec["root"], rec["repo"], path))
    if not dest.startswith(rec["root"] + os.sep):
        raise ValueError("bad path")
    return dest


def dl_blocked(rec):
    """Why this download's folder must not be touched, or ""."""
    roots = {dest_root()} | {os.path.realpath(os.path.expanduser(d)) for d in CFG.get("model_dirs", [])}
    if rec["root"] not in roots:
        return "It is in %s, which is no longer one of your model folders." % rec["root"]
    if not os.path.isdir(rec["root"]):
        return "The folder %s was not found. If it is on another drive, connect it first." % rec["root"]
    return ""


def dl_have(rec, path):
    """Usable bytes of one file on disk, and whether it is finished."""
    size = rec["sizes"][path]
    try:
        dest = dl_dest(rec, path)
        if os.path.isfile(dest) and os.path.getsize(dest) == size:
            return size, True
        have = os.path.getsize(dest + ".part")
    except (OSError, ValueError):
        return 0, False
    return (have if have <= size else 0), False


def dl_complete(rec):
    return all(dl_have(rec, p)[1] for p in rec["paths"])


def dl_remove(rec, files):
    """Delete the partial files, and finished parts of a set that is not complete. Never a complete model."""
    whole = dl_complete(rec)
    for path in files:
        dest = dl_dest(rec, path)
        if os.path.exists(dest + ".part"):
            os.remove(dest + ".part")
        if not whole and dl_have(rec, path)[1]:
            os.remove(dest)
        folder = os.path.dirname(dest)
        try:
            while folder.startswith(rec["root"] + os.sep):
                os.rmdir(folder)        # only when empty
                folder = os.path.dirname(folder)
        except OSError:
            pass


def dl_group(repo, path):
    """The file or split set as it is on Hugging Face now."""
    try:
        group = next((g for g in hf_files(repo) if path in g["paths"]), None)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):
            raise ValueError("%s is not available on Hugging Face any more." % repo)
        raise ValueError("Hugging Face answered with an error (%d). Try again later." % e.code)
    except OSError:
        raise ValueError("Could not reach Hugging Face. Check your connection and try again.")
    if not group:
        raise ValueError("This file is not in %s any more." % repo)
    return group


def dl_start(repo, path):
    group = dl_group(repo, path)
    with DL_LOCK:
        for d in DOWNLOADS.values():    # already known: go on with it instead of adding a second one
            if d["state"] != "done" and d["repo"] == repo and set(d["paths"]) & set(group["paths"]) and not dl_blocked(d):
                return dl_go(d, group)
        root = dest_root()
        os.makedirs(root, exist_ok=True)
        return dl_go(dl_new({"repo": repo, "root": root, "name": group["name"], "paths": [], "sizes": {}, "hashes": {}, "total": 0}, "paused"), group)


def dl_resume(rid, restart=False):
    rec = DOWNLOADS.get(rid)
    if not rec or rec["state"] == "done":
        raise ValueError("This download is not in the list any more.")
    if dl_blocked(rec):
        raise ValueError(dl_blocked(rec))
    group = dl_group(rec["repo"], rec["paths"][0])
    with DL_LOCK:
        if rid not in DOWNLOADS:
            raise ValueError("This download is not in the list any more.")
        return dl_go(rec, group, restart)


def dl_go(rec, group, restart=False):
    """Start or continue `rec` with the files in `group`. Call with DL_LOCK held. When a file changed on Hugging Face,
    the bytes on disk are of no use: say so, and throw them away only when asked to (restart)."""
    if rec["state"] == "running":
        return {"ok": True, "id": rec["id"]}
    stale = [p for p in rec["paths"] if dl_have(rec, p)[0] and (rec["sizes"][p], rec["hashes"][p]) != (group["sizes"].get(p), group["hashes"].get(p))]
    if stale and not restart:
        return {"ok": False, "changed": True, "id": rec["id"], "message": "%s has changed on Hugging Face since this download began." % rec["name"]}
    dl_remove(rec, stale)
    rec.update(name=group["name"], paths=group["paths"], sizes=group["sizes"], hashes=group["hashes"], total=group["size"],
               state="running", error="", cancel=False, speed=0)
    rec["done"] = sum(dl_have(rec, p)[0] for p in rec["paths"])
    dl_save()
    threading.Thread(target=dl_run, args=(rec,), daemon=True).start()
    return {"ok": True, "id": rec["id"]}


def dl_discard(rid):
    """Forget an unfinished download and delete its partial files. In a folder that is not ours any more: only forget it."""
    with DL_LOCK:
        rec = DOWNLOADS.get(rid)
        if rec and rec["state"] == "running":
            raise ValueError("Pause the download first.")
        if rec:
            if rec["state"] != "done" and not dl_blocked(rec):
                dl_remove(rec, rec["paths"])
            del DOWNLOADS[rid]
            dl_save()
    return {"ok": True}


def dl_check(rec, part, want):
    """A resumed file was put together from two or more pieces, and the first could have been changed or damaged since."""
    rec["checking"], rec["speed"] = True, 0
    try:
        h = hashlib.sha256()
        with open(part, "rb") as f:
            while chunk := f.read(1 << 22):
                h.update(chunk)
                if rec["cancel"]:
                    raise DlPaused
    finally:
        rec["checking"] = False
    if h.hexdigest() != want:
        os.remove(part)
        raise OSError("The downloaded file was damaged and has been removed. Resume downloads it again.")


def dl_network(fn, *args, **kwargs):
    """Keep local file errors distinct from connection errors; Pause only hides the latter."""
    try:
        return fn(*args, **kwargs)
    except (OSError, http.client.HTTPException) as e:
        raise DlNetwork(str(e)) from e


def dl_fetch(rec, path, base_done):
    """Download one file into .part, going on from what is there, and rename it when it is whole."""
    dest = dl_dest(rec, path)
    have, finished = dl_have(rec, path)
    if finished:
        return
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    size, part, resumed = rec["sizes"][path], dest + ".part", have > 0
    if have < size or not size:
        if shutil.disk_usage(os.path.dirname(dest)).free < (rec["total"] - base_done - have) + (1 << 30):
            raise OSError("not enough free disk space")
        url = "%s/%s/resolve/main/%s" % (HF, urllib.parse.quote(rec["repo"], safe="/"), urllib.parse.quote(path))
        hdr = {"User-Agent": "llama-xui"}
        if have:
            hdr["Range"] = "bytes=%d-" % have
        with dl_network(urllib.request.urlopen, urllib.request.Request(url, headers=hdr), timeout=DL_TIMEOUT) as r:
            if have and r.status != 206:
                have, resumed = 0, False  # server ignored Range: restart this file
            last_t, last_b = time.time(), base_done + have
            with open(part, "ab" if have else "wb") as f:
                while chunk := dl_network(r.read, 1 << 20):
                    f.write(chunk)
                    have += len(chunk)
                    rec["done"] = base_done + have
                    now = time.time()
                    if now - last_t >= 1:
                        rec["speed"] = (rec["done"] - last_b) / (now - last_t)
                        last_t, last_b = now, rec["done"]
                    if rec["cancel"]:
                        raise DlPaused
        got = os.path.getsize(part)
        if got != size:
            raise OSError("The connection ended early." if got < size else "The file on Hugging Face has another size than expected.")
    if resumed and rec["hashes"][path]:     # a complete .part that was never renamed also comes here
        dl_check(rec, part, rec["hashes"][path])
    os.replace(part, dest)


def dl_run(rec):
    base_done, state, error = 0, "done", ""
    try:
        for path in rec["paths"]:
            if rec["cancel"]:
                raise DlPaused
            dl_fetch(rec, path, base_done)
            base_done += rec["sizes"][path]
            rec["done"] = base_done
    except DlPaused:
        state = "paused"
    except (DlNetwork, urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError) as e:
        state = "paused" if rec["cancel"] else "error"
        error = "" if state == "paused" else str(e)
    except Exception as e:
        state, error = "error", str(e)
    with DL_LOCK:       # last, when the file is closed: from here on it can be resumed or discarded
        rec.update(state=state, error=error, speed=0)
        dl_save()


def dl_list():
    out = []
    for d in list(DOWNLOADS.values()):
        e = {k: d[k] for k in ("id", "repo", "name", "total", "done", "speed", "state", "error", "checking")}
        if d["state"] == "running" and d["cancel"]:
            e["pausing"] = True
        if d["state"] in ("paused", "error"):
            e["blocked"] = dl_blocked(d)
            e["done"] = sum(dl_have(d, p)[0] for p in d["paths"])
        out.append(e)
    return out


_KV = ["f32", "f16", "bf16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0"]
FIELDS = [
    {"key": "ctx", "flag": "-c", "label": "Context size (tokens)", "type": "int"},
    {"key": "ngl", "flag": "-ngl", "label": "GPU layers (-ngl)", "type": "int"},
    {"key": "fa", "flag": "-fa", "label": "Flash attention", "type": "select", "options": ["on", "off", "auto"]},
    {"key": "ctk", "flag": "-ctk", "label": "KV cache type, K", "type": "select", "options": _KV},
    {"key": "ctv", "flag": "-ctv", "label": "KV cache type, V", "type": "select", "options": _KV},
    {"key": "batch", "flag": "--batch-size", "label": "Batch size", "type": "int"},
    {"key": "ubatch", "flag": "--ubatch-size", "label": "Micro-batch size", "type": "int"},
    {"key": "parallel", "flag": "--parallel", "label": "Parallel slots", "type": "int"},
    {"key": "cache_reuse", "flag": "--cache-reuse", "label": "Cache reuse (tokens)", "type": "int"},
    {"key": "alias", "flag": "--alias", "label": "Model alias (name in the API)", "type": "text", "model_only": True},
    {"key": "device", "flag": "--device", "label": "Device", "type": "text"},
    {"key": "slot_save_path", "flag": "--slot-save-path", "label": "Slot save path", "type": "text", "global": True},
    {"key": "host", "flag": "--host", "label": "Bind host", "type": "text", "global": True, "page": "network"},
    {"key": "port", "flag": "--port", "label": "Port", "type": "int", "global": True},
    {"key": "extra", "flag": None, "label": "Extra arguments", "type": "text"},
]
FBY = {f["key"]: f for f in FIELDS}


def load_lc():
    try:
        with open(P.launch_config) as f:
            return json.load(f)
    except FileNotFoundError:
        raise ValueError("launch-config.json not found in " + P.config_dir)


def save_lc(c):
    tmp = P.launch_config + ".tmp"
    with open(tmp, "w") as f:
        json.dump(c, f, indent=2)
    os.replace(tmp, P.launch_config)


def clean_values(values, scope_model):
    out = {}
    for k, v in (values or {}).items():
        f = FBY.get(k)
        if not f or f.get("page") or (scope_model and f.get("global")) or (not scope_model and f.get("model_only")) or v is None or str(v).strip() == "":
            continue
        v = str(v).strip()
        if "\n" in v or "\r" in v or "\0" in v:
            raise ValueError(f"{f['label']}: no line breaks")
        if f["type"] == "int":
            if not re.fullmatch(r"\d+", v):
                raise ValueError(f"{f['label']} must be a whole number")
            v = int(v)
        elif f["type"] == "select" and v not in f["options"]:
            raise ValueError(f"{f['label']}: invalid choice")
        elif k == "extra":
            shlex.split(v)
        out[k] = v
    return out


def build_args(model_path, overrides=None, cfg=None):
    cfg = cfg or load_lc()
    eff = dict(cfg["defaults"])
    eff.update(cfg["models"].get(model_path, {}) if overrides is None else overrides)
    if model_path and not eff.get("alias"):  # short API name by default: the file name without .gguf
        eff["alias"] = os.path.basename(model_path)[:-5]
    argv = list(cfg["binary"])
    for f in FIELDS:
        v = eff.get(f["key"])
        if f["flag"] and v not in (None, ""):
            argv += [f["flag"], str(v)]
    argv += shlex.split(str(eff.get("extra") or ""))
    argv += network.key_args(CFG, P.api_key, argv)
    if model_path:
        argv += ["-m", model_path]
        mm = sorted(glob.glob(os.path.join(glob.escape(os.path.dirname(model_path)), "*mmproj*.gguf")))
        if mm:
            argv += ["--mmproj", mm[0]]
    else:
        argv += ["-hf", cfg["default_hf"]]
    return argv


def read_sel():
    try:
        with open(P.model_sel) as f:
            k, v = f.read().split("\n")[:2]
        return {"kind": k, "value": v}
    except Exception:
        return None


def write_launch():
    """Write the exact command the service will run (read by run-llama.sh)."""
    sel = read_sel()
    argv = build_args(sel["value"] if sel and sel["kind"] == "file" else None)
    P.makedirs()
    if P.api_key in argv:
        network.ensure_key(P.api_key)
    tmp = P.launch_args + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(argv) + "\n")
    os.replace(tmp, P.launch_args)
    return argv


def select_model(path):
    real = os.path.realpath(path)
    roots = [os.path.realpath(os.path.expanduser(d)) for d in CFG.get("model_dirs", [])]
    if not (real.lower().endswith(".gguf") and os.path.isfile(real) and any(real.startswith(r + os.sep) for r in roots)):
        return "Model must be a .gguf inside a configured model folder"
    P.makedirs()
    with open(P.model_sel, "w") as f:
        f.write(f"file\n{path}\n")
    write_launch()
    return None


def launch_get():
    c = load_lc()
    return {"fields": [f for f in FIELDS if not f.get("page")], "defaults": c["defaults"], "models": c["models"], "selected": read_sel()}


def launch_preview(scope, values):
    sel = read_sel()
    model = scope or (sel["value"] if sel and sel["kind"] == "file" else None)
    cfg = load_lc()
    vals = clean_values(values, bool(scope))
    if scope:
        ov = vals
    else:
        cfg["defaults"] = {**cfg["defaults"], **vals}; ov = None
    return {"cmd": shlex.join(build_args(model, ov, cfg))}


def launch_save(scope, values):
    vals = clean_values(values, bool(scope))
    c = load_lc()
    if scope:
        if not select_model_ok(scope):
            raise ValueError("Unknown model")
        if vals:
            c["models"][scope] = vals
        else:
            c["models"].pop(scope, None)
    else:
        merged = {k: v for k, v in {**c["defaults"], **{k: "" for k, f in FBY.items() if not f.get("page")}, **vals}.items() if v != ""}
        for k in ("device", "ctk", "ctv", "fa", "extra"):  # blank means "not passed"
            merged.setdefault(k, "")
        c["defaults"] = merged
    save_lc(c)
    write_launch()
    return {"ok": True, "message": "Saved. Used the next time the model loads."}


def select_model_ok(path):
    real = os.path.realpath(path)
    roots = [os.path.realpath(os.path.expanduser(d)) for d in CFG.get("model_dirs", [])]
    return real.lower().endswith(".gguf") and os.path.isfile(real) and any(real.startswith(r + os.sep) for r in roots)


# state: idle | running | done | error; while running, percent is set during the llama.cpp download
_SETUP, _SETUP_LOCK = {"state": "idle", "message": "", "percent": None}, threading.Lock()


def setup_get():
    from . import setup
    d = svc.show(SERVICE)
    state = svc.setup_state(d)
    try:
        download = not setup.binary(P, d.get("ExecStart", ""))
    except (OSError, ValueError):
        download = False
    try:
        details = "" if state == "done" else setup.describe(setup.gui_plan(SERVICE, P, state == "no-service"), False)
    except SystemExit as e:
        details = str(e)
    if download:
        details = setup.describe_download(P) + "\n" + details
    return {**_SETUP, "service": SERVICE, "details": details.strip(), "create": state == "no-service", "download": download,
            "password": state != "done"}


def setup_start():
    """Run the one-time setup in the background: the password prompt can stay open for as long as the user likes.
    Takes nothing from the request."""
    from . import setup
    if MODE["dev"] or MODE["legacy"]:
        return {"ok": False, "message": "Setup is only available in the installed app."}
    with _SETUP_LOCK:
        if _SETUP["state"] == "running":
            return {"ok": True, "message": ""}
        _SETUP.update(state="running", message="", percent=None)

    def work():
        try:
            setup.provide_binary(P, SERVICE, lambda percent: _SETUP.update(percent=percent))
            _SETUP["percent"] = None
            write_launch()  # the new entry point needs a command to run, even if the next start is a reboot
            done = svc.setup_state(svc.show(SERVICE)) == "done"      # only llama-server was missing: no password needed
            r = {"ok": True, "message": ""} if done else setup.gui_apply(SERVICE, P)
        except Exception as e:
            r = {"ok": False, "message": str(e)}
        _SETUP.update(state="done" if r["ok"] else "error", message=r["message"])
    threading.Thread(target=work, daemon=True, name="setup").start()
    return {"ok": True, "message": ""}


def control(action, model=None, runner=None, keep_idle=False):
    """Start / stop / restart the service. Never called by opening the app, only by an explicit user action."""
    if action not in svc.ACTIONS:
        return {"ok": False, "message": "bad action"}
    if action != "stop":
        if not service_info()["wrapper"]:
            return {"ok": False, "setup": True, "message": "The model server is not set up yet. "
                    "Press Set up in the Llama Server window, or run in a terminal: llama-xui setup"}
        if model:
            err = select_model(model)
            if err:
                return {"ok": False, "message": err}
        try:
            write_launch()
        except Exception as e:
            return {"ok": False, "message": f"Bad launch config: {e}"}
    pid = service_info()["pid"]
    idle = bool(pid) and is_idle(cmdline(pid))
    return svc.control(action, SERVICE, P, idle=idle, runner=runner or svc.run, mode="idle" if idle and keep_idle else "model")


# ---------- sharing on the local network (network.py) ----------
_KEYS = {}                          # pid -> key it was started with; the file may hold a newer one until the restart
_NETS, _FW = network.Cache(20), network.Cache(20)


def running_key(pid, argv):
    if pid not in _KEYS:
        key = network.key_of(argv)
        _KEYS.clear()
        if key:
            _KEYS[pid] = key
        return key
    return _KEYS[pid]


# ---------- the server keeps failing (trouble.py) ----------
_TR = network.Cache(10)


def last_crash(since):
    rc, text = run(["journalctl", "-u", SERVICE, "-b", "--since", "-%ds" % since, "--no-pager", "-o", "short-iso", "-g", EV_GREP], timeout=10)
    return next((e for e in reversed(parse_events(text.splitlines())) if e["kind"] == "crash"), None) if rc == 0 else None


def get_trouble(state):
    """What to tell the user when the server keeps failing, else None. `state` as in get_status()."""
    rec = trouble.read(P)
    if not rec or state in ("running", "idle"):
        return None
    failed = state == "failed"          # systemd's own limit: many failures within seconds
    if not (rec["stopped"] or failed or rec["count"] >= trouble.SHOW):
        return None

    def look():
        d = load_lc()["defaults"]
        crash = last_crash(int(trouble.now() - rec["last"]) + 2 * trouble.SHORT)
        return trouble.explain(rec, failed, crash, int(d.get("port") or 8080))
    return _TR.get((rec["count"], rec["stopped"], failed), look)


def free_port(start):
    import socket
    for p in range(start, min(start + 50, 65536)):
        if p == GUI_PORT:
            continue
        with socket.socket() as k:
            k.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                k.bind(("0.0.0.0", p))
                return p
            except OSError:
                pass
    raise ValueError("No free port found near %d" % start)


def trouble_post(body):
    """{"do": "port"}: move the server to a free port and start it. {"do": "dismiss"}: hide the message."""
    _TR.clear()
    if body.get("do") == "dismiss":
        trouble.clear(P)
        return {"ok": True, "message": ""}
    if body.get("do") != "port":
        raise ValueError("Unknown action")
    c = load_lc()
    c["defaults"]["port"] = port = free_port(int(c["defaults"].get("port") or 8080) + 1)
    save_lc(c)
    r = control("restart", keep_idle=True)
    return {**r, "message": "The model server now uses port %d. Update the address in apps and devices that connect to it." % port} if r["ok"] else r


def network_get():
    si = service_info()
    argv = cmdline(si["pid"]) if si["pid"] else []
    d = load_lc()["defaults"]
    port = int(d.get("port") or 8080)
    nets, name = _NETS.get("", lambda: (network.interfaces(), network.local_name()))
    share, want_key = network.is_shared(d.get("host")), CFG.get(network.KEY) is True
    live = network.is_shared(network.arg(argv, "--host")) if argv else False
    live_key = any(f in argv for f in network.KEY_FLAGS)
    own_key = live_key and P.api_key not in argv      # --api-key given by hand in the extra arguments
    pending = bool(argv) and (live != share or running_port(argv) != port or (share and not own_key and live_key != want_key)
                              or (live_key and not own_key and _key_changed(si)))
    hosts = ([name] if name else []) + [n["ip"] for n in nets]
    return {"share": share, "key": want_key, "own_key": own_key, "ready": si["wrapper"], "running": bool(argv), "live": live, "live_key": live_key,
            "pending": pending, "port": port, "urls": ["http://%s:%d" % (h, port) for h in hosts],
            "public": any(n["public"] for n in nets),
            "firewall": _FW.get(port, lambda: network.firewall(P.firewall, port, nets))}


def _key_changed(si):
    """The key was replaced after the server read it. (Uptime leaves out sleep, so the file's age alone can miss it.)"""
    if _KEYS.get(si["pid"], network.read_key(P.api_key)) != network.read_key(P.api_key):
        return True
    try:
        return si["uptime"] is not None and os.stat(P.api_key).st_mtime > time.time() - si["uptime"] + 1
    except OSError:
        return False


def network_set(body):
    """{"share": bool, "key": bool, "new_key": true}; what is present changes. Takes effect when the server restarts."""
    if not body or any(k not in ("share", "key", "new_key") or not isinstance(v, bool) for k, v in body.items()):
        raise ValueError("Unknown network setting")
    if body.get("share") and not service_info()["wrapper"]:
        raise ValueError("Finish the setup first: the server does not use this app's settings yet")
    if "key" in body or (body.get("share") and network.KEY not in CFG):   # sharing for the first time: with a key
        on = body.get("key", True)
        if on:
            network.ensure_key(P.api_key)
        startup.save_config_key(P, network.KEY, on)
        CFG[network.KEY] = on
    if body.get("new_key"):
        si = service_info()
        if si["pid"]:
            running_key(si["pid"], cmdline(si["pid"]))   # remember the one in use until the restart
        network.new_key(P.api_key)
    if "share" in body:
        c = load_lc()
        if network.is_shared(c["defaults"].get("host")) != body["share"]:   # keep a specific address set by hand
            c["defaults"]["host"] = network.OPEN_HOST if body["share"] else network.LOCAL_HOST
            save_lc(c)
    write_launch()
    return {"ok": True, "message": "", **network_get()}


def network_key():
    return {"ok": True, "key": network.read_key(P.api_key)}


def network_firewall(body):
    try:
        port = int(load_lc()["defaults"].get("port") or 8080)
        return network.firewall_change(P.firewall, body.get("open") is True, port, network.interfaces())
    finally:
        _FW.clear()


def dl_pause(body):
    d = DOWNLOADS.get(int(body.get("id", 0)))
    if d:
        d["cancel"] = True
    return {"ok": True}


# Requests name a download by its number in the list, never by a path.
BODY_POST = {"/api/hf/download": lambda b: dl_start(b.get("repo", ""), b.get("path", "")), "/api/hf/pause": dl_pause,
             "/api/hf/resume": lambda b: dl_resume(int(b.get("id", 0)), b.get("restart") is True),
             "/api/hf/discard": lambda b: dl_discard(int(b.get("id", 0))),
             "/api/remote": lambda b: remote_set(b), "/api/remote/firewall": lambda b: remote_firewall(b),
             "/api/trouble": trouble_post, "/api/network": network_set, "/api/network/key": lambda _b: network_key(), "/api/network/firewall": network_firewall,
                "/api/network/apply": lambda _b: control("restart", keep_idle=True)}


class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        if os.environ.get("LLAMA_XUI_LOG_REQUESTS"):  # debugging aid: one line per request on stderr
            sys.stderr.write("http: " + fmt % a + "\n")

    def _send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def _save_launch(self, scope, values):
        return launch_save(scope, values)

    def _host_ok(self):  # DNS-rebinding guard
        h = self.headers.get("Host") or ""
        host = h.rsplit(":", 1)[0].strip("[]") if not h.endswith("]") else h.strip("[]")
        return host in ("localhost", "127.0.0.1", "::1")  # the server only listens on loopback anyway

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        path = self.path.split("?")[0]
        try:
            if path in ("/", "/index.html"):
                return self._send(200, static_file("index.html"), "text/html; charset=utf-8")
            if path in ("/favicon.svg", "/favicon.ico"):  # browsers probe .ico by default
                return self._send(200, static_file("favicon.svg"), "image/svg+xml")
            if path == "/api/status":
                return self._send(200, get_status())
            if path == "/api/config":
                return self._send(200, get_config())
            if path == "/api/setup":
                return self._send(200, setup_get())
            if path == "/api/settings":
                return self._send(200, settings_get())
            if path == "/api/network":
                return self._send(200, network_get())
            if path == "/api/remote":
                return self._send(200, remote_get())
            if path == "/api/update":
                return self._send(200, updater.get())
            if path == "/api/launch":
                return self._send(200, launch_get())
            if path == "/api/models":
                return self._send(200, get_models())
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if path == "/api/hf/search":
                return self._send(200, {"results": hf_search(q.get("q", [""])[0], q.get("sort", ["downloads"])[0])})
            if path == "/api/hf/files":
                return self._send(200, {"files": hf_files(q.get("repo", [""])[0]), "dir": dest_root(), "machine": machine_specs()})
            if path == "/api/hf/downloads":
                return self._send(200, {"downloads": dl_list()})
            if path == "/api/events":
                return self._send(200, get_events())
            if path == "/api/logs":
                return self._send(200, {"lines": journal_lines(300)})
        except Exception as e:
            return self._send(500, {"error": str(e)})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-XUI") != "1":  # custom header blocks cross-site forms
            return self._send(403, {"error": "forbidden"})
        if self.path == "/api/app/restart":
            return self._send(200, app_restart())
        if self.path == "/api/update/check":
            return self._send(200, updater.check() if updater.supported() else updater.get())
        if self.path == "/api/update/install":
            return self._send(200, app_update())
        if self.path == "/api/setup":
            return self._send(200, setup_start())
        if self.path == "/api/settings":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                return self._send(200, settings_set(json.loads(self.rfile.read(n))))
            except Exception as e:
                return self._send(200, {"ok": False, "message": str(e)})
        if self.path in BODY_POST:
            try:
                n = int(self.headers.get("Content-Length") or 0)
                return self._send(200, BODY_POST[self.path](json.loads(self.rfile.read(n)) if n else {}))
            except Exception as e:
                return self._send(200, {"ok": False, "message": str(e)})
        if self.path in ("/api/launch", "/api/launch/preview"):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n))
                fn = self._save_launch if self.path == "/api/launch" else launch_preview
                return self._send(200, fn(body.get("scope") or "", body.get("values") or {}))
            except Exception as e:
                return self._send(200, {"ok": False, "message": str(e), "cmd": ""})
        if self.path == "/api/models/delete":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                return self._send(200, delete_model(json.loads(self.rfile.read(n))["path"]))
            except Exception as e:
                return self._send(400, {"ok": False, "message": str(e)})
        if self.path == "/api/open":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                return self._send(200, open_folder(json.loads(self.rfile.read(n))["path"]))
            except Exception as e:
                return self._send(400, {"ok": False, "message": str(e)})
        m = re.fullmatch(r"/api/service/(\w+)", self.path)
        if m:
            model = None
            try:
                n = int(self.headers.get("Content-Length") or 0)
                model = (json.loads(self.rfile.read(n)) if n else {}).get("model")
            except Exception:
                pass
            return self._send(200, control(m.group(1), model))
        self._send(404, {"error": "not found"})


# ---------- this app's page for other devices, behind a password (remote.py) ----------
AUTH = remote.Auth()
_REMOTE = {"server": None, "error": ""}
_RFW = network.Cache(20)
COOKIE = "xui_session"
# What another device may post, besides /api/service/*. Anything else opens something on this computer's screen, asks for
# its password or decides who may connect, and a new endpoint stays local until it is added here.
REMOTE_POSTS = ("/api/launch", "/api/launch/preview", "/api/models/delete", "/api/hf/download", "/api/hf/pause",
                "/api/hf/resume", "/api/hf/discard", "/api/trouble", "/api/network", "/api/network/key",
                "/api/network/apply", "/api/settings", "/api/update/check")
# These can make llama-server run commands or write files, which is more than controlling it.
LOCAL_FIELDS = ("extra", "slot_save_path")
_RLOCK = threading.RLock()      # one start or stop of the listener at a time


def _locked(fn):
    def run_locked(*args):
        with _RLOCK:
            return fn(*args)
    return run_locked


def remote_port():
    return int(CFG["remote_port"]) if "remote_port" in CFG else GUI_PORT + 100


class RemoteH(H):
    """The same page and API for another device: nothing but the sign-in page without a password."""
    timeout = 30            # a device that stops sending does not hold a thread

    def _host_ok(self):
        return remote.local_client(self.client_address[0]) and remote.local_host_header(self.headers.get("Host"))

    def _token(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE:
                return value
        return ""

    def _cookie(self, value, age):
        self._extra = "%s=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Strict" % (COOKIE, value, age)

    def end_headers(self):
        if getattr(self, "_extra", None):
            self.send_header("Set-Cookie", self._extra)
        self.send_header("X-Frame-Options", "DENY")
        super().end_headers()

    def _send(self, code, body, ctype="application/json"):
        if self.path.split("?")[0] == "/api/status" and code == 200:
            body = dict(body, endpoints=remote_endpoints(body["endpoints"], self.headers.get("Host")))
        elif ctype.startswith("text/html") and body == static_file("index.html"):
            body = body.replace(b"<body", b"<body data-remote", 1)
        super()._send(code, body, ctype)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        path = self.path.split("?")[0]
        if not AUTH.valid(self._token()) and path not in ("/favicon.svg", "/favicon.ico"):
            if path in ("/", "/index.html"):
                return self._send(200, static_file("login.html"), "text/html; charset=utf-8")
            return self._send(401, {"error": "sign in first"})
        super().do_GET()

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-XUI") != "1":
            return self._send(403, {"error": "forbidden"})
        if self.path == "/login":
            return self._login()
        if not AUTH.valid(self._token()):
            return self._send(401, {"error": "sign in first"})
        if self.path == "/logout":
            AUTH.logout(self._token())
            self._cookie("", 0)
            return self._send(200, {"ok": True})
        if self.path not in REMOTE_POSTS and not re.fullmatch(r"/api/service/\w+", self.path):
            return self._send(403, {"ok": False, "message": "This can only be done on the server computer."})
        super().do_POST()

    def _save_launch(self, scope, values):
        c = load_lc()
        old = c["models"].get(scope, {}) if scope else c["defaults"]
        for k in LOCAL_FIELDS:
            if not (scope and FBY[k].get("global")) and str(values.get(k) or "").strip() != str(old.get(k) or "").strip():
                raise ValueError("%s can only be changed on the server computer." % FBY[k]["label"])
        return launch_save(scope, values)

    def _login(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 < n <= 4096:
                raise ValueError
            token = AUTH.login(P.gui_password, json.loads(self.rfile.read(n))["password"], self.client_address[0])
        except remote.Locked as e:
            return self._send(429, {"ok": False, "message": str(e)})
        except (ValueError, KeyError, TypeError):
            return self._send(400, {"ok": False, "message": "Enter the password."})
        if not token:
            return self._send(403, {"ok": False, "message": "Wrong password."})
        self._cookie(token, remote.SESSION_SECONDS)
        self._send(200, {"ok": True})


def remote_endpoints(ep, host):
    """llama-server's chat page is reachable from the other device only when the model server is shared too."""
    chat, local = ep.get("chat"), "http://%s:" % CFG.get("api_host", "127.0.0.1")
    if chat and ep.get("lan") and chat.startswith(local):
        name = (host or "").rsplit(":", 1)[0]
        chat = "http://%s:%s" % (name, chat[len(local):])
    else:
        chat = None
    return dict(ep, chat=chat)


@_locked
def remote_sync():
    """Start or stop the network listener to match the settings."""
    want = CFG.get(remote.KEY) is True and remote.has_password(P.gui_password)
    _REMOTE["error"] = ""
    if not want:
        return remote_stop()
    if _REMOTE["server"]:
        return
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", remote_port()), RemoteH)
    except OSError as e:
        _REMOTE["error"] = "Port %d cannot be used (%s)." % (remote_port(), e.strerror or e)
        return
    threading.Thread(target=srv.serve_forever, daemon=True, name="http-remote").start()
    _REMOTE["server"] = srv


@_locked
def remote_stop():
    AUTH.clear()
    srv, _REMOTE["server"] = _REMOTE["server"], None
    if srv:
        srv.shutdown()
        srv.server_close()


def remote_get():
    srv = _REMOTE["server"]
    port = srv.server_address[1] if srv else remote_port()
    nets, name = _NETS.get("", lambda: (network.interfaces(), network.local_name()))
    hosts = ([name] if name else []) + [n["ip"] for n in nets]
    return {"enabled": CFG.get(remote.KEY) is True, "listening": bool(srv), "has_password": remote.has_password(P.gui_password),
            "error": _REMOTE["error"], "port": port, "urls": ["http://%s:%d" % (h, port) for h in hosts],
            "public": any(n["public"] for n in nets),
            "firewall": _RFW.get(port, lambda: network.firewall(P.gui_firewall, port, nets))}


@_locked
def remote_set(body):
    """{"enabled": bool, "password": str}; what is present changes, at once."""
    if not body or any(k not in ("enabled", "password") for k in body) or not isinstance(body.get("enabled", False), bool):
        raise ValueError("Unknown network setting")
    if "password" in body:
        remote.set_password(P.gui_password, body["password"])
        AUTH.clear()
    if "enabled" in body:
        if body["enabled"] and not remote.has_password(P.gui_password):
            raise ValueError("Set a password first")
        startup.save_config_key(P, remote.KEY, body["enabled"])
        CFG[remote.KEY] = body["enabled"]
    remote_sync()
    return {"ok": True, "message": _REMOTE["error"], **remote_get()}


def remote_firewall(body):
    try:
        return network.firewall_change(P.gui_firewall, body.get("open") is True, remote_port(), network.interfaces())
    finally:
        _RFW.clear()


def make_server(port):
    """Bind the HTTP server on loopback. Raises OSError (EADDRINUSE) if the port is taken."""
    return ThreadingHTTPServer(("127.0.0.1", port), H)


def downloads_active():
    return [d for d in list(DOWNLOADS.values()) if d["state"] == "running"]
