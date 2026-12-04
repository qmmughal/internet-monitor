"""Application Readiness, Verified Repairs and their API (no network: probes and commands are mocked)."""

import json

import pytest

from internet_monitor import config, readiness, repairs, server, storage
from internet_monitor.runner import CommandResult


# ── readiness ───────────────────────────────────────────────────

class FakeProbes(readiness.Probes):
    def __init__(self, dns_ok=True, tcp_ms=(20, 22, 21, 23), tls_ok=True, status=200, fail_port=None):
        self.calls = []
        it = iter(list(tcp_ms) * 50)

        def resolve(host, timeout_s=3.0):
            self.calls.append(("dns", host))
            return {"ok": dns_ok, "ms": 5.0, "addresses": ["203.0.113.5"] if dns_ok else [], "error": None if dns_ok
                    else "not found"}

        def tcp(addr, port, timeout_s=2.0):
            self.calls.append(("tcp", addr, port))
            if port == fail_port:
                return {"reachable": False, "open": False, "error": "timeout"}
            ms = next(it)
            return {"reachable": ms is not None, "open": ms is not None, "rtt_ms": ms}

        def tls(host, port, address=None, timeout_s=4.0):
            return {"ok": tls_ok, "ms": 30.0, "version": "TLSv1.3"} if tls_ok else {"ok": False, "error": "bad cert"}

        def https(url, expect=None, timeout_s=5.0):
            self.calls.append(("https", url))
            return {"ok": True, "status": status, "ms": 50.0}

        super().__init__(resolve, tcp, tls, https)


PROFILE = {"id": "svc", "name": "Service", "endpoints": [
    {"host": "svc.example.com", "label": "web"},
    {"host": "svc.example.com", "port": 22, "protocol": "tcp", "required": False, "label": "ssh"}],
    "expectations": {"latency_good_ms": 50, "latency_max_ms": 250, "jitter_good_ms": 10, "jitter_max_ms": 50,
                     "loss_max_pct": 25}}


def test_builtin_profiles_are_valid():
    profs = readiness.load_profiles(include_user=False)
    assert len(profs) >= 18 and not [p for p in profs.values() if p.get("invalid")]
    for pid in ("teams", "zoom", "google_meet", "github", "gitlab", "azure_devops", "docker", "pypi", "npm",
                "nuget", "ssh_remote", "vpn", "gaming", "streaming", "openai_api", "anthropic_api", "cloud_apis",
                "video_calls"):
        assert pid in profs and profs[pid]["limitations"]


@pytest.mark.parametrize("bad", [
    {"id": "x", "name": "n", "endpoints": [{"host": "a.com"}]},                          # id too short
    {"id": "ok_id", "name": "n", "endpoints": [{"host": "https://user:pw@a.com/"}]},     # URL, credentials
    {"id": "ok_id", "name": "n", "endpoints": [{"host": "a.com", "path": "/x;rm -rf"}]},  # unsafe path
    {"id": "ok_id", "name": "n", "endpoints": [{"host": "a.com", "port": 70000}]},
    {"id": "ok_id", "name": "n", "endpoints": [{"host": "a.com", "cmd": "ls"}]},         # unknown key
    {"id": "ok_id", "name": "n", "endpoints": []},
    {"id": "ok_id", "name": "n", "endpoints": [{"host": "a.com"}], "expectations": {"latency_good_ms": "fast"}},
])
def test_profile_validation_rejects(bad):
    assert readiness.validate_profile(bad)


def test_custom_profiles_load_and_invalid_are_reported(isolated_home):
    d = readiness.user_dir()
    d.mkdir(parents=True)
    (d / "mine.json").write_text(json.dumps(PROFILE))
    (d / "broken.json").write_text("{not json")
    profs = readiness.load_profiles()
    assert profs["svc"]["origin"] == "custom"
    assert any(p.get("invalid") for p in profs.values())


def test_ready_score_is_reproducible():
    r = readiness.check_profile(PROFILE, FakeProbes())
    assert r["status"] == "ready" and r["score"] == 100
    assert r["measured"]["latency_ms"] == 21.5 and r["kind"] == "synthetic endpoint checks"
    stages = [s["stage"] for s in r["endpoints"][0]["stages"]]
    assert stages == ["dns", "tcp", "tls", "https"]
    assert [s["stage"] for s in r["endpoints"][1]["stages"]] == ["dns", "tcp"]  # tcp-only endpoint


def test_slow_and_jittery_is_degraded():
    r = readiness.check_profile(PROFILE, FakeProbes(tcp_ms=(150, 250, 100, 260)))
    assert r["status"] == "degraded" and r["score"] < 80
    assert any("Latency" in a for a in r["advice"])


def test_required_failure_is_not_ready_and_optional_failure_degrades():
    r = readiness.check_profile(PROFILE, FakeProbes(dns_ok=False))
    assert r["status"] == "not_ready" and "web: dns" in r["failed_required"]
    r2 = readiness.check_profile(PROFILE, FakeProbes(fail_port=22))
    assert r2["status"] == "degraded" and r2["failed_optional"] == ["ssh: tcp"]


def test_server_error_status_fails_https_stage():
    r = readiness.check_profile(PROFILE, FakeProbes(status=503))
    assert r["status"] == "not_ready"


def test_check_unknown_profile_and_persist(tmp_path):
    with pytest.raises(readiness.ProfileError):
        readiness.check(["nope"], FakeProbes(), profiles={"svc": PROFILE})
    st = storage.Store(tmp_path / "r.db", batch_s=0.05)
    readiness.check(["svc"], FakeProbes(), store=st, profiles={"svc": PROFILE})
    st.flush()
    assert st.readiness_history("svc", 0)[0]["status"] == "ready"
    st.close()


# ── repairs ─────────────────────────────────────────────────────

BAD = {"gateway": {"loss_pct": 0, "median_ms": 3}, "internet": {"loss_pct": 0, "median_ms": 20},
       "dns": {"ok": 0, "of": 3, "median_ms": None}}
GOOD = {"gateway": {"loss_pct": 0, "median_ms": 3}, "internet": {"loss_pct": 0, "median_ms": 20},
        "dns": {"ok": 3, "of": 3, "median_ms": 12}}


def manager(measurements, system="Windows", ok=True, **kw):
    it = iter(measurements)
    ran = []

    def runner(argv, timeout=5.0):
        ran.append(argv)
        return CommandResult(argv, 0 if ok else 1, "done", "", None)
    m = repairs.RepairManager(measure=lambda: next(it), runner=runner, system=system, sleep=lambda s: None,
                              context_fn=lambda: {"iface": "wlan0"}, **kw)
    return m, ran


def test_catalog_has_no_free_form_commands():
    for r in repairs.CATALOG.values():
        for argv in r.commands.values():
            assert all(isinstance(a, str) and (a == "{iface}" or "{" not in a) for a in argv)
            assert argv[0] in ("ipconfig", "resolvectl", "dscacheutil", "nmcli")


def test_flush_dns_full_workflow_improves():
    m, ran = manager([BAD, GOOD])
    p = m.prepare("dns_flush")
    assert p["plan"]["mode"] == "automatic" and p["plan"]["command"] == ["ipconfig", "/flushdns"]
    assert "confirm_token" in p
    rec = m.execute(p["attempt_id"], p["confirm_token"], True)
    assert ran == [["ipconfig", "/flushdns"]]
    assert rec["status"] == "verified" and rec["outcome"] == "improved"
    assert any("DNS lookups succeeding 0/3 → 3/3" in x for x in rec["verification"][0]["better"])


def test_execute_requires_confirm_and_valid_single_use_token():
    m, ran = manager([BAD, GOOD, GOOD])
    p = m.prepare("dns_flush")
    with pytest.raises(repairs.RepairError):
        m.execute(p["attempt_id"], p["confirm_token"], False)
    p = m.prepare("dns_flush")
    with pytest.raises(PermissionError):
        m.execute(p["attempt_id"], "wrong", True)
    with pytest.raises(PermissionError):  # a failed attempt burns the token
        m.execute(p["attempt_id"], p["confirm_token"], True)
    assert ran == []


def test_token_expires():
    clock = {"t": 0.0}
    m, ran = manager([BAD, GOOD], clock=lambda: clock["t"])
    p = m.prepare("dns_flush")
    clock["t"] += repairs.TOKEN_TTL_S + 1
    with pytest.raises(PermissionError):
        m.execute(p["attempt_id"], p["confirm_token"], True)
    assert ran == []


def test_guided_repairs_are_never_executed_but_can_be_verified():
    m, ran = manager([BAD, GOOD], system="Windows")
    p = m.prepare("router_restart")
    assert p["plan"]["mode"] == "guided" and p["plan"]["steps"] and "confirm_token" not in p
    with pytest.raises(PermissionError):
        m.execute(p["attempt_id"], "anything", True)
    rec = m.verify(p["attempt_id"])
    assert rec["outcome"] == "improved" and rec["verification"][0]["manual"] is True
    assert ran == []


def test_admin_only_repairs_become_guided():
    m, _ = manager([BAD], system="Darwin")
    assert m.prepare("dns_flush")["plan"]["mode"] == "guided"
    m2, _ = manager([BAD], system="Windows")
    assert m2.prepare("adapter_restart")["plan"]["mode"] == "guided"


def test_failed_command_is_recorded_not_verified():
    m, _ = manager([BAD], ok=False)
    p = m.prepare("dns_flush")
    rec = m.execute(p["attempt_id"], p["confirm_token"], True)
    assert rec["status"] == "failed" and rec["verification"] == []


def test_unknown_and_unsupported():
    m, _ = manager([BAD], system="Windows")
    with pytest.raises(repairs.RepairError):
        m.prepare("rm_rf")
    with pytest.raises(repairs.RepairError):
        manager([BAD], system="Plan9")[0].prepare("dns_flush")


def test_reset_settings_and_rollback(isolated_home):
    config.write_json("config.json", {"thresholds": {"weak_signal_dbm": -60}, "ai": {"enabled": True}})
    m, _ = manager([])
    p = m.prepare("reset_detection_settings")
    rec = m.execute(p["attempt_id"], p["confirm_token"], True)
    assert rec["status"] == "applied"
    assert "thresholds" not in config.read_json("config.json", {})
    m.rollback(p["attempt_id"])
    cfg = config.read_json("config.json", {})
    assert cfg["thresholds"] == {"weak_signal_dbm": -60} and cfg["ai"] == {"enabled": True}


def test_compare_rules():
    assert repairs.compare(GOOD, GOOD)["outcome"] == "no_change"
    assert repairs.compare(GOOD, BAD)["outcome"] == "worse"
    slow = {"internet": {"loss_pct": 0, "median_ms": 120}}
    fast = {"internet": {"loss_pct": 0, "median_ms": 25}}
    assert repairs.compare(slow, fast)["outcome"] == "improved"


def test_repairs_persist(tmp_path):
    st = storage.Store(tmp_path / "x.db", batch_s=0.05)
    m, _ = manager([BAD, GOOD], store=st)
    p = m.prepare("dns_flush")
    m.execute(p["attempt_id"], p["confirm_token"], True)
    st.flush()
    saved = st.repairs()
    assert saved[0]["outcome"] == "improved"
    assert "confirm_token" not in json.dumps(saved)  # tokens are never stored
    st.close()


# ── API ─────────────────────────────────────────────────────────

class FakeSampler:
    def sample(self, min_interval=0.0):
        return {"mode": "live", "primary": "Wi-Fi", "primary_type": "wifi", "rx_bps": 0, "tx_bps": 0,
                "interfaces": []}


def make_app(tmp_path, **kw):
    from internet_monitor.providers.demo import DemoProvider
    from internet_monitor.models import ProviderResult
    st = storage.Store(tmp_path / "api.db", batch_s=0.05)
    app = server.App(provider=DemoProvider(seed=1), traffic=FakeSampler(), store=st,
                     route_fn=lambda: ProviderResult(mode="live", source="t", data={}), **kw)
    m, ran = manager([BAD, BAD, GOOD, GOOD], store=st)
    app.repairs = m
    return app, st, ran


def test_api_repairs_flow(tmp_path):
    app, st, ran = make_app(tmp_path)
    code, body = app.get("/api/v1/repairs")
    assert code == 200 and any(r["id"] == "dns_flush" for r in body["repairs"])
    code, p = app.post("/api/v1/repairs/prepare", {"repair_id": "dns_flush"})
    assert code == 200
    code, err = app.post("/api/v1/repairs/execute", {"attempt_id": p["attempt_id"], "token": "x", "confirm": True})
    assert code == 403 and ran == []
    code, p = app.post("/api/v1/repairs/prepare", {"repair_id": "dns_flush"})
    code, rec = app.post("/api/v1/repairs/execute", {"attempt_id": p["attempt_id"], "token": p["confirm_token"],
                                                     "confirm": True})
    assert code == 200 and rec["outcome"] == "improved"
    assert app.get("/api/v1/repairs/history")[1]["attempts"]
    assert app.post("/api/v1/repairs/prepare", {"repair_id": 5})[0] == 400
    assert app.post("/api/v1/repairs/verify", {"attempt_id": "nope"})[0] == 404
    assert app.post("/api/v1/repairs/shell", {"attempt_id": "x"})[0] == 404
    st.close()


def test_api_repairs_and_readiness_disabled_in_demo(tmp_path):
    app = server.App(demo=True)
    assert app.post("/api/v1/repairs/prepare", {"repair_id": "dns_flush"})[0] == 400
    assert app.post("/api/v1/applications/readiness", {})[0] == 400


def test_api_readiness(tmp_path, monkeypatch):
    app, st, _ = make_app(tmp_path)
    assert app.get("/api/v1/applications/readiness")[0] == 404
    monkeypatch.setattr(readiness, "check", lambda ids, store=None: {"results": [{"profile": ids[0]}]})
    code, body = app.post("/api/v1/applications/readiness", {"profiles": ["github"]})
    assert code == 200 and body["results"][0]["profile"] == "github"
    assert app.post("/api/v1/applications/readiness", {"profiles": "github"})[0] == 400
    assert app.get("/api/v1/applications/profiles")[1]["profiles"]
    st.close()


def test_api_incidents_storage_health(tmp_path):
    import time
    from internet_monitor.history import Sample
    app, st, _ = make_app(tmp_path)
    t0 = time.time() - 100
    for i in range(4):
        s = Sample(ts=t0 + i * 10, mode="live", connected=True, internet_ms=None, dns_ms=None,
                   gateway_loss_pct=0.0, gateway_ms=2.0, probed=True, iface="Wi-Fi", iface_type="wifi")
        app.history.add(s)
        app.engine.on_sample(s)
    code, body = app.get("/api/v1/incidents", {"window": [str(400 * 86400)]})
    assert code == 200 and body["incidents"][0]["classification"] == "internet_outage"
    iid = body["incidents"][0]["incident_id"]
    assert app.get(f"/api/v1/incidents/{iid}")[1]["incident_id"] == iid
    tl = app.get(f"/api/v1/incidents/{iid}/timeline")[1]
    assert len(tl["samples"]) == 4
    code, raw = app.get(f"/api/v1/incidents/{iid}/export", {"format": ["md"]})
    assert code == 200 and b"Suspected causes" in raw.body and raw.filename.endswith(".md")
    assert app.get(f"/api/v1/incidents/{iid}/export", {"format": ["exe"]})[0] == 400
    assert app.get("/api/v1/incidents/00000000-0000-0000-0000-000000000000")[0] == 404
    assert app.get("/api/v1/incidents/../../etc")[0] == 404
    assert app.get("/api/v1/incidents", {"kind": ["drop table"]})[0] == 400
    assert app.get("/api/v1/health")[1]["status"] == "degraded"
    assert app.get("/api/v1/storage")[1]["enabled"] is True
    assert app.get("/api/v1/coverage")[0] == 200
    assert app.get("/api/v1/history", {"window": ["86400"]})[1]["storage"].startswith("sqlite")
    st.close()
