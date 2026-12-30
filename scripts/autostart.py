#!/usr/bin/env python3
"""Start Taskmaster automatically when you log in (macOS, Windows, Linux).

    python3 scripts/autostart.py install     # start at login, and start it now
    python3 scripts/autostart.py status      # is it running? which version?
    python3 scripts/autostart.py restart     # e.g. after `git pull`
    python3 scripts/autostart.py stop | start
    python3 scripts/autostart.py uninstall   # stop starting at login

Run it from anywhere; it works on the repository it lives in. Settings (instance name, sync
URL and token, port) go in the repository's .env file, which the app reads on start; see
.env.example. The app listens on 127.0.0.1 only (there is no login).

Per platform:
- macOS: a LaunchAgent (~/Library/LaunchAgents/io.taskmaster.app.plist), restarted if it crashes.
- Linux: a systemd user service (~/.config/systemd/user/taskmaster.service), restarted if it crashes.
- Windows: a hidden launcher in the Startup folder (Taskmaster.vbs); it restarts the app if it stops.

Only the standard library is used, so any Python 3.8+ can run this script; the app itself
runs through uv (https://docs.astral.sh/uv/), which must be installed.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LOGS = REPO / "data" / "logs"
LOG = LOGS / "taskmaster.log"
PIDFILE = REPO / "data" / "taskmaster.pid"
LABEL = "io.taskmaster.app"
UNIT = "taskmaster.service"


# Settings --------------------------------------------------------------------------------

def env_file_value(key: str, default: str = "") -> str:
    path = REPO / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("export "):
                line = line[7:]
            if line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key:
                return v.strip().strip("\"'")
    return default


def port() -> int:
    return int(os.environ.get("TASKMASTER_PORT") or env_file_value("TASKMASTER_PORT", "8000"))


def find_uv() -> str:
    found = shutil.which("uv")
    if found:
        return str(Path(found).resolve())
    home = Path.home()
    for candidate in (home / ".local/bin/uv", home / ".cargo/bin/uv", Path("/opt/homebrew/bin/uv"),
                      Path("/usr/local/bin/uv"), home / ".local/bin/uv.exe",
                      home / "AppData/Local/Programs/uv/uv.exe"):
        if candidate.is_file():
            return str(candidate)
    sys.exit("uv was not found. Install it first: https://docs.astral.sh/uv/getting-started/installation/")


def command(uv: str, p: int) -> list[str]:
    """The command that runs the app (from the repository folder)."""
    return [uv, "run", "--no-dev", "--frozen", "uvicorn", "taskmaster.app:app",
            "--host", "127.0.0.1", "--port", str(p)]


# Files for each platform (pure functions, so they can be tested anywhere) ---------------

def mac_plist(uv: str, p: int) -> dict:
    return {
        "Label": LABEL,
        "ProgramArguments": command(uv, p),
        "WorkingDirectory": str(REPO),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},  # restart after a crash, not after a clean stop
        "ThrottleInterval": 10,
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
        "EnvironmentVariables": {"PATH": f"{Path(uv).parent}:/usr/bin:/bin:/usr/sbin:/sbin"},
    }


def systemd_unit(uv: str, p: int) -> str:
    cmd = " ".join(f'"{a}"' if " " in a else a for a in command(uv, p))
    return f"""[Unit]
Description=Taskmaster
After=network-online.target

[Service]
WorkingDirectory={REPO}
ExecStart={cmd}
Restart=on-failure
RestartSec=10
StandardOutput=append:{LOG}
StandardError=append:{LOG}

[Install]
WantedBy=default.target
"""


def windows_cmdline(uv: str, p: int) -> str:
    """cmd.exe line. The outer quotes matter: cmd /c strips one pair when the line starts
    with a quoted path."""
    args = " ".join(f'"{a}"' if (" " in a or "\\" in a or "/" in a) else a for a in command(uv, p))
    return f'cmd /c "{args} >> "{LOG}" 2>&1"'


def windows_vbs(uv: str, p: int) -> str:
    def lit(s):  # a VBScript string literal
        return '"' + str(s).replace('"', '""') + '"'
    return f"""' Taskmaster launcher (made by scripts/autostart.py). Runs hidden; restarts the app if it stops.
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = {lit(REPO)}
shell.Environment("Process")("TASKMASTER_PIDFILE") = {lit(PIDFILE)}
Do
  shell.Run {lit(windows_cmdline(uv, p))}, 0, True
  If CreateObject("Scripting.FileSystemObject").FileExists({lit(REPO / 'data' / 'taskmaster.stop')}) Then Exit Do
  WScript.Sleep 10000
Loop
"""


# Platform actions --------------------------------------------------------------------------

def run(*args, check=True):
    return subprocess.run(list(args), check=check, capture_output=True, text=True)


class Mac:
    path = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    domain = f"gui/{os.getuid()}" if hasattr(os, "getuid") else ""

    def install(self, uv, p):
        import plistlib
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "wb") as f:
            plistlib.dump(mac_plist(uv, p), f)
        self.stop()
        self.start()

    def start(self):
        run("launchctl", "bootstrap", self.domain, str(self.path), check=False)

    def stop(self):
        run("launchctl", "bootout", f"{self.domain}/{LABEL}", check=False)

    def restart(self):
        if run("launchctl", "kickstart", "-k", f"{self.domain}/{LABEL}", check=False).returncode:
            self.start()

    def uninstall(self):
        self.stop()
        self.path.unlink(missing_ok=True)

    def installed(self):
        return self.path.is_file()

    def describe(self):
        return f"LaunchAgent {self.path}"


class Linux:
    path = Path.home() / ".config/systemd/user" / UNIT

    def install(self, uv, p):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(systemd_unit(uv, p))
        run("systemctl", "--user", "daemon-reload")
        run("systemctl", "--user", "enable", UNIT)
        self.restart()

    def start(self):
        run("systemctl", "--user", "start", UNIT)

    def stop(self):
        run("systemctl", "--user", "stop", UNIT, check=False)

    def restart(self):
        run("systemctl", "--user", "restart", UNIT)

    def uninstall(self):
        run("systemctl", "--user", "disable", "--now", UNIT, check=False)
        self.path.unlink(missing_ok=True)
        run("systemctl", "--user", "daemon-reload", check=False)

    def installed(self):
        return self.path.is_file()

    def describe(self):
        return f"systemd user service {self.path}"


class Windows:
    @property
    def path(self):
        return (Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
                / "Microsoft/Windows/Start Menu/Programs/Startup/Taskmaster.vbs")

    def install(self, uv, p):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # UTF-16 with a BOM: Windows Script Host reads that correctly for any user name.
        self.path.write_text(windows_vbs(uv, p), encoding="utf-16")
        self.stop()
        self.start()

    def start(self):
        (REPO / "data" / "taskmaster.stop").unlink(missing_ok=True)
        subprocess.Popen(["wscript", str(self.path)], close_fds=True)

    def stop(self):
        stop_flag = REPO / "data" / "taskmaster.stop"
        stop_flag.parent.mkdir(parents=True, exist_ok=True)
        stop_flag.write_text("stop")  # so the launcher doesn't restart it
        if PIDFILE.is_file():
            run("taskkill", "/PID", PIDFILE.read_text().strip(), "/T", "/F", check=False)
            PIDFILE.unlink(missing_ok=True)
        time.sleep(3)  # let the old launcher see the stop flag before a restart clears it

    def restart(self):
        self.stop()
        self.start()

    def uninstall(self):
        self.stop()
        self.path.unlink(missing_ok=True)

    def installed(self):
        return self.path.is_file()

    def describe(self):
        return f"Startup launcher {self.path}"


def platform_impl():
    system = platform.system()
    if system == "Darwin":
        return Mac()
    if system == "Windows":
        return Windows()
    if system == "Linux":
        if not shutil.which("systemctl"):
            sys.exit("This Linux system has no systemd; start Taskmaster from your desktop's autostart instead.")
        return Linux()
    sys.exit(f"Unsupported system: {system}")


# Commands ----------------------------------------------------------------------------------

def health(p: int, timeout: float = 2.0) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{p}/api/health", timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


def wait_until_up(p: int, seconds: int = 60) -> dict | None:
    """The first start can take a while: uv may install the dependencies."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        h = health(p)
        if h:
            return h
        time.sleep(1)
    return None


def report(p: int, impl) -> int:
    h = wait_until_up(p)
    if h:
        print(f"Running: http://127.0.0.1:{p} (copy '{h.get('instance')}', version {h.get('version', '?')}).")
        return 0
    print(f"Not answering on port {p} yet. See the log: {LOG}")
    return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Start Taskmaster automatically at login.")
    ap.add_argument("action", choices=["install", "uninstall", "start", "stop", "restart", "status"])
    ap.add_argument("--port", type=int, help="port (default: TASKMASTER_PORT in .env, else 8000)")
    args = ap.parse_args(argv)
    p = args.port or port()
    impl = platform_impl()
    LOGS.mkdir(parents=True, exist_ok=True)

    if args.action == "install":
        if not (REPO / ".env").is_file():
            print("Note: no .env file yet. Copy .env.example to .env to set the instance name and sync.")
        uv = find_uv()
        impl.install(uv, p)
        print(f"Installed: {impl.describe()}")
        print("Taskmaster now starts when you log in. Starting it now (the first start can take a minute)…")
        return report(p, impl)
    if args.action == "uninstall":
        impl.uninstall()
        print("Removed. Taskmaster no longer starts at login. Your data in data/ is untouched.")
        return 0
    if not impl.installed():
        print("Not installed yet. Run: python3 scripts/autostart.py install")
        return 1
    if args.action == "stop":
        impl.stop()
        print("Stopped. It starts again at the next login (or: python3 scripts/autostart.py start).")
        return 0
    if args.action in ("start", "restart"):
        getattr(impl, args.action)()
        return report(p, impl)
    h = health(p)
    print(f"Installed: {impl.describe()}")
    print(f"Running: http://127.0.0.1:{p} (copy '{h.get('instance')}', version {h.get('version', '?')})" if h
          else f"Not running on port {p}. Log: {LOG}")
    return 0 if h else 1


if __name__ == "__main__":
    sys.exit(main())
