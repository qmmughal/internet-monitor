"""SQLite store, history persistence and monitoring gaps."""

import io
import json
import sqlite3

import pytest

from internet_monitor import storage
from internet_monitor.collector import Collector
from internet_monitor.history import History, Sample
from internet_monitor.models import ProviderResult


@pytest.fixture
def store(tmp_path):
    s = storage.Store(tmp_path / "t.db", batch_s=0.05)
    yield s
    s.close()


def sample(ts, **kw):
    base = dict(ts=ts, mode="live", connected=True, ssid="Home", bssid="aa:bb:cc:dd:ee:ff", signal_dbm=-55,
                gateway_ms=3.0, internet_ms=20.0, dns_ms=15.0, iface="Wi-Fi", iface_type="wifi", probed=True)
    base.update(kw)
    return Sample(**base)


def test_wal_and_migrations(store):
    rows = store.query("PRAGMA journal_mode")
    assert rows[0][0].lower() == "wal"
    assert store.schema_version == storage.MIGRATIONS[-1][0]
    # reopening does not re-run migrations
    path = store.path
    store.close()
    again = storage.Store(path)
    assert again.schema_version == storage.MIGRATIONS[-1][0]
    again.close()


def test_samples_roundtrip_and_types(store):
    store.add_sample(sample(1000.0).__dict__)
    store.add_sample(sample(1010.0, connected=False, probed=None).__dict__)
    store.flush()
    rows = store.samples(0)
    assert [r["ts"] for r in rows] == [1000.0, 1010.0]
    assert rows[0]["connected"] is True and rows[1]["connected"] is False
    assert rows[0]["probed"] is True and rows[1]["probed"] is None


def test_history_persists_and_reloads(tmp_path):
    path = tmp_path / "h.db"
    st = storage.Store(path, batch_s=0.05)
    h = History(store=st)
    import time
    now = time.time()
    for i in range(5):
        h.add(sample(now - 50 + i * 10))
    h.alerts.raise_alert("k", "t", "warning", "title", "detail", ["e"], False, now)
    st.close()

    st2 = storage.Store(path, batch_s=0.05)
    h2 = History(store=st2)
    assert len(h2.window(None)) == 5
    assert [a.title for a in h2.alerts.list()] == ["title"]
    a = h2.alerts.raise_alert("k2", "t", "warning", "second", "d", [], False, now)
    assert a.id == 2  # ids continue after reload
    st2.close()


def test_between_reads_from_disk_beyond_memory(store):
    h = History(max_samples=10, store=store)
    for i in range(30):
        h.add(sample(1000.0 + i))
    store.flush()
    assert len(h.window(None)) == 10
    assert len(h.between(1000.0, 1029.0)) == 30


def test_rollup_and_retention(tmp_path):
    clock = {"t": 10 * 86400.0}
    st = storage.Store(tmp_path / "r.db", batch_s=0.05, clock=lambda: clock["t"],
                       retention_days={"raw": 1, "minute": 2})
    for i in range(120):  # two minutes of samples, 9 days ago
        st.add_sample(sample(clock["t"] - 9 * 86400 + i, internet_ms=float(i)).__dict__)
    for i in range(60):  # one minute now
        st.add_sample(sample(clock["t"] - 120 + i).__dict__)
    st.flush()
    st.maintain()
    assert all(r["ts"] > clock["t"] - 86400 for r in st.samples(0))  # raw older than 1 day removed
    minutes = st.aggregates("minute", 0)
    assert len(minutes) == 1  # old minute buckets beyond 2 days removed
    hours = st.aggregates("hour", 0)
    assert len(hours) == 2 and sum(h["n"] for h in hours) == 180
    with pytest.raises(ValueError):
        st.aggregates("week", 0)
    st.close()


def test_export_import_and_refuses_unknown(store, tmp_path):
    store.add_sample(sample(1000.0).__dict__)
    store.set_kv("pref", {"a": 1})
    store.flush()
    buf = io.StringIO()
    assert store.export_jsonl(buf) >= 2
    other = storage.Store(tmp_path / "o.db", batch_s=0.05)
    counts = other.import_jsonl(io.StringIO(buf.getvalue()))
    assert counts["samples"] == 1 and other.get_kv("pref") == {"a": 1}
    bad = '{"format": "internet-monitor-export"}\n{"table": "samples; DROP TABLE x", "row": {}}\n'
    with pytest.raises(storage.StorageError):
        other.import_jsonl(io.StringIO(bad))
    with pytest.raises(storage.StorageError):
        other.import_jsonl(io.StringIO('{"format": "other"}\n'))
    other.close()


def test_backup(store, tmp_path):
    store.add_sample(sample(1.0).__dict__)
    dest = store.backup(tmp_path / "b" / "copy.db")
    with sqlite3.connect(dest) as conn:
        assert conn.execute("SELECT COUNT(*) FROM samples").fetchone()[0] == 1


def test_corrupt_file_is_moved_aside(tmp_path):
    path = tmp_path / "bad.db"
    path.write_bytes(b"this is not a database" * 100)
    st = storage.Store(path)
    assert st.recovered and "moved to" in st.recovered
    assert any(p.name.startswith("bad.db.corrupt-") for p in tmp_path.iterdir())
    st.add_sample(sample(1.0).__dict__)
    st.flush()
    assert len(st.samples(0)) == 1
    st.close()


def test_size_cap_trims_oldest(tmp_path):
    st = storage.Store(tmp_path / "s.db", batch_s=0.05, max_mb=0.2)
    for i in range(6000):
        st.add_sample(sample(float(i), error="x" * 50).__dict__)
    st.flush()
    st.maintain(now=6000.0)
    assert st.size_bytes() <= st.max_bytes * 1.5  # SQLite page granularity
    remaining = st.samples(0)
    assert remaining and remaining[0]["ts"] > 0  # the oldest went first
    st.close()


def test_status_and_closed_store(store):
    status = store.status()
    assert status["schema_version"] >= 1 and status["rows"]["samples"] == 0
    store.close()
    with pytest.raises(storage.StorageError):
        store.add_sample(sample(1.0).__dict__)


# ── monitoring gaps ─────────────────────────────────────────────

class FakeProvider:
    def connected_interface(self):
        from internet_monitor.models import Measurement, WifiInterface
        return ProviderResult(mode="live", source="t", data=WifiInterface(
            name="wlan0", connected=True, ssid="Home", signal_dbm=Measurement(-50, "dBm", "t", "live")))


def test_collector_records_sleep_as_gap_not_outage(store):
    clock = {"t": 1000.0}
    h = History(store=store)
    gaps = []
    c = Collector(FakeProvider(), h, interval_s=10, demo=True, clock=lambda: clock["t"])
    c.gap_listeners.append(lambda a, b, r: gaps.append((a, b)))
    c.tick()
    clock["t"] += 10
    c.tick()
    assert gaps == []
    clock["t"] += 3600  # laptop slept for an hour
    c.tick()
    assert gaps == [(1010.0, 4610.0)]
    store.flush()
    assert store.gaps(0)[0]["kind"] == "gap"
    assert any(e.type == "monitoring_gap" for e in h.event_list(None))
    assert c.status()["gaps_recorded"] == 1


def test_interface_change_event():
    h = History()
    h.add(sample(1.0, iface="Wi-Fi", iface_type="wifi"))
    h.add(sample(2.0, iface="Ethernet", iface_type="ethernet"))
    ev = [e for e in h.event_list(None) if e.type == "interface_change"]
    assert ev and ev[0].data["to_type"] == "ethernet"


def test_config_has_storage_defaults():
    from internet_monitor import config
    cfg = config.load()
    assert cfg["storage"]["enabled"] is True and cfg["storage"]["retention_days"]["raw"] == 7
    assert cfg["speedtest"]["scheduled_enabled"] is False
    assert json.dumps(cfg)  # serialisable


def test_speedtests_roundtrip_export_and_retention(tmp_path):
    clock = {"t": 10 * 86400.0}
    st = storage.Store(tmp_path / "sp.db", batch_s=0.05, clock=lambda: clock["t"],
                       retention_days={"records": 2})
    old_ts = clock["t"] - 5 * 86400
    new_ts = clock["t"] - 60
    st.add_speedtest(old_ts, {"mode": "live", "download_mbps": 120.0, "upload_mbps": 40.0,
                              "latency": {"median_ms": 12.0, "jitter_ms": 1.5, "loss_pct": 0.0},
                              "data_used_mb": 20.0, "server": "speed.cloudflare.com"}, trigger="manual")
    st.add_speedtest(new_ts, {"mode": "live", "download_mbps": 75.5, "upload_mbps": 28.0,
                              "latency": {"median_ms": 28.0, "jitter_ms": 4.0, "loss_pct": 0.0},
                              "data_used_mb": 25.0, "server": "speed.cloudflare.com"}, trigger="scheduled")
    st.flush()
    rows = st.speedtests(0)
    assert len(rows) == 2
    assert rows[0]["trigger"] == "manual" and rows[0]["download_mbps"] == 120.0
    assert rows[1]["trigger"] == "scheduled" and rows[1]["latency_ms"] == 28.0
    assert st.status()["rows"]["speedtests"] == 2

    buf = io.StringIO()
    st.export_jsonl(buf)
    other = storage.Store(tmp_path / "sp2.db", batch_s=0.05)
    counts = other.import_jsonl(io.StringIO(buf.getvalue()))
    assert counts["speedtests"] == 2 and len(other.speedtests(0)) == 2
    other.close()

    st.maintain()
    kept = st.speedtests(0)
    assert len(kept) == 1 and kept[0]["ts"] == new_ts
    st.close()
