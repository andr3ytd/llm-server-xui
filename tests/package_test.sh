#!/bin/bash
# Install, update and remove a real package. ONLY for a throwaway container or CI machine: it needs root, installs
# packages and writes to /etc/systemd.   tests/package_test.sh deb|rpm|arch PACKAGE NEWER_PACKAGE
set -euo pipefail
[ "${CI:-}" = true ] || { echo "refusing to run outside CI (set CI=true in a throwaway container)" >&2; exit 2; }
KIND=$1 OLD=$(realpath "$2") NEW=$(realpath "$3")
step() { echo "=== $*"; }
app() { PYTHONPATH=/usr/lib/llama-xui python3 -P -W ignore -c "$1"; }
case $KIND in
deb)  add() { DEBIAN_FRONTEND=noninteractive apt-get install -y "$1"; }; del() { apt-get remove -y llama-xui; } ;;
rpm)  add() { dnf install -y "$1"; };                                    # keep the libraries: the window test that follows needs them
      del() { dnf remove -y --setopt=clean_requirements_on_remove=False llama-xui; } ;;
arch) add() { pacman -U --noconfirm "$1"; };                             del() { pacman -R --noconfirm llama-xui; } ;;
esac

step "install"
add "$OLD"
[ "$KIND" != arch ] || pacman -S --noconfirm --needed libayatana-appindicator   # optional there
step "the libraries load, the tray included, and the app knows its package type"
cd /
app "from llama_xui import app, updater; assert app.AppIndicator, 'no tray library'; assert updater.supported(); k = updater.kind(); assert k == {'arch': None}.get('$KIND', '$KIND'), k"
llama-xui setup --dry-run >/dev/null

step "removal is refused while a service uses the app"
D=/etc/systemd/system/llama-server.service.d
mkdir -p $D
printf '[Service]\nExecStart=\nExecStart=/usr/bin/llama-xui service-run\n' > $D/xui.conf
if del; then echo "FAIL: the package was removed" >&2; exit 1; fi
test -x /usr/bin/llama-xui

step "update to the newer package while the service uses the app"
if [ "$KIND" = arch ]; then
  add "$NEW"
else   # with the script the app runs as root
  app "
import hashlib
from llama_xui import updater
sha = hashlib.sha256(open('$NEW', 'rb').read()).hexdigest()
print(updater.install_script('$NEW', {'kind': '$KIND', 'version': '99.0.0', 'name': updater.ASSETS['$KIND'] % '99.0.0', 'sha256': sha}))" > /tmp/update.sh
  /bin/sh -s < /tmp/update.sh
  if /bin/sh -s < /tmp/update.sh; then echo "FAIL: the same version was installed twice" >&2; exit 1; fi
fi
case $KIND in
deb)  V=$(dpkg-query -W -f '${Version}' llama-xui) ;;
rpm)  V=$(rpm -q --qf '%{VERSION}' llama-xui) ;;
arch) V=$(pacman -Q llama-xui | sed 's/.* //; s/-1$//') ;;
esac
test "$V" = 99.0.0

step "removal works after the undo"
rm -r $D
del
test ! -e /usr/bin/llama-xui
test ! -e /usr/lib/llama-xui/llama_xui/app.py
step "all passed"
