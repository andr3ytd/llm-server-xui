"""The "Start at login" autostart entry (XDG autostart). Off unless the user ticks the tray checkbox."""
import os

APP_NAME = "Llama Server"


def entry_path(app_id, config_home):
    return os.path.join(config_home, "autostart", app_id + ".desktop")


def entry_text(app_id, exec_cmd="/usr/bin/llama-xui"):
    return ("[Desktop Entry]\nType=Application\nName=%s\nComment=Llama Server in the system tray\n"
            "Exec=%s --hidden\nIcon=%s\nTerminal=false\nX-GNOME-Autostart-enabled=true\n" % (APP_NAME, exec_cmd, app_id))


def is_enabled(app_id, config_home):
    p = entry_path(app_id, config_home)
    if not os.path.isfile(p):
        return False
    return "X-GNOME-Autostart-enabled=false" not in open(p).read()


def set_enabled(app_id, config_home, on, exec_cmd="/usr/bin/llama-xui"):
    p = entry_path(app_id, config_home)
    if on:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w") as f:
            f.write(entry_text(app_id, exec_cmd))
        os.replace(tmp, p)
    else:
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
