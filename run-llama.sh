#!/usr/bin/env bash
# Entry point for the systemd service. The GUI writes the full command (model + per-model settings)
# to launch.args, one argument per line; this just runs it.
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Only systemd may exec the server. Run by hand (terminal/launcher) -> hand off to the single entry point,
# which (re)starts the service instead of fighting it for the port.
SERVICE="$(python3 -c "import json;print(json.load(open('$DIR/config.json')).get('service','llama-server'))" 2>/dev/null || echo llama-server)"
# We are the service only if this process lives in the service's cgroup. (INVOCATION_ID is inherited by desktop-launched
# terminals, and asking systemd for MainPID can race at startup; the cgroup is set by systemd before exec.)
grep -q "/$SERVICE.service" /proc/self/cgroup || exec "$DIR/llama-ctl.sh" up
# Idle-on-boot: while $DIR/start-idle exists, the service comes up in llama.cpp router mode with NO model loaded
# (no VRAM used). llama-ctl.sh start|restart|up removes the flag, so any explicit start from the GUI/launcher
# loads the selected model as before. Delete the file to go back to loading the model at boot.
if [ -e "$DIR/start-idle" ]; then
  read -r HOST PORT < <(python3 -c "import json;d=json.load(open('$DIR/launch-config.json'))['defaults'];print(d.get('host','127.0.0.1'),d.get('port',8080))" 2>/dev/null || echo "127.0.0.1 8080")
  BIN="$(python3 -c "import json;print(' '.join(json.load(open('$DIR/launch-config.json'))['binary']))" 2>/dev/null || echo "$HOME/.llama-app/llama server")"
  echo "run-llama: start-idle flag set -> router mode, no model loaded ($HOST:$PORT)" >&2
  # shellcheck disable=SC2086
  exec $BIN --no-models-autoload --models-dir "$HOME/llm-model-storage/llm-server" --host "$HOST" --port "$PORT"
fi
[ -s "$DIR/launch.args" ] || { echo "run-llama: $DIR/launch.args missing; start the GUI once (./llama-ctl.sh gui)" >&2; exit 1; }
mapfile -t CMD < "$DIR/launch.args"
echo "run-llama: ${CMD[*]}" >&2
exec "${CMD[@]}"
