"""Verified repairs: a fixed catalog of safe fixes, applied only with consent and then checked.

Workflow (ADR-008)::

    prepare  → checks the platform and preconditions, measures a baseline, explains
               the impact, returns a single-use token valid for 5 minutes
    execute  → needs that token and confirm=true; runs the fixed command (no shell,
               no user-supplied arguments), waits for the network to settle,
               measures again and compares with the baseline
    verify   → measures again later and records the outcome
    rollback → only for repairs that can be undone (the app's own settings)

*Guided* repairs (router restart, DNS server change, …) are never executed by
the app: it shows the steps, and ``verify`` measures whether they helped.
Repairs that need administrator rights say so and are offered as guided steps
rather than run with elevation. Every attempt is recorded.
"""

from __future__ import annotations

import copy
import hmac
import platform
import re
import secrets
import statistics
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from . import config, probes
from .models import utc_now
from .runner import run as run_command

TOKEN_TTL_S = 300
_IFACE = re.compile(r"^[A-Za-z0-9 ._()\-]{1,64}$")


@dataclass
class Repair:
    id: str
    title: str
    description: str
    impact: str
    disruption: str                      # none | brief | moderate
    addresses: List[str]                 # incident classifications it may help
    commands: Dict[str, List[str]] = field(default_factory=dict)   # OS → argv (fixed); "{iface}" allowed
    needs_admin: Dict[str, bool] = field(default_factory=dict)
    guided: Dict[str, List[str]] = field(default_factory=dict)     # OS ("*" = any) → manual steps
    settle_s: float = 3.0
    rollback: Optional[str] = None       # how to undo; "auto" when the app can undo it
    precondition: Optional[Callable[[dict], Optional[str]]] = None  # returns a reason it cannot run
    internal: bool = False               # changes only this app's own files (no OS command)

    def plan(self, system: str) -> dict:
        argv = self.commands.get(system)
        admin = self.needs_admin.get(system, False)
        steps = self.guided.get(system) or self.guided.get("*") or []
        mode = "automatic" if (argv and not admin) or self.internal else "guided" if steps else "unsupported"
        return {"mode": mode, "command": argv if mode == "automatic" else None, "needs_admin": admin,
                "steps": steps if mode == "guided" else [], "platform": system}

    def summary(self, system: str) -> dict:
        p = self.plan(system)
        return {"id": self.id, "title": self.title, "description": self.description, "impact": self.impact,
                "disruption": self.disruption, "addresses": self.addresses, "rollback": self.rollback,
                "supported_platforms": sorted(set(self.commands) | {k for k in self.guided if k != "*"}
                                              | ({"Windows", "Linux", "Darwin"} if "*" in self.guided
                                                 or self.internal else set())),
                **p}


def _which(name: str) -> Optional[str]:
    from .runner import which
    return None if which(name) else f"'{name}' is not installed on this system"


def _need_iface(ctx: dict) -> Optional[str]:
    iface = ctx.get("iface")
    if not iface or not _IFACE.match(iface):
        return "the active network interface is not known"
    return None


CATALOG: Dict[str, Repair] = {r.id: r for r in [
    Repair("dns_flush", "Clear the DNS cache",
           "Forgets cached name lookups so the next lookups ask the DNS server again.",
           "Harmless. The next page you open may load a fraction of a second slower.", "none",
           ["dns_failure", "high_dns_latency"],
           commands={"Windows": ["ipconfig", "/flushdns"], "Linux": ["resolvectl", "flush-caches"],
                     "Darwin": ["dscacheutil", "-flushcache"]},
           needs_admin={"Darwin": True},
           guided={"Darwin": ["Open Terminal and run: sudo dscacheutil -flushcache; sudo killall -HUP mDNSResponder",
                              "Enter your password when asked."]},
           precondition=lambda ctx: _which("resolvectl") if ctx.get("system") == "Linux" else None),
    Repair("dhcp_renew", "Renew the network address (DHCP)",
           "Asks the router for a fresh address lease. Fixes stale leases after the router restarted.",
           "The connection drops for a few seconds; calls and downloads in progress may be interrupted.", "brief",
           ["gateway_unreachable", "internet_outage"],
           commands={"Windows": ["ipconfig", "/renew"], "Linux": ["nmcli", "device", "reapply", "{iface}"]},
           guided={"Darwin": ["Open System Settings → Network → your connection → Details → TCP/IP.",
                              "Click 'Renew DHCP Lease'."]},
           settle_s=10.0,
           precondition=lambda ctx: (_which("nmcli") or _need_iface(ctx)) if ctx.get("system") == "Linux" else None),
    Repair("adapter_restart", "Restart the network adapter",
           "Turns the network connection off and on again.",
           "The connection drops for 5–20 seconds.", "moderate",
           ["wifi_disconnect", "gateway_unreachable", "packet_loss"],
           commands={"Linux": ["nmcli", "device", "connect", "{iface}"]},
           guided={"Windows": ["Open Settings → Network & internet → Advanced network settings.",
                               "Next to your adapter choose 'Disable', wait 5 seconds, then 'Enable'.",
                               "(Doing this from the app would need administrator rights, so it is not automated.)"],
                   "Darwin": ["Click the Wi-Fi icon in the menu bar, turn Wi-Fi off, wait 5 seconds, turn it on."]},
           settle_s=15.0,
           precondition=lambda ctx: (_which("nmcli") or _need_iface(ctx)) if ctx.get("system") == "Linux" else None),
    Repair("reset_detection_settings", "Reset alert and incident thresholds",
           "Restores Internet Monitor's own alert and incident thresholds to the defaults.",
           "Only changes this app's settings file. Can be undone.", "none", [],
           rollback="auto", settle_s=0.0, internal=True),
    Repair("dns_server_change", "Use a different DNS server",
           "Switch to a public resolver such as Cloudflare (1.1.1.1) or Quad9 (9.9.9.9) when your ISP's DNS is "
           "failing or slow.", "Changes which company answers your name lookups. Needs administrator rights.",
           "none", ["dns_failure", "high_dns_latency"],
           guided={"Windows": ["Settings → Network & internet → your connection → Hardware properties.",
                               "DNS server assignment → Edit → Manual → IPv4 on → Preferred 1.1.1.1, Alternate 9.9.9.9.",
                               "To undo: set DNS server assignment back to Automatic (DHCP)."],
                   "Darwin": ["System Settings → Network → your connection → Details → DNS.",
                              "Add 1.1.1.1 and 9.9.9.9; remove them later to undo."],
                   "Linux": ["NetworkManager: nm-connection-editor → your connection → IPv4 → DNS servers 1.1.1.1, 9.9.9.9.",
                             "To undo, clear the field."]},
           rollback="manual: restore automatic DNS (steps shown)"),
    Repair("router_restart", "Restart the router and modem",
           "Power-cycles the equipment between you and the ISP.",
           "Everyone on the network loses the internet for 1–3 minutes.", "moderate",
           ["internet_outage", "gateway_unreachable", "high_latency", "packet_loss"],
           guided={"*": ["Unplug the modem and router power.", "Wait 30 seconds.",
                         "Plug in the modem first; wait until its internet light is steady.",
                         "Plug in the router and wait two minutes.",
                         "Then press 'Verify' here to measure whether it helped."]}),
    Repair("remove_upnp_forward", "Remove an unwanted UPnP port forward",
           "Closes a port forward that a program opened on the router through UPnP.",
           "The program that opened it can no longer accept connections from the internet.", "none", [],
           guided={"*": ["Open Security Center and run the check.",
                         "Choose 'Remove this port forward' next to the forward you do not recognise.",
                         "The removal is recorded with the security check."]}),
]}


# ── measurements for verification ──────────────────────────────────

def quick_measure(route_fn=None, ping=probes.ping, tcp=probes.tcp_latency, resolve=probes.resolve) -> dict:
    """About 3 seconds of light probing (a few KB): router, internet TCP, DNS."""
    from . import netinfo

    route = (route_fn or netinfo.default_route)()
    gw = (route.data or {}).get("gateway") if route.ok else None
    out: dict = {"timestamp": utc_now(), "gateway": None, "internet": None, "dns": None}
    if gw:
        p = ping(gw, count=4, timeout_s=1.0)
        out["gateway"] = {"loss_pct": p.loss_pct, "median_ms": p.median_ms}
    t = tcp("1.1.1.1", 443, count=5, timeout_s=2.0)
    out["internet"] = {"loss_pct": round(100 * (t.sent - t.received) / t.sent) if t.sent else None,
                       "median_ms": t.median_ms}
    names = ("www.cloudflare.com", "www.google.com", "www.microsoft.com")
    results = [resolve(n, timeout_s=3.0) for n in names]
    ok = [r["ms"] for r in results if r.get("ok") and r.get("ms") is not None]
    out["dns"] = {"ok": len(ok), "of": len(names), "median_ms": round(statistics.median(ok), 1) if ok else None}
    return out


def compare(before: dict, after: dict) -> dict:
    """Rule-based comparison. Improvement must be clear (≥20 % and ≥10 ms, or more lookups/probes succeeding)."""
    better: List[str] = []
    worse: List[str] = []

    def lat(label, b, a):
        if b is None or a is None:
            return
        if b - a >= max(10, 0.2 * b):
            better.append(f"{label} latency {b} → {a} ms")
        elif a - b >= max(10, 0.2 * b):
            worse.append(f"{label} latency {b} → {a} ms")

    def loss(label, b, a):
        if b is None or a is None:
            return
        if a < b:
            better.append(f"{label} loss {b}% → {a}%")
        elif a > b:
            worse.append(f"{label} loss {b}% → {a}%")

    for key, label in (("gateway", "router"), ("internet", "internet")):
        b, a = before.get(key) or {}, after.get(key) or {}
        loss(label, b.get("loss_pct"), a.get("loss_pct"))
        lat(label, b.get("median_ms"), a.get("median_ms"))
    bd, ad = before.get("dns") or {}, after.get("dns") or {}
    if bd.get("ok") is not None and ad.get("ok") is not None:
        if ad["ok"] > bd["ok"]:
            better.append(f"DNS lookups succeeding {bd['ok']}/{bd['of']} → {ad['ok']}/{ad['of']}")
        elif ad["ok"] < bd["ok"]:
            worse.append(f"DNS lookups succeeding {bd['ok']}/{bd['of']} → {ad['ok']}/{ad['of']}")
    lat("DNS", bd.get("median_ms"), ad.get("median_ms"))
    outcome = "worse" if worse and not better else "improved" if better and not worse else \
        "mixed" if better and worse else "no_change"
    return {"outcome": outcome, "better": better, "worse": worse,
            "note": "Measured a few seconds apart; one comparison is evidence, not proof."}


# ── the workflow ──────────────────────────────────────────────────

class RepairError(ValueError):
    pass


class RepairManager:
    def __init__(self, store=None, measure: Callable[[], dict] = quick_measure, runner=run_command,
                 system: Optional[str] = None, context_fn: Optional[Callable[[], dict]] = None,
                 sleep=time.sleep, clock=time.time) -> None:
        self.store = store
        self.measure = measure
        self.runner = runner
        self.system = system or platform.system()
        self.context_fn = context_fn or (lambda: {})
        self.sleep = sleep
        self.clock = clock
        self._attempts: Dict[str, dict] = {}
        self._tokens: Dict[str, tuple] = {}   # attempt id → (token, expiry)
        self._lock = threading.Lock()

    def catalog(self, classification: Optional[str] = None) -> List[dict]:
        ctx = dict(self.context_fn(), system=self.system)
        out = []
        for r in CATALOG.values():
            if classification and classification not in r.addresses:
                continue
            s = r.summary(self.system)
            reason = r.precondition(ctx) if r.precondition and s["mode"] == "automatic" else None
            if reason:
                s["mode"], s["blocked_reason"] = "unavailable", reason
            out.append(s)
        return out

    def _save(self, rec: dict) -> None:
        self._attempts[rec["attempt_id"]] = rec
        if self.store is not None:
            self.store.put_repair(rec)

    def _get(self, attempt_id: str) -> dict:
        rec = self._attempts.get(attempt_id)
        if rec is None and self.store is not None:
            self.store.flush()
            rec = next((r for r in self.store.repairs(500) if r["attempt_id"] == attempt_id), None)
        if rec is None:
            raise KeyError(attempt_id)
        return rec

    def prepare(self, repair_id: str, incident_id: Optional[str] = None) -> dict:
        r = CATALOG.get(repair_id)
        if r is None:
            raise RepairError(f"unknown repair '{repair_id}'")
        plan = r.plan(self.system)
        if plan["mode"] == "unsupported":
            raise RepairError(f"'{repair_id}' is not supported on {self.system}")
        ctx = dict(self.context_fn(), system=self.system)
        if plan["mode"] == "automatic" and r.precondition:
            reason = r.precondition(ctx)
            if reason:
                raise RepairError(f"cannot run '{repair_id}': {reason}")
        if plan["command"]:
            plan["command"] = [a.replace("{iface}", ctx.get("iface") or "") for a in plan["command"]]
        rec = {"attempt_id": str(uuid.uuid4()), "repair_id": repair_id, "title": r.title, "incident_id": incident_id,
               "created_ts": self.clock(), "created_at": utc_now(), "status": "prepared", "plan": plan,
               "impact": r.impact, "disruption": r.disruption, "rollback": r.rollback,
               "baseline": self.measure() if repair_id != "reset_detection_settings" else None,
               "result": None, "verification": [], "platform": self.system}
        with self._lock:
            self._save(rec)
            token = secrets.token_urlsafe(24)
            if plan["mode"] == "automatic":
                self._tokens[rec["attempt_id"]] = (token, self.clock() + TOKEN_TTL_S)
        out = dict(rec)
        if plan["mode"] == "automatic":
            out["confirm_token"] = token
            out["token_expires_in_s"] = TOKEN_TTL_S
        return out

    def record_external(self, repair_id: str, ok: bool, result: dict, outcome: str, detail: str) -> dict:
        """Record a repair applied by another part of the app (e.g. removing a UPnP forward from Security
        Center, which has its own confirmation) so that it appears in the repair history."""
        r = CATALOG[repair_id]
        rec = {"attempt_id": str(uuid.uuid4()), "repair_id": repair_id, "title": r.title, "incident_id": None,
               "created_ts": self.clock(), "created_at": utc_now(), "executed_at": utc_now(),
               "status": "verified" if ok and outcome == "improved" else "applied" if ok else "failed",
               "plan": {"mode": "external", "detail": detail}, "impact": r.impact,
               "disruption": r.disruption, "rollback": r.rollback, "baseline": None, "result": result,
               "verification": [], "outcome": outcome, "platform": self.system}
        with self._lock:
            self._save(rec)
        return rec

    def execute(self, attempt_id: str, token: str, confirm: bool) -> dict:
        if confirm is not True:
            raise RepairError("set confirm to true to apply the repair")
        with self._lock:
            entry = self._tokens.pop(attempt_id, None)  # single use, even when the check below fails
        if entry is None or not isinstance(token, str) or not hmac.compare_digest(entry[0], token):
            raise PermissionError("invalid or already used confirmation token; prepare the repair again")
        if self.clock() > entry[1]:
            raise PermissionError("the confirmation token expired; prepare the repair again")
        rec = self._get(attempt_id)
        if rec["status"] != "prepared":
            raise RepairError(f"attempt is already {rec['status']}")
        r = CATALOG[rec["repair_id"]]
        rec["executed_at"] = utc_now()
        if r.id == "reset_detection_settings":
            rec["result"] = self._reset_settings(rec)
        else:
            res = self.runner(list(rec["plan"]["command"]), timeout=60)
            rec["result"] = {"ok": res.ok, "returncode": res.returncode, "error": res.error,
                             "output": (res.stdout or res.stderr or "")[-2000:]}
        rec["status"] = "applied" if rec["result"]["ok"] else "failed"
        self._save(rec)
        if rec["status"] == "applied" and rec["baseline"] is not None:
            self.sleep(r.settle_s)
            self.verify(attempt_id)
        return self._get(attempt_id)

    def verify(self, attempt_id: str) -> dict:
        rec = self._get(attempt_id)
        if rec["status"] not in ("applied", "prepared", "verified") or rec["baseline"] is None:
            raise RepairError("nothing to verify for this attempt")
        after = self.measure()
        cmp = compare(rec["baseline"], after)
        rec["verification"].append({"at": utc_now(), "measurement": after, **cmp,
                                    "manual": rec["plan"]["mode"] == "guided"})
        rec["outcome"] = cmp["outcome"]
        rec["status"] = "verified"
        self._save(rec)
        return rec

    def rollback(self, attempt_id: str) -> dict:
        rec = self._get(attempt_id)
        if CATALOG[rec["repair_id"]].rollback != "auto" or rec["status"] not in ("applied", "verified"):
            raise RepairError("this repair cannot be undone automatically")
        prev = (rec.get("result") or {}).get("previous")
        cfg = config.read_json("config.json", {})
        cfg = cfg if isinstance(cfg, dict) else {}
        for k, v in (prev or {}).items():
            if v is None:
                cfg.pop(k, None)
            else:
                cfg[k] = v
        config.write_json("config.json", cfg)
        rec["status"] = "rolled_back"
        rec["rolled_back_at"] = utc_now()
        self._save(rec)
        return rec

    def _reset_settings(self, rec: dict) -> dict:
        cfg = config.read_json("config.json", {})
        cfg = cfg if isinstance(cfg, dict) else {}
        previous = {k: copy.deepcopy(cfg.get(k)) for k in ("thresholds", "incidents")}
        for k in previous:
            cfg.pop(k, None)
        config.write_json("config.json", cfg)
        return {"ok": True, "previous": previous, "output": "thresholds reset to defaults (restart serve to apply)"}

    def history(self, limit: int = 100) -> List[dict]:
        if self.store is not None:
            self.store.flush()
            return self.store.repairs(limit)
        return sorted(self._attempts.values(), key=lambda r: r["created_ts"], reverse=True)[:limit]
