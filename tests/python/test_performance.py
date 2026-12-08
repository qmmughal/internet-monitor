"""Performance Reports, Peak-Hour Analysis, Scheduled Speed Tests, API and CLI tests."""

import json
import threading
import time

import pytest

from internet_monitor import cli, performance, server, storage
from internet_monitor.history import History, Sample
from internet_monitor.providers import DemoProvider


def _seed_multiday_store(path, now: float):
    """Create a 3-day dataset with distinct off-peak, normal, and evening peak congestion hours."""
    st = storage.Store(path, batch_s=0.02, clock=lambda: now)
    base = now - 3 * 86400.0
    # Align base to UTC midnight so hour-of-day tests with utc_offset_min=0 are deterministic
    base = float(int(base // 86400) * 86400)
    now = base + 3 * 86400.0

    for day in range(3):
        day_start = base + day * 86400.0
        for hour in range(24):
            ts = day_start + hour * 3600.0 + 300.0
            if hour == 2:
                # Monitoring gap on day 0 at 02:00 (laptop sleeping)
                if day == 0:
                    st.add_gap(ts - 200, ts + 1600, "system sleep")
                    continue
            if 20 <= hour <= 22:
                # Evening peak: heavy ongoing traffic, slower real speed test, higher latency
                rx_bps, tx_bps = 4_000_000.0, 500_000.0  # 32 Mbps down / 4 Mbps up ongoing
                inet_ms, gw_ms, dns_ms, loss, sig = 68.0, 8.0, 45.0, 1.0, -64
                st_down, st_up, st_lat = 45.0 + day, 18.0, 55.0
            elif 3 <= hour <= 5:
                # Off-peak early morning: very light traffic, fast real speed, low latency
                rx_bps, tx_bps = 25_000.0, 10_000.0  # 0.2 Mbps down
                inet_ms, gw_ms, dns_ms, loss, sig = 14.0, 2.0, 12.0, 0.0, -54
                st_down, st_up, st_lat = 190.0 + day, 75.0, 13.0
            else:
                # Normal daytime hours
                rx_bps, tx_bps = 500_000.0, 100_000.0  # 4 Mbps down / 0.8 Mbps up
                inet_ms, gw_ms, dns_ms, loss, sig = 22.0, 3.0, 18.0, 0.0, -58
                st_down, st_up, st_lat = (145.0, 60.0, 20.0) if hour == 12 else (None, None, None)

            for step in range(4):
                st.add_sample(Sample(
                    ts=ts + step * 60.0,
                    mode="live",
                    connected=True,
                    ssid="Home",
                    bssid="02:00:00:00:00:01",
                    signal_dbm=sig,
                    signal_mode="live",
                    gateway_ms=gw_ms,
                    gateway_loss_pct=loss,
                    internet_ms=inet_ms,
                    dns_ms=dns_ms,
                    iface="Wi-Fi",
                    iface_type="wifi",
                    rx_bps=rx_bps,
                    tx_bps=tx_bps,
                    probed=True,
                ).__dict__)

            if st_down is not None:
                st.add_speedtest(ts + 120.0, {
                    "mode": "live",
                    "download_mbps": st_down,
                    "upload_mbps": st_up,
                    "latency": {"median_ms": st_lat, "jitter_ms": 2.0, "loss_pct": 0.0},
                    "data_used_mb": 25.0,
                    "server": "speed.cloudflare.com",
                }, trigger="scheduled")

    st.flush()
    return st, now


def test_parse_period():
    assert performance.parse_period("24h") == ("24h", 86400)
    assert performance.parse_period("1d") == ("1d", 86400)
    assert performance.parse_period("2d") == ("2d", 2 * 86400)
    assert performance.parse_period("3d") == ("3d", 3 * 86400)
    assert performance.parse_period("7d") == ("7d", 7 * 86400)
    assert performance.parse_period("week") == ("week", 7 * 86400)
    assert performance.parse_period("7200") == ("7200s", 7200)
    with pytest.raises(ValueError):
        performance.parse_period("bogus")
    with pytest.raises(ValueError):
        performance.parse_period("10")


@pytest.mark.parametrize("period", ["24h", "2d", "3d", "7d"])
def test_build_report_periods_and_peak_analysis(tmp_path, period):
    st, now = _seed_multiday_store(tmp_path / "perf.db", time.time())
    try:
        rep = performance.build_report(store=st, period=period, now=now, utc_offset_min=0)
    finally:
        st.close()

    cov = rep["coverage"]
    assert cov["period"] == period
    assert cov["samples"] > 0
    assert cov["uptime_pct"] if "uptime_pct" in cov else rep["reliability"]["uptime_pct"] == 100.0
    assert rep["reliability"]["score"] is not None and rep["reliability"]["grade"] in ("A", "B", "C", "D", "F")

    pk = rep["peak_analysis"]
    # Peak usage hours should be in evening 20-22 (32 Mbps ongoing)
    assert pk["busiest_traffic_hours"][0]["hour"] in (20, 21, 22)
    # Slowest real speed test hours should be in evening 20-22 (~45-47 Mbps)
    assert pk["slowest_speed_hours"][0]["hour"] in (20, 21, 22)
    # Fastest real speed test hours should be off-peak 03-05 (~190 Mbps)
    assert pk["fastest_speed_hours"][0]["hour"] in (3, 4, 5)
    # Highest latency hours should be evening 20-22 (68 ms)
    assert pk["highest_latency_hours"][0]["hour"] in (20, 21, 22)
    assert any("slowest" in f.lower() or "peak" in f.lower() for f in pk["findings"])

    if period in ("2d", "3d", "7d"):
        assert len(rep["daily_summary"]) >= 2
    if period in ("3d", "7d"):
        assert cov["gap_count"] == 1 and cov["gap_s"] == 1800.0


def test_build_report_empty_and_memory_fallback():
    h = History()
    empty = performance.build_report(history=h, period="24h", now=100000.0)
    assert empty["coverage"]["samples"] == 0
    assert empty["reliability"]["score"] is None
    assert empty["summary"]["speedtest"]["count"] == 0

    # Memory-only with samples and speedtests
    for i in range(10):
        h.add(Sample(ts=90000.0 + i * 10.0, mode="live", connected=True, rx_bps=125_000.0,
                     tx_bps=62_500.0, internet_ms=25.0, probed=True))
    rep = performance.build_report(
        history=h, period="24h", now=90200.0,
        speedtests=[{"ts": 90050.0, "timestamp": "1970-01-02T01:00:50+00:00", "mode": "live",
                     "download_mbps": 100.0, "upload_mbps": 50.0, "latency_ms": 15.0,
                     "jitter_ms": 2.0, "data_used_mb": 20.0, "trigger": "manual"}],
    )
    assert rep["summary"]["ongoing"]["download_avg_mbps"] == 1.0
    assert rep["summary"]["speedtest"]["download_mbps"]["avg"] == 100.0


def test_build_report_uses_aggregates_for_old_windows(tmp_path):
    now = 40 * 86400.0
    st = storage.Store(tmp_path / "agg.db", batch_s=0.02, clock=lambda: now, retention_days={"raw": 2})
    old_ts = now - 10 * 86400.0
    for i in range(12):
        st.add_sample(Sample(ts=old_ts + i * 60.0, mode="live", connected=True,
                             rx_bps=250_000.0, tx_bps=125_000.0, internet_ms=30.0, probed=True).__dict__)
    st.flush()
    st.maintain(now=now)
    assert st.samples(0) == []  # raw samples pruned after 2 days
    rep = performance.build_report(store=st, period="30d", now=now, utc_offset_min=0)
    st.close()
    assert rep["coverage"]["samples"] == 12
    assert rep["summary"]["ongoing"]["download_avg_mbps"] == 2.0


def test_render_report_all_formats(tmp_path):
    st, now = _seed_multiday_store(tmp_path / "fmt.db", time.time())
    try:
        rep = performance.build_report(store=st, period="2d", now=now, utc_offset_min=0)
    finally:
        st.close()

    for fmt in ("json", "md", "html", "csv", "pdf"):
        body, ctype, ext = performance.render_report(rep, fmt)
        assert ext == fmt and len(body) > 50
        if fmt == "json":
            assert json.loads(body)["coverage"]["period"] == "2d"
        elif fmt == "md":
            text = body.decode()
            assert "Peak Time vs. Normal Time" in text and "Real Download" in text
        elif fmt == "html":
            text = body.decode()
            assert "<!DOCTYPE html>" in text and "Peak Time vs. Normal Time" in text
        elif fmt == "csv":
            text = body.decode()
            assert text.startswith("timestamp,samples,connected_pct")
        elif fmt == "pdf":
            assert body.startswith(b"%PDF-1.4") and b"%%EOF" in body and ctype == "application/pdf"


def test_scheduler_opt_in_and_battery():
    clock = {"t": 1000.0}
    recorded = []
    lock = threading.Lock()
    battery = {"on": False}
    sched = performance.SpeedTestScheduler(
        run_fn=lambda max_mb: {"mode": "live", "download_mbps": 88.0, "upload_mbps": 22.0,
                               "latency": {"median_ms": 14.0, "jitter_ms": 1.0, "loss_pct": 0.0},
                               "data_used_mb": float(max_mb)},
        lock=lock,
        on_result=lambda ts, res: recorded.append((ts, res)),
        cfg={"scheduled_enabled": False, "interval_minutes": 60, "max_mb": 25, "skip_on_battery": True},
        battery_fn=lambda: battery["on"],
        clock=lambda: clock["t"],
    )
    assert sched.status()["enabled"] is False
    assert sched.run_once() is None and recorded == []

    sched.configure(enabled=True, interval_minutes=30, max_mb=20, skip_on_battery=True)
    assert sched.status()["estimated_daily_mb"] == 960.0

    battery["on"] = True
    assert sched.run_once() is None and sched.status()["skipped_battery"] == 1

    battery["on"] = False
    res = sched.run_once()
    assert res["download_mbps"] == 88.0 and len(recorded) == 1 and sched.status()["runs_count"] == 1

    with pytest.raises(ValueError):
        sched.configure(interval_minutes=5)
    with pytest.raises(ValueError):
        sched.configure(max_mb=True)


def test_api_endpoints_for_reports_and_schedule(tmp_path):
    st, now = _seed_multiday_store(tmp_path / "api.db", time.time())
    try:
        app = server.App(
            provider=DemoProvider(),
            store=st,
            speedtest_fn=lambda max_mb: {"mode": "live", "download_mbps": 111.0, "upload_mbps": 44.0,
                                        "latency": {"median_ms": 16.0, "jitter_ms": 2.0, "loss_pct": 0.0},
                                        "data_used_mb": float(max_mb), "server": "speed.cloudflare.com"},
        )
        code, body = app.post("/api/v1/speedtest", {"max_mb": 25})
        assert code == 200 and body["download_mbps"] == 111.0
        st.flush()

        code, hist = app.get("/api/v1/speedtest/history", {"window": ["604800"]})
        assert code == 200 and hist["count"] >= 1 and hist["tests"][-1]["download_mbps"] == 111.0

        code, rep = app.get("/api/v1/reports/performance", {"period": ["3d"], "utc_offset_min": ["0"]})
        assert code == 200 and rep["coverage"]["period"] == "3d" and len(rep["daily_summary"]) >= 2

        code, raw = app.get("/api/v1/reports/performance/export", {"period": ["7d"], "format": ["pdf"]})
        assert code == 200 and isinstance(raw, server.Raw) and raw.body.startswith(b"%PDF-1.4")

        assert app.get("/api/v1/reports/performance", {"period": ["bad"]})[0] == 400
        assert app.get("/api/v1/reports/performance/export", {"format": ["xml"]})[0] == 400

        code, sched = app.post("/api/v1/speedtest/schedule", {"enabled": True, "interval_minutes": 120, "max_mb": 30})
        assert code == 200 and sched["enabled"] is True and sched["interval_minutes"] == 120
        assert app.get("/api/v1/speedtest/schedule")[1]["max_mb"] == 30
        assert app.post("/api/v1/speedtest/schedule", {"unknown": 1})[0] == 400
        assert server.App(demo=True).post("/api/v1/speedtest/schedule", {"enabled": True})[0] == 400
    finally:
        st.close()


def test_cli_report_command(capsys, tmp_path, monkeypatch):
    def run_cli(argv):
        code = cli.main(argv)
        return code, capsys.readouterr().out

    # No database yet -> exit code 3
    assert run_cli(["report", "--period", "24h"])[0] == cli.EXIT_UNAVAILABLE

    st, now = _seed_multiday_store(storage.default_path(), time.time())
    st.close()

    code, out = run_cli(["report", "--period", "3d", "--json"])
    assert code == 0
    rep = json.loads(out)
    assert rep["coverage"]["period"] == "3d" and len(rep["daily_summary"]) >= 2

    out_pdf = tmp_path / "weekly.pdf"
    assert run_cli(["report", "--period", "7d", "--format", "pdf", "-o", str(out_pdf)])[0] == 0
    assert out_pdf.read_bytes().startswith(b"%PDF-1.4")

    monkeypatch.setattr(
        "internet_monitor.speedtest.run",
        lambda max_mb=25: {"mode": "live", "download_mbps": 135.0, "upload_mbps": 52.0,
                           "latency": {"median_ms": 15.0, "jitter_ms": 1.0, "loss_pct": 0.0},
                           "data_used_mb": float(max_mb), "server": "speed.cloudflare.com"},
    )
    code, out2 = run_cli(["report", "--period", "24h", "--run-speedtest", "--json"])
    assert code == 0
    rep2 = json.loads(out2)
    assert any(t["download_mbps"] == 135.0 for t in rep2["speedtests"])
