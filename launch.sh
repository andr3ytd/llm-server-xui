#!/usr/bin/env bash
# Desktop-launcher entry point: (re)start llama-server + GUI; notify on failure. Usage: launch.sh [up|stop]
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
act="${1:-up}"
if out="$("$DIR/llama-ctl.sh" "$act" 2>&1)"; then
  [ "$act" = stop ] && notify-send "Llama Server" "Stopped"
else
  notify-send -u critical "Llama Server: $act failed" "${out:0:300}"
  exit 1
fi
