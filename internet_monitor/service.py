"""Run ``internet-monitor serve`` in the background at login, without administrator rights.

* **Linux**: a systemd *user* unit (``~/.config/systemd/user/internet-monitor.service``),
  restarted on failure.
* **macOS**: a LaunchAgent (``~/Library/LaunchAgents/io.github.qmmughal.internet-monitor.plist``),
  restarted if it exits with an error.
* **Windows**: a small launcher in the user's Startup folder that starts
  ``pythonw -m internet_monitor serve`` at login (no console window, no admin).
  ``--method task`` uses a Task Scheduler logon task instead, which restarts on
  failure but may need administrator rights on some systems.

Nothing is installed until the user runs ``internet-monitor service install``;
``--dry-run`` shows exactly what would be written and run. Output goes to
``serve.log`` in the configuration folder.
"""

from __future__ import annotations

import os
import platform
import shlex
import sys
from pathlib import Path
from typing import List, Optional

from . import config
from .runner import run as run_command

NAME = "internet-monitor"
LABEL = "io.github.qmmughal.internet-monitor"
TASK_NAME = "Internet Monitor"


def log_path() -> Path:
    return config.home() / "serve.log"


def serve_argv(port: int = 8765, python: Optional[str] = None, windowless: bool = False) -> List[str]:
    exe = python or sys.executable
    if windowless and exe.lower().endswith("python.exe"):
        cand = exe[:-len("python.exe")] + "pythonw.exe"
        if os.path.exists(cand):
            exe = cand
    return [exe, "-m", "internet_monitor", "serve", "--port", str(int(port)), "--log-file", str(log_path())]


def _xml(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def files(system: str, port: int = 8765, python: Optional[str] = None, method: str = "startup") -> dict:
    """What would be written: {path: content}, plus commands to activate it. Pure (testable)."""
    home = Path.home()
    if system == "Linux":
        argv = serve_argv(port, python)
        path = home / ".config" / "systemd" / "user" / f"{NAME}.service"
        content = f"""[Unit]
Description=Internet Monitor (local network monitoring and dashboard)
After=network-online.target

[Service]
ExecStart={" ".join(shlex.quote(a) for a in argv)}
Restart=on-failure
RestartSec=10
# Runs as you, without extra privileges.
NoNewPrivileges=true

[Install]
WantedBy=default.target
"""
        return {"files": {str(path): content},
                "activate": [["systemctl", "--user", "daemon-reload"],
                             ["systemctl", "--user", "enable", "--now", f"{NAME}.service"]],
                "deactivate": [["systemctl", "--user", "disable", "--now", f"{NAME}.service"]],
                "note": "To keep it running when you are logged out: loginctl enable-linger $USER (optional)."}
    if system == "Darwin":
        argv = serve_argv(port, python)
        path = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        args = "\n".join(f"    <string>{_xml(a)}</string>" for a in argv)
        content = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>
{args}
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>30</integer>
</dict>
</plist>
"""
        uid = str(os.getuid()) if hasattr(os, "getuid") else "501"
        return {"files": {str(path): content},
                "activate": [["launchctl", "bootstrap", f"gui/{uid}", str(path)]],
                "deactivate": [["launchctl", "bootout", f"gui/{uid}", str(path)]], "note": None}
    if system == "Windows":
        argv = serve_argv(port, python, windowless=True)
        if method == "task":
            tr = " ".join(f'"{a}"' if " " in a else a for a in argv)
            return {"files": {},
                    "activate": [["schtasks", "/Create", "/TN", TASK_NAME, "/TR", tr, "/SC", "ONLOGON",
                                  "/RL", "LIMITED", "/F"]],
                    "deactivate": [["schtasks", "/Delete", "/TN", TASK_NAME, "/F"]],
                    "note": "Task Scheduler logon tasks may need administrator rights; use the default method if "
                            "this is refused."}
        startup = Path(os.environ.get("APPDATA", str(home / "AppData" / "Roaming"))) / \
            "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
        path = startup / "Internet Monitor.cmd"
        quoted = " ".join(f'"{a}"' for a in argv)
        content = f"""@echo off
rem Starts Internet Monitor in the background at login. Remove this file to stop that.
start "" /b {quoted}
"""
        return {"files": {str(path): content}, "activate": [], "deactivate": [],
                "note": "Starts at your next login. It does not restart automatically after a crash; use "
                        "--method task for that."}
    raise ValueError(f"background service is not supported on {system}")


def install(port: int = 8765, method: str = "startup", dry_run: bool = False, system: Optional[str] = None,
            runner=run_command, start_now: bool = True) -> dict:
    system = system or platform.system()
    plan = files(system, port, method=method)
    steps = []
    if dry_run:
        return dict(plan, system=system, dry_run=True, steps=[])
    for path, content in plan["files"].items():
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        steps.append({"wrote": path})
    for argv in plan["activate"]:
        r = runner(argv, timeout=30)
        steps.append({"ran": argv, "ok": r.ok, "error": r.error or (None if r.ok else (r.stderr or r.stdout)[-500:])})
        if not r.ok:
            return dict(plan, system=system, ok=False, steps=steps)
    if system == "Windows" and method == "startup" and start_now:
        import subprocess
        argv = serve_argv(port, windowless=True)
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            subprocess.Popen(argv, creationflags=flags, close_fds=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            steps.append({"started": argv})
        except OSError as exc:
            steps.append({"started": argv, "error": str(exc)})
    return dict(plan, system=system, ok=True, steps=steps)


def uninstall(method: str = "startup", system: Optional[str] = None, runner=run_command) -> dict:
    system = system or platform.system()
    plan = files(system, method=method)
    steps = []
    for argv in plan["deactivate"]:
        r = runner(argv, timeout=30)
        steps.append({"ran": argv, "ok": r.ok})
    for path in plan["files"]:
        p = Path(path)
        if p.exists():
            p.unlink()
            steps.append({"removed": path})
    return {"system": system, "ok": True, "steps": steps,
            "note": "A server that is already running keeps running until you stop it or log out."}


def status(port: int = 8765, system: Optional[str] = None, runner=run_command) -> dict:
    system = system or platform.system()
    plan = files(system, port)
    installed = any(Path(p).exists() for p in plan["files"])
    out = {"system": system, "installed": installed, "files": list(plan["files"]), "log": str(log_path())}
    if system == "Windows":
        r = runner(["schtasks", "/Query", "/TN", TASK_NAME], timeout=15)
        out["task_installed"] = r.ok
        out["installed"] = installed or r.ok
    elif system == "Linux":
        r = runner(["systemctl", "--user", "is-active", f"{NAME}.service"], timeout=15)
        out["active"] = (r.stdout or "").strip() == "active"
    elif system == "Darwin":
        uid = str(os.getuid()) if hasattr(os, "getuid") else "501"
        out["active"] = runner(["launchctl", "print", f"gui/{uid}/{LABEL}"], timeout=15).ok
    try:
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/api/v1/health", timeout=2) as resp:
            out["responding"] = resp.status == 200
    except Exception:
        out["responding"] = False
    return out
