import json
import os
import stat
import subprocess
from unittest import mock

from llama_xui import backend, entry, network, startup, svc
from tests.helpers import TmpCase, fake_exe

ADDR = json.dumps([
    {"ifname": "lo", "addr_info": [{"local": "127.0.0.1", "prefixlen": 8, "scope": "host"}]},
    {"ifname": "wlan0", "addr_info": [{"local": "192.168.1.20", "prefixlen": 24, "scope": "global"}]},
    {"ifname": "eth0", "addr_info": [{"local": "192.168.1.7", "prefixlen": 24, "scope": "global"}]},
    {"ifname": "docker0", "addr_info": [{"local": "172.17.0.1", "prefixlen": 16, "scope": "global"}]},
    {"ifname": "tun0", "addr_info": [{"local": "10.8.0.2", "prefixlen": 24, "scope": "global"}]}])
ROUTES = json.dumps([{"dev": "tun0", "metric": 50}, {"dev": "wlan0", "metric": 600}, {"dev": "eth0", "metric": 100}])
NET = [{"dev": "eth0", "ip": "192.168.1.7", "subnet": "192.168.1.0/24", "public": False}]
RUNNING = {"LoadState": "loaded", "ActiveState": "active", "MainPID": "4242", "ExecStart": "llama-xui service-run"}


class Pure(TmpCase):
    def test_which_hosts_are_shared(self):
        for h in (None, "", "127.0.0.1", "localhost", "::1", "/run/llama.sock", "127.0.0.1,::1"):
            self.assertFalse(network.is_shared(h), h)
        for h in ("0.0.0.0", "::", "192.168.1.7", "127.0.0.1,192.168.1.7", "my-pc"):
            self.assertTrue(network.is_shared(h), h)

    def test_key_file_is_private_and_replaced(self):
        old = os.umask(0)
        try:
            a = network.ensure_key(self.paths.api_key)
        finally:
            os.umask(old)
        self.assertRegex(a, r"^[a-z2-9]{5}(-[a-z2-9]{5}){3}$")
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.api_key).st_mode), 0o600)
        self.assertEqual(network.ensure_key(self.paths.api_key), a)
        self.assertNotEqual(network.new_key(self.paths.api_key), a)

    def test_key_of_a_running_command(self):
        network.new_key(self.paths.api_key)
        self.assertEqual(network.key_of(["x", "--api-key-file", self.paths.api_key]), network.read_key(self.paths.api_key))
        self.assertEqual(network.key_of(["x", "--api-key", "one,two"]), "one")
        self.assertIsNone(network.key_of(["x"]))

    def test_last_flag_wins(self):
        self.assertEqual(network.arg(["--host", "a", "--host", "b"], "--host"), "b")
        self.assertIsNone(network.arg(["--host"], "--host"))

    def test_addresses_of_real_cards_only(self):
        for d in ("wlan0", "eth0", "tun0"):
            os.makedirs(os.path.join(self.root, "net", d, "device"))
        run = lambda cmd, *_a: (0, ROUTES if "route" in cmd else ADDR)
        self.assertEqual([n["ip"] for n in network.interfaces(run, os.path.join(self.root, "net"))], ["192.168.1.7", "192.168.1.20"])
        self.assertEqual(network.interfaces(lambda *_a: (127, "")), [])

    def test_local_name(self):
        self.assertEqual(network.local_name(lambda c: (0, 's "my-pc.local"')), "my-pc.local")
        self.assertIsNone(network.local_name(lambda c: (1, "")))
        self.assertIsNone(network.local_name(lambda c: (0, 's "<b>.local"')))


class Firewall(TmpCase):
    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.root, "bin"); os.mkdir(self.bin)
        self.conf = self.touch(os.path.join(self.root, "ufw.conf"), "ENABLED=yes\n")
        self.kw = {"ufw_conf": self.conf, "which": lambda _n: None}

    def root_run(self, reply="Rule added", rc=0):
        """Runs the real script with a fake ufw/firewall-cmd, and no pkexec."""
        log = os.path.join(self.root, "log")
        for n in ("ufw", "firewall-cmd"):
            fake_exe(self.bin, n, 'printf "%%s\\n" "%s $*" >> %s\ncase "$*" in *query*) exit 1;; esac\necho "%s"\nexit %d\n' % (n, log, reply, rc))

        def go(cmd, input, **kw):
            self.assertEqual(cmd, ["pkexec", "/bin/sh", "-s"])
            return subprocess.run(["/bin/sh", "-s"], input=input.replace("PATH=", "PATH=%s:" % self.bin), **kw)
        return go, lambda: open(log).read().splitlines() if os.path.exists(log) else []

    def test_ufw_open_then_close(self):
        root, log = self.root_run()
        rec = self.paths.firewall
        self.assertEqual(network.firewall(rec, 8080, NET, **self.kw), {"tool": "ufw", "state": "unknown", "ours": False})
        self.assertTrue(network.firewall_change(rec, True, 8080, NET, root=root, **self.kw)["ok"])
        self.assertEqual(log(), ["ufw allow from 192.168.1.0/24 to any port 8080 proto tcp comment Llama Server"])
        self.assertEqual(network.firewall(rec, 8080, NET, **self.kw), {"tool": "ufw", "state": "open", "ours": True})
        self.assertEqual(network.firewall(rec, 9000, NET, **self.kw)["state"], "unknown")      # another port: not covered
        self.assertTrue(network.firewall_change(rec, False, 8080, NET, root=root, **self.kw)["ok"])
        self.assertEqual(log()[-1], "ufw delete allow from 192.168.1.0/24 to any port 8080 proto tcp")
        self.assertFalse(os.path.exists(rec))

    def test_changing_the_port_moves_the_rule(self):
        root, log = self.root_run()
        network.firewall_change(self.paths.firewall, True, 8080, NET, root=root, **self.kw)
        network.firewall_change(self.paths.firewall, True, 9000, NET, root=root, **self.kw)
        self.assertEqual([l.split()[1] for l in log()], ["allow", "delete", "allow"])
        self.assertEqual(network.read_record(self.paths.firewall)["port"], 9000)

    def test_a_rule_the_user_made_is_never_removed(self):
        root, log = self.root_run("Skipping adding existing rule")
        network.firewall_change(self.paths.firewall, True, 8080, NET, root=root, **self.kw)
        self.assertEqual(network.firewall(self.paths.firewall, 8080, NET, **self.kw), {"tool": "ufw", "state": "open", "ours": False})
        network.firewall_change(self.paths.firewall, False, 8080, NET, root=root, **self.kw)
        self.assertEqual(len(log()), 1)

    def test_firewalld(self):
        root, log = self.root_run()
        answers = {"--state": (0, "running"), "--get-zone-of-interface=eth0": (0, "home"), "--list-ports": (0, "22/tcp 5000-6000/tcp 8080/udp")}
        run = lambda cmd, *_a: next((v for k, v in answers.items() if k in cmd), (1, ""))
        kw = {"ufw_conf": "/nonexistent", "which": lambda _n: "/x"}
        self.assertEqual(network.firewall(self.paths.firewall, 8080, NET, run, **kw)["state"], "closed")
        self.assertEqual(network.firewall(self.paths.firewall, 5500, NET, run, **kw)["state"], "open")
        self.assertTrue(network.firewall_change(self.paths.firewall, True, 8080, NET, run, root, **kw)["ok"])
        adds = [l for l in log() if "--add-rich-rule" in l]
        self.assertEqual(len(adds), 2)                                                         # now, and after a reboot
        self.assertTrue(all("--zone=home" in l and 'source address="192.168.1.0/24" port port="8080"' in l for l in adds))
        self.assertTrue(network.read_record(self.paths.firewall)["added"])

    def test_refused_password_failure_and_public_address(self):
        rec = self.paths.firewall
        for rc, text in ((126, "not granted"), (1, "ufw broke")):
            r = network.firewall_change(rec, True, 8080, NET, root=lambda *a, **k: subprocess.CompletedProcess(a, rc, "", "ufw broke"), **self.kw)
            self.assertFalse(r["ok"]); self.assertIn(text, r["message"]); self.assertFalse(os.path.exists(rec))
        with self.assertRaises(ValueError):
            network.firewall_change(rec, True, 8080, [{**NET[0], "public": True}], root=None, **self.kw)

    def test_a_tampered_record_never_reaches_the_root_script(self):
        for bad in ({"tool": "ufw", "port": 80, "subnet": "x; rm -rf /"}, {"tool": "firewalld", "port": 80, "subnet": "10.0.0.0/8", "zone": "a;b"},
                    {"tool": "sh", "port": 80, "subnet": "10.0.0.0/8"}, {"tool": "ufw", "port": "1;2", "subnet": "10.0.0.0/8"}, []):
            self.write_json(self.paths.firewall, bad)
            self.assertIsNone(network.read_record(self.paths.firewall), bad)


class Sharing(TmpCase):
    def setUp(self):
        super().setUp()
        lc = backend.load_lc(); lc["defaults"]["host"] = "127.0.0.1"; backend.save_lc(lc)
        self.argv, self.unit = [], dict(RUNNING)
        for p in (mock.patch.object(svc, "show", lambda *a, **k: self.unit), mock.patch.object(backend, "cmdline", lambda pid: self.argv),
                  mock.patch.object(network, "interfaces", lambda *a: NET), mock.patch.object(network, "local_name", lambda *a: "pc.local"),
                  mock.patch.object(network, "firewall", lambda *a: {"tool": None, "state": "none", "ours": False})):
            p.start(); self.addCleanup(p.stop)
        for c in (backend._NETS, backend._FW, backend._KEYS):
            c.clear(); self.addCleanup(c.clear)

    def host(self):
        return backend.load_lc()["defaults"]["host"]

    def test_first_share_turns_the_key_on(self):
        r = backend.network_set({"share": True})
        self.assertEqual((r["share"], r["key"], self.host()), (True, True, "0.0.0.0"))
        self.assertEqual(r["urls"], ["http://pc.local:8080", "http://192.168.1.7:8080"])
        with open(self.paths.launch_args) as f:
            args = f.read()
        key = backend.network_key()["key"]
        self.assertIn("--api-key-file\n" + self.paths.api_key, args)
        self.assertNotIn(key, args)
        self.assertNotIn(key, json.dumps(r))                       # only the explicit request returns it
        r = backend.network_set({"share": False})
        self.assertEqual((r["share"], self.host()), (False, "127.0.0.1"))
        self.assertNotIn("--api-key-file", backend.build_args(None))

    def test_server_without_a_model_asks_for_the_key_too(self):
        backend.network_set({"share": True})
        cfg = backend.load_config(self.paths)
        self.assertIn("--api-key-file", entry.idle_command(self.paths, cfg))
        backend.network_set({"share": False})
        self.assertNotIn("--api-key-file", entry.idle_command(self.paths, cfg))

    def test_existing_open_server_is_not_locked(self):
        lc = backend.load_lc(); lc["defaults"]["host"] = "0.0.0.0"; backend.save_lc(lc)
        r = backend.network_get()
        self.assertEqual((r["share"], r["key"]), (True, False))
        self.assertNotIn("--api-key-file", backend.build_args(None))
        self.assertTrue(backend.network_set({"key": True})["key"])
        self.assertIn("--api-key-file", backend.build_args(None))

    def test_key_choice_and_specific_address_are_kept(self):
        backend.network_set({"key": False}); backend.network_set({"share": True})
        self.assertFalse(backend.network_get()["key"])
        lc = backend.load_lc(); lc["defaults"]["host"] = "192.168.1.7"; backend.save_lc(lc)
        backend.network_set({"share": True})
        self.assertEqual(self.host(), "192.168.1.7")

    def test_key_given_by_hand_wins(self):
        lc = backend.load_lc(); lc["defaults"].update(host="0.0.0.0", extra="--api-key mine"); backend.save_lc(lc)
        backend.network_set({"key": True})
        self.assertNotIn("--api-key-file", backend.build_args(None))

    def test_pending_until_the_server_restarts(self):
        self.argv = ["llama-server", "--host", "127.0.0.1", "--port", "8080"]
        self.assertFalse(backend.network_get()["pending"])
        self.assertTrue(backend.network_set({"share": True})["pending"])
        self.argv = backend.build_args(None)
        self.assertFalse(backend.network_get()["pending"])
        old = backend.network_key()["key"]
        self.assertTrue(backend.network_set({"new_key": True})["pending"])
        self.assertEqual(backend.running_key(4242, self.argv), old)          # status keeps working until the restart
        self.unit["MainPID"] = "4243"
        self.assertEqual(backend.running_key(4243, self.argv), backend.network_key()["key"])
        self.assertFalse(backend.network_get()["pending"])

    def test_status_uses_the_key(self):
        backend.network_set({"share": True}); self.argv = backend.build_args(None)
        asked = {}
        with mock.patch.object(backend, "http_json", lambda path, **k: (asked.update({path: k.get("key")}), (200, {}))[1]), \
                mock.patch.object(backend, "get_requests", lambda: []), mock.patch.object(backend, "speed_ingest", lambda *a: None):
            backend.get_status()
        self.assertEqual(asked, {"/health": None, "/props": backend.network_key()["key"], "/slots": backend.network_key()["key"]})

    def test_restart_keeps_an_idle_server_idle(self):
        self.argv = ["llama-server", startup.IDLE_FLAG]
        run = lambda *a, **k: (0, "")
        self.assertTrue(backend.control("restart", runner=run, keep_idle=True)["ok"])
        self.assertEqual(startup.read_session(self.paths), "idle")
        backend.control("restart", runner=run)
        self.assertEqual(startup.read_session(self.paths), "model")

    def test_refusals(self):
        for bad in ({}, {"share": "yes"}, {"host": True}):
            with self.assertRaises(ValueError):
                backend.network_set(bad)
        self.unit["ExecStart"] = "/usr/bin/other"
        with self.assertRaises(ValueError):
            backend.network_set({"share": True})
        self.assertEqual(self.host(), "127.0.0.1")

    def test_default_settings_form_cannot_change_sharing(self):
        self.assertNotIn("host", [f["key"] for f in backend.launch_get()["fields"]])
        backend.network_set({"share": True})
        backend.launch_save("", {"ctx": "4096", "port": "8080", "host": "127.0.0.1"})
        self.assertEqual(self.host(), "0.0.0.0")
