# Changelog

Notable changes in each version. The app shows these notes before it installs an update.

## 1.8.0

### Added

- **Open this app from another device** on your network, to check activity and control the server from its browser.
  Turn it on under **Network** and set a password; it is off until you do. Opening folders, installing updates, setup,
  firewall changes and the password itself stay on the server computer. Traffic is not encrypted, so use it only on a
  network you trust.
- **Activity** shows system RAM, and how much of it the model server uses, including the part the GPU holds. On
  computers with shared memory, such as Ryzen AI Max, that is where models are.

## 1.7.2

### Fixed

- Pausing a download now shows **Pausing…** immediately. If the connection stalls or times out after you pause, the
  download is left **paused** instead of failing, and **Resume** continues it.

## 1.7.1

### Added

- **Find models** lists downloads that did not finish, also after you close and reopen the app, with how far each one got.
  **Resume** continues from there; nothing resumes by itself. **Discard** deletes what was downloaded so far, after asking.
- A running download can be paused. This replaces Cancel.
- A chat button next to the server's status opens llama-server's own chat page in your browser, to try the model that is
  running.
- A resumed file is checked against the SHA-256 that Hugging Face publishes before it is used.

### Fixed

- The Copy path and Open in Files tooltips in folder headings now appear below the buttons, instead of being hidden by
  the page header.
- When a file changed on Hugging Face after its download was interrupted, the app no longer joins the old and new parts
  into a broken file. It asks before starting over.

## 1.7.0

### Added

- Setup now works on a computer that has no model server yet. It creates the background service for you, and when
  `llama-server` is missing it downloads an official llama.cpp build (Vulkan, for AMD, Intel and NVIDIA cards).
- `llama-xui setup --binary FILE` uses a `llama-server` you already have.

### Fixed

- Start, in the window or the tray menu, opens the setup when it is not finished, instead of failing with a message about the
  service's entry point.

## 1.6.0

### Added

- **Network page**: share the model server with your laptop or other devices at home with one switch. It shows the
  addresses to open, and what to enter in chat apps and coding tools.
- An access key protects a shared server. It is created for you, and you can copy, replace or turn it off.
- Firewall help for ufw and firewalld: the app can open the port to your own network, and close it again when you stop
  sharing.
- When the model server keeps failing, the app stops retrying after 10 failures in a row, sends a notification and explains
  the cause: not enough GPU memory (with the programs using the most), a port that another program has taken (with
  its name), or a setting that is not accepted. From there you can try again, change the model's settings or use
  another port.

### Changed

- A new app icon.
- "Bind host" moved from the default model settings to the Network page. If your server was already open to your network,
  it stays open without a key; the Network page suggests adding one.
- The tray status now follows the server when its port is changed.
- Dividers between setting rows are no longer missing in some places.

## 1.5.0

First public release.

### Added

- Updates from inside the app: it checks GitHub once a day, shows what changed, and installs the new version when you
  choose to. Turn the check off in Settings.
- Packages for Fedora and Arch Linux, next to the one for Ubuntu and Debian.
- A new app icon.
- Install instructions for new users, including a sample `llama-server` service.

### Changed

- The app's own page now uses port 27184 instead of 8000, which is less likely to clash with other programs. A port
  already set as `gui_port` in `config.json` is kept.
- On a desktop without tray icons, closing the window asks whether to keep the model server running.
