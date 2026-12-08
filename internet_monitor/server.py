"""Local dashboard server and JSON API (standard library only).

Security model
* Binds to 127.0.0.1 by default. A non-loopback bind needs ``--allow-remote``
  because the API is unauthenticated (use ``internet-monitor hub`` for
  authenticated multi-machine monitoring).
* The Host header must name a loopback address (blocks DNS-rebinding attacks
  from web pages the user visits).
* No CORS headers are sent, so other origins cannot read responses.
* Every POST requires a custom header that cross-site forms cannot send, an
  absent or loopback Origin, and a JSON body of at most 16 KB. Long-running
  actions (diagnostics, speed test, device sweep) allow one run at a time.
* No request value is ever passed to an OS command; inputs are validated.
* Nothing changes system, router, DNS or firewall settings, except a repair
  from the fixed catalog in ``repairs.py`` that the user prepared and then
  confirmed (two requests, single-use token), or removing a UPnP forward the
  user picked from the security check.
"""

from __future__ import annotations

import ipaddress
import json
import mimetypes
import os
import platform
import re
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple
from urllib.parse import parse_qs, unquote

from . import __version__, ai, apps, audit, channels, config, devices, metrics, netinfo, oiif, performance, reports, standards, survey
from . import incidents as incidents_mod
from . import readiness, repairs
from .traffic import InterfaceSampler
from . import speedtest as speedtest_mod
from .diagnostics import Probes, run_diagnostics
from .history import History
from .models import SIMULATED, ProviderResult, utc_now
from .providers import get_provider

def _find_static_root() -> Path:
    """Dashboard files: `src/` in a source checkout, `internet_monitor/web/` when installed."""
    here = Path(__file__).resolve().parent
    for candidate in (here.parent / "src", here / "web"):
        if (candidate / "index.html").is_file():
            return candidate
    return here / "web"


STATIC_ROOT = _find_static_root()
API_HEADER = "X-Internet-Monitor"
MAX_POST_BODY = 16 * 1024
# Everything the dashboard needs is served locally (ADR-005), so it loads with the internet down.
# connect-src allows www.cloudflare.com only for the optional in-browser latency test.
CSP = (
    "default-src 'self'; script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; font-src 'self'; "
    "img-src 'self' data:; connect-src 'self' https://www.cloudflare.com; frame-ancestors 'none'; base-uri 'none'"
)


@dataclass
class Raw:
    """A non-JSON API response (exports, Prometheus)."""

    body: bytes
    content_type: str
    filename: Optional[str] = None


class TTLCache:
    """Avoid running OS commands more often than needed when several tabs poll."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: Dict[str, Tuple[float, object]] = {}

    def get(self, key: str, ttl: float, fn: Callable[[], object]):
        with self._lock:
            hit = self._data.get(key)
            if hit and time.monotonic() - hit[0] < ttl:
                return hit[1]
        value = fn()
        with self._lock:
            self._data[key] = (time.monotonic(), value)
        return value


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _int_param(query: dict, name: str, default: Optional[int], lo: int, hi: int) -> Optional[int]:
    raw = (query.get(name) or [None])[0]
    if raw is None or raw == "":
        return default
    try:
        val = int(raw)
    except ValueError:
        raise ValueError(f"'{name}' must be an integer")
    if not lo <= val <= hi:
        raise ValueError(f"'{name}' must be between {lo} and {hi}")
    return val


class App:
    """HTTP-independent API logic (unit-testable without sockets)."""

    def __init__(self, demo: bool = False, provider=None, route_fn=None, diagnostics_fn=None,
                 history: Optional[History] = None, collector=None, cfg: Optional[dict] = None,
                 speedtest_fn=None, discover_fn=None, ai_provider=None, traffic=None, usage_fn=None,
                 connections_fn=None, rate_tracker=None, audit_fn=None, upnp_fn=None, store=None,
                 engine=None) -> None:
        self.demo = demo
        self.cfg = cfg or config.load()
        self.provider = provider or get_provider(demo=demo)
        self.route_fn = route_fn or netinfo.default_route
        self.diagnostics_fn = diagnostics_fn or (lambda: run_diagnostics(
            p=Probes(wifi=self.provider.interfaces, activity=apps.activity_snapshot)))
        self.speedtest_fn = speedtest_fn or speedtest_mod.run
        self.discover_fn = discover_fn or devices.discover
        self.ai_provider = ai_provider
        self.history = history or History(max_samples=self.cfg["collector"]["retention_samples"],
                                          thresholds=self.cfg["thresholds"])
        self.collector = collector
        self.cache = TTLCache()
        self.locks = {k: threading.Lock() for k in ("diagnostics", "speedtest", "devices", "survey", "ai", "security")}
        self.audit_fn = audit_fn or audit.run_audit
        self.upnp_fn = upnp_fn or audit.upnp_status
        self.last_audit: Optional[dict] = None
        self._upnp_state: Optional[dict] = None
        self.last_report: Optional[dict] = None
        self.last_speedtest: Optional[dict] = None
        self.speedtest_history: list = []
        self.last_devices: Optional[dict] = None
        self.traffic = traffic or InterfaceSampler()
        # The Live Speed view polls every second; it keeps its own counter baseline
        # so its short intervals never disturb the rates in /status.
        self.meter = InterfaceSampler() if traffic is None else traffic
        self.usage_fn = usage_fn or apps.usage
        self.connections_fn = connections_fn or apps.connections
        self.rate_tracker = rate_tracker
        if self.rate_tracker is None and platform.system() == "Windows" and usage_fn is None:
            self.rate_tracker = apps.AppRateTracker()
        self.locks["apps"] = threading.Lock()
        self.store = store
        if store is not None and self.history.store is None:
            self.history.attach(store)
        self.locks["readiness"] = threading.Lock()
        self.locks["repairs"] = threading.Lock()
        self.last_readiness: Optional[dict] = None
        self.repairs = repairs.RepairManager(store=store, context_fn=self._repair_context)
        self.engine = engine or incidents_mod.IncidentEngine(
            dict(self.cfg["incidents"], interval_s=self.cfg["collector"]["interval_s"]), store=store,
            history=self.history, alerts=self.history.alerts)
        self.speedtest_scheduler = performance.SpeedTestScheduler(
            run_fn=self.speedtest_fn,
            lock=self.locks["speedtest"],
            on_result=lambda ts, res: self._record_speedtest(ts, res, trigger="scheduled"),
            cfg=self.cfg.get("speedtest"),
            demo=self.demo,
        )

    def _record_speedtest(self, ts: float, result: dict, trigger: str = "manual") -> None:
        self.last_speedtest = result
        lat = result.get("latency") or {}
        entry = {
            "ts": ts,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(ts)),
            "mode": result.get("mode") or "unavailable",
            "download_mbps": result.get("download_mbps"),
            "upload_mbps": result.get("upload_mbps"),
            "latency_ms": lat.get("median_ms"),
            "jitter_ms": lat.get("jitter_ms"),
            "loss_pct": lat.get("loss_pct"),
            "data_used_mb": result.get("data_used_mb"),
            "server": result.get("server"),
            "trigger": trigger,
            "errors": result.get("errors") or [],
            "started": result.get("started"),
            "finished": result.get("finished"),
        }
        self.speedtest_history.append(entry)
        if len(self.speedtest_history) > 500:
            self.speedtest_history = self.speedtest_history[-500:]
        if self.store is not None and not self.demo:
            self.store.add_speedtest(ts, result, trigger=trigger)

    # ── helpers ─────────────────────────────────────────────────
    def _wifi(self) -> ProviderResult:
        return self.cache.get("wifi", 1.0, self.provider.interfaces)

    def _route(self) -> ProviderResult:
        if self.demo:
            return ProviderResult(mode=SIMULATED, source="demo", data={"gateway": None, "local_ip": None})
        return self.cache.get("route", 5.0, self.route_fn)

    def _connected(self):
        res = self._wifi()
        if not res.ok:
            return None
        return next((i for i in res.data or [] if i.connected), None)

    def _standard(self) -> Optional[dict]:
        iface = self._connected()
        return standards.describe(iface) if iface else None

    def _channels(self) -> dict:
        aps = self.cache.get("aps", 10.0, self.provider.access_points)
        if not aps.ok:
            return {"mode": "unavailable", "error": aps.error, "hint": aps.hint}
        iface = self._connected()
        return channels.analyze(aps.data, aps.mode, own_ssid=iface.ssid if iface else None)

    def _security(self) -> dict:
        devs = ((self.last_devices or {}).get("result") or {}).get("data")
        prev = devices.gateway_history(devs, persist=False) if devs and not self.demo else None
        return {"findings": devices.security_posture(self._connected(), devs, prev),
                "devices_scanned": devs is not None,
                "note": "Observations only; a finding is not proof of an attack."}

    def _traffic(self) -> dict:
        if self.demo:
            return {"mode": SIMULATED, "error": "traffic is not simulated in demo mode", "interfaces": []}
        return self.traffic.sample(min_interval=1.0)

    def _traffic_live(self) -> dict:
        if self.demo:
            return {"mode": SIMULATED, "error": "live speed is not simulated in demo mode", "interfaces": []}
        return self.meter.sample(min_interval=0.5)

    def _repair_context(self) -> dict:
        t = self._traffic() if not self.demo else {}
        return {"iface": t.get("primary"), "iface_type": t.get("primary_type")}

    def _app_usage(self, window: int) -> dict:
        if self.demo:
            return {"mode": "unavailable", "error": "per-app usage is not available in demo mode", "apps": []}
        return self.cache.get(f"apps:{window}", 20.0, lambda: self.usage_fn(window))

    def _app_live(self) -> dict:
        if self.demo:
            return {"mode": "unavailable", "error": "per-app usage is not available in demo mode", "apps": []}
        if self.rate_tracker is not None:  # Windows: difference the system usage records
            return self.cache.get("apps:live", 15.0, self.rate_tracker.poll)
        return self.cache.get("apps:live", 3.0, lambda: self.usage_fn(300))  # Linux/macOS sample in real time

    def ai_status(self) -> dict:
        a = self.cfg["ai"]
        external = None
        if a.get("enabled"):
            try:
                external = getattr(ai.provider_from_config(a), "external", True)
            except ai.ProviderError:
                external = None
        return {"enabled": bool(a.get("enabled")), "provider": a.get("provider"), "model": a.get("model"),
                "external": external, "identifiers_redacted": not a.get("send_identifiers")}

    def ai_data(self) -> dict:
        return {
            "diagnostics": self.last_report,
            "wifi": self._wifi().to_dict(),
            "wifi_standard": self._standard(),
            "history_stats_1h": self.history.stats(3600),
            "baseline": self.history.baseline(),
            "events_1h": [e.to_dict() for e in self.history.event_list(3600)][-20:],
            "alerts": [a.to_dict() for a in self.history.alerts.list(include_acknowledged=False)][-10:],
            "speedtest": self.last_speedtest,
            "traffic_now": {k: v for k, v in self._traffic().items() if k != "interfaces"},
            "top_apps_5min": [{k: a.get(k) for k in ("app", "bytes_received", "bytes_sent")}
                              for a in (self._app_usage(300).get("apps") or [])[:5]],
        }

    # ── GET ─────────────────────────────────────────────────────
    def get(self, path: str, query: Optional[dict] = None):
        q = query or {}
        try:
            return self._get(path, q)
        except ValueError as exc:
            return 400, {"error": str(exc)}

    def _get(self, path: str, q: dict):
        if path == "/api/v1/status":
            return 200, {
                "timestamp": utc_now(), "version": __version__, "platform": platform.system(),
                "provider": self.provider.name, "demo": self.demo,
                "wifi": self._wifi().to_dict(), "network": self._route().to_dict(),
                "wifi_standard": self._standard(),
                "traffic": self._traffic(),
                "collector": self.collector.status() if self.collector else {"running": False},
                "features": {"ai": self.ai_status()["enabled"]},
            }
        if path == "/api/v1/wifi/interfaces":
            return 200, self._wifi().to_dict()
        if path == "/api/v1/wifi/signal":
            res = self.cache.get("signal", 1.0, self.provider.connected_interface)
            body = res.to_dict()
            body["data"] = res.data.signal_dbm.to_dict() if res.ok and res.data.signal_dbm else None
            return 200, body
        if path == "/api/v1/wifi/access-points":
            return 200, self.cache.get("aps", 10.0, self.provider.access_points).to_dict()
        if path == "/api/v1/wifi/standard":
            std = self._standard()
            return (200, std) if std else (200, {"mode": "unavailable", "error": "no connected Wi-Fi interface"})
        if path == "/api/v1/channels":
            return 200, self._channels()
        if path == "/api/v1/traffic":
            return 200, self._traffic()
        if path == "/api/v1/traffic/live":
            return 200, self._traffic_live()
        if path == "/api/v1/apps":
            window = _int_param(q, "window", 300, 60, 30 * 86400)
            return 200, dict(self._app_usage(window), window_s=window)
        if path == "/api/v1/apps/live":
            return 200, self._app_live()
        if path == "/api/v1/connections":
            if self.demo:
                return 200, {"mode": "unavailable", "error": "not available in demo mode", "apps": []}
            return 200, self.cache.get("connections", 3.0, self.connections_fn)
        if path == "/api/v1/network":
            return 200, self._route().to_dict()
        if path == "/api/v1/capabilities":
            return 200, {"platform": platform.system(), "provider": self.provider.name, "demo": self.demo,
                         "capabilities": self.provider.capabilities()}
        if path == "/api/v1/diagnostics":
            if self.last_report is None:
                return 404, {"error": "no diagnostics have been run yet; POST to this endpoint to run them"}
            return 200, self.last_report
        if path == "/api/v1/history":
            window = _int_param(q, "window", None, 10, 7 * 86400)
            limit = _int_param(q, "limit", 1000, 1, 10000)
            data = (self.history.between(time.time() - window) if window else self.history.window(None))[-limit:]
            return 200, {"samples": [s.to_dict() for s in data], "count": len(data),
                         "storage": "sqlite (kept on disk)" if self.store is not None
                         else "memory (lost when the server stops)"}
        if path == "/api/v1/history/aggregates":
            if self.store is None:
                return 404, {"error": "aggregates need persistent storage (disabled or demo mode)"}
            tier = (q.get("tier") or ["hour"])[0]
            window = _int_param(q, "window", 7 * 86400, 60, 400 * 86400)
            return 200, {"tier": tier, "buckets": self.store.aggregates(tier, time.time() - window)}
        if path == "/api/v1/coverage":
            window = _int_param(q, "window", 86400, 60, 400 * 86400)
            return 200, {"gaps": self.history.gaps(time.time() - window),
                         "note": "Gaps are periods without measurements (sleep, shutdown). They are neither "
                                 "uptime nor downtime."}
        if path == "/api/v1/storage":
            if self.store is None:
                return 200, {"enabled": False, "reason": "demo mode" if self.demo else "storage disabled or not "
                                                                                     "started by this process"}
            return 200, dict(self.store.status(), enabled=True)
        if path == "/api/v1/health":
            active = self.engine.active()
            return 200, {"timestamp": utc_now(), "version": __version__, "demo": self.demo,
                         "active_incidents": [{k: i[k] for k in ("incident_id", "classification", "title", "state",
                                                                   "severity", "started_at")} for i in active],
                         "status": "degraded" if active else "ok",
                         "collector": self.collector.status() if self.collector else {"running": False},
                         "storage": self.store is not None}
        if path == "/api/v1/applications/profiles":
            profs = readiness.load_profiles()
            return 200, {"profiles": [p for p in profs.values() if not p.get("invalid")],
                         "invalid": [p for p in profs.values() if p.get("invalid")],
                         "custom_folder": str(readiness.user_dir())}
        if path == "/api/v1/applications/readiness":
            if self.last_readiness is None:
                return 404, {"error": "no readiness check yet; POST to this endpoint to run one"}
            return 200, self.last_readiness
        if path == "/api/v1/applications/readiness/history":
            if self.store is None:
                return 404, {"error": "readiness history needs persistent storage"}
            window = _int_param(q, "window", 7 * 86400, 60, 400 * 86400)
            prof = (q.get("profile") or [None])[0]
            return 200, {"history": self.store.readiness_history(prof, time.time() - window)}
        if path == "/api/v1/repairs":
            kind = (q.get("for") or [None])[0]
            return 200, {"platform": platform.system(), "repairs": self.repairs.catalog(kind),
                         "note": "Repairs run only after you prepare and confirm them. Guided repairs are steps "
                                 "for you to follow; the app then measures whether they helped."}
        if path == "/api/v1/repairs/history":
            return 200, {"attempts": self.repairs.history(_int_param(q, "limit", 50, 1, 500))}
        if path == "/api/v1/incidents":
            window = _int_param(q, "window", 30 * 86400, 60, 400 * 86400)
            limit = _int_param(q, "limit", 100, 1, 1000)
            kind = (q.get("kind") or [None])[0]
            if kind is not None and kind not in incidents_mod.KINDS:
                raise ValueError(f"'kind' must be one of {', '.join(incidents_mod.KINDS)}")
            items = self.engine.list(time.time() - window, limit, kind)
            return 200, {"incidents": items, "count": len(items), "active": len(self.engine.active()),
                         "persistent": self.store is not None}
        m = re.fullmatch(r"/api/v1/incidents/([0-9a-fA-F-]{8,64})(/timeline|/export)?", path)
        if m:
            inc = self.engine.get(m.group(1))
            if inc is None:
                return 404, {"error": "no such incident"}
            ic = self.cfg["incidents"]
            if m.group(2) == "/timeline":
                return 200, incidents_mod.timeline(inc, self.history, ic["pre_window_s"], ic["post_window_s"])
            if m.group(2) == "/export":
                fmt = (q.get("format") or ["json"])[0]
                redacted = (q.get("redact") or ["1"])[0] != "0"
                doc = oiif.build(inc, self.history, ic["pre_window_s"], ic["post_window_s"], redacted=redacted)
                body, ctype, ext = reports.render(doc, fmt)
                return 200, Raw(body, ctype, f"incident_{inc['incident_id'][:8]}.{ext}")
            return 200, inc
        if path == "/api/v1/history/stats":
            window = _int_param(q, "window", 3600, 10, 7 * 86400)
            return 200, {"stats": self.history.stats(window), "baseline": self.history.baseline(),
                         "thresholds": self.history.th,
                         "collector": self.collector.status() if self.collector else {"running": False}}
        if path == "/api/v1/history/export":
            fmt = (q.get("format") or ["csv"])[0]
            stamp = time.strftime("%Y%m%d_%H%M%S")
            if fmt == "csv":
                return 200, Raw(self.history.to_csv().encode(), "text/csv; charset=utf-8", f"wifi_history_{stamp}.csv")
            if fmt == "json":
                body = json.dumps([s.to_dict() for s in self.history.window(None)], indent=2).encode()
                return 200, Raw(body, "application/json", f"wifi_history_{stamp}.json")
            raise ValueError("'format' must be csv or json")
        if path == "/api/v1/events":
            window = _int_param(q, "window", None, 10, 7 * 86400)
            return 200, {"events": [e.to_dict() for e in self.history.event_list(window)]}
        if path == "/api/v1/alerts":
            active = (q.get("active") or ["0"])[0] == "1"
            return 200, {"alerts": [a.to_dict() for a in self.history.alerts.list(include_acknowledged=not active)]}
        if path == "/api/v1/devices":
            if self.last_devices is None:
                return 404, {"error": "no device scan yet; POST /api/v1/devices/scan"}
            return 200, self.last_devices
        if path == "/api/v1/security":
            return 200, self._security()
        if path == "/api/v1/security/report":
            if self.last_audit is None:
                return 404, {"error": "no security check yet; POST /api/v1/security/scan"}
            return 200, self.last_audit
        if path == "/api/v1/speedtest":
            if self.last_speedtest is None:
                return 404, {"error": "no speed test yet; POST to this endpoint to run one"}
            return 200, self.last_speedtest
        if path == "/api/v1/speedtest/history":
            window = _int_param(q, "window", 7 * 86400, 60, 400 * 86400)
            limit = _int_param(q, "limit", 500, 1, 2000)
            since = time.time() - window
            if self.store is not None:
                items = self.store.speedtests(since, limit=limit)
            else:
                items = [t for t in self.speedtest_history if t["ts"] >= since][-limit:]
            return 200, {"tests": items, "count": len(items), "persistent": self.store is not None}
        if path == "/api/v1/speedtest/schedule":
            return 200, self.speedtest_scheduler.status()
        if path in ("/api/v1/reports/performance", "/api/v1/reports/performance/export"):
            raw_period = (q.get("period") or q.get("window") or ["24h"])[0]
            period_key, window_s = performance.parse_period(raw_period)
            utc_offset = _int_param(q, "utc_offset_min", None, -840, 840)
            rep = performance.build_report(
                store=self.store,
                history=self.history,
                period=period_key,
                speedtests=None if self.store is not None else self.speedtest_history,
                incidents=None if self.store is not None else self.engine.list(time.time() - window_s, 500),
                utc_offset_min=utc_offset,
            )
            if path.endswith("/export"):
                fmt = (q.get("format") or ["html"])[0]
                body, ctype, ext = performance.render_report(rep, fmt)
                stamp = time.strftime("%Y%m%d_%H%M%S")
                return 200, Raw(body, ctype, f"performance_report_{period_key}_{stamp}.{ext}")
            rep["schedule"] = self.speedtest_scheduler.status()
            return 200, rep
        if path == "/api/v1/survey":
            return 200, survey.report()
        if path == "/api/v1/ai/status":
            return 200, self.ai_status()
        if path == "/metrics":
            return 200, Raw(metrics.render(self.history).encode(), "text/plain; version=0.0.4; charset=utf-8")
        return 404, {"error": "not found"}

    # ── POST ────────────────────────────────────────────────────
    def post(self, path: str, body: Optional[dict] = None):
        b = body or {}
        try:
            return self._post(path, b)
        except ValueError as exc:
            return 400, {"error": str(exc)}

    def _run_audit(self) -> Tuple[int, dict]:
        """Run the security check; raise an alert for each new critical/warning finding."""
        rd = self._route().data or {}
        try:
            upnp = self.upnp_fn()
        except Exception as exc:
            upnp = {"enabled": False, "note": f"UPnP check failed: {exc}"}
        self._upnp_state = upnp
        aps = self.provider.access_points()
        devs = self._cached_devices()
        prev = devices.gateway_history(devs, persist=False) if devs else None
        report = self.audit_fn(wifi_iface=self._connected(), access_points=aps.data if aps.ok else None,
                               device_scan=self.last_devices, gateway=rd.get("gateway"), local_ip=rd.get("local_ip"),
                               gateway_history=prev, upnp_fn=lambda: upnp)
        report["checked_at"] = time.time()
        now = time.time()
        for f in report["findings"]:
            if f["severity"] in ("critical", "warning"):
                self.history.alerts.raise_alert(
                    key=f"security:{f['id']}", type_="security", severity=f["severity"], title=f["title"],
                    detail=f.get("why") or f["title"], evidence=f["evidence"][:4], simulated=False, now=now,
                    cooldown_s=6 * 3600)
        self.last_audit = report
        if self.store is not None:
            self.store.add_security_run(time.time(), report)
        return 200, report

    def _cached_devices(self) -> list:
        """The device list of the last scan (mutable), or [] before the first scan."""
        return ((self.last_devices or {}).get("result") or {}).get("data") or []

    def _patch_device(self, mac: str, **changes) -> None:
        mac = devices.normalize_mac(mac)
        for d in self._cached_devices():
            if d.get("mac") == mac:
                d.update(changes)

    def _exclusive(self, name: str, fn: Callable[[], Tuple[int, dict]]):
        lock = self.locks[name]
        if not lock.acquire(blocking=False):
            return 409, {"error": f"{name} is already running"}
        try:
            return fn()
        finally:
            lock.release()

    def _post(self, path: str, b: dict):
        if path == "/api/v1/diagnostics":
            if self.demo:
                return 400, {"error": "diagnostics always use real measurements and are disabled in demo mode"}

            def run_diag():
                self.last_report = self.diagnostics_fn().to_dict()
                return 200, self.last_report
            return self._exclusive("diagnostics", run_diag)

        if path == "/api/v1/speedtest":
            if self.demo:
                return 400, {"error": "the speed test uses real measurements and is disabled in demo mode"}
            max_mb = b.get("max_mb", 50)
            if not isinstance(max_mb, int) or isinstance(max_mb, bool) or not 5 <= max_mb <= 500:
                raise ValueError("'max_mb' must be an integer between 5 and 500")

            def run_speed():
                res = self.speedtest_fn(max_mb=max_mb)
                self._record_speedtest(time.time(), res, trigger="manual")
                return 200, res
            return self._exclusive("speedtest", run_speed)

        if path == "/api/v1/speedtest/schedule":
            if self.demo:
                return 400, {"error": "scheduled speed tests are disabled in demo mode"}
            allowed = {"enabled", "interval_minutes", "max_mb", "skip_on_battery"}
            unknown = set(b) - allowed
            if unknown:
                raise ValueError(f"unknown field(s): {', '.join(sorted(unknown))}")
            status = self.speedtest_scheduler.configure(
                enabled=b.get("enabled"),
                interval_minutes=b.get("interval_minutes"),
                max_mb=b.get("max_mb"),
                skip_on_battery=b.get("skip_on_battery"),
            )
            self.cfg = config.update_section("speedtest", {
                "scheduled_enabled": status["enabled"],
                "interval_minutes": status["interval_minutes"],
                "max_mb": status["max_mb"],
                "skip_on_battery": status["skip_on_battery"],
            })
            return 200, status

        if path == "/api/v1/devices/scan":
            if self.demo:
                return 400, {"error": "device discovery is disabled in demo mode"}
            probe = b.get("probe", False)
            ident = b.get("identify", False)
            if not isinstance(probe, bool) or not isinstance(ident, bool):
                raise ValueError("'probe' and 'identify' must be true or false")

            def run_devices():
                result = self.discover_fn(probe=probe, identify_devices=ident)
                devs = (result.get("result") or {}).get("data") or []
                previous = devices.gateway_history(devs)
                result["gateway_mac_previous"] = previous
                for mac in result.get("new_devices", []):
                    d = next((x for x in devs if x["mac"] == mac), {})
                    self.history.alerts.raise_alert(
                        key=f"new_device:{mac}", type_="new_device", severity="info", title="New device seen",
                        detail=f"{d.get('vendor') or 'Unknown vendor'} at {d.get('ip')} ({mac}) appeared on the network.",
                        evidence=["not seen in earlier scans", "a new device is not necessarily a threat"]
                        + (["uses a randomized MAC address"] if d.get("randomized_mac") else []),
                        simulated=False, now=time.time(), cooldown_s=0)
                self.last_devices = result
                if self.store is not None:
                    self.store.add_device_scan(time.time(), result)
                return 200, result
            return self._exclusive("devices", run_devices)

        if path == "/api/v1/devices/name":
            mac, name = b.get("mac"), b.get("name")
            if not isinstance(mac, str) or (name is not None and not isinstance(name, str)):
                raise ValueError("'mac' must be a string and 'name' a string or null")
            devices.KnownDevices().set_name(mac, name)
            self._patch_device(mac, name=name)
            return 200, {"ok": True}

        if path == "/api/v1/devices/type":
            mac, kind = b.get("mac"), b.get("type")
            if not isinstance(mac, str) or (kind is not None and not isinstance(kind, str)):
                raise ValueError("'mac' must be a string and 'type' a string or null")
            devices.KnownDevices().set_type(mac, kind)
            for d in self._cached_devices():
                if d.get("mac") == devices.normalize_mac(mac):
                    fields = devices.Device.__dataclass_fields__
                    obj = devices.Device(**{k: v for k, v in d.items() if k in fields})
                    obj.type, obj.type_source = (kind, "user") if kind else ("unknown", "auto")
                    devices.annotate_types([obj])
                    d.update(obj.to_dict())
            return 200, {"ok": True}

        if path == "/api/v1/devices/forget":
            mac = b.get("mac")
            if not isinstance(mac, str):
                raise ValueError("'mac' must be a string")
            if not devices.KnownDevices().forget(mac):
                return 404, {"error": "not a known device"}
            cached = self._cached_devices()
            cached[:] = [d for d in cached if d.get("mac") != devices.normalize_mac(mac)]
            return 200, {"ok": True}

        if path == "/api/v1/security/scan":
            if self.demo:
                return 400, {"error": "the security check uses real measurements and is disabled in demo mode"}
            return self._exclusive("security", self._run_audit)

        if path == "/api/v1/security/fix":
            if self.demo:
                return 400, {"error": "disabled in demo mode"}
            action, mapping = b.get("action"), b.get("mapping")
            if action != "upnp_delete" or not isinstance(mapping, dict):
                raise ValueError("'action' must be 'upnp_delete' with a 'mapping' object")
            listed = [f["action"]["mapping"] for f in (self.last_audit or {}).get("findings", [])
                      if (f.get("action") or {}).get("type") == "upnp_delete"]
            if mapping not in listed or not (self._upnp_state or {}).get("control_url"):
                return 409, {"error": "that port forward is not in the last security check; run the check again"}

            def run_fix():
                st = self._upnp_state
                res = audit.upnp_delete(st["control_url"], st["service_type"], mapping)
                outcome = "not verified"
                if res.get("ok"):
                    self._run_audit()
                    still = [f["action"]["mapping"] for f in (self.last_audit or {}).get("findings", [])
                             if (f.get("action") or {}).get("type") == "upnp_delete"]
                    # The router's own list is the evidence: the forward is gone, or it is not.
                    outcome = "improved" if mapping not in still else "no change"
                    res["verified"] = outcome == "improved"
                desc = f"{mapping.get('protocol', '')} port {mapping.get('external_port', '')}"
                self.repairs.record_external("remove_upnp_forward", bool(res.get("ok")),
                                            {"ok": bool(res.get("ok")), "error": res.get("error")}, outcome,
                                            f"Removed from Security Center: {desc}")
                return (200 if res.get("ok") else 502), res
            return self._exclusive("security", run_fix)

        if path == "/api/v1/devices/vendors/update":
            if self.demo:
                return 400, {"error": "disabled in demo mode"}
            return self._exclusive("devices", lambda: (200, devices.update_vendor_database()))

        if path == "/api/v1/alerts/ack":
            alert_id = b.get("id")
            if not isinstance(alert_id, int) or isinstance(alert_id, bool):
                raise ValueError("'id' must be an integer")
            ok = self.history.alerts.acknowledge(alert_id)
            return (200, {"ok": True}) if ok else (404, {"error": "no such alert"})
        if path == "/api/v1/alerts/clear":
            self.history.alerts.clear()
            return 200, {"ok": True}
        if path == "/api/v1/history/clear":
            self.history.clear()
            return 200, {"ok": True}

        if path == "/api/v1/applications/readiness":
            if self.demo:
                return 400, {"error": "readiness checks use real measurements and are disabled in demo mode"}
            ids = b.get("profiles")
            if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)
                                    or len(ids) > 50):
                raise ValueError("'profiles' must be a list of profile ids")

            def run_ready():
                try:
                    self.last_readiness = readiness.check(ids or None, store=self.store)
                except readiness.ProfileError as exc:
                    return 400, {"error": str(exc)}
                return 200, self.last_readiness
            return self._exclusive("readiness", run_ready)

        if path.startswith("/api/v1/repairs/"):
            if self.demo:
                return 400, {"error": "repairs are disabled in demo mode"}
            action = path.rsplit("/", 1)[-1]
            try:
                if action == "prepare":
                    rid, iid = b.get("repair_id"), b.get("incident_id")
                    if not isinstance(rid, str) or (iid is not None and not isinstance(iid, str)):
                        raise ValueError("'repair_id' must be a string")
                    return self._exclusive("repairs", lambda: (200, self.repairs.prepare(rid, iid)))
                attempt = b.get("attempt_id")
                if not isinstance(attempt, str):
                    raise ValueError("'attempt_id' must be a string")
                if action == "execute":
                    return self._exclusive("repairs", lambda: (200, self.repairs.execute(
                        attempt, b.get("token"), b.get("confirm"))))
                if action == "verify":
                    return self._exclusive("repairs", lambda: (200, self.repairs.verify(attempt)))
                if action == "rollback":
                    return self._exclusive("repairs", lambda: (200, self.repairs.rollback(attempt)))
            except PermissionError as exc:
                return 403, {"error": str(exc)}
            except KeyError:
                return 404, {"error": "no such repair attempt"}
            except repairs.RepairError as exc:
                return 409, {"error": str(exc)}
            return 404, {"error": "not found"}

        if path == "/api/v1/survey/points":
            label = b.get("label")
            samples = b.get("samples", 5)
            if not isinstance(label, str):
                raise ValueError("'label' must be a string")
            if not isinstance(samples, int) or isinstance(samples, bool) or not 1 <= samples <= 30:
                raise ValueError("'samples' must be an integer between 1 and 30")
            return self._exclusive("survey", lambda: (200, survey.record(label, self.provider, samples=samples)))
        if path == "/api/v1/survey/clear":
            survey.clear()
            return 200, {"ok": True}

        if path in ("/api/v1/ai/ask", "/api/v1/ai/preview"):
            question = b.get("question", "")
            if not isinstance(question, str) or len(question) > ai.MAX_QUESTION_CHARS:
                raise ValueError(f"'question' must be a string of at most {ai.MAX_QUESTION_CHARS} characters")
            if path.endswith("preview"):
                return 200, ai.preview(question, self.ai_data(), self.cfg["ai"])

            def run_ask():
                if self.last_report is None and not self.demo:  # explanations need evidence
                    with self.locks["diagnostics"]:
                        self.last_report = self.diagnostics_fn().to_dict()
                return 200, ai.ask(question, self.ai_data(), self.cfg["ai"], provider=self.ai_provider)
            return self._exclusive("ai", run_ask)
        return 404, {"error": "not found"}


def make_handler(app: App, allow_remote: bool, static_root: Path = STATIC_ROOT):
    root = static_root.resolve()

    class Handler(BaseHTTPRequestHandler):
        server_version = f"internet-monitor/{__version__}"
        sys_version = ""

        def log_message(self, fmt, *args):  # quieter, and never logs query strings
            if config.env("HTTP_LOG"):
                super().log_message(fmt, *args)

        def _host_ok(self) -> bool:
            if allow_remote:
                return True
            host = (self.headers.get("Host") or "").strip()
            name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
            return is_loopback(name)

        def _send(self, status: int, body: bytes, ctype: str, extra: Optional[dict] = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _reply(self, status: int, obj) -> None:
            if isinstance(obj, Raw):
                extra = {"Cache-Control": "no-store"}
                if obj.filename:
                    extra["Content-Disposition"] = f'attachment; filename="{obj.filename}"'
                return self._send(status, obj.body, obj.content_type, extra)
            self._send(status, json.dumps(obj, default=str).encode(), "application/json", {"Cache-Control": "no-store"})

        def _split(self) -> Tuple[str, dict]:
            raw = self.path.split("#", 1)[0]
            path, _, qs = raw.partition("?")
            return unquote(path), parse_qs(qs, max_num_fields=20)

        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                return self._reply(421, {"error": "invalid Host header"})
            path, query = self._split()
            if path.startswith("/api/") or path == "/metrics":
                return self._reply(*app.get(path, query))
            return self._static(path)

        do_HEAD = do_GET

        def do_POST(self):  # noqa: N802
            from .hub import read_body

            raw, err = read_body(self, MAX_POST_BODY)  # read first so error replies are not reset
            if not self._host_ok():
                return self._reply(421, {"error": "invalid Host header"})
            if self.headers.get(API_HEADER) != "1":
                return self._reply(403, {"error": f"missing {API_HEADER} header"})
            origin = self.headers.get("Origin")
            if origin and not allow_remote:
                host = origin.split("://", 1)[-1].rsplit(":", 1)[0]
                if not is_loopback(host):
                    return self._reply(403, {"error": "cross-origin request refused"})
            if err:
                return self._reply(*err)
            body = {}
            if raw:
                if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                    return self._reply(415, {"error": "Content-Type must be application/json"})
                try:
                    body = json.loads(raw)
                except ValueError:
                    return self._reply(400, {"error": "invalid JSON"})
                if not isinstance(body, dict):
                    return self._reply(400, {"error": "JSON body must be an object"})
            path, _ = self._split()
            return self._reply(*app.post(path, body))

        def _static(self, path: str) -> None:
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            target = (root / rel).resolve()
            if root not in target.parents or not target.is_file():
                return self._send(404, b"not found", "text/plain")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
                ctype += "; charset=utf-8"
            extra = {"Cache-Control": "no-cache"}
            if target.suffix == ".html":
                extra.update({"Content-Security-Policy": CSP, "X-Frame-Options": "DENY"})
            self._send(200, target.read_bytes(), ctype, extra)

    return Handler


def _graceful_sigterm() -> None:
    """Service managers stop us with SIGTERM: treat it like Ctrl+C so the database is closed cleanly."""
    import signal

    def handler(signum, frame):
        raise KeyboardInterrupt

    if threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGTERM"):
        try:
            signal.signal(signal.SIGTERM, handler)
        except (ValueError, OSError):
            pass


def serve(host: str = "127.0.0.1", port: int = 8765, demo: bool = False, allow_remote: bool = False,
          collect: bool = True, interval_s: Optional[float] = None, mqtt: bool = False) -> int:
    from .collector import Collector

    if not is_loopback(host) and not allow_remote:
        print(f"Refusing to bind to {host}: the API is unauthenticated. Use --allow-remote only on a trusted network.")
        return 2
    mimetypes.add_type("application/javascript", ".js")
    cfg = config.load()
    store = None
    if cfg["storage"]["enabled"] and not demo:  # simulated data is never written to disk
        from .storage import Store

        try:
            store = Store(cfg["storage"]["path"] or None, retention_days=cfg["storage"]["retention_days"],
                          max_mb=cfg["storage"]["max_mb"])
        except Exception as exc:
            print(f"Storage disabled: cannot open the database ({exc}). History is kept in memory only.")
            store = None
    app = App(demo=demo, cfg=cfg, store=store)
    if store is not None and store.recovered:
        print(f"Storage: {store.recovered}")
    collector = None
    publisher = None
    if collect:
        collector = Collector(app.provider, app.history, interval_s=interval_s or cfg["collector"]["interval_s"],
                              latency_every=cfg["collector"]["latency_every"], demo=demo,
                              gap_factor=cfg["collector"]["gap_factor"],
                              battery_factor=cfg["collector"].get("battery_factor", 1.0))
        app.collector = collector
        app.engine.th["interval_s"] = collector.interval_s
        collector.listeners.append(app.engine.on_sample)
        collector.gap_listeners.append(app.engine.on_gap)
        last = app.history.window(None)
        if last and time.time() - last[-1].ts > collector.interval_s * collector.gap_factor:
            collector.note_gap(last[-1].ts, time.time(), "the monitor was not running")
        if mqtt:
            from .mqtt import MqttPublisher

            try:
                publisher = MqttPublisher(cfg["mqtt"])
                publisher.start()
                collector.listeners.append(publisher.publish)
                print(f"MQTT: publishing to {cfg['mqtt']['host']} as {publisher.prefix}/{publisher.node}")
            except Exception as exc:
                print(f"MQTT disabled: {exc}")
                publisher = None
        collector.start()
    if not demo:
        app.speedtest_scheduler.start()
    httpd = ThreadingHTTPServer((host, port), make_handler(app, allow_remote))
    httpd.daemon_threads = True
    shown = f"[{host}]" if ":" in host else host
    print(f"Internet Monitor {__version__} — dashboard and API on http://{shown}:{port}/")
    print("Mode: SIMULATED demo data" if demo else f"Mode: live ({app.provider.name})")
    if not (STATIC_ROOT / "index.html").is_file():
        print(f"Warning: dashboard files not found at {STATIC_ROOT}; only the API is available. "
              "Reinstall with `pip install .` from the project folder.")
    if collector:
        where = f"saved to {store.path}" if store is not None else "kept in memory only (lost on exit)"
        print(f"History: sampling every {collector.interval_s:g} s, {where}")
    print("Press Ctrl+C to stop.")
    _graceful_sigterm()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        app.speedtest_scheduler.stop()
        if collector:
            collector.stop()
        if publisher:
            publisher.stop()
        httpd.server_close()
        if store is not None:
            store.close()
    return 0
