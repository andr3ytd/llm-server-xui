"""Opening this app's own page to other devices on the local network: the password, logins and who may ask.

The listener itself is in backend.py. It runs only while `remote_access` is true in config.json and a password is set.
Only a salted scrypt hash of the password is stored, in a file only the user can read. Logins are kept in memory, so
restarting the app, changing the password or turning this off signs every device out.

Stdlib only, no GTK.
"""
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import socket
import threading
import time

KEY = "remote_access"
MIN_PASSWORD, MAX_PASSWORD = 8, 200
SESSION_SECONDS = 7 * 24 * 3600
TRIES, LOCK_SECONDS = 5, 60
HOME_SUFFIXES = (".local", ".lan", ".home.arpa", ".internal")   # names only a home network gives out
SCRYPT = {"n": 1 << 14, "r": 8, "p": 1}


def _hash(password, salt, n, r, p):
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=1 << 26)


def set_password(path, password):
    if not isinstance(password, str) or not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise ValueError("The password needs %d to %d characters" % (MIN_PASSWORD, MAX_PASSWORD))
    salt = os.urandom(16)
    tmp = path + ".tmp"
    try:
        os.remove(tmp)
    except FileNotFoundError:
        pass
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump({"salt": salt.hex(), "hash": _hash(password, salt, **SCRYPT).hex(), **SCRYPT}, f)
    os.replace(tmp, path)


def _record(path):
    try:
        with open(path) as f:
            r = json.load(f)
        return bytes.fromhex(r["salt"]), bytes.fromhex(r["hash"]), {k: int(r[k]) for k in SCRYPT}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def has_password(path):
    return _record(path) is not None


class Locked(Exception):
    pass


class Auth:
    """Logins, and a pause for an address that keeps guessing."""
    def __init__(self, clock=time.monotonic):
        self.clock, self.lock = clock, threading.Lock()
        self.sessions, self.failed = {}, {}          # token -> expiry; address -> (count, time of the last one)

    def login(self, path, password, addr):
        """A new session token, or None for a wrong password. One check at a time, so guesses cannot be run in parallel."""
        with self.lock:
            now = self.clock()
            count, last = self.failed.get(addr, (0, 0))
            if count >= TRIES:
                if now - last < LOCK_SECONDS:
                    raise Locked("Too many wrong passwords. Try again in a minute.")
                count = 0
            rec = _record(path)
            if not rec or not isinstance(password, str) or len(password) > MAX_PASSWORD \
                    or not hmac.compare_digest(_hash(password, rec[0], **rec[2]), rec[1]):
                self.failed[addr] = (count + 1, now)
                return None
            self.failed.pop(addr, None)
            self.sessions = {t: e for t, e in self.sessions.items() if e > now}
            token = secrets.token_urlsafe(32)
            self.sessions[token] = now + SESSION_SECONDS
            return token

    def valid(self, token):
        return self.sessions.get(token, 0) > self.clock()

    # Both wait for a login that is being checked, so it cannot add a session for a password that was just replaced.
    def logout(self, token):
        with self.lock:
            self.sessions.pop(token, None)

    def clear(self):
        with self.lock:
            self.sessions.clear()


def local_client(addr):
    """Only devices on a private network, also when this computer has a public address."""
    try:
        return ipaddress.ip_address(addr).is_private
    except ValueError:
        return False


def local_host_header(header):
    """DNS-rebinding guard: an address, this computer's name, or a .local name; not a domain someone else controls."""
    h = (header or "").strip()
    host = h[1:].split("]")[0] if h.startswith("[") else h.split(":")[0]
    host = host.lower().rstrip(".")
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return "." not in host or host.endswith(HOME_SUFFIXES) or host == socket.gethostname().lower()
