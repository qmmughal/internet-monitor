"""Performance Reports, Peak-Hour Analysis and Internet Quality Passport (Milestone 2.6).

Combines continuous background monitoring (ongoing adapter download/upload rates,
router/internet latency, DNS lookup time, packet loss and Wi-Fi signal) with real
throughput speed tests (manual or opt-in scheduled Cloudflare tests) over 24 h,
1–3 days, weekly (7 d), 30 d or 90 d windows.

Peak vs. normal time analysis compares each hour of the day against the user's
normal baseline to identify peak usage hours, peak congestion / slowest speed
hours and quiet off-peak hours. Monitoring gaps (sleep, shutdown) are excluded
from uptime and coverage calculations.
"""

from __future__ import annotations

import csv
import html
import io
import json
import platform
import statistics
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Tuple

from . import __version__, collector as collector_mod, reports as reports_mod

PERIODS: Dict[str, int] = {
    "24h": 86400,
    "1d": 86400,
    "2d": 2 * 86400,
    "3d": 3 * 86400,
    "7d": 7 * 86400,
    "week": 7 * 86400,
    "14d": 14 * 86400,
    "30d": 30 * 86400,
    "90d": 90 * 86400,
}

PERIOD_LABELS: Dict[str, str] = {
    "24h": "Last 24 hours",
    "1d": "Last 24 hours",
    "2d": "Last 2 days",
    "3d": "Last 3 days",
    "7d": "Last 7 days (Weekly)",
    "week": "Last 7 days (Weekly)",
    "14d": "Last 14 days",
    "30d": "Last 30 days",
    "90d": "Last 90 days",
}

FORMATS = reports_mod.FORMATS


def parse_period(raw: Optional[str] = None, default: str = "24h") -> Tuple[str, int]:
    """Parse a period name (24h, 1d, 2d, 3d, 7d, week, 14d, 30d, 90d) or integer seconds."""
    text = (raw or default).strip().lower()
    if text in PERIODS:
        return text, PERIODS[text]
    try:
        secs = int(text)
    except ValueError:
        raise ValueError(f"'period' must be one of {', '.join(PERIODS)} or seconds (3600..{90 * 86400})") from None
    if not 3600 <= secs <= 90 * 86400:
        raise ValueError(f"'window' must be between 3600 and {90 * 86400}")
    return f"{secs}s", secs


def _period_label(key: str, window_s: int) -> str:
    if key in PERIOD_LABELS:
        return PERIOD_LABELS[key]
    days = window_s / 86400.0
    if abs(days - round(days)) < 0.05 and days >= 1:
        d = int(round(days))
        return f"Last {d} day" + ("" if d == 1 else "s")
    return f"Last {round(window_s / 3600.0, 1)} hours"


def _bucket_size(window_s: int) -> int:
    if window_s <= 86400:
        return 1800  # 30 minutes (up to 48 points)
    if window_s <= 7 * 86400:
        return 3600  # 1 hour (up to 168 points)
    if window_s <= 30 * 86400:
        return 6 * 3600  # 6 hours (up to 120 points)
    return 86400  # 1 day (up to 90 points)


def _bps_to_mbps(bps: Optional[float]) -> Optional[float]:
    if bps is None:
        return None
    return round(float(bps) * 8.0 / 1e6, 2)


def _round_opt(val: Optional[float], digits: int = 1) -> Optional[float]:
    return None if val is None else round(float(val), digits)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _local_dt(ts: float, utc_offset_min: Optional[int] = None) -> datetime:
    if utc_offset_min is not None:
        return datetime.fromtimestamp(ts, timezone(timedelta(minutes=int(utc_offset_min))))
    return datetime.fromtimestamp(ts)


def _mean(vals: List[float]) -> Optional[float]:
    return statistics.fmean(vals) if vals else None


def _median(vals: List[float]) -> Optional[float]:
    return statistics.median(vals) if vals else None


def _percentile(vals: List[float], pct: float) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    k = (len(s) - 1) * pct / 100.0
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _summarize_list(vals: List[float], digits: int = 1) -> Optional[dict]:
    if not vals:
        return None
    return {
        "count": len(vals),
        "avg": round(statistics.fmean(vals), digits),
        "median": round(statistics.median(vals), digits),
        "min": round(min(vals), digits),
        "max": round(max(vals), digits),
        "p95": round(_percentile(vals, 95) or max(vals), digits),
    }


def _agg_sql_exprs() -> str:
    return (
        "COUNT(*) AS n, "
        "SUM(connected) AS connected_n, "
        "SUM(CASE WHEN probed = 1 AND internet_ms IS NOT NULL THEN 1 ELSE 0 END) AS internet_n, "
        "SUM(CASE WHEN probed = 1 THEN 1 ELSE 0 END) AS probed_n, "
        "AVG(signal_dbm) AS signal_avg, MIN(signal_dbm) AS signal_min, "
        "AVG(gateway_ms) AS gateway_avg, MAX(gateway_ms) AS gateway_max, "
        "AVG(gateway_loss_pct) AS loss_avg, "
        "AVG(internet_ms) AS internet_avg, MAX(internet_ms) AS internet_max, "
        "AVG(dns_ms) AS dns_avg, MAX(dns_ms) AS dns_max, "
        "AVG(rx_bps) AS rx_avg, MAX(rx_bps) AS rx_max, "
        "AVG(tx_bps) AS tx_avg, MAX(tx_bps) AS tx_max"
    )


def _row_to_bucket(bucket_ts: float, row: dict) -> dict:
    n = int(row.get("n") or 0)
    conn = int(row.get("connected_n") or 0)
    probed_n = int(row.get("probed_n") or 0)
    internet_n = int(row.get("internet_n") or 0)
    if probed_n > 0:
        uptime_pct = round(100.0 * min(conn, internet_n if internet_n <= conn else conn) / max(n, 1), 1)
        # Prefer actual internet reachability when probed samples exist
        reach_pct = round(100.0 * internet_n / probed_n, 1)
        uptime_pct = round(min(100.0 * conn / max(n, 1), reach_pct), 1)
    elif n > 0:
        uptime_pct = round(100.0 * conn / n, 1)
    else:
        uptime_pct = None
    return {
        "ts": bucket_ts,
        "timestamp": _iso(bucket_ts),
        "samples": n,
        "connected_n": conn,
        "probed_n": probed_n,
        "internet_n": internet_n,
        "connected_pct": round(100.0 * conn / n, 1) if n else None,
        "uptime_pct": uptime_pct,
        "ongoing_down_avg_mbps": _bps_to_mbps(row.get("rx_avg")),
        "ongoing_down_peak_mbps": _bps_to_mbps(row.get("rx_max")),
        "ongoing_up_avg_mbps": _bps_to_mbps(row.get("tx_avg")),
        "ongoing_up_peak_mbps": _bps_to_mbps(row.get("tx_max")),
        "rx_avg_bps": row.get("rx_avg"),
        "tx_avg_bps": row.get("tx_avg"),
        "internet_ms_avg": _round_opt(row.get("internet_avg"), 1),
        "internet_ms_max": _round_opt(row.get("internet_max"), 1),
        "gateway_ms_avg": _round_opt(row.get("gateway_avg"), 1),
        "gateway_ms_max": _round_opt(row.get("gateway_max"), 1),
        "dns_ms_avg": _round_opt(row.get("dns_avg"), 1),
        "dns_ms_max": _round_opt(row.get("dns_max"), 1),
        "loss_pct_avg": _round_opt(row.get("loss_avg"), 1),
        "signal_dbm_avg": _round_opt(row.get("signal_avg"), 1),
        "signal_dbm_min": _round_opt(row.get("signal_min"), 1),
    }


def _aggregate_from_samples(samples: List[dict], bucket_s: int) -> List[dict]:
    grouped: Dict[float, List[dict]] = {}
    for s in samples:
        b = float(int(s["ts"] // bucket_s) * bucket_s)
        grouped.setdefault(b, []).append(s)
    out = []
    for b in sorted(grouped):
        rows = grouped[b]
        n = len(rows)
        conn = sum(1 for r in rows if r.get("connected"))
        probed = [r for r in rows if r.get("probed")]
        internet_ok = sum(1 for r in probed if r.get("internet_ms") is not None)
        sigs = [r["signal_dbm"] for r in rows if r.get("signal_dbm") is not None]
        gws = [r["gateway_ms"] for r in rows if r.get("gateway_ms") is not None]
        losses = [r["gateway_loss_pct"] for r in rows if r.get("gateway_loss_pct") is not None]
        inets = [r["internet_ms"] for r in rows if r.get("internet_ms") is not None]
        dnss = [r["dns_ms"] for r in rows if r.get("dns_ms") is not None]
        rxs = [r["rx_bps"] for r in rows if r.get("rx_bps") is not None]
        txs = [r["tx_bps"] for r in rows if r.get("tx_bps") is not None]
        out.append(_row_to_bucket(b, {
            "n": n,
            "connected_n": conn,
            "probed_n": len(probed),
            "internet_n": internet_ok,
            "signal_avg": _mean(sigs), "signal_min": min(sigs) if sigs else None,
            "gateway_avg": _mean(gws), "gateway_max": max(gws) if gws else None,
            "loss_avg": _mean(losses),
            "internet_avg": _mean(inets), "internet_max": max(inets) if inets else None,
            "dns_avg": _mean(dnss), "dns_max": max(dnss) if dnss else None,
            "rx_avg": _mean(rxs), "rx_max": max(rxs) if rxs else None,
            "tx_avg": _mean(txs), "tx_max": max(txs) if txs else None,
        }))
    return out


def _rebin_aggregates(agg_rows: List[dict], target_bucket_s: int) -> List[dict]:
    """Re-group stored `aggregates` rows (hour/day) into `target_bucket_s` buckets."""
    grouped: Dict[float, List[dict]] = {}
    for r in agg_rows:
        b = float(int(r["bucket"] // target_bucket_s) * target_bucket_s)
        grouped.setdefault(b, []).append(r)

    def wavg(rows: List[dict], col: str, weight_col: str = "n") -> Optional[float]:
        num, den = 0.0, 0.0
        for r in rows:
            val = r.get(col)
            w = r.get(weight_col) or 0
            if val is not None and w > 0:
                num += float(val) * float(w)
                den += float(w)
        return (num / den) if den > 0 else None

    out = []
    for b in sorted(grouped):
        rows = grouped[b]
        n = sum(int(r.get("n") or 0) for r in rows)
        conn = sum(int(r.get("connected_n") or 0) for r in rows)
        inet_n = sum(int(r.get("internet_n") or 0) for r in rows)
        sigs_min = [r["signal_min"] for r in rows if r.get("signal_min") is not None]
        gws_max = [r["gateway_max"] for r in rows if r.get("gateway_max") is not None]
        inets_max = [r["internet_max"] for r in rows if r.get("internet_max") is not None]
        dnss_max = [r["dns_max"] for r in rows if r.get("dns_max") is not None]
        rxs_max = [r["rx_max"] for r in rows if r.get("rx_max") is not None]
        txs_max = [r["tx_max"] for r in rows if r.get("tx_max") is not None]
        out.append(_row_to_bucket(b, {
            "n": n,
            "connected_n": conn,
            "probed_n": 0,  # aggregates do not retain exact probed count; internet_n still captured
            "internet_n": inet_n,
            "signal_avg": wavg(rows, "signal_avg"), "signal_min": min(sigs_min) if sigs_min else None,
            "gateway_avg": wavg(rows, "gateway_avg"), "gateway_max": max(gws_max) if gws_max else None,
            "loss_avg": wavg(rows, "loss_avg"),
            "internet_avg": wavg(rows, "internet_avg", "internet_n") or wavg(rows, "internet_avg"),
            "internet_max": max(inets_max) if inets_max else None,
            "dns_avg": wavg(rows, "dns_avg"), "dns_max": max(dnss_max) if dnss_max else None,
            "rx_avg": wavg(rows, "rx_avg"), "rx_max": max(rxs_max) if rxs_max else None,
            "tx_avg": wavg(rows, "tx_avg"), "tx_max": max(txs_max) if txs_max else None,
        }))
    return out


def _load_store_buckets(store, since: float, until: float, bucket_s: int) -> List[dict]:
    """Read buckets from raw samples + older aggregates without waiting for periodic rollup."""
    exprs = _agg_sql_exprs()
    raw_rows = store.query(
        f"SELECT CAST(ts / ? AS INTEGER) * ? AS bucket_ts, {exprs} "
        f"FROM samples WHERE ts >= ? AND ts <= ? "
        f"GROUP BY CAST(ts / ? AS INTEGER) ORDER BY bucket_ts",
        (bucket_s, bucket_s, since, until, bucket_s),
    )
    by_bucket: Dict[float, dict] = {
        float(r["bucket_ts"]): _row_to_bucket(float(r["bucket_ts"]), dict(r))
        for r in raw_rows
    }
    oldest_raw = store.query("SELECT MIN(ts) FROM samples WHERE ts >= ?", (since,))[0][0]
    if oldest_raw is None or float(oldest_raw) > since + bucket_s:
        cutoff = float(oldest_raw) if oldest_raw is not None else until
        tier = "day" if bucket_s >= 86400 else "hour"
        agg_rows = store.aggregates(tier, since, cutoff)
        for b in _rebin_aggregates(agg_rows, bucket_s):
            if b["ts"] not in by_bucket:
                by_bucket[b["ts"]] = b
    return [by_bucket[k] for k in sorted(by_bucket)]


def _merge_speedtests_into_buckets(buckets: List[dict], tests: List[dict], bucket_s: int) -> List[dict]:
    """Attach real speed-test aggregates onto timeline buckets and ensure test-only buckets appear."""
    by_b: Dict[float, dict] = {b["ts"]: dict(b) for b in buckets}
    grouped_tests: Dict[float, List[dict]] = {}
    for t in tests:
        if t.get("mode") != "live":
            continue
        b = float(int(t["ts"] // bucket_s) * bucket_s)
        grouped_tests.setdefault(b, []).append(t)
    for b, items in grouped_tests.items():
        if b not in by_b:
            by_b[b] = _row_to_bucket(b, {"n": 0})
        downs = [x["download_mbps"] for x in items if x.get("download_mbps") is not None]
        ups = [x["upload_mbps"] for x in items if x.get("upload_mbps") is not None]
        lats = [x["latency_ms"] for x in items if x.get("latency_ms") is not None]
        by_b[b]["speedtest_count"] = len(items)
        by_b[b]["speedtest_down_mbps"] = _round_opt(_mean(downs), 1)
        by_b[b]["speedtest_up_mbps"] = _round_opt(_mean(ups), 1)
        by_b[b]["speedtest_latency_ms"] = _round_opt(_mean(lats), 1)
    out = []
    for k in sorted(by_b):
        row = by_b[k]
        row.setdefault("speedtest_count", 0)
        row.setdefault("speedtest_down_mbps", None)
        row.setdefault("speedtest_up_mbps", None)
        row.setdefault("speedtest_latency_ms", None)
        out.append(row)
    return out


def _estimate_total_bytes(store, samples: Optional[List[dict]], buckets: List[dict],
                          since: float, until: float) -> Tuple[int, int]:
    """Estimate total downloaded/uploaded bytes in [since, until] from continuous adapter samples."""
    if samples is not None:
        rx_b, tx_b = 0.0, 0.0
        for idx, s in enumerate(samples):
            dt = 10.0 if idx == 0 else min(60.0, max(1.0, s["ts"] - samples[idx - 1]["ts"]))
            if s.get("rx_bps"):
                rx_b += float(s["rx_bps"]) * dt
            if s.get("tx_bps"):
                tx_b += float(s["tx_bps"]) * dt
        return int(round(rx_b)), int(round(tx_b))

    if store is not None:
        # Compute median sample spacing on raw samples in window (fallback 10 s)
        rows = store.query("SELECT ts, rx_bps, tx_bps FROM samples WHERE ts >= ? AND ts <= ? ORDER BY ts", (since, until))
        if rows:
            rx_b, tx_b = 0.0, 0.0
            prev_ts: Optional[float] = None
            for r in rows:
                dt = 10.0 if prev_ts is None else min(60.0, max(1.0, float(r["ts"]) - prev_ts))
                prev_ts = float(r["ts"])
                if r["rx_bps"]:
                    rx_b += float(r["rx_bps"]) * dt
                if r["tx_bps"]:
                    tx_b += float(r["tx_bps"]) * dt
            return int(round(rx_b)), int(round(tx_b))

    # Fallback from aggregate buckets
    rx_b = sum((b.get("rx_avg_bps") or 0.0) * (b.get("samples") or 0) * 10.0 for b in buckets)
    tx_b = sum((b.get("tx_avg_bps") or 0.0) * (b.get("samples") or 0) * 10.0 for b in buckets)
    return int(round(rx_b)), int(round(tx_b))


def _build_hourly_profile(hourly_buckets: List[dict], tests: List[dict],
                          utc_offset_min: Optional[int]) -> Tuple[List[dict], dict]:
    by_h: Dict[int, dict] = {
        h: {
            "samples": 0,
            "rx_weighted": 0.0, "rx_weight": 0, "rx_peaks": [],
            "tx_weighted": 0.0, "tx_weight": 0, "tx_peaks": [],
            "inet_weighted": 0.0, "inet_weight": 0,
            "gw_weighted": 0.0, "gw_weight": 0,
            "dns_weighted": 0.0, "dns_weight": 0,
            "loss_weighted": 0.0, "loss_weight": 0,
            "sig_weighted": 0.0, "sig_weight": 0,
            "st_down": [], "st_up": [], "st_lat": [],
        }
        for h in range(24)
    }

    for b in hourly_buckets:
        n = int(b.get("samples") or 0)
        if n <= 0:
            continue
        h = _local_dt(b["ts"], utc_offset_min).hour
        acc = by_h[h]
        acc["samples"] += n
        if b.get("ongoing_down_avg_mbps") is not None:
            acc["rx_weighted"] += b["ongoing_down_avg_mbps"] * n
            acc["rx_weight"] += n
        if b.get("ongoing_down_peak_mbps") is not None:
            acc["rx_peaks"].append(b["ongoing_down_peak_mbps"])
        if b.get("ongoing_up_avg_mbps") is not None:
            acc["tx_weighted"] += b["ongoing_up_avg_mbps"] * n
            acc["tx_weight"] += n
        if b.get("ongoing_up_peak_mbps") is not None:
            acc["tx_peaks"].append(b["ongoing_up_peak_mbps"])
        for bkey, wkey, ckey in (
            ("internet_ms_avg", "inet_weighted", "inet_weight"),
            ("gateway_ms_avg", "gw_weighted", "gw_weight"),
            ("dns_ms_avg", "dns_weighted", "dns_weight"),
            ("loss_pct_avg", "loss_weighted", "loss_weight"),
            ("signal_dbm_avg", "sig_weighted", "sig_weight"),
        ):
            if b.get(bkey) is not None:
                acc[wkey] += b[bkey] * n
                acc[ckey] += n

    for t in tests:
        if t.get("mode") != "live":
            continue
        h = _local_dt(t["ts"], utc_offset_min).hour
        acc = by_h[h]
        if t.get("download_mbps") is not None:
            acc["st_down"].append(float(t["download_mbps"]))
        if t.get("upload_mbps") is not None:
            acc["st_up"].append(float(t["upload_mbps"]))
        if t.get("latency_ms") is not None:
            acc["st_lat"].append(float(t["latency_ms"]))

    profile: List[dict] = []
    for h in range(24):
        a = by_h[h]
        st_count = max(len(a["st_down"]), len(a["st_up"]))
        profile.append({
            "hour": h,
            "label": f"{h:02d}:00",
            "samples": a["samples"],
            "ongoing_down_avg_mbps": round(a["rx_weighted"] / a["rx_weight"], 2) if a["rx_weight"] else None,
            "ongoing_down_peak_mbps": round(max(a["rx_peaks"]), 2) if a["rx_peaks"] else None,
            "ongoing_up_avg_mbps": round(a["tx_weighted"] / a["tx_weight"], 2) if a["tx_weight"] else None,
            "ongoing_up_peak_mbps": round(max(a["tx_peaks"]), 2) if a["tx_peaks"] else None,
            "speedtest_count": st_count,
            "speedtest_down_avg_mbps": _round_opt(_mean(a["st_down"]), 1),
            "speedtest_up_avg_mbps": _round_opt(_mean(a["st_up"]), 1),
            "speedtest_latency_avg_ms": _round_opt(_mean(a["st_lat"]), 1),
            "internet_ms_avg": round(a["inet_weighted"] / a["inet_weight"], 1) if a["inet_weight"] else None,
            "gateway_ms_avg": round(a["gw_weighted"] / a["gw_weight"], 1) if a["gw_weight"] else None,
            "dns_ms_avg": round(a["dns_weighted"] / a["dns_weight"], 1) if a["dns_weight"] else None,
            "loss_pct_avg": round(a["loss_weighted"] / a["loss_weight"], 1) if a["loss_weight"] else None,
            "signal_dbm_avg": round(a["sig_weighted"] / a["sig_weight"], 1) if a["sig_weight"] else None,
            "classification": "no_data",
        })

    # Compute normal baselines across active hours
    active = [p for p in profile if p["samples"] > 0 or p["speedtest_count"] > 0]
    norm_down = _round_opt(_median([p["ongoing_down_avg_mbps"] for p in active if p["ongoing_down_avg_mbps"] is not None]), 2)
    norm_up = _round_opt(_median([p["ongoing_up_avg_mbps"] for p in active if p["ongoing_up_avg_mbps"] is not None]), 2)
    norm_st_down = _round_opt(_median([p["speedtest_down_avg_mbps"] for p in active if p["speedtest_down_avg_mbps"] is not None]), 1)
    norm_st_up = _round_opt(_median([p["speedtest_up_avg_mbps"] for p in active if p["speedtest_up_avg_mbps"] is not None]), 1)
    norm_inet = _round_opt(_median([p["internet_ms_avg"] for p in active if p["internet_ms_avg"] is not None]), 1)
    norm_gw = _round_opt(_median([p["gateway_ms_avg"] for p in active if p["gateway_ms_avg"] is not None]), 1)
    norm_dns = _round_opt(_median([p["dns_ms_avg"] for p in active if p["dns_ms_avg"] is not None]), 1)
    norm_loss = _round_opt(_median([p["loss_pct_avg"] for p in active if p["loss_pct_avg"] is not None]), 1)
    norm_sig = _round_opt(_median([p["signal_dbm_avg"] for p in active if p["signal_dbm_avg"] is not None]), 1)

    with_traffic = [p for p in active if (p["ongoing_down_avg_mbps"] or 0) + (p["ongoing_up_avg_mbps"] or 0) > 0]
    busiest = sorted(with_traffic, key=lambda p: (p["ongoing_down_avg_mbps"] or 0) + (p["ongoing_up_avg_mbps"] or 0),
                     reverse=True)[:3]

    with_st_down = [p for p in active if p["speedtest_down_avg_mbps"] is not None]
    slowest_speed = sorted(with_st_down, key=lambda p: p["speedtest_down_avg_mbps"])[:3] if len(with_st_down) >= 2 else []
    fastest_speed = sorted(with_st_down, key=lambda p: p["speedtest_down_avg_mbps"], reverse=True)[:3] if len(with_st_down) >= 2 else []

    with_lat = [p for p in active if p["internet_ms_avg"] is not None]
    highest_lat = sorted(with_lat, key=lambda p: p["internet_ms_avg"], reverse=True)[:3] if len(with_lat) >= 2 else []
    quietest = sorted(
        [p for p in active if p["samples"] > 0],
        key=lambda p: ((p["internet_ms_avg"] if p["internet_ms_avg"] is not None else 9999.0),
                       (p["ongoing_down_avg_mbps"] or 0.0) + (p["ongoing_up_avg_mbps"] or 0.0)),
    )[:3] if len(active) >= 2 else []

    slow_hours_set = {
        p["hour"] for p in slowest_speed
        if norm_st_down and p["speedtest_down_avg_mbps"] <= norm_st_down * 0.85
    }
    fast_hours_set = {p["hour"] for p in fastest_speed}
    norm_total = (norm_down or 0.0) + (norm_up or 0.0)

    for p in profile:
        if p["samples"] == 0 and p["speedtest_count"] == 0:
            p["classification"] = "no_data"
            continue
        congested = False
        if p["hour"] in slow_hours_set:
            congested = True
        if norm_inet is not None and p["internet_ms_avg"] is not None:
            if p["internet_ms_avg"] >= max(norm_inet * 1.35, norm_inet + 15.0):
                congested = True
        if p["loss_pct_avg"] is not None and p["loss_pct_avg"] >= 2.0:
            congested = True
        total_mbps = (p["ongoing_down_avg_mbps"] or 0.0) + (p["ongoing_up_avg_mbps"] or 0.0)
        if congested:
            p["classification"] = "peak_congestion"
        elif total_mbps >= max(norm_total * 1.5, 2.0):
            p["classification"] = "peak_usage"
        elif (
            (p["hour"] in fast_hours_set and total_mbps <= max(norm_total, 1.0))
            or (
                norm_inet is not None and p["internet_ms_avg"] is not None
                and p["internet_ms_avg"] <= norm_inet * 0.95
                and total_mbps <= max(norm_total * 0.85, 0.5)
            )
        ):
            p["classification"] = "off_peak"
        else:
            p["classification"] = "normal"

    def _hour_ref(p: dict) -> dict:
        return {
            "hour": p["hour"],
            "label": p["label"],
            "ongoing_down_avg_mbps": p["ongoing_down_avg_mbps"],
            "ongoing_up_avg_mbps": p["ongoing_up_avg_mbps"],
            "speedtest_down_avg_mbps": p["speedtest_down_avg_mbps"],
            "speedtest_up_avg_mbps": p["speedtest_up_avg_mbps"],
            "internet_ms_avg": p["internet_ms_avg"],
            "loss_pct_avg": p["loss_pct_avg"],
        }

    findings: List[str] = []
    if busiest:
        top = busiest[0]
        findings.append(
            f"Peak usage hour: {top['label']} (avg ongoing ↓ {top['ongoing_down_avg_mbps'] or 0:.2f} Mbps, "
            f"↑ {top['ongoing_up_avg_mbps'] or 0:.2f} Mbps; normal median ↓ {norm_down or 0:.2f} Mbps)."
        )
    if slowest_speed and fastest_speed and norm_st_down:
        s0, f0 = slowest_speed[0], fastest_speed[0]
        diff_pct = round(100.0 * (f0["speedtest_down_avg_mbps"] - s0["speedtest_down_avg_mbps"]) / f0["speedtest_down_avg_mbps"], 1) if f0["speedtest_down_avg_mbps"] else 0.0
        findings.append(
            f"Real speed test peak vs. normal: slowest at {s0['label']} ({s0['speedtest_down_avg_mbps']} Mbps) "
            f"vs. fastest at {f0['label']} ({f0['speedtest_down_avg_mbps']} Mbps; normal median {norm_st_down} Mbps, "
            f"{diff_pct}% spread)."
        )
    elif len(with_st_down) == 1:
        only = with_st_down[0]
        findings.append(
            f"Real speed tests recorded at {only['label']} ({only['speedtest_down_avg_mbps']} Mbps ↓). "
            "Run real speed tests at different hours (or enable scheduled speed tests) to compare peak vs. normal throughput."
        )
    else:
        findings.append(
            "No real speed tests recorded in this window yet. Click 'Run real speed test' or enable scheduled tests "
            "to measure true ISP throughput alongside continuous traffic."
        )
    if highest_lat and norm_inet is not None:
        h0 = highest_lat[0]
        if h0["internet_ms_avg"] >= max(norm_inet * 1.25, norm_inet + 10.0):
            findings.append(
                f"Highest latency at {h0['label']} ({h0['internet_ms_avg']} ms vs. normal median {norm_inet} ms) "
                "— indicates evening/peak congestion."
            )
        else:
            findings.append(
                f"Latency stayed steady across measured hours (peak hour {h0['label']}: {h0['internet_ms_avg']} ms, "
                f"normal median {norm_inet} ms)."
            )
    if quietest:
        q0 = quietest[0]
        findings.append(
            f"Best / quietest time: {q0['label']} (internet latency {q0['internet_ms_avg'] if q0['internet_ms_avg'] is not None else '—'} ms, "
            f"ongoing ↓ {q0['ongoing_down_avg_mbps'] if q0['ongoing_down_avg_mbps'] is not None else 0:.2f} Mbps)."
        )

    peak_analysis = {
        "active_hours": len(active),
        "speedtest_hours": len(with_st_down),
        "normal_baseline": {
            "ongoing_down_mbps": norm_down,
            "ongoing_up_mbps": norm_up,
            "speedtest_down_mbps": norm_st_down,
            "speedtest_up_mbps": norm_st_up,
            "internet_ms": norm_inet,
            "gateway_ms": norm_gw,
            "dns_ms": norm_dns,
            "loss_pct": norm_loss,
            "signal_dbm": norm_sig,
        },
        "busiest_traffic_hours": [_hour_ref(p) for p in busiest],
        "slowest_speed_hours": [_hour_ref(p) for p in slowest_speed],
        "fastest_speed_hours": [_hour_ref(p) for p in fastest_speed],
        "highest_latency_hours": [_hour_ref(p) for p in highest_lat],
        "quietest_hours": [_hour_ref(p) for p in quietest],
        "findings": findings,
    }
    return profile, peak_analysis


def _build_daily_summary(hourly_buckets: List[dict], tests: List[dict], incidents: List[dict],
                         utc_offset_min: Optional[int]) -> List[dict]:
    days: Dict[str, dict] = {}

    def ensure(dkey: str) -> dict:
        if dkey not in days:
            days[dkey] = {
                "date": dkey,
                "samples": 0, "connected_n": 0, "probed_n": 0, "internet_n": 0,
                "rx_w": 0.0, "rx_n": 0, "rx_peaks": [],
                "tx_w": 0.0, "tx_n": 0, "tx_peaks": [],
                "inet_w": 0.0, "inet_n": 0,
                "gw_w": 0.0, "gw_n": 0,
                "dns_w": 0.0, "dns_n": 0,
                "loss_w": 0.0, "loss_n": 0,
                "sig_w": 0.0, "sig_n": 0,
                "st_down": [], "st_up": [], "st_lat": [],
                "incidents": 0,
            }
        return days[dkey]

    for b in hourly_buckets:
        n = int(b.get("samples") or 0)
        if n <= 0:
            continue
        dkey = _local_dt(b["ts"], utc_offset_min).strftime("%Y-%m-%d")
        d = ensure(dkey)
        d["samples"] += n
        d["connected_n"] += int(b.get("connected_n") or 0)
        d["probed_n"] += int(b.get("probed_n") or 0)
        d["internet_n"] += int(b.get("internet_n") or 0)
        if b.get("ongoing_down_avg_mbps") is not None:
            d["rx_w"] += b["ongoing_down_avg_mbps"] * n
            d["rx_n"] += n
        if b.get("ongoing_down_peak_mbps") is not None:
            d["rx_peaks"].append(b["ongoing_down_peak_mbps"])
        if b.get("ongoing_up_avg_mbps") is not None:
            d["tx_w"] += b["ongoing_up_avg_mbps"] * n
            d["tx_n"] += n
        if b.get("ongoing_up_peak_mbps") is not None:
            d["tx_peaks"].append(b["ongoing_up_peak_mbps"])
        for bkey, wkey, ckey in (
            ("internet_ms_avg", "inet_w", "inet_n"),
            ("gateway_ms_avg", "gw_w", "gw_n"),
            ("dns_ms_avg", "dns_w", "dns_n"),
            ("loss_pct_avg", "loss_w", "loss_n"),
            ("signal_dbm_avg", "sig_w", "sig_n"),
        ):
            if b.get(bkey) is not None:
                d[wkey] += b[bkey] * n
                d[ckey] += n

    for t in tests:
        if t.get("mode") != "live":
            continue
        dkey = _local_dt(t["ts"], utc_offset_min).strftime("%Y-%m-%d")
        d = ensure(dkey)
        if t.get("download_mbps") is not None:
            d["st_down"].append(float(t["download_mbps"]))
        if t.get("upload_mbps") is not None:
            d["st_up"].append(float(t["upload_mbps"]))
        if t.get("latency_ms") is not None:
            d["st_lat"].append(float(t["latency_ms"]))

    for inc in incidents:
        ts = inc.get("started_ts")
        if ts is None:
            continue
        dkey = _local_dt(float(ts), utc_offset_min).strftime("%Y-%m-%d")
        ensure(dkey)["incidents"] += 1

    out = []
    for dkey in sorted(days):
        d = days[dkey]
        n = d["samples"]
        conn_pct = round(100.0 * d["connected_n"] / n, 1) if n else None
        if d["probed_n"] > 0 and conn_pct is not None:
            uptime_pct = round(min(conn_pct, 100.0 * d["internet_n"] / d["probed_n"]), 1)
        else:
            uptime_pct = conn_pct
        out.append({
            "date": dkey,
            "samples": n,
            "connected_pct": conn_pct,
            "uptime_pct": uptime_pct,
            "ongoing_down_avg_mbps": round(d["rx_w"] / d["rx_n"], 2) if d["rx_n"] else None,
            "ongoing_down_peak_mbps": round(max(d["rx_peaks"]), 2) if d["rx_peaks"] else None,
            "ongoing_up_avg_mbps": round(d["tx_w"] / d["tx_n"], 2) if d["tx_n"] else None,
            "ongoing_up_peak_mbps": round(max(d["tx_peaks"]), 2) if d["tx_peaks"] else None,
            "speedtest_count": max(len(d["st_down"]), len(d["st_up"])),
            "speedtest_down_avg_mbps": _round_opt(_mean(d["st_down"]), 1),
            "speedtest_down_min_mbps": _round_opt(min(d["st_down"]) if d["st_down"] else None, 1),
            "speedtest_down_max_mbps": _round_opt(max(d["st_down"]) if d["st_down"] else None, 1),
            "speedtest_up_avg_mbps": _round_opt(_mean(d["st_up"]), 1),
            "speedtest_up_min_mbps": _round_opt(min(d["st_up"]) if d["st_up"] else None, 1),
            "speedtest_up_max_mbps": _round_opt(max(d["st_up"]) if d["st_up"] else None, 1),
            "internet_ms_avg": round(d["inet_w"] / d["inet_n"], 1) if d["inet_n"] else None,
            "gateway_ms_avg": round(d["gw_w"] / d["gw_n"], 1) if d["gw_n"] else None,
            "dns_ms_avg": round(d["dns_w"] / d["dns_n"], 1) if d["dns_n"] else None,
            "loss_pct_avg": round(d["loss_w"] / d["loss_n"], 1) if d["loss_n"] else None,
            "signal_dbm_avg": round(d["sig_w"] / d["sig_n"], 1) if d["sig_n"] else None,
            "incidents_count": d["incidents"],
        })
    return out


def _compute_reliability(samples_count: int, uptime_pct: Optional[float], internet_avg: Optional[float],
                         loss_avg: Optional[float], dns_avg: Optional[float],
                         incidents: List[dict]) -> dict:
    by_kind: Dict[str, int] = {}
    for inc in incidents:
        k = inc.get("classification") or "unknown"
        by_kind[k] = by_kind.get(k, 0) + 1

    weights = {"connectivity": 0.45, "latency": 0.25, "packet_loss": 0.15, "dns": 0.15}
    if samples_count < 6 or uptime_pct is None:
        return {
            "score": None,
            "grade": None,
            "uptime_pct": uptime_pct,
            "incidents_count": len(incidents),
            "incidents_by_kind": by_kind,
            "components": {"connectivity": None, "latency": None, "packet_loss": None, "dns": None},
            "weights": weights,
        }

    c_conn = max(0.0, min(100.0, float(uptime_pct)))
    if internet_avg is None:
        c_lat = 100.0
    else:
        c_lat = max(0.0, min(100.0, 100.0 - max(0.0, (internet_avg - 30.0) * (100.0 / 220.0))))
    c_loss = 100.0 if loss_avg is None else max(0.0, min(100.0, 100.0 - float(loss_avg) * 10.0))
    c_dns = 100.0 if dns_avg is None else max(0.0, min(100.0, 100.0 - max(0.0, (dns_avg - 40.0) * (100.0 / 460.0))))

    score = round(
        weights["connectivity"] * c_conn
        + weights["latency"] * c_lat
        + weights["packet_loss"] * c_loss
        + weights["dns"] * c_dns,
        1,
    )
    grade = "A" if score >= 90 else "B" if score >= 80 else "C" if score >= 70 else "D" if score >= 55 else "F"
    return {
        "score": score,
        "grade": grade,
        "uptime_pct": uptime_pct,
        "incidents_count": len(incidents),
        "incidents_by_kind": by_kind,
        "components": {
            "connectivity": round(c_conn, 1),
            "latency": round(c_lat, 1),
            "packet_loss": round(c_loss, 1),
            "dns": round(c_dns, 1),
        },
        "weights": weights,
    }


def _coverage_stats(since: float, until: float, gaps: List[dict], samples_count: int) -> dict:
    gap_s = 0.0
    cleaned_gaps = []
    for g in gaps:
        gs = max(since, float(g["start"]))
        ge = min(until, float(g["end"]))
        if ge > gs:
            gap_s += ge - gs
            cleaned_gaps.append({
                "start": gs,
                "end": ge,
                "start_at": _iso(gs),
                "end_at": _iso(ge),
                "duration_s": round(ge - gs, 1),
                "reason": g.get("reason") or "monitoring gap",
            })
    window_s = max(1.0, until - since)
    gap_s = min(window_s, gap_s)
    monitored_s = max(0.0, window_s - gap_s)
    coverage_pct = round(100.0 * monitored_s / window_s, 1) if samples_count > 0 else 0.0
    return {
        "samples": samples_count,
        "gap_count": len(cleaned_gaps),
        "gap_s": round(gap_s, 1),
        "monitored_s": round(monitored_s, 1),
        "coverage_pct": coverage_pct,
        "gaps": cleaned_gaps,
    }


def build_report(
    store=None,
    history=None,
    period: str = "24h",
    now: Optional[float] = None,
    speedtests: Optional[List[dict]] = None,
    incidents: Optional[List[dict]] = None,
    utc_offset_min: Optional[int] = None,
) -> dict:
    """Build a complete Performance & Peak-Hour Analysis report over [now - window, now]."""
    key, window_s = parse_period(period)
    until = float(now if now is not None else time.time())
    since = until - window_s
    bucket_s = _bucket_size(window_s)

    raw_samples_dicts: Optional[List[dict]] = None
    if store is not None:
        timeline_raw = _load_store_buckets(store, since, until, bucket_s)
        hourly_buckets = timeline_raw if bucket_s == 3600 else _load_store_buckets(store, since, until, 3600)
        gaps = store.gaps(since, until)
        tests = list(speedtests) if speedtests is not None else store.speedtests(since, until)
        inc_list = list(incidents) if incidents is not None else store.incidents(since, limit=500)
    elif history is not None:
        raw_objs = history.between(since, until)
        raw_samples_dicts = [
            {
                "ts": s.ts,
                "connected": s.connected,
                "probed": s.probed,
                "signal_dbm": s.signal_dbm,
                "gateway_ms": s.gateway_ms,
                "gateway_loss_pct": s.gateway_loss_pct,
                "internet_ms": s.internet_ms,
                "dns_ms": s.dns_ms,
                "rx_bps": s.rx_bps,
                "tx_bps": s.tx_bps,
            }
            for s in raw_objs
        ]
        timeline_raw = _aggregate_from_samples(raw_samples_dicts, bucket_s)
        hourly_buckets = timeline_raw if bucket_s == 3600 else _aggregate_from_samples(raw_samples_dicts, 3600)
        gaps = history.gaps(since, until)
        tests = [t for t in (speedtests or []) if since <= t["ts"] <= until]
        inc_list = [i for i in (incidents or []) if (i.get("started_ts") or 0) >= since]
    else:
        timeline_raw = []
        hourly_buckets = []
        gaps = []
        tests = list(speedtests or [])
        inc_list = list(incidents or [])

    timeline = _merge_speedtests_into_buckets(timeline_raw, tests, bucket_s)
    total_samples = sum(b["samples"] for b in hourly_buckets)

    # Summary statistics across all buckets & real speed tests
    live_tests = [t for t in tests if t.get("mode") == "live"]
    st_downs = [float(t["download_mbps"]) for t in live_tests if t.get("download_mbps") is not None]
    st_ups = [float(t["upload_mbps"]) for t in live_tests if t.get("upload_mbps") is not None]
    st_lats = [float(t["latency_ms"]) for t in live_tests if t.get("latency_ms") is not None]
    st_jits = [float(t["jitter_ms"]) for t in live_tests if t.get("jitter_ms") is not None]

    # Weighted summary from hourly_buckets (accurate even over 90 days)
    def _bucket_wavg(col: str) -> Optional[float]:
        num, den = 0.0, 0
        for b in hourly_buckets:
            if b.get(col) is not None and b["samples"] > 0:
                num += float(b[col]) * b["samples"]
                den += b["samples"]
        return (num / den) if den else None

    down_avgs = [b["ongoing_down_avg_mbps"] for b in hourly_buckets if b.get("ongoing_down_avg_mbps") is not None]
    down_peaks = [b["ongoing_down_peak_mbps"] for b in hourly_buckets if b.get("ongoing_down_peak_mbps") is not None]
    up_avgs = [b["ongoing_up_avg_mbps"] for b in hourly_buckets if b.get("ongoing_up_avg_mbps") is not None]
    up_peaks = [b["ongoing_up_peak_mbps"] for b in hourly_buckets if b.get("ongoing_up_peak_mbps") is not None]
    inet_avgs = [b["internet_ms_avg"] for b in hourly_buckets if b.get("internet_ms_avg") is not None]
    inet_maxs = [b["internet_ms_max"] for b in hourly_buckets if b.get("internet_ms_max") is not None]
    gw_avgs = [b["gateway_ms_avg"] for b in hourly_buckets if b.get("gateway_ms_avg") is not None]
    gw_maxs = [b["gateway_ms_max"] for b in hourly_buckets if b.get("gateway_ms_max") is not None]
    dns_avgs = [b["dns_ms_avg"] for b in hourly_buckets if b.get("dns_ms_avg") is not None]
    dns_maxs = [b["dns_ms_max"] for b in hourly_buckets if b.get("dns_ms_max") is not None]
    loss_avgs = [b["loss_pct_avg"] for b in hourly_buckets if b.get("loss_pct_avg") is not None]
    sig_avgs = [b["signal_dbm_avg"] for b in hourly_buckets if b.get("signal_dbm_avg") is not None]
    sig_mins = [b["signal_dbm_min"] for b in hourly_buckets if b.get("signal_dbm_min") is not None]

    total_rx_bytes, total_tx_bytes = _estimate_total_bytes(store, raw_samples_dicts, hourly_buckets, since, until)

    conn_total = sum(b["connected_n"] for b in hourly_buckets)
    probed_total = sum(b["probed_n"] for b in hourly_buckets)
    inet_total = sum(b["internet_n"] for b in hourly_buckets)
    connected_pct = round(100.0 * conn_total / total_samples, 1) if total_samples else None
    if probed_total > 0 and connected_pct is not None:
        uptime_pct = round(min(connected_pct, 100.0 * inet_total / probed_total), 1)
    else:
        uptime_pct = connected_pct

    internet_wavg = _round_opt(_bucket_wavg("internet_ms_avg"), 1)
    loss_wavg = _round_opt(_bucket_wavg("loss_pct_avg"), 1)
    dns_wavg = _round_opt(_bucket_wavg("dns_ms_avg"), 1)

    summary = {
        "speedtest": {
            "count": len(live_tests),
            "total_attempts": len(tests),
            "download_mbps": _summarize_list(st_downs, 1),
            "upload_mbps": _summarize_list(st_ups, 1),
            "latency_ms": _summarize_list(st_lats, 1),
            "jitter_ms": _summarize_list(st_jits, 1),
            "total_data_used_mb": round(sum(float(t.get("data_used_mb") or 0.0) for t in live_tests), 1),
        },
        "ongoing": {
            "samples": total_samples,
            "download_avg_mbps": _round_opt(_bucket_wavg("ongoing_down_avg_mbps"), 2),
            "download_median_mbps": _round_opt(_median(down_avgs), 2),
            "download_peak_mbps": _round_opt(max(down_peaks) if down_peaks else None, 2),
            "upload_avg_mbps": _round_opt(_bucket_wavg("ongoing_up_avg_mbps"), 2),
            "upload_median_mbps": _round_opt(_median(up_avgs), 2),
            "upload_peak_mbps": _round_opt(max(up_peaks) if up_peaks else None, 2),
            "total_rx_bytes": total_rx_bytes,
            "total_tx_bytes": total_tx_bytes,
        },
        "parameters": {
            "internet_ms": {
                "avg": internet_wavg,
                "median": _round_opt(_median(inet_avgs), 1),
                "max": _round_opt(max(inet_maxs) if inet_maxs else None, 1),
            } if inet_avgs else None,
            "gateway_ms": {
                "avg": _round_opt(_bucket_wavg("gateway_ms_avg"), 1),
                "median": _round_opt(_median(gw_avgs), 1),
                "max": _round_opt(max(gw_maxs) if gw_maxs else None, 1),
            } if gw_avgs else None,
            "dns_ms": {
                "avg": dns_wavg,
                "median": _round_opt(_median(dns_avgs), 1),
                "max": _round_opt(max(dns_maxs) if dns_maxs else None, 1),
            } if dns_avgs else None,
            "loss_pct": {
                "avg": loss_wavg,
                "max": _round_opt(max(loss_avgs) if loss_avgs else None, 1),
            } if loss_avgs else None,
            "signal_dbm": {
                "avg": _round_opt(_bucket_wavg("signal_dbm_avg"), 1),
                "min": _round_opt(min(sig_mins) if sig_mins else None, 1),
            } if sig_avgs else None,
        },
    }

    hourly_profile, peak_analysis = _build_hourly_profile(hourly_buckets, tests, utc_offset_min)
    daily_summary = _build_daily_summary(hourly_buckets, tests, inc_list, utc_offset_min)
    cov = _coverage_stats(since, until, gaps, total_samples)
    coverage = {
        "period": key,
        "period_label": _period_label(key, window_s),
        "window_s": window_s,
        "bucket_s": bucket_s,
        "started_ts": since,
        "ended_ts": until,
        "started_at": _iso(since),
        "ended_at": _iso(until),
        **cov,
    }
    reliability = _compute_reliability(total_samples, uptime_pct, internet_wavg, loss_wavg, dns_wavg, inc_list)

    return {
        "generated_at": _iso(until),
        "source": {"software": "internet-monitor", "version": __version__, "platform": platform.system()},
        "coverage": coverage,
        "summary": summary,
        "reliability": reliability,
        "peak_analysis": peak_analysis,
        "hourly_profile": hourly_profile,
        "daily_summary": daily_summary,
        "timeline": timeline,
        "speedtests": [
            {k: v for k, v in t.items() if k != "errors"} | {"errors": t.get("errors") or []}
            for t in tests
        ],
        "limitations": [
            "Measurements reflect this computer's network path; other devices on your network affect available ISP bandwidth.",
            "Ongoing download/upload rates show actual traffic flowing through this computer's adapter, whereas real speed tests measure available capacity against speed.cloudflare.com.",
            "Times without measurements (system sleep, shutdown, paused monitor) are recorded as monitoring gaps and excluded from uptime.",
        ],
    }


# ── Exporters ────────────────────────────────────────────────────

def _fmt_bytes(n: int) -> str:
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.2f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


def _v(val, suffix: str = "") -> str:
    return "—" if val is None else f"{val}{suffix}"


def markdown_report(rep: dict) -> str:
    cov = rep["coverage"]
    sm = rep["summary"]
    st = sm["speedtest"]
    on = sm["ongoing"]
    par = sm["parameters"]
    rel = rep["reliability"]
    pk = rep["peak_analysis"]

    lines = [
        f"# Performance & Peak-Hour Report ({cov['period_label']})",
        "",
        f"- Generated: {rep['generated_at']} (UTC)",
        f"- Window: {cov['started_at']} → {cov['ended_at']} ({cov['samples']} continuous samples, {cov['coverage_pct']}% coverage, {cov['gap_count']} monitoring gap(s))",
        f"- Reliability: grade {rel['grade'] or '—'} ({_v(rel['score'], '/100')}) · uptime {_v(rel['uptime_pct'], '%')} · incidents: {rel['incidents_count']}",
        "",
        "## Real Speed Tests vs. Continuous Ongoing Monitoring",
        "",
        "| Metric | Average | Median / Normal | Min / Best | Max / Peak | Notes |",
        "|---|---|---|---|---|---|",
        f"| Real Download (Mbps) | {_v((st['download_mbps'] or {}).get('avg'))} | {_v((st['download_mbps'] or {}).get('median'))} | {_v((st['download_mbps'] or {}).get('min'))} | {_v((st['download_mbps'] or {}).get('max'))} | {st['count']} live test(s) |",
        f"| Real Upload (Mbps) | {_v((st['upload_mbps'] or {}).get('avg'))} | {_v((st['upload_mbps'] or {}).get('median'))} | {_v((st['upload_mbps'] or {}).get('min'))} | {_v((st['upload_mbps'] or {}).get('max'))} | Cloudflare edge |",
        f"| Ongoing Download (Mbps) | {_v(on['download_avg_mbps'])} | {_v(on['download_median_mbps'])} | — | {_v(on['download_peak_mbps'])} | {_fmt_bytes(on['total_rx_bytes'])} total |",
        f"| Ongoing Upload (Mbps) | {_v(on['upload_avg_mbps'])} | {_v(on['upload_median_mbps'])} | — | {_v(on['upload_peak_mbps'])} | {_fmt_bytes(on['total_tx_bytes'])} total |",
        f"| Internet Latency (ms) | {_v((par['internet_ms'] or {}).get('avg'))} | {_v((par['internet_ms'] or {}).get('median'))} | — | {_v((par['internet_ms'] or {}).get('max'))} | TCP probe |",
        f"| Router Latency (ms) | {_v((par['gateway_ms'] or {}).get('avg'))} | {_v((par['gateway_ms'] or {}).get('median'))} | — | {_v((par['gateway_ms'] or {}).get('max'))} | ICMP ping |",
        f"| DNS Lookup (ms) | {_v((par['dns_ms'] or {}).get('avg'))} | {_v((par['dns_ms'] or {}).get('median'))} | — | {_v((par['dns_ms'] or {}).get('max'))} | — |",
        f"| Packet Loss (%) | {_v((par['loss_pct'] or {}).get('avg'))} | — | — | {_v((par['loss_pct'] or {}).get('max'))} | — |",
        f"| Wi-Fi Signal (dBm) | {_v((par['signal_dbm'] or {}).get('avg'))} | — | {_v((par['signal_dbm'] or {}).get('min'))} | — | — |",
        "",
        "## Peak Time vs. Normal Time",
        "",
    ]
    for f in pk["findings"]:
        lines.append(f"- {f}")

    active_hours = [h for h in rep["hourly_profile"] if h["samples"] > 0 or h["speedtest_count"] > 0]
    if active_hours:
        lines += [
            "",
            "### 24-Hour Profile",
            "",
            "| Hour | Classification | Ongoing ↓ (Mbps) | Ongoing Peak ↓ | Real ↓ (Mbps) | Real ↑ (Mbps) | Latency (ms) | Loss (%) |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for h in active_hours:
            lines.append(
                f"| {h['label']} | {h['classification']} | {_v(h['ongoing_down_avg_mbps'])} | "
                f"{_v(h['ongoing_down_peak_mbps'])} | {_v(h['speedtest_down_avg_mbps'])} | "
                f"{_v(h['speedtest_up_avg_mbps'])} | {_v(h['internet_ms_avg'])} | {_v(h['loss_pct_avg'])} |"
            )

    if rep["daily_summary"]:
        lines += [
            "",
            "### Daily Breakdown",
            "",
            "| Date | Real ↓ avg (min–max) | Real ↑ avg | Ongoing ↓ avg / peak | Latency (ms) | Loss (%) | Uptime (%) | Tests |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for d in rep["daily_summary"]:
            st_range = (
                f"{d['speedtest_down_avg_mbps']} ({d['speedtest_down_min_mbps']}–{d['speedtest_down_max_mbps']})"
                if d["speedtest_down_avg_mbps"] is not None else "—"
            )
            on_pair = (
                f"{_v(d['ongoing_down_avg_mbps'])} / {_v(d['ongoing_down_peak_mbps'])}"
                if d["ongoing_down_avg_mbps"] is not None else "—"
            )
            lines.append(
                f"| {d['date']} | {st_range} | {_v(d['speedtest_up_avg_mbps'])} | {on_pair} | "
                f"{_v(d['internet_ms_avg'])} | {_v(d['loss_pct_avg'])} | {_v(d['uptime_pct'])} | {d['speedtest_count']} |"
            )

    if rep["speedtests"]:
        lines += [
            "",
            "### Real Speed Tests Recorded",
            "",
            "| Timestamp (UTC) | Trigger | Mode | Download (Mbps) | Upload (Mbps) | Latency (ms) | Jitter (ms) | Data (MB) |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for t in rep["speedtests"][-100:]:
            lines.append(
                f"| {t['timestamp']} | {t['trigger']} | {t['mode']} | {_v(t.get('download_mbps'))} | "
                f"{_v(t.get('upload_mbps'))} | {_v(t.get('latency_ms'))} | {_v(t.get('jitter_ms'))} | {_v(t.get('data_used_mb'))} |"
            )

    lines += ["", "## Limits", ""] + [f"- {x}" for x in rep["limitations"]] + [""]
    return "\n".join(lines)


def html_report(rep: dict) -> str:
    e = html.escape
    cov = rep["coverage"]
    sm = rep["summary"]
    st = sm["speedtest"]
    on = sm["ongoing"]
    par = sm["parameters"]
    rel = rep["reliability"]
    pk = rep["peak_analysis"]

    findings_html = "".join(f"<li>{e(f)}</li>" for f in pk["findings"])
    hour_rows = "".join(
        f"<tr><td>{e(h['label'])}</td><td>{e(h['classification'])}</td>"
        f"<td>{e(_v(h['ongoing_down_avg_mbps']))}</td><td>{e(_v(h['ongoing_down_peak_mbps']))}</td>"
        f"<td>{e(_v(h['speedtest_down_avg_mbps']))}</td><td>{e(_v(h['speedtest_up_avg_mbps']))}</td>"
        f"<td>{e(_v(h['internet_ms_avg']))}</td><td>{e(_v(h['loss_pct_avg']))}</td></tr>"
        for h in rep["hourly_profile"] if h["samples"] > 0 or h["speedtest_count"] > 0
    )
    day_rows = "".join(
        f"<tr><td>{e(d['date'])}</td><td>{e(_v(d['speedtest_down_avg_mbps']))}</td>"
        f"<td>{e(_v(d['speedtest_up_avg_mbps']))}</td><td>{e(_v(d['ongoing_down_avg_mbps']))}</td>"
        f"<td>{e(_v(d['ongoing_down_peak_mbps']))}</td><td>{e(_v(d['internet_ms_avg']))}</td>"
        f"<td>{e(_v(d['loss_pct_avg']))}</td><td>{e(_v(d['uptime_pct'], '%'))}</td>"
        f"<td>{e(str(d['speedtest_count']))}</td></tr>"
        for d in rep["daily_summary"]
    )
    test_rows = "".join(
        f"<tr><td>{e(t['timestamp'])}</td><td>{e(t['trigger'])}</td><td>{e(t['mode'])}</td>"
        f"<td>{e(_v(t.get('download_mbps')))}</td><td>{e(_v(t.get('upload_mbps')))}</td>"
        f"<td>{e(_v(t.get('latency_ms')))}</td><td>{e(_v(t.get('jitter_ms')))}</td>"
        f"<td>{e(_v(t.get('data_used_mb')))}</td></tr>"
        for t in rep["speedtests"][-200:]
    )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Performance Report — {e(cov['period_label'])}</title>
<style>body{{font:14px/1.5 system-ui,sans-serif;max-width:1040px;margin:24px auto;padding:0 16px;color:#111}}
h1{{font-size:22px}}h2{{font-size:17px;margin-top:26px;border-bottom:1px solid #ddd}}
table{{border-collapse:collapse;font-size:12px;width:100%;margin-top:8px}}
td,th{{border:1px solid #ddd;padding:4px 8px;text-align:left}}th{{background:#f6f8fa}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:14px 0}}
.tile{{background:#f6f8fa;border:1px solid #e1e4e8;border-radius:6px;padding:10px 12px}}
.tile .k{{font-size:11px;color:#555;text-transform:uppercase}}.tile .v{{font-size:20px;font-weight:700}}
.note{{color:#555;font-size:12px}}</style></head><body>
<h1>Performance &amp; Peak-Hour Report — {e(cov['period_label'])}</h1>
<p class="note">Generated {e(rep['generated_at'])} · Window {e(cov['started_at'])} to {e(cov['ended_at'])} ·
{e(str(cov['samples']))} samples · coverage {e(str(cov['coverage_pct']))}% · {e(str(cov['gap_count']))} gap(s) ·
Reliability {e(rel['grade'] or '—')} ({e(_v(rel['score'], '/100'))}), uptime {e(_v(rel['uptime_pct'], '%'))}</p>
<div class="grid">
  <div class="tile"><div class="k">Real Download (avg)</div><div class="v">{e(_v((st['download_mbps'] or {}).get('avg'), ' Mbps'))}</div></div>
  <div class="tile"><div class="k">Real Upload (avg)</div><div class="v">{e(_v((st['upload_mbps'] or {}).get('avg'), ' Mbps'))}</div></div>
  <div class="tile"><div class="k">Ongoing Download (avg / peak)</div><div class="v">{e(_v(on['download_avg_mbps']))} / {e(_v(on['download_peak_mbps'], ' Mbps'))}</div></div>
  <div class="tile"><div class="k">Ongoing Upload (avg / peak)</div><div class="v">{e(_v(on['upload_avg_mbps']))} / {e(_v(on['upload_peak_mbps'], ' Mbps'))}</div></div>
  <div class="tile"><div class="k">Internet Latency (avg)</div><div class="v">{e(_v((par['internet_ms'] or {}).get('avg'), ' ms'))}</div></div>
  <div class="tile"><div class="k">Total Data (↓ / ↑)</div><div class="v">{e(_fmt_bytes(on['total_rx_bytes']))} / {e(_fmt_bytes(on['total_tx_bytes']))}</div></div>
</div>
<h2>Peak Time vs. Normal Time</h2><ul>{findings_html}</ul>
<h2>24-Hour Profile</h2>
{f'<table><tr><th>Hour</th><th>Classification</th><th>Ongoing ↓ Mbps</th><th>Ongoing Peak ↓</th><th>Real ↓ Mbps</th><th>Real ↑ Mbps</th><th>Latency ms</th><th>Loss %</th></tr>{hour_rows}</table>' if hour_rows else '<p class="note">No hourly data yet.</p>'}
<h2>Daily Breakdown</h2>
{f'<table><tr><th>Date</th><th>Real ↓ Mbps</th><th>Real ↑ Mbps</th><th>Ongoing ↓ avg</th><th>Ongoing ↓ peak</th><th>Latency ms</th><th>Loss %</th><th>Uptime</th><th>Tests</th></tr>{day_rows}</table>' if day_rows else '<p class="note">No daily data yet.</p>'}
<h2>Real Speed Tests</h2>
{f'<table><tr><th>Timestamp (UTC)</th><th>Trigger</th><th>Mode</th><th>Download Mbps</th><th>Upload Mbps</th><th>Latency ms</th><th>Jitter ms</th><th>Data MB</th></tr>{test_rows}</table>' if test_rows else '<p class="note">No real speed tests recorded in this period.</p>'}
<h2>Limits</h2><ul class="note">{''.join(f'<li>{e(x)}</li>' for x in rep['limitations'])}</ul>
</body></html>"""


def csv_report(rep: dict) -> str:
    fields = [
        "timestamp", "samples", "connected_pct", "uptime_pct",
        "speedtest_count", "speedtest_down_mbps", "speedtest_up_mbps", "speedtest_latency_ms",
        "ongoing_down_avg_mbps", "ongoing_down_peak_mbps", "ongoing_up_avg_mbps", "ongoing_up_peak_mbps",
        "internet_ms_avg", "internet_ms_max", "gateway_ms_avg", "gateway_ms_max",
        "dns_ms_avg", "loss_pct_avg", "signal_dbm_avg",
    ]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    for row in rep.get("timeline") or []:
        safe_row = {}
        for k in fields:
            val = row.get(k)
            if isinstance(val, str) and val[:1] in ("=", "+", "@", "-", "\t", "\r") and k != "timestamp":
                val = "'" + val
            safe_row[k] = val
        w.writerow(safe_row)
    return buf.getvalue()


def render_report(rep: dict, fmt: str) -> Tuple[bytes, str, str]:
    """Return (body_bytes, content_type, extension) for json | md | html | csv | pdf."""
    if fmt not in FORMATS:
        raise ValueError(f"'format' must be one of {', '.join(FORMATS)}")
    if fmt == "pdf":
        md = markdown_report(rep)
        title = f"Performance Report - {rep['coverage']['period_label']}"
        return reports_mod.markdown_to_pdf(md, title=title, footer_prefix="Internet Monitor performance report"), FORMATS[fmt], fmt
    if fmt == "json":
        body = json.dumps(rep, indent=2, default=str)
    elif fmt == "md":
        body = markdown_report(rep)
    elif fmt == "html":
        body = html_report(rep)
    else:
        body = csv_report(rep)
    return body.encode("utf-8"), FORMATS[fmt], fmt


# ── Opt-in Scheduled Real Speed Test Runner ──────────────────────

class SpeedTestScheduler:
    """Opt-in background scheduler for periodic real speed tests (off by default)."""

    def __init__(
        self,
        run_fn: Callable[..., dict],
        lock: threading.Lock,
        on_result: Callable[[float, dict], None],
        cfg: Optional[dict] = None,
        battery_fn: Optional[Callable[[], bool]] = None,
        clock: Callable[[], float] = time.time,
        demo: bool = False,
    ) -> None:
        self._run_fn = run_fn
        self._lock = lock
        self._on_result = on_result
        self._battery = battery_fn if battery_fn is not None else collector_mod._on_battery
        self.clock = clock
        self.demo = demo

        c = cfg or {}
        self._state_lock = threading.Lock()
        self.enabled = False if demo else bool(c.get("scheduled_enabled", False))
        self.interval_minutes = self._clamp_interval(c.get("interval_minutes", 60))
        self.max_mb = self._clamp_max_mb(c.get("max_mb", 25))
        self.skip_on_battery = bool(c.get("skip_on_battery", True))

        self.last_run_ts: Optional[float] = None
        self.next_run_ts: Optional[float] = (self.clock() + self.interval_minutes * 60) if self.enabled else None
        self.runs_count = 0
        self.skipped_battery = 0
        self.last_error: Optional[str] = None

        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @staticmethod
    def _clamp_interval(val) -> int:
        if isinstance(val, bool) or not isinstance(val, int):
            raise ValueError("'interval_minutes' must be an integer between 15 and 1440")
        if not 15 <= val <= 1440:
            raise ValueError("'interval_minutes' must be between 15 and 1440")
        return val

    @staticmethod
    def _clamp_max_mb(val) -> int:
        if isinstance(val, bool) or not isinstance(val, int):
            raise ValueError("'max_mb' must be an integer between 5 and 200")
        if not 5 <= val <= 200:
            raise ValueError("'max_mb' must be between 5 and 200")
        return val

    def configure(
        self,
        enabled: Optional[bool] = None,
        interval_minutes: Optional[int] = None,
        max_mb: Optional[int] = None,
        skip_on_battery: Optional[bool] = None,
    ) -> dict:
        if self.demo:
            raise ValueError("scheduled speed tests are disabled in demo mode")
        with self._state_lock:
            if enabled is not None:
                if not isinstance(enabled, bool):
                    raise ValueError("'enabled' must be true or false")
                self.enabled = enabled
            if interval_minutes is not None:
                self.interval_minutes = self._clamp_interval(interval_minutes)
            if max_mb is not None:
                self.max_mb = self._clamp_max_mb(max_mb)
            if skip_on_battery is not None:
                if not isinstance(skip_on_battery, bool):
                    raise ValueError("'skip_on_battery' must be true or false")
                self.skip_on_battery = skip_on_battery
            if self.enabled:
                base = self.last_run_ts if self.last_run_ts is not None else self.clock()
                self.next_run_ts = max(self.clock() + 5.0, base + self.interval_minutes * 60.0)
            else:
                self.next_run_ts = None
        self._wake.set()
        return self.status()

    def run_once(self) -> Optional[dict]:
        """Run one scheduled check if due/allowed; returns result dict or None if skipped."""
        with self._state_lock:
            if not self.enabled or self.demo:
                return None
            max_mb = self.max_mb
            skip_bat = self.skip_on_battery
            interval_s = self.interval_minutes * 60.0

        if skip_bat:
            try:
                if self._battery():
                    with self._state_lock:
                        self.skipped_battery += 1
                        self.next_run_ts = self.clock() + interval_s
                    return None
            except Exception:
                pass

        if not self._lock.acquire(blocking=False):
            with self._state_lock:
                self.next_run_ts = self.clock() + min(300.0, interval_s)
            return None

        res: Optional[dict] = None
        try:
            res = self._run_fn(max_mb=max_mb)
            ts = self.clock()
            self._on_result(ts, res)
            with self._state_lock:
                self.last_run_ts = ts
                self.runs_count += 1
                self.last_error = None
                self.next_run_ts = (ts + interval_s) if self.enabled else None
        except Exception as exc:
            with self._state_lock:
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.next_run_ts = (self.clock() + interval_s) if self.enabled else None
        finally:
            self._lock.release()
        return res

    def _loop(self) -> None:
        while not self._stop.is_set():
            with self._state_lock:
                enabled = self.enabled
                nxt = self.next_run_ts
            now = self.clock()
            if not enabled or nxt is None:
                wait_s = 60.0
            elif now >= nxt:
                self.run_once()
                continue
            else:
                wait_s = min(60.0, max(0.5, nxt - now))
            self._wake.wait(wait_s)
            self._wake.clear()

    def start(self) -> None:
        if self.demo:
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._wake.clear()
        self._thread = threading.Thread(target=self._loop, name="internet-monitor-speedtest-sched", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)

    def status(self) -> dict:
        with self._state_lock:
            daily_mb = round((1440.0 / self.interval_minutes) * self.max_mb, 1) if self.enabled else 0.0
            return {
                "enabled": self.enabled,
                "interval_minutes": self.interval_minutes,
                "max_mb": self.max_mb,
                "skip_on_battery": self.skip_on_battery,
                "running": bool(self._thread and self._thread.is_alive()),
                "last_run_ts": self.last_run_ts,
                "last_run_at": _iso(self.last_run_ts) if self.last_run_ts else None,
                "next_run_ts": self.next_run_ts,
                "next_run_at": _iso(self.next_run_ts) if self.next_run_ts else None,
                "runs_count": self.runs_count,
                "skipped_battery": self.skipped_battery,
                "estimated_daily_mb": daily_mb,
                "last_error": self.last_error,
            }
