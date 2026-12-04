"""Network Black Box: incident detection, lifecycle, OIIF and reports (fault simulation with synthetic samples)."""

import json

import pytest

from internet_monitor import incidents, oiif, reports, storage
from internet_monitor.history import History, Sample


def good(ts, **kw):
    base = dict(ts=ts, mode="live", connected=True, ssid="Home", bssid="aa:bb:cc:dd:ee:01", signal_dbm=-55,
                gateway_ms=3.0, gateway_loss_pct=0.0, internet_ms=20.0, dns_ms=15.0, iface="Wi-Fi",
                iface_type="wifi", probed=True)
    base.update(kw)
    return Sample(**base)


def run(engine, history, samples):
    changed = []
    for s in samples:
        history.add(s)
        changed += engine.on_sample(s)
    return changed


@pytest.fixture
def setup():
    h = History()
    e = incidents.IncidentEngine({"open_after": 2, "close_after": 2, "resolve_after_s": 60}, history=h,
                                 alerts=h.alerts)
    return e, h


def test_single_blip_opens_nothing(setup):
    e, h = setup
    run(e, h, [good(0), good(10, internet_ms=None), good(20)])
    assert e.list() == []


def test_internet_outage_lifecycle(setup):
    e, h = setup
    seq = [good(t) for t in range(0, 100, 10)]
    seq += [good(100 + i * 10, internet_ms=None, dns_ms=None) for i in range(5)]   # outage, router fine
    seq += [good(150 + i * 10) for i in range(3)]                                  # recovery
    run(e, h, seq)
    inc = e.list()[0]
    assert inc["classification"] == "internet_outage"
    assert inc["state"] == "recovered" and inc["started_ts"] == 100 and inc["ended_ts"] == 160
    assert inc["duration_s"] == 60
    top = inc["hypotheses"][0]
    assert "upstream" in top["cause"] and "the router answered pings during the outage" in top["supporting"]
    assert any("DNS lookup failed too" in o for o in inc["observations"])
    # one alert for the whole incident, not one per sample
    assert len([a for a in h.alerts.list() if a.type == "incident_internet_outage"]) == 1
    # DNS failure during the outage was suppressed (internet layer below DNS)
    assert all(i["classification"] != "dns_failure" for i in e.list())
    run(e, h, [good(300)])
    assert e.list()[0]["state"] == "resolved"


def test_relapse_reopens_same_incident(setup):
    e, h = setup
    run(e, h, [good(0), good(10, internet_ms=None), good(20, internet_ms=None), good(30), good(40),
               good(50, internet_ms=None), good(60, internet_ms=None)])
    items = e.list()
    assert len(items) == 1 and items[0]["relapses"] == 1 and items[0]["state"] == "ongoing"


def test_gateway_down_suppresses_internet_and_ping_block_is_not_failure(setup):
    e, h = setup
    run(e, h, [good(0, gateway_loss_pct=100.0, gateway_ms=None), good(10, gateway_loss_pct=100.0, gateway_ms=None)])
    assert e.list() == []  # router ignores ping but internet works: not an incident
    down = dict(gateway_loss_pct=100.0, gateway_ms=None, internet_ms=None, dns_ms=None)
    run(e, h, [good(20, **down), good(30, **down), good(40, **down)])
    kinds = {i["classification"] for i in e.list()}
    assert kinds == {"gateway_unreachable"}


def test_wifi_disconnect_only_when_wifi_was_in_use(setup):
    e, h = setup
    eth = dict(connected=False, ssid=None, signal_dbm=None, iface="Ethernet", iface_type="ethernet")
    run(e, h, [good(0, **eth), good(10, **eth), good(20, **eth)])
    assert e.list() == []  # wired machine without Wi-Fi
    e2, h2 = incidents.IncidentEngine({"open_after": 2}, history=History()), History()
    e2.history = h2
    run(e2, h2, [good(0), good(10, connected=False, signal_dbm=None, probed=None),
                 good(20, connected=False, signal_dbm=None, probed=None)])
    assert e2.list()[0]["classification"] == "wifi_disconnect"


def test_latency_hypotheses_use_local_traffic(setup):
    e, h = setup
    run(e, h, [good(t) for t in range(0, 60, 10)])
    run(e, h, [good(60 + i * 10, internet_ms=400.0, tx_bps=3_000_000) for i in range(3)])
    inc = e.list()[0]
    assert inc["classification"] == "high_latency"
    causes = [x["cause"] for x in inc["hypotheses"]]
    assert any("bufferbloat" in c for c in causes)
    isp = next(x for x in inc["hypotheses"] if "ISP" in x["cause"])
    assert "this computer was busy at the same time" in isp["contradicting"]


def test_simulated_samples_never_create_incidents(setup):
    e, h = setup
    run(e, h, [good(t, mode="simulated", internet_ms=None) for t in range(0, 50, 10)])
    assert e.list() == []


def test_gap_closes_open_incident_as_unknown(setup):
    e, h = setup
    run(e, h, [good(0, internet_ms=None), good(10, internet_ms=None)])
    e.on_gap(15, 3600, "sleep")
    inc = e.list()[0]
    assert inc["state"] == "unknown" and inc["ended_ts"] == 15
    assert "not known" in inc["recovery_evidence"][-1]


def test_incidents_persist(tmp_path):
    st = storage.Store(tmp_path / "i.db", batch_s=0.05)
    h = History(store=st)
    e = incidents.IncidentEngine({"open_after": 2}, store=st, history=h)
    run(e, h, [good(0, dns_ms=None), good(10, dns_ms=None)])
    st.flush()
    saved = st.incidents()
    assert saved and saved[0]["classification"] == "dns_failure"
    assert e.get(saved[0]["incident_id"])["classification"] == "dns_failure"
    st.close()


# ── OIIF ────────────────────────────────────────────────────────

def _incident():
    h = History()
    e = incidents.IncidentEngine({"open_after": 2, "close_after": 2}, history=h)
    run(e, h, [good(t, bssid="aa:bb:cc:dd:ee:ff") for t in range(1000, 1100, 10)]
        + [good(1100 + i * 10, internet_ms=None) for i in range(3)] + [good(1130), good(1140)])
    return e.list()[0], h


def test_schema_uses_only_supported_keywords():
    def walk(schema):
        assert set(schema) <= oiif.SUPPORTED_KEYWORDS, set(schema) - oiif.SUPPORTED_KEYWORDS
        for sub in schema.get("properties", {}).values():
            walk(sub)
        if isinstance(schema.get("items"), dict):
            walk(schema["items"])
    walk(oiif.load_schema())


def test_export_is_valid_and_redacted():
    inc, h = _incident()
    doc = oiif.build(inc, h, 60, 60, now=2000)
    assert oiif.validate(doc) == []
    text = json.dumps(doc)
    assert "aa:bb:cc:dd:ee:ff" not in text and "Home" not in text
    assert doc["redaction"]["applied"] and "affected_interfaces.name" in doc["redaction"]["removed_fields"]
    assert all("ssid" not in m for m in doc["measurements"])
    assert doc["measurements"] and doc["measurements"][0]["timestamp"]
    raw = oiif.build(inc, h, 60, 60, redacted=False, now=2000)
    assert raw["redaction"]["applied"] is False


def test_validator_reports_errors():
    inc, h = _incident()
    doc = oiif.build(inc, h, now=2000)
    doc["severity"] = "apocalyptic"
    del doc["incident_id"]
    errors = oiif.validate(doc)
    assert any("severity" in x for x in errors) and any("incident_id" in x for x in errors)
    with pytest.raises(ValueError):
        oiif.to_incident(doc)


def test_import_roundtrip():
    inc, h = _incident()
    doc = oiif.build(inc, h, now=2000)
    back = oiif.to_incident(json.loads(json.dumps(doc)))
    assert back["started_ts"] == inc["started_ts"] and back["imported"] is True


def test_redact_text_keeps_public_probe_targets():
    assert oiif.redact_text("TCP to 1.1.1.1 from 192.168.1.20 mac 00:11:22:33:44:55") == \
        "TCP to 1.1.1.1 from [ip] mac [mac]"


def test_example_file_is_valid():
    ex = oiif.schema_dir() / "examples" / "internet-outage.json"
    with open(ex, encoding="utf-8") as fh:
        assert oiif.validate(json.load(fh)) == []


# ── reports ─────────────────────────────────────────────────────

@pytest.mark.parametrize("fmt", ["json", "md", "html", "csv"])
def test_reports_render(fmt):
    inc, h = _incident()
    doc = oiif.build(inc, h, now=2000)
    body, ctype, ext = reports.render(doc, fmt)
    assert body and ext == fmt
    text = body.decode()
    if fmt in ("md", "html"):
        assert "observed (facts)" in text and "Suspected causes (not proven)" in text


def test_pdf_report_structure():
    inc, h = _incident()
    doc = oiif.build(inc, h, now=2000)
    doc["evidence"] = ["a (bracketed) value \\ and an arrow → here"] * 120   # forces several pages
    body, ctype, ext = reports.render(doc, "pdf")
    assert ctype == "application/pdf" and ext == "pdf"
    assert body.startswith(b"%PDF-1.4") and body.rstrip().endswith(b"%%EOF")
    assert rb"What was observed \(facts\)" in body and rb"Suspected causes \(not proven\)" in body
    assert rb"value \\ and" in body and b"->" in body and b"/Count 1 " not in body
    # every xref offset points at its object
    xref = int(body.rsplit(b"startxref", 1)[1].split()[0])
    entries = body[xref:].split(b"\n")[3:]
    for n, e in enumerate(entries, 1):
        if not e.endswith(b" n "):
            break
        off = int(e[:10])
        assert body[off:].startswith(b"%d 0 obj" % n)


def test_html_report_escapes():
    inc, h = _incident()
    doc = oiif.build(inc, h, now=2000)
    doc["evidence"] = ["<script>alert(1)</script>"]
    assert "<script>alert" not in reports.html_report(doc)


def test_report_rejects_unknown_format():
    with pytest.raises(ValueError):
        reports.render({}, "exe")
