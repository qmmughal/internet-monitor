"""2.0 detectors: captive portal, VPN degradation, routing change, battery-aware sampling, schema migration 2."""

import sqlite3

from internet_monitor import incidents, oiif, storage
from internet_monitor.collector import Collector
from internet_monitor.history import History, Sample
from internet_monitor.models import Measurement, ProviderResult, WifiInterface
from internet_monitor.probes import LatencySample


def good(ts, **kw):
    base = dict(ts=ts, mode="live", connected=True, ssid="Hotel", signal_dbm=-55, gateway_ms=3.0,
                gateway_loss_pct=0.0, internet_ms=20.0, dns_ms=15.0, iface="Wi-Fi", iface_type="wifi", probed=True)
    base.update(kw)
    return Sample(**base)


def engine():
    h = History()
    return incidents.IncidentEngine({"open_after": 2, "close_after": 2, "resolve_after_s": 60}, history=h,
                                    alerts=h.alerts), h


def feed(e, h, samples):
    for s in samples:
        h.add(s)
        e.on_sample(s)


# ── captive portal ────────────────────────────────────────────

def test_captive_portal_is_one_incident_not_an_outage():
    e, h = engine()
    feed(e, h, [good(t) for t in range(0, 50, 10)])
    feed(e, h, [good(50 + i * 10, internet_ms=None, dns_ms=None, captive=True) for i in range(4)])
    kinds = [i["classification"] for i in e.list()]
    assert kinds == ["captive_portal"]
    inc = e.list()[0]
    assert "sign" in inc["hypotheses"][0]["cause"].lower()
    feed(e, h, [good(100 + i * 10, captive=None) for i in range(3)])   # signed in: internet works again
    assert e.list()[0]["state"] == "recovered"
    doc = oiif.build(e.list()[0], h, 300, 300, redacted=True, now=200)
    assert oiif.validate(doc, oiif.load_schema()) == []


def test_unanswered_captive_check_still_reports_outage():
    e, h = engine()
    feed(e, h, [good(t * 10, internet_ms=None, dns_ms=None, captive=None) for t in range(3)])
    assert [i["classification"] for i in e.list()] == ["internet_outage"]


def test_captive_false_does_not_open():
    e, h = engine()
    feed(e, h, [good(t * 10, internet_ms=None, captive=False) for t in range(3)])
    assert "captive_portal" not in [i["classification"] for i in e.list()]


# ── VPN degradation ───────────────────────────────────────────

def test_slow_vpn_reported_as_vpn_degradation():
    e, h = engine()
    feed(e, h, [good(t * 10, iface="wg0", iface_type="vpn", connected=False, internet_ms=400.0) for t in range(3)])
    kinds = [i["classification"] for i in e.list()]
    assert kinds == ["vpn_degradation"]
    assert "VPN" in e.list()[0]["hypotheses"][0]["cause"]


def test_slow_without_vpn_is_high_latency():
    e, h = engine()
    feed(e, h, [good(t * 10, internet_ms=400.0) for t in range(3)])
    assert [i["classification"] for i in e.list()] == ["high_latency"]


# ── collector: captive check, routing change, battery ─────────

class Iface:
    def connected_interface(self):
        return ProviderResult(mode="live", source="t", data=WifiInterface(
            name="w", connected=True, ssid="Hotel", bssid=None, channel=1, band="2.4 GHz",
            signal_dbm=Measurement(-50, "dBm", "t", "live")))


def collector(tcp_ok=True, http=None, gateways=("192.168.1.1",), battery=False, factor=2.0, clock=None):
    gws = list(gateways)
    http_calls = []

    def route():
        return ProviderResult(mode="live", source="t", data={"gateway": gws.pop(0) if len(gws) > 1 else gws[0]})

    def http_fn(url, expect_status=None, timeout_s=5.0):
        http_calls.append(url)
        return http or {"status": 204, "captive_portal_suspected": False}

    c = Collector(Iface(), History(), interval_s=10, latency_every=1, route_fn=route,
                  ping_fn=lambda h, count=3, timeout_s=1.0: LatencySample(h, "icmp", 3, 3, [1.0, 1.0, 1.0]),
                  tcp_fn=lambda h, p, count=1, timeout_s=2.0: LatencySample(h, "tcp", 1, 1 if tcp_ok else 0,
                                                                            [20.0] if tcp_ok else []),
                  dns_fn=lambda h, timeout_s=3.0: {"ok": tcp_ok, "ms": 5.0 if tcp_ok else None},
                  traffic=_NoTraffic(), http_fn=http_fn, battery_factor=factor, battery_fn=lambda: battery,
                  **({"clock": clock} if clock else {}))
    return c, http_calls


class _NoTraffic:
    def sample(self):
        return {"mode": "unavailable"}


def test_captive_check_only_runs_when_probes_fail():
    c, calls = collector(tcp_ok=True)
    assert c.tick().captive is None and calls == []
    c, calls = collector(tcp_ok=False, http={"status": 302, "captive_portal_suspected": True})
    s = c.tick()
    assert s.captive is True and calls == ["http://cp.cloudflare.com/generate_204"]
    c, _ = collector(tcp_ok=False, http={"status": None, "captive_portal_suspected": False})
    assert c.tick().captive is None          # nothing answered: cannot tell


def test_routing_change_event():
    c, _ = collector(gateways=("192.168.1.1", "10.8.0.1"))
    c.tick()
    c.tick()
    ev = [e for e in c.history.events if e.type == "routing_change"]
    assert len(ev) == 1 and ev[0].data["from"] == "192.168.1.1" and ev[0].data["to"] == "10.8.0.1"


def test_battery_slows_sampling_and_gap_threshold_follows():
    t = {"now": 0.0}
    c, _ = collector(battery=True, factor=2.0, clock=lambda: t["now"])
    c.tick()
    assert c.effective_interval() == 20.0
    t["now"] = 55.0          # 55 s < 3 × 20 s: not a gap on battery (it would be at 10 s mains interval)
    c.tick()
    assert c.gaps_recorded == 0
    assert c.status()["interval_now_s"] == 20.0
    c2, _ = collector(battery=False, factor=2.0)
    assert c2.effective_interval() == 10.0
    c3, _ = collector(battery=True, factor=1.0)
    assert c3.effective_interval() == 10.0


def test_battery_probe_failure_counts_as_mains():
    def boom():
        raise OSError("no sensor")
    c, _ = collector(factor=2.0)
    c._battery = boom
    assert c.effective_interval() == 10.0


# ── storage migration 2 ───────────────────────────────────────

def test_migration_2_adds_captive_to_a_v1_database(tmp_path):
    path = tmp_path / "v1.db"
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied REAL)")
    conn.execute(f"CREATE TABLE samples ({', '.join(storage._SAMPLE_COLUMNS_V1)})")
    conn.executescript(storage.MIGRATIONS[0][1].split("CREATE TABLE samples", 1)[0]
                       + "CREATE INDEX samples_ts ON samples(ts);"
                       + storage.MIGRATIONS[0][1].split("CREATE INDEX samples_ts ON samples(ts);", 1)[1])
    conn.execute("INSERT INTO schema_migrations VALUES (1, 0)")
    conn.execute("INSERT INTO samples (ts, mode, connected) VALUES (5, 'live', 1)")
    conn.commit()
    conn.close()
    st = storage.Store(path, batch_s=0.05)
    try:
        assert st.schema_version == storage.MIGRATIONS[-1][0]
        assert {r[0] for r in st.query("SELECT version FROM schema_migrations")} >= {1, 2}
        st.add_sample(good(10, captive=True).to_dict())
        st.flush()
        rows = st.samples(0)
        assert [r["captive"] for r in rows] == [None, True]
    finally:
        st.close()
