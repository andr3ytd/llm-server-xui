"""Sharing the model server with other devices on the local network: the access key, this computer's addresses, the firewall.

Whether the server is shared is the `host` value in launch-config.json, nothing else. The key is a file of its own that
only the user can read, passed to llama-server as --api-key-file, so it never shows up in a command line or the journal.
`network_key` in config.json: true = require the key, false = the user turned it off, absent = never chosen (someone who
opened the server by hand before this page existed: nothing changes for them until they say so).

Stdlib only, no GTK: the systemd entry point uses it too.
"""
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import time

KEY = "network_key"
KEY_FLAGS = ("--api-key", "--api-key-file")
OPEN_HOST, LOCAL_HOST = "0.0.0.0", "127.0.0.1"
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"   # no i/l/1/o/0: the key may have to be typed on another device


def run(cmd, timeout=5):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env={**os.environ, "LC_ALL": "C"})
        return r.returncode, r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return 127, ""


# ---------- command line ----------
def arg(argv, name):
    """Value of a flag; llama-server uses the last one when it is repeated."""
    for i in range(len(argv) - 2, -1, -1):
        if argv[i] == name:
            return argv[i + 1]
    return None


def is_shared(host):
    """True when a server bound to this --host value can be reached from other devices."""
    for h in str(host or LOCAL_HOST).split(","):
        h = h.strip().strip("[]")
        if h == "localhost" or h.endswith(".sock"):
            continue
        try:
            if ipaddress.ip_address(h).is_loopback:
                continue
        except ValueError:
            pass   # a host name: assume it is reachable
        return True
    return False


def key_args(cfg, key_file, argv):
    """What to add to this command: the key, when the server is shared, one is wanted, and the user did not pass their own."""
    if cfg.get(KEY) is True and is_shared(arg(argv, "--host")) and not any(f in argv for f in KEY_FLAGS):
        return ["--api-key-file", key_file]
    return []


# ---------- key ----------
def read_key(path):
    try:
        with open(path) as f:
            return next((l.strip() for l in f if l.strip() and not l.startswith("#")), None)
    except (OSError, UnicodeDecodeError):
        return None


def new_key(path):
    key = "-".join("".join(secrets.choice(ALPHABET) for _ in range(5)) for _ in range(4))
    tmp = path + ".tmp"
    try:
        os.remove(tmp)
    except FileNotFoundError:
        pass
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(key + "\n")
    os.replace(tmp, path)
    return key


def ensure_key(path):
    return read_key(path) or new_key(path)


def key_of(argv):
    """The key a running server asks for, taken from its command line."""
    f = arg(argv, "--api-key-file")
    return (read_key(f) if f else None) or (arg(argv, "--api-key") or "").split(",")[0] or None


# ---------- addresses ----------
def interfaces(runner=run, sysfs="/sys/class/net"):
    """[{dev, ip, subnet, public}] of real network cards, the one with the default route first.
    Virtual ones (containers, virtual machines, VPNs) are not how a laptop at home reaches this computer."""
    try:
        addrs = json.loads(runner(["ip", "-j", "-4", "addr", "show", "up"])[1] or "[]")
        routes = json.loads(runner(["ip", "-j", "-4", "route", "show", "default"])[1] or "[]")
    except ValueError:
        return []
    metric = {}
    for r in routes:
        metric[r.get("dev")] = min(r.get("metric", 0), metric.get(r.get("dev"), 1 << 32))
    out = []
    for a in addrs:
        dev = a.get("ifname", "")
        if not os.path.exists(os.path.join(sysfs, dev, "device")) and dev not in metric:
            continue
        if re.match(r"(lo|docker|veth|virbr|tun|tap|wg|tailscale|zt|ppp|proton|nordlynx)", dev):
            continue
        for i in a.get("addr_info", []):
            try:
                n = ipaddress.ip_interface("%s/%d" % (i["local"], i["prefixlen"]))
            except (KeyError, ValueError, TypeError):
                continue
            if i.get("scope") == "global" and not n.is_link_local:
                out.append({"dev": dev, "ip": str(n.ip), "subnet": str(n.network), "public": n.ip.is_global})
    return sorted(out, key=lambda x: metric.get(x["dev"], 1 << 32))


def local_name(runner=run):
    """This computer's name on the network (my-pc.local), if Avahi announces one."""
    rc, out = runner(["busctl", "--system", "--auto-start=no", "call", "org.freedesktop.Avahi", "/", "org.freedesktop.Avahi.Server", "GetHostNameFqdn"])
    m = re.fullmatch(r's "([A-Za-z0-9.-]+\.local)"', out) if rc == 0 else None
    return m.group(1) if m else None


# ---------- firewall ----------
def _ufw_on(path):
    try:
        with open(path) as f:
            return bool(re.search(r"^ENABLED=yes\s*$", f.read(), re.M | re.I))
    except OSError:
        return False


def rich_rule(subnet, port):
    return 'rule family="ipv4" source address="%s" port port="%d" protocol="tcp" accept' % (subnet, port)


def _zone_open(zone, port, subnet, runner):
    """Does this firewalld zone let the port in? None when it will not say."""
    if zone == "trusted":
        return True
    rc, out = runner(["firewall-cmd", "--zone=" + zone, "--list-ports"])
    if rc != 0:
        return None
    for p in out.split():
        m = re.fullmatch(r"(\d+)(?:-(\d+))?/tcp", p)
        if m and int(m.group(1)) <= port <= int(m.group(2) or m.group(1)):
            return True
    return runner(["firewall-cmd", "--zone=" + zone, "--query-rich-rule=" + rich_rule(subnet, port)])[0] == 0


def firewall(record, port, nets, runner=run, ufw_conf="/etc/ufw/ufw.conf", which=shutil.which):
    """{"tool": ufw|firewalld|None, "state": none|open|closed|unknown, "ours": bool}. Never asks for a password.
    ufw's rules can only be read by root, so there we only know about the rule this app added."""
    rec = read_record(record)
    out = {"tool": None, "state": "none", "ours": bool(rec and rec["added"])}
    net = nets[0] if nets else None
    if _ufw_on(ufw_conf):
        ok = rec and net and rec["tool"] == "ufw" and rec["port"] == port and rec["subnet"] == net["subnet"]
        out.update(tool="ufw", state="open" if ok else "unknown")
    elif which("firewall-cmd") and runner(["firewall-cmd", "--state"])[1] == "running":
        zone = firewalld_zone(net["dev"], runner) if net else None
        is_open = _zone_open(zone, port, net["subnet"], runner) if zone else None
        out.update(tool="firewalld", state={True: "open", False: "closed", None: "unknown"}[is_open])
    return out


def firewalld_zone(dev, runner=run):
    for cmd in (["firewall-cmd", "--get-zone-of-interface=" + dev], ["firewall-cmd", "--get-default-zone"]):
        rc, out = runner(cmd)
        if rc == 0 and re.fullmatch(r"[\w-]+", out):
            return out
    return None


def read_record(path):
    """The rule this app asked for, or None. `added` is false if the user already had the same one: that one is never removed.
     Checked again here because it ends up in a script that runs as root."""
    try:
        with open(path) as f:
            r = json.load(f)
        return {**_rule(r["tool"], r["port"], r["subnet"], r.get("zone")), "added": r.get("added") is True}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _rule(tool, port, subnet, zone=None):
    if tool not in ("ufw", "firewalld") or not 0 < int(port) < 65536 or (tool == "firewalld" and not re.fullmatch(r"[\w-]+", zone or "")):
        raise ValueError("bad firewall rule")
    return {"tool": tool, "port": int(port), "subnet": str(ipaddress.IPv4Network(subnet)), "zone": zone}


def firewall_script(add=None, remove=None):
    """Root shell script. Prints ADDED only if the rule is new, so a rule the user made is never recorded as ours."""
    out = ["set -eu", "export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin"]
    for r, adding in ((remove, False), (add, True)):
        if not r:
            continue
        if r["tool"] == "ufw":
            spec = "from %s to any port %d proto tcp" % (r["subnet"], r["port"])
            if adding:
                out += ["O=$(ufw allow %s comment 'Llama Server')" % spec, 'case "$O" in *"Rule added"*) echo ADDED;; esac']
            else:
                out += ["ufw delete allow %s >/dev/null || true" % spec]
        else:
            z, rule = "--zone=" + r["zone"], shlex.quote(rich_rule(r["subnet"], r["port"]))
            if adding:
                out += ["if ! firewall-cmd --permanent %s --query-rich-rule=%s >/dev/null 2>&1; then" % (z, rule),
                        "  firewall-cmd --permanent %s --add-rich-rule=%s >/dev/null; echo ADDED" % (z, rule), "fi",
                        "firewall-cmd %s --add-rich-rule=%s >/dev/null" % (z, rule)]
            else:
                out += ["firewall-cmd %s%s --remove-rich-rule=%s >/dev/null || true" % (p, z, rule) for p in ("--permanent ", "")]
    return "\n".join(out) + "\n"


def firewall_change(record, opening, port, nets, runner=run, root=subprocess.run, **kw):
    """Open the port to this computer's own network, or take our rule away again. Asks for the password (pkexec)."""
    old, add = read_record(record), None
    if opening:
        tool = firewall(record, port, nets, runner, **kw)["tool"]
        if not tool or not nets:
            raise ValueError("No firewall that this app can change was found")
        if nets[0]["public"]:
            raise ValueError("This computer has a public internet address, so the app will not open the port")
        add = _rule(tool, port, nets[0]["subnet"], firewalld_zone(nets[0]["dev"], runner) if tool == "firewalld" else None)
        if old and all(old[k] == add[k] for k in add):
            add["added"], old = old["added"], None
    elif not old:
        return {"ok": True, "message": ""}
    elif not old["added"]:
        os.remove(record)
        return {"ok": True, "message": ""}
    r = root(["pkexec", "/bin/sh", "-s"], input=firewall_script(add, old if old and old["added"] else None), text=True, capture_output=True)
    if r.returncode in (126, 127):
        return {"ok": False, "message": "Permission was not granted, so the firewall was not changed."}
    if r.returncode:
        return {"ok": False, "message": "The firewall was not changed: " + ((r.stderr or r.stdout or "").strip()[-300:] or "exit code %d" % r.returncode)}
    if add:
        add["added"] = "ADDED" in r.stdout.split() or add.get("added", False)
        with open(record + ".tmp", "w") as f:
            json.dump(add, f)
        os.replace(record + ".tmp", record)
    else:
        os.remove(record)
    return {"ok": True, "message": "Port %d is open to your network." % port if opening else "Port %d is closed again." % old["port"]}


class Cache:
    """Remember a slow answer for a while: the page asks every two seconds."""
    def __init__(self, seconds):
        self.seconds, self.at, self.key, self.val = seconds, 0, None, None

    def get(self, key, fn):
        if self.key != key or time.monotonic() - self.at > self.seconds:
            self.val, self.key, self.at = fn(), key, time.monotonic()
        return self.val

    def clear(self):
        self.key = None
