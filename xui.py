#!/usr/bin/env python3
"""Legacy entry point, kept so the old in-folder scripts (llama-ctl.sh, launch.sh, stop.sh, run-llama.sh) that the
current systemd unit still uses keep working until you switch to the installed app (see README.md).

It runs the same backend as the new app, but reads and writes this folder's files, as before.
New installs should use `llama-xui` instead."""
import os
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from llama_xui import backend, paths  # noqa: E402

if __name__ == "__main__":
    backend.init(paths.legacy_paths(HERE), legacy=True)
    port = backend.GUI_PORT
    print(f"llama-server XUI (legacy) on http://127.0.0.1:{port}  (service: {backend.SERVICE})")
    try:
        backend.write_launch()
    except Exception as e:
        print("launch.args not written:", e)
    try:
        srv = backend.make_server(port)  # bind first: a second instance fails here without opening a tab
    except OSError as e:
        sys.exit(f"cannot listen on 127.0.0.1:{port}: {e}")
    if "--no-open" not in sys.argv:
        url = f"http://127.0.0.1:{port}"
        threading.Timer(0.5, lambda: subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, start_new_session=True)).start()
    srv.serve_forever()
