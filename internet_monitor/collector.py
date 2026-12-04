"""Background sampling loop used by ``serve`` and ``agent``.

Each cycle reads the Wi-Fi link (cheap OS call). Every ``latency_every``
cycles it also measures router ping (3 probes), one TCP handshake to
1.1.1.1:443 and one DNS lookup — a few hundred bytes of traffic. When the
TCP probe or DNS fails, one plain-HTTP request to a connectivity-check URL
tells a captive portal (hotel or airport sign-in page) from a real outage.
A change of default gateway is recorded as a ``routing_change`` event. In demo
mode no network probes run and every sample is marked simulated.

On battery power the interval is multiplied by ``battery_factor`` (1 = off),
and the gap threshold follows the interval actually in use.

A pause longer than ``gap_factor`` × the interval (system sleep, a stopped
process) is recorded as a *monitoring gap*. Gaps are coverage holes, never
outages. With a store attached, maintenance (roll-ups, retention, size cap)
runs every ``maintain_every_s`` seconds.
"""

from __future__ import annotations

import threading
import time
from typing import Callable, List, Optional

from . import netinfo, probes
from .history import History, Sample
from .models import SIMULATED
from .traffic import InterfaceSampler


# Plain HTTP on purpose: captive portals intercept HTTP; over HTTPS they only cause a TLS error.
CAPTIVE_CHECK_URL = "http://cp.cloudflare.com/generate_204"


def _on_battery() -> bool:
    """True only when the OS reports running on battery. Unknown (desktop, no sensor) counts as mains."""
    try:
        import psutil

        b = psutil.sensors_battery()
    except Exception:
        return False
    return bool(b is not None and b.power_plugged is False)


class Collector:
    def __init__(self, provider, history: History, interval_s: float = 10, latency_every: int = 3,
                 demo: bool = False, route_fn=netinfo.default_route, ping_fn=probes.ping,
                 tcp_fn=probes.tcp_latency, dns_fn=probes.resolve, traffic: Optional[InterfaceSampler] = None,
                 gap_factor: float = 3.0, maintain_every_s: float = 600, clock: Callable[[], float] = time.time,
                 http_fn=probes.https_check, battery_factor: float = 1.0, battery_fn=None) -> None:
        self.provider = provider
        self.history = history
        self.interval_s = max(2.0, float(interval_s))
        self.latency_every = max(1, int(latency_every))
        self.demo = demo
        self._route, self._ping, self._tcp, self._dns, self._http = route_fn, ping_fn, tcp_fn, dns_fn, http_fn
        self.battery_factor = max(1.0, float(battery_factor or 1.0))
        self._battery = battery_fn if battery_fn is not None else _on_battery
        self._last_gw: Optional[str] = None
        self.traffic = traffic if traffic is not None else (InterfaceSampler() if not demo else None)
        if self.traffic is not None:
            self.traffic.sample()  # baseline reading so the first cycle has a rate
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._cycle = 0
        self.listeners: List[Callable[[Sample], None]] = []
        self.gap_listeners: List[Callable[[float, float, str], None]] = []
        self.last_error: Optional[str] = None
        self.gap_factor = max(1.5, float(gap_factor))
        self.maintain_every_s = maintain_every_s
        self.clock = clock
        self._last_tick: Optional[float] = None
        self._last_maintain = clock()
        self.gaps_recorded = 0

    def measure(self) -> Sample:
        res = self.provider.connected_interface()
        now = self.clock()
        if res.ok:
            i = res.data
            s = Sample(ts=now, mode=res.mode, connected=True, ssid=i.ssid, bssid=i.bssid,
                       signal_dbm=i.signal_dbm.value if i.signal_dbm else None,
                       signal_mode=i.signal_dbm.mode if i.signal_dbm else None,
                       channel=i.channel, band=i.band)
        else:
            s = Sample(ts=now, mode=res.mode, connected=False, error=res.error)

        if self.traffic is not None:
            t = self.traffic.sample()
            if t.get("mode") == "live":
                s.iface, s.iface_type = t.get("primary"), t.get("primary_type")
                s.rx_bps, s.tx_bps = t.get("rx_bps"), t.get("tx_bps")
                primary = next((i for i in t.get("interfaces") or [] if i.get("primary")), None)
                s.link_mbps = (primary or {}).get("link_speed_mbps")

        if not self.demo and self._cycle % self.latency_every == 0:
            s.probed = True
            route = self._route()
            gw = (route.data or {}).get("gateway") if route.ok else None
            if gw:
                p = self._ping(gw, count=3, timeout_s=1.0)
                if p.sent:
                    s.gateway_ms, s.gateway_loss_pct = p.median_ms, p.loss_pct
            t = self._tcp("1.1.1.1", 443, count=1, timeout_s=2.0)
            s.internet_ms = t.median_ms
            d = self._dns("www.cloudflare.com", timeout_s=3.0)
            s.dns_ms = d.get("ms") if d.get("ok") else None
            if s.internet_ms is None or s.dns_ms is None:
                s.captive = self._captive_check()
            if gw and self._last_gw and gw != self._last_gw:
                self.history.add_route_change(now, self._last_gw, gw, s.iface)
            if gw:
                self._last_gw = gw
        self._cycle += 1
        return s

    def _captive_check(self) -> Optional[bool]:
        """True if a sign-in page answered instead of the check URL, False if the URL answered normally,
        None if nothing answered (then this sample cannot tell)."""
        r = self._http(CAPTIVE_CHECK_URL, expect_status=204, timeout_s=3.0)
        if r.get("captive_portal_suspected"):
            return True
        return False if r.get("status") == 204 else None

    def effective_interval(self) -> float:
        if self.battery_factor > 1 and not self.demo:
            try:
                if self._battery():
                    return self.interval_s * self.battery_factor
            except Exception:
                pass
        return self.interval_s

    def note_gap(self, start: float, end: float, reason: str) -> None:
        self.history.add_gap(start, end, reason)
        self.gaps_recorded += 1
        for fn in list(self.gap_listeners):
            try:
                fn(start, end, reason)
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"

    def tick(self) -> Sample:
        now = self.clock()
        self._interval_now = self.effective_interval()
        if self._last_tick is not None and now - self._last_tick > self._interval_now * self.gap_factor:
            self.note_gap(self._last_tick, now, "system sleep, suspended process or the monitor was paused")
        self._last_tick = now
        s = self.measure()
        self.history.add(s)
        for fn in list(self.listeners):
            try:
                fn(s)
            except Exception as exc:  # an integration failing must not stop collection
                self.last_error = f"{type(exc).__name__}: {exc}"
        return s

    def _loop(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self.tick()
                self.last_error = None
                store = getattr(self.history, "store", None)
                if store is not None and self.clock() - self._last_maintain >= self.maintain_every_s:
                    self._last_maintain = self.clock()
                    store.maintain()
            except Exception as exc:  # keep collecting; surface the error in /api/v1/history/stats
                self.last_error = f"{type(exc).__name__}: {exc}"
            self._stop.wait(max(0.5, getattr(self, "_interval_now", self.interval_s) - (time.monotonic() - started)))

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="internet-monitor-collector", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def status(self) -> dict:
        return {"running": self.running, "interval_s": self.interval_s, "latency_every": self.latency_every,
                "mode": SIMULATED if self.demo else "live", "last_error": self.last_error,
                "gap_threshold_s": round(getattr(self, "_interval_now", self.interval_s) * self.gap_factor, 1),
                "gaps_recorded": self.gaps_recorded, "battery_factor": self.battery_factor,
                "interval_now_s": round(getattr(self, "_interval_now", self.interval_s), 1)}
