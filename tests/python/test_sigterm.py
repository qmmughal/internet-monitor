"""`serve` stops cleanly on SIGTERM (how systemd and launchd stop the background service).

Runs a real server process. Skipped on Windows, which has no SIGTERM; there the service is stopped with the
process (Startup folder) or by Task Scheduler.
"""

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no SIGTERM on Windows")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_sigterm_closes_database_and_exits_zero(tmp_path):
    port = _free_port()
    env = dict(os.environ, INTERNET_MONITOR_HOME=str(tmp_path))
    proc = subprocess.Popen([sys.executable, "-m", "internet_monitor", "serve", "--port", str(port), "--no-collect"],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        # Generous: the first start on a CI runner (macOS especially) can be slow.
        deadline = time.time() + 90
        health = None
        while time.time() < deadline and health is None and proc.poll() is None:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=2) as r:
                    health = json.load(r)
            except OSError:
                time.sleep(0.3)
        if health is None:
            if proc.poll() is None:
                proc.kill()
            out, _ = proc.communicate(timeout=10)
            pytest.fail(f"server did not start (exit code {proc.returncode}); output:\n{out}")
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 0, out
    assert "Stopped." in out
    db = tmp_path / "internet-monitor.db"
    assert db.exists()
    wal = tmp_path / "internet-monitor.db-wal"
    assert not wal.exists() or wal.stat().st_size == 0   # checkpointed on close
    with sqlite3.connect(str(db)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
