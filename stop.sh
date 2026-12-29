#!/usr/bin/env bash
# Stop everything: the llama-server service and the GUI (xui.py).
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
rc=0

# GUI: match by full script path (how llama-ctl.sh / launchers start it)
if pgrep -f "python3? .*$DIR/xui.py" >/dev/null; then
  pkill -TERM -f "python3? .*$DIR/xui.py"
  for _ in $(seq 1 50); do pgrep -f "python3? .*$DIR/xui.py" >/dev/null || break; sleep 0.1; done
  pkill -KILL -f "python3? .*$DIR/xui.py" 2>/dev/null
  echo "GUI: stopped"
else
  echo "GUI: not running"
fi

# llama-server service
"$DIR/llama-ctl.sh" stop || rc=1
exit $rc
