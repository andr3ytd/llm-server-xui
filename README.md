# Llama Server (llama-xui)

The goal: an easy-to-use graphical interface for anyone who wants to turn their computer into a local AI server,
on consumer-grade hardware. You should not need deep knowledge of AI or coding to use it, and it may also offer features
for people who code or use the command line, so that it is powerful for beginners and power users alike.

It is a Linux desktop app for running local LLMs with `llama-server` from [llama.cpp](https://github.com/ggml-org/llama.cpp).
Pick a model, load it and watch it work, without editing command lines or systemd units each time.

![Activity page: a loaded model, its API address, token speeds, context use, GPU memory and load, and recent requests](docs/screenshot.webp)

*Shown with sample data; speeds depend on your hardware and model.*

## Main features

- **Control the server**: load, restart or stop from the window or the tray icon. `llama-server` runs as a systemd
  service, so closing the window leaves it running.
- **Watch activity**: generation and prompt speed, context use, recent requests, events and the live log, plus VRAM,
  load, temperature and power on AMD GPUs.
- **Find and download models**: search Hugging Face for GGUF files, see whether each should fit in memory (VRAM is
  detected on AMD GPUs only), and pause or resume downloads,
  also after closing the app.
- **Tune each model**: context size, GPU layers, KV cache type and extra flags, with shared defaults.
- **Connect other apps**: copy the OpenAI-compatible base URL into any chat app or coding tool.
- **Share on your network**: one switch lets a laptop or phone at home use the model, protected by an access key.
- **Start your way**: load the last model at boot, or start idle with no GPU memory used.
- **Stay up to date**: the app tells you about new versions, shows what changed and installs them for you.
- **Small and local**: Python 3, GTK 3 and WebKit2GTK from your distribution, with no pip or npm packages. The dashboard
  listens on `127.0.0.1` only.

See [Install](#install) to get started.

## How it behaves

- Opening the app shows the window. It never restarts the server. Only the Start / Restart / Stop buttons
  (page or tray menu) touch the service.
- Launching it again shows the existing window (single instance). Minimise works normally.
- Closing the window (X) hides it to the tray; downloads, the local backend and the server keep running.
- **Quit and stop server** (tray menu or Ctrl+Q) stops `llama-server`
  and then exits, showing "Stopping server…" meanwhile. If the server is already stopped it just exits. If the
  stop fails you get the error with "Stay open" or "Quit anyway". With downloads active it asks once first.
  Only an explicit quit stops the server: SIGTERM, logout or a crash do not. Opening the app never starts it.
  The development copy (`make run`) does not stop the server on quit (its menu says so);
  `LLAMA_XUI_STOP_ON_QUIT=0|1` overrides either way.
- Pages, in the sidebar: **Activity** (speed, GPU, requests, events, journal), **Models** (load, Configure, delete),
  **Find models** (Hugging Face search and downloads), **Network** (sharing with other devices) and **Settings** (theme, startup, default model settings, and
  read-only details under Advanced). The app reopens on the last page.
- The chat button next to the status opens llama-server's built-in chat page in the default browser. It shows while a model
  is running, and not when the server was started with `--no-webui`.
- Unfinished downloads are listed on the Find models page after the app is opened again. They stay paused until you press
  Resume, which continues in the folder where they began and checks the finished file's SHA-256. If the file has
  changed on Hugging Face, the app asks before starting over. Discard deletes the partial files (`*.gguf.part`). Partial
  files from version 1.7.0 or older are not listed: press Download on the same file again to continue them.
- If `llama-server` fails 10 times in a row, each time within 5 minutes of starting, the service is stopped instead of retrying
  forever, also when the app is closed. The app sends a notification and says why: not enough GPU memory, a port in use
  by another program, or a setting that is not accepted. Start, load or restart begins a new count, and so does a reboot.
- Updates: the installed app asks GitHub once a day whether there is a newer [release](https://github.com/andr3ytd/llm-server-xui/releases)
  (Settings, Updates; can be turned off). It shows the notes of every version you missed. **Update** downloads the
  package, checks it against the SHA-256 that GitHub publishes, asks for your password, installs it with apt or
  dnf and restarts the app. On Arch it only tells you: update with pacman or your AUR helper. The model server keeps running. Nothing is downloaded or installed without your click.
- Updating by hand: installing a newer package does not change the copy that is running. The app notices within seconds and
  offers **Restart to update** (in the window and the tray menu). That restarts only the app, not `llama-server`.
- Tray menu: server status, Open, Start / Restart / Stop server (Start reads "Load selected model" while the server is up idle), "Start at login" (off by default; writes
  `~/.config/autostart/dev.llamaxui.LlamaServer.desktop` which runs `llama-xui --hidden`), Quit and stop server.
- Without the tray library, or on a desktop with no tray host, the app still works; closing the window then quits
  instead of hiding, so a window is never stranded invisible. It asks whether to keep the model server running.
- The backend listens on `127.0.0.1` (port `gui_port`, default 27184) inside the app process; the network access above
  is a second listener that exists only while it is turned on. If the port is
  taken the app says so and exits. Requests are checked for a loopback `Host` header and POSTs need `X-XUI: 1`.
  Model-folder path checks guard delete, open-folder and model selection.

## Open the app from another device

Under **Network**, set a password and turn on **Open this app from my network**. The page shows the addresses to open,
such as `http://my-pc.local:27284` (port `remote_port` in `config.json`, default `gui_port` + 100). After signing in you
get the same pages as on the server computer.

- Anyone with the password can control the server and delete models. Extra arguments and the slot save path are read-only
  there, because they can make `llama-server` run commands or write files. Opening folders, installing updates, setup,
  firewall changes and managing this access work only on the server computer.
- Traffic is plain HTTP: the password can be read by others on the same network. Use it at home, not on public Wi-Fi,
  and do not reuse an important password.
- Only devices with a private network address are answered. Five wrong passwords pause that device for a minute.
- It works while the app is running, also hidden in the tray. A login lasts up to 7 days, and ends when the app restarts
  or the password changes.

## Use it from another device

Open **Network** and turn on **Share on my network**. The page then shows:

- the addresses to open in a browser on the other device, such as `http://my-pc.local:8080`. `llama-server` has its own chat
  page there. The first time it says "Access denied": choose **Enter API Key** and paste the access key.
- the base URL, key and model name for chat apps and coding tools.

If ufw or firewalld is active, the page offers to open the port to your own network. Other firewalls are yours to set up.
Turning sharing off makes the server local again, and removes the firewall rule the app added.

Things to know:

- Traffic is plain HTTP, so anyone on the same network could read it, key included. Share at home, not on public Wi-Fi.
- Nothing here makes the server reachable from the internet. If this computer has a public address, the page warns you.
- While sharing with a key is on, apps on this computer need the key too.
- Load a model first. While none is loaded, other devices can connect but not chat.
- Only the model server is shared. This app's own page stays on `127.0.0.1`.
- The switch sets `host` in `launch-config.json` (`0.0.0.0` or `127.0.0.1`). A specific address you put there yourself is kept.

## Where things live

| What | Where |
|---|---|
| Code | `/usr/lib/llama-xui` (launcher `/usr/bin/llama-xui`) |
| Settings: `config.json`, `launch-config.json`; the access key: `api-key` (readable by you only) | `${XDG_CONFIG_HOME:-~/.config}/llama-xui` |
| State: `model.sel`, `launch.args`, `session`, `speed-history.json`, `downloads.json` (unfinished downloads), `webkit/` (theme etc.) | `${XDG_STATE_HOME:-~/.local/state}/llama-xui` |

`config.json` has the service name, ports and model folders; `launch-config.json` the llama-server binary and
launch defaults. Generic examples: `llama_xui/defaults/`.

systemd starts the service without your desktop session's environment, so `llama-xui setup` writes the resolved
config and state directories into the service drop-in (`Environment=LLAMA_XUI_CONFIG_DIR=…`). The GUI and the
service therefore always read the same files.

First run: if the settings are missing, the app copies (never moves, never overwrites) them from the old
`llm-server-xui` folder, which it finds from the service's current `ExecStart` (or `LLAMA_XUI_LEGACY_DIR`, or
`llama-xui setup --from DIR`). This happens once per state directory (marker `.migrated-from`), so a cleared
`start-idle` is not brought back. With no old folder, generic defaults are created.

### Loading a model at startup

`load_on_start` in `config.json` (Settings, Startup; off until you turn it on) decides what happens when the computer
starts. On: the last model loads. Off: the service starts in router mode with no model and no GPU memory used. When it
is on, opening the app also loads the last model if the server is stopped, except after **Restart to update**.

Loading a model by hand never changes the setting. It is recorded in the `session` state file together with the kernel's
boot id, so a crash brings the same model back and the next boot follows the setting again. See `llama_xui/startup.py`.
The `start-idle` flag of older versions is honoured until the app is first opened, then removed.

### How it works

The app writes the final command to `launch.args`, which the service runs. Token speeds are parsed from the service's
journal, and GPU stats come from amdgpu sysfs (no rocm-smi).

## Development

```bash
make run     # development copy: app id dev.llamaxui.LlamaServer.Dev, port 27185, data in ./.dev
make test    # unittest suite (stdlib only)
make smoke   # drives the real window, service control faked (needs a display)
make shots   # screenshots of every page from the app's engine, service faked (build/shots/)
make deb     # dist/llama-xui_<version>_all.deb
make rpm     # dist/llama-xui-<version>-1.noarch.rpm  (needs rpm-build)
make arch    # dist/llama-xui-<version>-1-any.pkg.tar.zst and its PKGBUILD  (needs base-devel)
```

`make run` can run beside the installed app. It does not write the live service's files (it uses `./.dev`, and only
*reads* the old folder for the first-run copy). **Its Start / Restart / Stop buttons control the real
`llama-server` service**, and the page shows a banner saying so. Its model and settings are its own copy; the
service reads the installed app's. It has no desktop file, so the dock shows a generic icon, and "Start at login"
is disabled.

`make smoke` runs `tests/gui_smoke.py`, a window test with a fake tray. It is not part of `make test`.

Layout: `llama_xui/` (`paths.py` directories and migration, `svc.py` systemd control, `entry.py` the service entry
point, `backend.py` HTTP API, `llamacpp.py` llama-server download, `app.py` GTK window and tray, `setup.py`, `updater.py`, `cli.py`), `llama_xui/static/` (page and
icon), `packaging/`, `tests/`. The shell scripts in the root and `xui.py` (now a thin shim) only serve
the old folder setup.

### Releasing

1. Set the version in `llama_xui/__init__.py` and add its section to [CHANGELOG.md](CHANGELOG.md).
2. Push to `main`, then push a matching tag, for example `v1.5.0`.

The release workflow tests, builds and publishes the `.deb`, `.rpm` and Arch packages with that changelog section as
their notes. Installed copies
offer it within a day.

## Install

Requirements: Ubuntu 24.04+, Debian 12+, Fedora or Arch Linux (or a distribution based on them). Live GPU stats need an
AMD GPU (amdgpu driver).

You do not need to install [llama.cpp](https://github.com/ggml-org/llama.cpp) or write a systemd unit first. When the app
opens for the first time, **Set up** adds what is missing:

- No `llama-server`: it downloads the newest official Vulkan build (x64 or arm64) from llama.cpp's GitHub releases, checks
  it against the published SHA-256, and puts it in `~/.local/state/llama-xui/llama.cpp`. It works with AMD, Intel and NVIDIA
  cards through your Vulkan driver, and on the processor without one. The app does not update it afterwards.
- No service: it creates and enables `/etc/systemd/system/llama-server.service`, which runs as your user.

An existing service or `llama-server` is used as it is; an existing unit file is never edited. To use your own build (CUDA or ROCm,
say), run `llama-xui setup --binary /full/path/to/llama-server`.

Download the package for your system from the [latest release](https://github.com/andr3ytd/llm-server-xui/releases/latest)
and install it from the folder you saved it in.

Ubuntu, Debian, Mint, Pop!_OS:

```bash
sudo apt install ./llama-xui_*_all.deb
```

Fedora:

```bash
sudo dnf install ./llama-xui-*.noarch.rpm
```

Arch, Manjaro, EndeavourOS (the tray icon needs `libayatana-appindicator`):

```bash
sudo pacman -U ./llama-xui-*-any.pkg.tar.zst
```

This only adds files under `/usr`: no user files are touched and the service is not restarted. To build a package
yourself, see [Development](#development). On another systemd distribution with Python 3.11+, PyGObject, GTK 3 and
WebKit2GTK 4.1, `sudo make install` puts the same files in place and `sudo make uninstall` removes them.

**Tray icon in GNOME:** it needs the *AppIndicator* extension. Ubuntu has it on already; on Fedora and Arch install
`gnome-shell-extension-appindicator`, log out and in, and turn it on in the Extensions app.

**SELinux (Fedora):** if the service log says permission was denied for a `llama-server` in your home folder, move it to
`/usr/local/bin`, or label it as a program:

```bash
sudo semanage fcontext -a -t bin_t "/full/path/to/llama-server" && sudo restorecon -v "/full/path/to/llama-server"
```

Start "Llama Server" from the app grid. Until the service uses this app, it opens on a **getting started** screen:
"Set up" installs what is missing (above), shows the system password prompt (pkexec), writes the drop-in and a sudoers rule that lets your user
`start|stop|restart` this one service without a password, then you pick a model to load. `llama-xui setup` does the same
in a terminal, and `llama-xui setup --dry-run` only prints the plan. The development copy never shows this screen.

Setup saves the full path of `llama-server` as `binary` in `~/.config/llama-xui/launch-config.json`, for example `["/opt/llama.cpp/llama-server"]`.

## Switch over from the old folder

Only for people who ran the earlier `llm-server-xui` scripts from a folder; new users can skip this and "Roll back".

1. Install the package (above).
2. Open the app and press **Set up**, or run `llama-xui setup` in a terminal, which does the same: it shows exactly what it will change and asks to continue. It copies your settings, then asks
   for your password (sudo, or `--use pkexec`) to: point the `llama-server` drop-in at `/usr/bin/llama-xui service-run`,
   make sure the sudoers rule for passwordless `start|stop|restart llama-server` exists (validated with `visudo`),
   and `daemon-reload`. It does **not** restart the server; `--dry-run` only prints the plan.
3. Apply it when convenient: **Restart** in the app (or tray), or reboot. Check with
   `systemctl cat llama-server` — `ExecStart` should be `/usr/bin/llama-xui service-run`.
4. Optional cleanup, yours to do: remove the old launcher `~/.local/share/applications/llama-server-xui.desktop`
   so the grid has one "Llama Server". The old folder can then be kept as a backup or removed.

## Roll back

```bash
llama-xui setup --undo      # restores the previous drop-in (saved as xui.conf.pre-llama-xui) and removes /etc/sudoers.d/llama-xui
```

A service that setup created is removed as well. Otherwise, Restart (or `sudo systemctl restart llama-server`). The service uses `run-llama.sh` in the old folder again,
with the old folder's own `config.json`, `launch.args` etc., which were never modified. Changes made in the new app
afterwards are not in the old folder. (The old `/etc/sudoers.d/llama-ctl`, if present, is never touched.)

## Uninstall

```bash
llama-xui setup --undo            # first: the package refuses to be removed while a drop-in uses it
sudo apt remove llama-xui         # Fedora: dnf remove, Arch: pacman -R
```

Your settings (`~/.config/llama-xui`), state (`~/.local/state/llama-xui`) and, if you ticked it, the autostart file
`~/.config/autostart/dev.llamaxui.LlamaServer.desktop` are left alone; delete them if you want them gone.

## Command line

```
llama-xui [--hidden]               open the app (--hidden: start in the tray)
llama-xui setup [--undo] [--dry-run] [--binary FILE] [--from DIR] [--use sudo|pkexec]
llama-xui ctl start|stop|restart|status
llama-xui service-run              systemd entry point; refuses to run outside the service
```

## License

[MIT](LICENSE), including the app icon, which is original artwork by Andrei Cotovanu.

`.claude/skills/polish-ui` is adapted from two MIT-licensed skills, see its
[NOTICE](.claude/skills/polish-ui/NOTICE.md).

This project is not affiliated with llama.cpp or Hugging Face.
