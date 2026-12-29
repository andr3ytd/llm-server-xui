# Changelog

Notable changes in each version. The app shows these notes before it installs an update.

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
