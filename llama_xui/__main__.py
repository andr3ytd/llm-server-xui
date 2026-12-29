"""Command line: llama-xui [--hidden] | service-run | setup | ctl | serve"""
import sys

USAGE = """usage: llama-xui [--hidden]        open the app (--hidden: start in the tray)
       llama-xui setup [--undo]    one-time: point the service at this app (see --help)
       llama-xui ctl start|stop|restart|status
       llama-xui service-run       systemd entry point (not for manual use)"""


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else ""
    if cmd == "service-run":
        from . import entry
        return entry.main(argv[1:])
    if cmd == "setup":
        from . import setup
        return setup.main(argv[1:])
    if cmd == "ctl":
        from . import cli
        return cli.main(argv[1:])
    from . import app
    return app.main(argv)


if __name__ == "__main__":
    sys.exit(main())
