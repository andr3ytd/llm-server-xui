#!/usr/bin/env bash
# Start / stop / inspect the llama-server systemd service, or launch the GUI.
#   ./llama-ctl.sh up      <- the one command: (re)start the service, start the GUI if needed, open it
#   ./llama-ctl.sh start | stop | restart | status | logs | gui | install-sudoers
set -u
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE="$(python3 -c "import json,sys;print(json.load(open('$DIR/config.json')).get('service','llama-server'))" 2>/dev/null || echo llama-server)"

sc() {  # run systemctl with privileges: root -> sudo without password -> interactive sudo
  if [ "$(id -u)" = 0 ]; then systemctl "$@"; return; fi
  if sudo -n systemctl "$@" 2>/dev/null; then return 0; fi
  if [ -t 0 ]; then sudo systemctl "$@"; return; fi
  echo "Need privileges to run 'systemctl $*'. Run once in a terminal:  $0 install-sudoers" >&2
  return 1
}

case "${1:-}" in
  start|stop|restart)
    act="$1"
    # An explicit start/restart means "load the model": drop the idle-on-boot flag (see run-llama.sh).
    # If the service is already up idle, a plain "start" would be a no-op, so restart it instead.
    if [ "$act" != stop ] && [ -e "$DIR/start-idle" ]; then rm -f "$DIR/start-idle"; act=restart; fi
    sc "$act" "$SERVICE" && echo "$SERVICE: $1 ok" ;;
  up)   # single launcher: idempotent, never starts a second server
    rm -f "$DIR/start-idle"   # explicit launch -> load the selected model
    sc restart "$SERVICE" || exit 1
    read -r API_PORT GUI_PORT < <(python3 -c "import json;c=json.load(open('$DIR/config.json'));print(c.get('api_port',8080),c.get('gui_port',27184))")
    up_port() { ss -ltn "sport = :$1" 2>/dev/null | grep -q LISTEN; }
    OPEN=1; up_port "$GUI_PORT" || { OPEN=0; setsid nohup python3 "$DIR/xui.py" >/dev/null 2>&1 & }  # new GUI opens its own page
    printf 'waiting for llama-server on :%s ' "$API_PORT"
    for _ in $(seq 1 120); do
      curl -fs "http://127.0.0.1:$API_PORT/health" >/dev/null 2>&1 && { echo ok; break; }
      systemctl is-active --quiet "$SERVICE" || { echo; echo "service failed: journalctl -u $SERVICE -n 30" >&2; exit 1; }
      printf .; sleep 1
    done
    [ "$OPEN" = 1 ] && { xdg-open "http://127.0.0.1:$GUI_PORT" >/dev/null 2>&1 || true; }
    echo "GUI: http://127.0.0.1:$GUI_PORT" ;;
  status)
    systemctl is-active "$SERVICE"; systemctl status "$SERVICE" --no-pager -n 0 2>/dev/null | sed -n '1,4p' ;;
  logs)
    journalctl -u "$SERVICE" -f -n 50 ;;
  gui)
    exec python3 "$DIR/xui.py" ;;
  install-wrapper)   # one-time: make the service start via run-llama.sh so the GUI can pick the model
    d=/etc/systemd/system/$SERVICE.service.d
    printf '[Service]\nExecStart=\nExecStart=%s/run-llama.sh\n' "$DIR" | { sudo mkdir -p "$d" && sudo tee "$d/xui.conf" >/dev/null; } \
      && sudo systemctl daemon-reload && echo "Installed $d/xui.conf. The running server is unchanged; pick a model in the GUI and Restart." ;;
  uninstall-wrapper)
    sudo rm -f "/etc/systemd/system/$SERVICE.service.d/xui.conf" && sudo systemctl daemon-reload && echo "Removed; original unit is in effect again." ;;
  install-sudoers)
    f=/etc/sudoers.d/llama-ctl
    rule="$USER ALL=(root) NOPASSWD: /usr/bin/systemctl start $SERVICE, /usr/bin/systemctl stop $SERVICE, /usr/bin/systemctl restart $SERVICE"
    echo "$rule" | sudo tee "$f.tmp" >/dev/null && sudo visudo -cf "$f.tmp" >/dev/null \
      && sudo chmod 440 "$f.tmp" && sudo mv "$f.tmp" "$f" && echo "Installed $f (passwordless start/stop/restart of $SERVICE)" \
      || { sudo rm -f "$f.tmp"; echo "failed" >&2; exit 1; } ;;
  *)
    echo "usage: $0 {up|start|stop|restart|status|logs|gui|install-sudoers|install-wrapper|uninstall-wrapper}" >&2; exit 2 ;;
esac
