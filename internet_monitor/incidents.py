"""Network Black Box: turn samples into incidents with evidence and hypotheses.

Detection is deterministic. Each detector has an *open* condition (N
consecutive bad samples) and a *close* condition (M consecutive good samples),
so a problem produces one incident however long it lasts, and a one-sample
blip produces none.

Lifecycle::

    detected → ongoing → recovered → resolved
                  ↑           │ (relapse within resolve_after_s)
                  └───────────┘
    any open state → unknown   (monitoring stopped: sleep, shutdown)

Root cause is never a single verdict. Each incident carries hypotheses, each
with supporting and contradicting evidence and a confidence derived from
explicit rules (see ``_hypotheses``). Observed facts (``observations``) are
kept separate from suspected causes.

Lower-layer problems suppress higher-layer ones: while Wi-Fi is disconnected
no "internet outage" is opened, and while the router is unreachable no DNS or
latency incident is opened.
"""

from __future__ import annotations

import platform
import statistics
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

from . import __version__
from .history import BUSY_BPS, Sample

SCHEMA_VERSION = "1.0"

# kind: (title, severity, layer, needs_probe)
KINDS: Dict[str, tuple] = {
    "wifi_disconnect": ("Wi-Fi disconnected", "critical", "link", False),
    "gateway_unreachable": ("Router not reachable", "critical", "gateway", True),
    "internet_outage": ("Internet unreachable beyond the router", "critical", "internet", True),
    "dns_failure": ("DNS lookups failing", "high", "dns", True),
    "high_dns_latency": ("Slow DNS lookups", "medium", "dns", True),
    "packet_loss": ("Packet loss to the router", "medium", "gateway", True),
    "high_latency": ("High internet latency", "medium", "internet", True),
    "weak_signal": ("Weak Wi-Fi signal", "low", "link", False),
    "bandwidth_saturation": ("Connection close to full", "low", "link", False),
    "captive_portal": ("Sign-in page (captive portal) blocking the internet", "high", "internet", True),
    "vpn_degradation": ("Slow connection through the VPN", "medium", "vpn", True),
}

# Higher-layer kinds suppressed while a lower-layer kind is open
SUPPRESSED_BY = {
    "wifi_disconnect": {"gateway_unreachable", "internet_outage", "dns_failure", "high_dns_latency", "packet_loss",
                        "high_latency", "weak_signal", "bandwidth_saturation"},
    "gateway_unreachable": {"internet_outage", "dns_failure", "high_dns_latency", "packet_loss", "high_latency"},
    "internet_outage": {"dns_failure", "high_dns_latency", "high_latency", "vpn_degradation"},
    # A sign-in page explains failing lookups and connections: one incident, not three.
    "captive_portal": {"internet_outage", "dns_failure", "high_dns_latency", "high_latency"},
}

OPEN_STATES = ("detected", "ongoing", "recovered")

# Kinds that suppress others are evaluated first, so both opening on the same sample still gives one incident.
_ORDER = {k: i for i, k in enumerate(("wifi_disconnect", "gateway_unreachable", "captive_portal",
                                      "internet_outage"))}


def iso(ts: Optional[float]) -> Optional[str]:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _mbit(bps: Optional[float]) -> str:
    return "—" if bps is None else f"{round(bps * 8 / 1e6, 1)} Mbit/s"


# ── per-sample conditions ─────────────────────────────────────────

def conditions(s: Sample, th: dict, wifi_seen: bool) -> Dict[str, Optional[List[str]]]:
    """For each kind: list of evidence if bad, [] if good, None if this sample cannot tell."""
    out: Dict[str, Optional[List[str]]] = {}
    wifi_iface = s.iface_type in (None, "wifi")
    if wifi_seen and wifi_iface:
        out["wifi_disconnect"] = [f"Wi-Fi not connected ({s.error or 'no association'})"] if not s.connected else []
    if s.signal_dbm is not None and s.connected:
        out["weak_signal"] = ([f"signal {s.signal_dbm} dBm (threshold {th['weak_signal_dbm']} dBm)"
                               + (" — estimated from the OS percentage" if s.signal_mode == "estimated" else "")]
                              if s.signal_dbm < th["weak_signal_dbm"] else [])
    if s.link_mbps and (s.rx_bps is not None or s.tx_bps is not None):
        cap = s.link_mbps * 1e6 / 8 * th["saturation_fraction"]
        busy = [f"{label} {_mbit(v)} on a {s.link_mbps:g} Mbit/s link"
                for label, v in (("downloading", s.rx_bps), ("uploading", s.tx_bps)) if v and v >= cap]
        out["bandwidth_saturation"] = busy
    if not s.probed:
        return out
    gw_down = s.gateway_loss_pct is not None and s.gateway_loss_pct >= 100
    net_down = s.internet_ms is None
    dns_down = s.dns_ms is None
    if s.gateway_loss_pct is not None:
        # A router that ignores ping while the internet answers is not a failure.
        out["gateway_unreachable"] = (["router did not answer any ping", "internet TCP probe failed too"]
                                      if gw_down and net_down else [])
        out["packet_loss"] = ([f"{s.gateway_loss_pct}% of pings to the router were lost"]
                              if th["packet_loss_pct"] <= s.gateway_loss_pct < 100 else [])
    out["internet_outage"] = (["TCP connection to 1.1.1.1:443 failed"]
                              + (["DNS lookup failed too"] if dns_down else [])
                              if net_down and not gw_down else [])
    if s.captive is not None:
        out["captive_portal"] = (["a plain-HTTP connectivity check was answered by another page (redirect or "
                                  "unexpected status) instead of the expected empty 204 response"]
                                 if s.captive else [])
    elif not net_down and not dns_down:
        out["captive_portal"] = []  # the internet works, so no sign-in page is in the way
    if not net_down:
        out["dns_failure"] = ["DNS lookup of www.cloudflare.com failed while TCP to 1.1.1.1 worked"] if dns_down else []
        slow = ([f"internet round trip {s.internet_ms} ms (threshold {th['high_latency_ms']} ms)"]
                if s.internet_ms > th["high_latency_ms"] else [])
        # Through a VPN the tunnel is the likeliest place for delay: report it as such, once.
        if s.iface_type == "vpn":
            out["vpn_degradation"] = [e + " through the VPN interface" for e in slow]
            out["high_latency"] = []
        else:
            out["high_latency"] = slow
            out["vpn_degradation"] = []
    if s.dns_ms is not None:
        out["high_dns_latency"] = ([f"DNS lookup took {s.dns_ms} ms (threshold {th['high_dns_ms']} ms)"]
                                   if s.dns_ms > th["high_dns_ms"] else [])
    return out


# ── hypotheses ────────────────────────────────────────────────────

def _confidence(supporting: List[str], contradicting: List[str]) -> str:
    score = len(supporting) - 2 * len(contradicting)
    return "high" if score >= 3 else "medium" if score >= 1 else "low"


def _hyp(cause: str, supporting: List[str], contradicting: List[str], next_step: str,
         remediation: Optional[str] = None, repairs: Optional[List[str]] = None) -> dict:
    return {"cause": cause, "supporting": supporting, "contradicting": contradicting,
            "confidence": _confidence(supporting, contradicting), "next_step": next_step,
            "remediation": remediation, "repair_ids": repairs or []}


def _hypotheses(inc: dict, ctx: dict) -> List[dict]:
    """Deterministic rules. ``ctx`` summarises samples during the incident and the hour before."""
    kind = inc["classification"]
    h: List[dict] = []
    weak = ctx.get("min_signal") is not None and ctx["min_signal"] < -75
    gw_ok = ctx.get("gateway_ok_samples", 0) > 0
    busy = ctx.get("busy_samples", 0) > 0
    vpn = "vpn" in ctx.get("iface_types", [])
    roams = ctx.get("roams", 0)
    if kind == "internet_outage":
        sup = ["the router answered pings during the outage"] if gw_ok else []
        sup += ["DNS failed at the same time"] if ctx.get("dns_failed") else []
        sup += [] if weak else ["Wi-Fi signal was not weak"] if ctx.get("min_signal") is not None else []
        con = ["Wi-Fi signal was weak"] if weak else []
        h.append(_hyp("Problem upstream of your router (modem, ISP line or ISP network)", sup, con,
                      "Check the modem's status lights and your ISP's status page; restart the modem if it shows "
                      "no internet.", "If outages repeat, send the incident report to your ISP."))
        h.append(_hyp("Router lost its internet (WAN) connection", sup[:1], [],
                      "Open the router's admin page and check the WAN/Internet status and its log.",
                      "Restart the router; if it recurs, check the cable between modem and router."))
        if vpn:
            h.append(_hyp("VPN tunnel dropped", ["the active interface is a VPN"], [],
                          "Disconnect the VPN and see whether the internet works without it."))
    elif kind == "gateway_unreachable":
        sup_w = ["Wi-Fi signal was weak"] if weak else []
        sup_w += [f"{roams} roaming event(s) between access points"] if roams else []
        h.append(_hyp("Wi-Fi link problem between this computer and the router", sup_w,
                      [] if sup_w else ["signal was not weak"],
                      "Move closer to the router or test with an Ethernet cable.", repairs=["adapter_restart"]))
        h.append(_hyp("Router stopped responding (crash, reboot or overload)", ["internet also failed"], [],
                      "Check whether other devices lost the network at the same time; restart the router.",
                      repairs=["dhcp_renew"]))
    elif kind == "wifi_disconnect":
        sup = ["signal was weak before the drop"] if weak else []
        sup += [f"{roams} roaming event(s)"] if roams else []
        h.append(_hyp("Poor coverage or interference", sup, [] if sup else ["signal was not weak beforehand"],
                      "Run a signal survey around the area; try the 5 GHz band or move the router."))
        h.append(_hyp("Router or Wi-Fi driver dropped the connection", [] if sup else ["signal was fine"], [],
                      "Check the router log for deauthentication; update the Wi-Fi driver.",
                      repairs=["adapter_restart"]))
    elif kind in ("dns_failure", "high_dns_latency"):
        h.append(_hyp("The DNS server in use is failing or slow",
                      ["TCP to an IP address worked while name lookups failed or were slow"], [],
                      "Compare with another resolver: `nslookup www.cloudflare.com 1.1.1.1`.",
                      "Flush the DNS cache; if it persists, use a different DNS server.", repairs=["dns_flush"]))
        h.append(_hyp("Local DNS cache or router DNS proxy problem", [], [],
                      "Flush the DNS cache and restart the router if it acts as your DNS server.",
                      repairs=["dns_flush"]))
    elif kind == "high_latency":
        gw_high = ctx.get("gateway_p50") is not None and ctx["gateway_p50"] > 30
        if busy:
            h.append(_hyp("This computer's own traffic is filling the connection (bufferbloat)",
                          [f"heavy traffic in {ctx['busy_samples']} sample(s)"], [],
                          "Pause large downloads/uploads or cloud backups and watch Live Speed.",
                          "Enable SQM/QoS on the router if it supports it."))
        if gw_high:
            h.append(_hyp("Delay inside your home network", [f"router latency median {ctx['gateway_p50']} ms"], [],
                          "Test with an Ethernet cable; check for other devices using the network heavily."))
        sup = ["router latency stayed low"] if ctx.get("gateway_p50") is not None and not gw_high else []
        sup += ["started at a typical evening peak hour"] if ctx.get("peak_hour") else []
        con = (["this computer was busy at the same time"] if busy else []) + (["router latency was high"]
                                                                               if gw_high else [])
        h.append(_hyp("Congestion at the ISP or on the path to the internet (suspected)", sup, con,
                      "Compare at different times of day; if it repeats at peak hours, report it with the incident "
                      "file."))
        if vpn:
            h.append(_hyp("VPN path adds latency", ["the active interface is a VPN"], [],
                          "Compare latency with the VPN disconnected or choose a nearer VPN server."))
    elif kind == "packet_loss":
        h.append(_hyp("Wi-Fi interference or weak signal", ["Wi-Fi signal was weak"] if weak else [],
                      [] if weak else ["signal was not weak"],
                      "Check the channel recommendation on the Network Scanner page."))
        h.append(_hyp("Router overloaded", ["this computer was busy"] if busy else [], [],
                      "Restart the router; check whether other devices are uploading heavily."))
    elif kind == "weak_signal":
        h.append(_hyp("Distance or obstacles between this computer and the access point", [], [],
                      "Move closer or add an access point/mesh node; prefer 5 GHz near the router."))
    elif kind == "captive_portal":
        h.append(_hyp("The network requires signing in or accepting terms (hotel, airport, guest Wi-Fi)",
                      ["the connectivity check was redirected or answered by another page"], [],
                      "Open any http:// website in a browser; the sign-in page should appear. Complete it.",
                      "If the page does not appear, disconnect and reconnect to the network."))
        h.append(_hyp("A filter or proxy on the network is intercepting web traffic", [], [],
                      "Ask the network's administrator whether web filtering is in place."))
    elif kind == "vpn_degradation":
        sup = ["the active interface is a VPN"]
        sup += ["router latency stayed low"] if ctx.get("gateway_p50") is not None and ctx["gateway_p50"] <= 30 else []
        con = ["this computer was busy at the same time"] if busy else []
        h.append(_hyp("The VPN server or the path to it is slow or overloaded", sup, con,
                      "Connect to a nearer VPN server, or compare with the VPN disconnected."))
        if busy:
            h.append(_hyp("This computer's own traffic is filling the tunnel",
                          [f"heavy traffic in {ctx['busy_samples']} sample(s)"], [],
                          "Pause large transfers and watch Live Speed."))
    elif kind == "bandwidth_saturation":
        h.append(_hyp("Large transfers on this computer", ["throughput close to the adapter's link speed"], [],
                      "See which apps use the most data on Apps & Traffic."))
    return sorted(h, key=lambda x: {"high": 0, "medium": 1, "low": 2}[x["confidence"]])


# ── the engine ────────────────────────────────────────────────────

class IncidentEngine:
    """Feed it samples (``on_sample``) and gaps (``on_gap``); it keeps incidents in memory and in the store."""

    def __init__(self, thresholds: Optional[dict] = None, store=None, history=None, alerts=None,
                 clock: Callable[[], float] = time.time) -> None:
        from .config import DEFAULTS

        self.th = dict(DEFAULTS["incidents"], **(thresholds or {}))
        self.store = store
        self.history = history
        self.alerts = alerts
        self.clock = clock
        self._lock = threading.Lock()
        self._bad: Dict[str, int] = {}
        self._good: Dict[str, int] = {}
        self._first_bad: Dict[str, float] = {}
        self._open: Dict[str, dict] = {}       # kind → incident (detected/ongoing/recovered)
        self._recent: List[dict] = []          # closed incidents kept in memory when there is no store
        self._wifi_seen = False

    # ── input ──────────────────────────────────────────────────
    def on_sample(self, s: Sample) -> List[dict]:
        """Returns incidents whose state changed with this sample."""
        if s.mode == "simulated":
            return []  # never create incidents from simulated data
        changed: List[dict] = []
        with self._lock:
            if s.connected and s.iface_type in (None, "wifi"):
                self._wifi_seen = True
            elif s.iface_type and s.iface_type not in ("wifi",) and not s.connected:
                self._wifi_seen = False  # wired/VPN primary: Wi-Fi being off is not a problem
            cond = conditions(s, self.th, self._wifi_seen)
            blocked = set()
            for k, inc in self._open.items():
                if inc["state"] != "recovered":
                    blocked |= SUPPRESSED_BY.get(k, set())
            for kind in sorted(cond, key=lambda k: _ORDER.get(k, len(_ORDER))):
                ev = cond[kind]
                if ev is None:
                    continue
                if ev:
                    self._good[kind] = 0
                    self._bad[kind] = self._bad.get(kind, 0) + 1
                    self._first_bad.setdefault(kind, s.ts)
                    inc = self._open.get(kind)
                    if inc is None and kind not in blocked and self._bad[kind] >= self.th["open_after"]:
                        inc = self._new(kind, self._first_bad[kind], s, ev)
                        self._open[kind] = inc
                        blocked |= SUPPRESSED_BY.get(kind, set())
                        changed.append(inc)
                    elif inc is not None:
                        if inc["state"] in ("detected", "recovered"):
                            if inc["state"] == "recovered":
                                inc["relapses"] += 1
                                inc["ended_ts"] = inc["ended_at"] = None
                            inc["state"] = "ongoing"
                            changed.append(inc)
                        self._observe(inc, s, ev)
                else:
                    self._bad[kind] = 0
                    self._first_bad.pop(kind, None)
                    self._good[kind] = self._good.get(kind, 0) + 1
                    inc = self._open.get(kind)
                    if inc is not None and inc["state"] != "recovered" and self._good[kind] >= self.th["close_after"]:
                        inc["state"] = "recovered"
                        inc["ended_ts"] = s.ts
                        inc["ended_at"] = iso(s.ts)
                        inc["recovery_evidence"].append(f"{iso(s.ts)}: {self.th['close_after']} consecutive good "
                                                        f"measurements")
                        changed.append(inc)
            for kind, inc in list(self._open.items()):
                if inc["state"] == "recovered" and s.ts - inc["ended_ts"] >= self.th["resolve_after_s"]:
                    inc["state"] = "resolved"
                    changed.append(inc)
                    self._close(kind)
                elif inc["sample_count"] % 10 == 0 and inc not in changed:
                    changed.append(inc)
            for inc in changed:
                self._finalize(inc)
        return changed

    def on_gap(self, start: float, end: float, reason: str) -> None:
        """Monitoring stopped: open incidents end as ``unknown`` at the gap start (ADR-006)."""
        with self._lock:
            for kind, inc in list(self._open.items()):
                if inc["state"] == "recovered":
                    inc["state"] = "resolved"
                else:
                    inc["state"] = "unknown"
                    inc["ended_ts"], inc["ended_at"] = start, iso(start)
                    inc["recovery_evidence"].append(f"Monitoring stopped at {iso(start)} ({reason}); "
                                                    "what happened next is not known.")
                self._finalize(inc)
                self._close(kind)
            self._bad.clear()
            self._good.clear()
            self._first_bad.clear()

    # ── internals ──────────────────────────────────────────────
    def _new(self, kind: str, started: float, s: Sample, ev: List[str]) -> dict:
        title, severity, layer, _ = KINDS[kind]
        inc = {
            "schema_version": SCHEMA_VERSION,
            "incident_id": str(uuid.uuid4()),
            "classification": kind,
            "title": title,
            "layer": layer,
            "state": "detected",
            "severity": severity,
            "confidence": None,
            "started_ts": started,
            "started_at": iso(started),
            "detected_at": iso(s.ts),
            "ended_ts": None,
            "ended_at": None,
            "duration_s": None,
            "affected_interfaces": [],
            "affected_profiles": [],
            "observations": [],
            "peak": {},
            "baseline": {},
            "hypotheses": [],
            "suspected_root_cause": None,
            "recommended_next_steps": [],
            "recovery_evidence": [],
            "monitoring_coverage": {},
            "relapses": 0,
            "sample_count": 0,
            "data_mode": s.mode,
            "source": {"software": "internet-monitor", "version": __version__, "platform": platform.system()},
        }
        self._observe(inc, s, ev)
        if self.alerts is not None:
            self.alerts.raise_alert(key=f"incident:{inc['incident_id']}", type_=f"incident_{kind}",
                                    severity="critical" if severity == "critical" else "warning",
                                    title=title, detail=f"Network Black Box opened an incident ({kind}).",
                                    evidence=[], simulated=False, now=s.ts, cooldown_s=0)
        return inc

    def _observe(self, inc: dict, s: Sample, ev: List[str]) -> None:
        inc["sample_count"] += 1
        if s.iface and not any(i["name"] == s.iface for i in inc["affected_interfaces"]):
            inc["affected_interfaces"].append({"name": s.iface, "type": s.iface_type})
        for e in ev:
            line = f"{iso(s.ts)}: {e}"
            if len(inc["observations"]) < 50 and (not inc["observations"] or
                                                  inc["observations"][-1].split(": ", 1)[-1] != e):
                inc["observations"].append(line)
        p = inc["peak"]
        for attr, worse in (("internet_ms", max), ("gateway_ms", max), ("dns_ms", max), ("gateway_loss_pct", max),
                            ("signal_dbm", min)):
            v = getattr(s, attr)
            if v is not None:
                p[attr] = v if p.get(attr) is None else worse(p[attr], v)

    def _context(self, inc: dict) -> dict:
        end = inc["ended_ts"] or self.clock()
        samples: List[Sample] = self.history.between(inc["started_ts"], end) if self.history else []
        before: List[Sample] = self.history.between(inc["started_ts"] - 3600, inc["started_ts"]) if self.history else []
        sig = [s.signal_dbm for s in samples if s.signal_dbm is not None]
        gw = [s.gateway_ms for s in samples if s.gateway_ms is not None]
        events = self.history.event_list(None) if self.history else []
        local_hour = datetime.fromtimestamp(inc["started_ts"]).hour
        ctx = {
            "min_signal": min(sig) if sig else None,
            "gateway_ok_samples": sum(1 for s in samples if s.gateway_loss_pct is not None and s.gateway_loss_pct < 100),
            "dns_failed": any(s.probed and s.dns_ms is None for s in samples),
            "busy_samples": sum(1 for s in samples if (s.rx_bps or 0) >= BUSY_BPS or (s.tx_bps or 0) >= BUSY_BPS),
            "iface_types": sorted({s.iface_type for s in samples if s.iface_type}),
            "roams": sum(1 for e in events if e.type == "roam" and inc["started_ts"] - 120 <= e.ts <= end),
            "gateway_p50": round(statistics.median(gw), 1) if gw else None,
            "peak_hour": 18 <= local_hour <= 23,
        }
        base = {}
        for attr in ("internet_ms", "gateway_ms", "dns_ms", "signal_dbm", "gateway_loss_pct"):
            vals = [getattr(s, attr) for s in before if getattr(s, attr) is not None]
            if len(vals) >= 6:
                base[attr] = {"median": round(statistics.median(vals), 1), "samples": len(vals)}
        inc["baseline"] = base
        expected = max(1, round((end - inc["started_ts"]) / max(1.0, self.th.get("interval_s", 10))))
        inc["monitoring_coverage"] = {"samples": len(samples), "window_s": round(end - inc["started_ts"], 1),
                                      "expected_samples_approx": expected,
                                      "gaps": [g for g in (self.history.gaps(inc["started_ts"], end)
                                                           if self.history else [])]}
        return ctx

    def _finalize(self, inc: dict) -> None:
        end = inc["ended_ts"] or self.clock()
        inc["duration_s"] = round(end - inc["started_ts"], 1)
        try:
            ctx = self._context(inc)
        except Exception:  # evidence gathering must never break detection
            ctx = {}
        inc["hypotheses"] = _hypotheses(inc, ctx)
        top = inc["hypotheses"][0] if inc["hypotheses"] else None
        inc["suspected_root_cause"] = top["cause"] if top else None
        inc["confidence"] = top["confidence"] if top else "low"
        inc["recommended_next_steps"] = [x["next_step"] for x in inc["hypotheses"]][:3]
        if self.store is not None:
            self.store.put_incident(inc)

    def _close(self, kind: str) -> None:
        inc = self._open.pop(kind)
        self._recent.append(inc)
        del self._recent[:-200]

    # ── queries ────────────────────────────────────────────────
    def active(self) -> List[dict]:
        with self._lock:
            return [dict(i) for i in self._open.values()]

    def list(self, since: float = 0, limit: int = 200, kind: Optional[str] = None) -> List[dict]:
        if self.store is not None:
            self.store.flush()
            items = self.store.incidents(since, limit, kind)
        else:
            with self._lock:
                items = [i for i in self._recent + list(self._open.values())
                         if i["started_ts"] >= since and (kind is None or i["classification"] == kind)]
            items = sorted(items, key=lambda i: i["started_ts"], reverse=True)[:limit]
        live = {i["incident_id"]: i for i in self.active()}
        return [live.get(i["incident_id"], i) for i in items]

    def get(self, incident_id: str) -> Optional[dict]:
        for i in self.active():
            if i["incident_id"] == incident_id:
                return i
        if self.store is not None:
            self.store.flush()
            return self.store.incident(incident_id)
        with self._lock:
            return next((dict(i) for i in self._recent if i["incident_id"] == incident_id), None)


def timeline(inc: dict, history, pre_s: float, post_s: float, now: Optional[float] = None) -> dict:
    """Synchronized measurements around an incident for replay."""
    now = now or time.time()
    start = inc["started_ts"] - pre_s
    end = min(now, (inc["ended_ts"] or now) + post_s)
    samples = history.between(start, end)
    events = [e.to_dict() for e in history.event_list(None) if start <= e.ts <= end]
    if getattr(history, "store", None) is not None:
        events = [dict(e, timestamp=iso(e["ts"])) for e in history.store.events(start, end)]
    return {"incident_id": inc["incident_id"], "from_ts": start, "to_ts": end, "from": iso(start), "to": iso(end),
            "incident_start_ts": inc["started_ts"], "incident_end_ts": inc["ended_ts"],
            "samples": [s.to_dict() for s in samples], "events": events,
            "gaps": history.gaps(start, end)}
