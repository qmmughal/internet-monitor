"""CLI for incidents, readiness, repairs, service, db and doctor (isolated config folder, no network)."""

import json
import time
from pathlib import Path

import pytest

from internet_monitor import cli, commands_v2, oiif, service, storage
from internet_monitor.history import History, Sample
from internet_monitor.incidents import IncidentEngine
from internet_monitor.runner import CommandResult


def _seed_incident():
    st = storage.Store(storage.default_path(), batch_s=0.05)
    h = History(store=st)
    e = IncidentEngine({"open_after": 2, "close_after": 2}, store=st, history=h)
    t0 = time.time() - 600
    for i in range(12):
        bad = 4 <= i < 8
        s = Sample(ts=t0 + i * 10, mode="live", connected=True, ssid="Home", signal_dbm=-50, gateway_ms=2.0,
                   gateway_loss_pct=0.0, internet_ms=None if bad else 20.0, dns_ms=None if bad else 10.0,
                   probed=True, iface="Wi-Fi", iface_type="wifi")
        h.add(s)
        e.on_sample(s)
    st.close()
    return e.list()[0]["incident_id"]


def run(argv, capsys):
    code = cli.main(argv)
    return code, capsys.readouterr().out


def test_incidents_commands(capsys, tmp_path):
    assert run(["incidents", "list"], capsys)[0] == 3  # no database yet
    iid = _seed_incident()
    code, text = run(["incidents", "list", "--json"], capsys)
    assert code == 0 and json.loads(text)["incidents"][0]["incident_id"] == iid
    code, text = run(["incidents", "show", iid[:8]], capsys)
    assert code == 0 and "Suspected causes" in text
    out_file = tmp_path / "inc.json"
    assert run(["incidents", "export", iid[:8], "--format", "json", "-o", str(out_file)], capsys)[0] == 0
    doc = json.loads(out_file.read_text())
    assert oiif.validate(doc) == [] and "Home" not in out_file.read_text()
    code, text = run(["incidents", "replay", iid[:8]], capsys)
    assert code == 0 and "Replay" in text
    assert run(["incidents", "show", "ffffffff"], capsys)[0] == 2
    assert run(["incidents", "show"], capsys)[0] == 2
    code, text = run(["incidents", "validate", str(out_file)], capsys)
    assert code == 0 and "Valid" in text
    doc["incident_id"] = "11111111-2222-3333-4444-555555555555"
    out_file.write_text(json.dumps(doc))
    assert run(["incidents", "import", str(out_file)], capsys)[0] == 0
    doc["severity"] = "bad"
    out_file.write_text(json.dumps(doc))
    assert run(["incidents", "validate", str(out_file)], capsys)[0] == 1
    assert run(["incidents", "import", str(out_file)], capsys)[0] == 1


def test_readiness_list(capsys):
    code, text = run(["readiness", "--list", "--json"], capsys)
    assert code == 0 and any(p["id"] == "github" for p in json.loads(text)["profiles"])
    assert run(["readiness", "--profile", "nope"], capsys)[0] == 2


def test_repair_cli(capsys, monkeypatch):
    from internet_monitor import repairs
    ran = []

    def measure():  # DNS works only after the flush has run
        return {"dns": {"ok": 3 if ran else 0, "of": 3}}

    def fake_manager(st):
        return repairs.RepairManager(store=st, measure=measure, system="Windows", sleep=lambda s: None,
                                     runner=lambda a, timeout=5: ran.append(a) or CommandResult(a, 0, "", "", None))
    monkeypatch.setattr(commands_v2, "_repair_manager", fake_manager)
    code, text = run(["repair", "list", "--json"], capsys)
    assert code == 0 and json.loads(text)["repairs"]
    code, text = run(["repair", "run", "dns_flush"], capsys)  # stdin is not a TTY in tests
    assert code == 2 and "--yes" in text and ran == []
    code, text = run(["repair", "run", "dns_flush", "--yes"], capsys)
    assert code == 0 and "improved" in text and ran == [["ipconfig", "/flushdns"]]
    code, text = run(["repair", "run", "router_restart", "--yes"], capsys)  # guided: never executed
    assert code == 0 and "will not change anything" in text and len(ran) == 1
    assert run(["repair", "history", "--json"], capsys)[0] == 0
    assert run(["repair", "run", "nope", "--yes"], capsys)[0] == 2


def test_db_commands(capsys, tmp_path):
    _seed_incident()
    code, text = run(["db", "status", "--json"], capsys)
    assert code == 0 and json.loads(text)["rows"]["incidents"] == 1
    assert run(["db", "backup", str(tmp_path / "b.db")], capsys)[0] == 0 and (tmp_path / "b.db").exists()
    assert run(["db", "export", str(tmp_path / "e.jsonl")], capsys)[0] == 0
    assert run(["db", "import", str(tmp_path / "e.jsonl")], capsys)[0] == 0
    (tmp_path / "bad.jsonl").write_text("nonsense\n")
    assert run(["db", "import", str(tmp_path / "bad.jsonl")], capsys)[0] == 2
    assert run(["db", "export"], capsys)[0] == 2


def test_doctor_does_not_create_files(capsys, isolated_home):
    code, text = run(["doctor", "--json"], capsys)
    checks = {c["check"]: c for c in json.loads(text)["checks"]}
    assert "not created yet" in checks["Database"]["detail"]
    assert not storage.default_path().exists()


# ── background service ──────────────────────────────────────────

@pytest.mark.parametrize("system,needle", [("Linux", "Restart=on-failure"), ("Darwin", "<key>RunAtLoad</key>"),
                                           ("Windows", "start \"\" /b")])
def test_service_files(system, needle, monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    plan = service.files(system, 9000, python="/usr/bin/python3")
    (path, content), = plan["files"].items()
    assert needle in content and "serve" in content and "9000" in content and "--log-file" in content
    assert str(tmp_path) in path


def test_launchagent_plist_parses(monkeypatch, tmp_path):
    import plistlib

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (content,) = service.files("Darwin", 9000, python="/opt/my python/bin/python3")["files"].values()
    plist = plistlib.loads(content.encode())
    assert plist["Label"] == service.LABEL and plist["RunAtLoad"] is True
    assert plist["KeepAlive"] == {"SuccessfulExit": False}
    assert plist["ProgramArguments"][:5] == ["/opt/my python/bin/python3", "-m", "internet_monitor", "serve", "--port"]


def test_service_install_uninstall_linux(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ran = []
    runner = lambda a, timeout=30: ran.append(a) or CommandResult(a, 0, "", "", None)  # noqa: E731
    dry = service.install(system="Linux", dry_run=True, runner=runner)
    assert dry["dry_run"] and ran == [] and not any(Path(p).exists() for p in dry["files"])
    res = service.install(system="Linux", runner=runner)
    assert res["ok"] and ["systemctl", "--user", "enable", "--now", "internet-monitor.service"] in ran
    unit = tmp_path / ".config/systemd/user/internet-monitor.service"
    assert unit.exists()
    service.uninstall(system="Linux", runner=runner)
    assert not unit.exists()


def test_service_install_reports_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    res = service.install(system="Windows", method="task",
                          runner=lambda a, timeout=30: CommandResult(a, 1, "", "Access is denied.", None))
    assert res["ok"] is False and "Access is denied" in res["steps"][0]["error"]


def test_service_unsupported():
    with pytest.raises(ValueError):
        service.files("Plan9")


def test_serve_log_file_option(tmp_path, monkeypatch):
    import sys
    log = tmp_path / "logs" / "serve.log"
    old = sys.stdout, sys.stderr
    try:
        cli._redirect_output(str(log))
        print("hello")
    finally:
        sys.stdout.flush()
        sys.stdout.close()
        sys.stdout, sys.stderr = old
    assert "hello" in log.read_text()


# ── offline dashboard ───────────────────────────────────────────

def test_dashboard_loads_nothing_from_the_internet():
    import re
    from internet_monitor import server
    html = (server.STATIC_ROOT / "index.html").read_text(encoding="utf-8")
    external = re.findall(r'(?:src|href)="(https?://[^"]+)"', html)
    # only plain navigation links (e.g. the GitHub project page) may point outside
    assert all(not u.endswith((".js", ".css")) and "fonts." not in u for u in external), external
    assert (server.STATIC_ROOT / "vendor" / "chart.umd.js").is_file()
    assert "script-src 'self';" in server.CSP and "googleapis" not in server.CSP
