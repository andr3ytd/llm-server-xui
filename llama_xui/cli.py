"""`llama-xui ctl`: terminal replacement for llama-ctl.sh (start/stop/restart/status)."""
import sys

from . import backend, paths as paths_mod, svc


def main(args):
    if not args or args[0] not in ("start", "stop", "restart", "status"):
        print("usage: llama-xui ctl start|stop|restart|status", file=sys.stderr)
        return 2
    P = paths_mod.resolve()
    backend.init(P)
    if args[0] == "status":
        d = svc.show(backend.SERVICE, "ActiveState,SubState,ExecStart")
        print("%s: %s (%s)\n%s" % (backend.SERVICE, d.get("ActiveState", "unknown"), d.get("SubState", ""),
              "entry point: " + ("llama-xui" if svc.is_ours(d.get("ExecStart", "")) else "NOT llama-xui yet (run: llama-xui setup)")))
        return 0
    if args[0] != "stop":
        res = backend.control(args[0]) if backend.service_info()["wrapper"] else \
            {"ok": False, "message": "The service does not use llama-xui yet. Run: llama-xui setup"}
    else:
        res = svc.control("stop", backend.SERVICE, P, interactive=sys.stdin.isatty())
    print(res["message"], file=sys.stderr if not res["ok"] else sys.stdout)
    return 0 if res["ok"] else 1
