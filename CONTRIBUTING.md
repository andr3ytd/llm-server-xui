# Contributing to Llama Server

Thanks for helping. Bug reports, ideas and pull requests are all welcome. By taking part you agree to follow the
[Code of Conduct](CODE_OF_CONDUCT.md).

## Project goal

An easy-to-use graphical interface for anyone who wants to turn their computer into a local AI server, on
consumer-grade hardware.

- **Accessible:** nobody should need deep knowledge of AI or coding to use it.
- **Powerful:** it may include features for people who code or use the command line. These should not get in the way
  of beginners.
- **Consumer-grade:** changes should not assume high-end equipment.

## Before you start

- **Bugs and ideas:** search the [issues](https://github.com/andr3ytd/llm-server-xui/issues) first, then open one with
  the matching template.
- **Security problems:** do not open an issue. See [SECURITY.md](SECURITY.md).
- **Larger changes:** open an issue before writing the code, so we can agree on the approach.

## What you need

Linux with systemd, and from your distribution:

- Python 3.11 or newer and `make`. This is enough for `make test`.
- For running the app: PyGObject, GTK 3, WebKit2GTK 4.1 and, for the tray icon, Ayatana AppIndicator. On Ubuntu or
  Debian: `python3-gi gir1.2-gtk-3.0 gir1.2-webkit2-4.1 gir1.2-ayatanaappindicator3-0.1`.

The app has no pip or npm packages, and changes should not add any.

## Run and test

```bash
make run     # development copy, port 27185, settings and state in ./.dev
make test    # unit tests (standard library only)
make smoke   # drives the real window with service control faked; needs a display
make shots   # screenshots of every page in build/shots/, with the service faked
```

Things to watch out for:

- **`make run` controls your real `llama-server` service.** Its settings are a separate copy, but Start, Restart and
  Stop act on the real service.
- Run `make smoke` as it is. On a desktop, do not wrap it in `dbus-run-session`.
- `make shots` reads your own settings, models and journal. Check the images for file paths, names and keys before
  attaching them to an issue or pull request.

## Where the code is

| Path | Contents |
|---|---|
| `llama_xui/` | The app: HTTP API (`backend.py`), GTK window and tray (`app.py`), service control (`svc.py`), setup, updates |
| `llama_xui/static/` | The page the window shows |
| `tests/` | Unit tests, the window smoke test, screenshots and the package test |
| `packaging/` | Files for the `.deb`, `.rpm` and Arch packages |

The [README](README.md#development) has more detail.

## Pull requests

1. Fork the repository and create a branch from `main`.
2. Keep one change per pull request, and add or update tests when behaviour changes.
3. Run `make test`. For changes to the window or the page, also run `make smoke`, and include screenshots from
   `make shots` if the look changes.
4. Update the README if what it describes changes.
5. Open the pull request against `main` and say what changed and how you checked it.

CI runs on every pull request, on Ubuntu 24.04, Debian 12 and 13, Fedora and Arch Linux. It runs the tests, builds the
packages, installs, updates and removes them in throwaway containers, and drives the window. `tests/package_test.sh`
is meant for those containers; you do not need to run it on your computer.

You do not need to change the version number or [CHANGELOG.md](CHANGELOG.md). The maintainer does that when releasing.
If users would notice your change, describe it in a sentence in the pull request.

## License

Contributions are released under the project's [MIT license](LICENSE).
