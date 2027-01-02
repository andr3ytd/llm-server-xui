# Security Policy

## Supported versions

Only the [latest release](https://github.com/andr3ytd/llm-server-xui/releases/latest) gets security fixes.

## Reporting a vulnerability

Please do not open a public issue, pull request or discussion about a security problem.

Report it privately through GitHub: on the repository's **Security** tab, choose
[**Report a vulnerability**](https://github.com/andr3ytd/llm-server-xui/security/advisories/new).

Include the version, your distribution, the steps to reproduce it and what an attacker could do. Remove passwords,
access keys and personal paths from logs.

This project is maintained in spare time. Expect a first reply within 7 days. Please allow time for a fix and a
release before you publish details.

## What is in scope

For example:

- Getting into **Open this app from my network** without the password, or doing there what only the server computer may
  do, such as changing extra arguments, installing updates or running setup.
- A website open in a browser that can reach or control the app.
- Running commands or writing files through the app beyond what it is meant to allow.
- Problems in the setup scripts, the sudoers rule, the update check or the packages.

Problems in [llama.cpp](https://github.com/ggml-org/llama.cpp) itself, including `llama-server` and its web page,
belong to that project.

## Known limitations

These are how the app works today. They do not need a report, but ideas for improving them are welcome as issues.

- **Network access uses plain HTTP.** With **Open this app from my network** or **Share on my network** turned on,
  anyone on the same network can read the traffic, including the password, the login cookie and the access key. Use it
  only on a network you trust, never on public Wi-Fi, do not reuse an important password, and do not forward these
  ports to the internet.
- **The password gives control of the server.** Whoever has it can start and stop it, change most settings, download
  models and delete them.
- **The page on the server computer has no password.** It listens on `127.0.0.1` only, but other users and programs on
  the same computer can use it. Do not run the app on a computer shared with people you do not trust.

Both network options are off until you turn them on. The [README](README.md#open-the-app-from-another-device) describes
what protects them.
