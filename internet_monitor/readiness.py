"""Application Readiness: synthetic checks of the endpoints an application depends on.

A *profile* (JSON, declarative, no code) lists public endpoints and the
latency/jitter/loss the application tolerates. For each endpoint the checks
are, in order: DNS lookup → TCP handshakes (latency, jitter, loss) → TLS
handshake with certificate verification → one HTTPS request without
credentials. Nothing logs in to anything.

This measures whether the *endpoints are reachable and how fast*, not how the
application itself performs (a Teams call uses UDP media relays this cannot
test, for example). Each profile states its limitations, and the score is
withheld unless every required check ran.

Scoring (reproducible; also returned with each result as ``scoring``)::

    reach   = required stages passed / required stages run           (0–1)
    latency = 1 at ≤ latency_good_ms, 0 at ≥ latency_max_ms, linear   (median TCP handshake)
    jitter  = 1 at ≤ jitter_good_ms,  0 at ≥ jitter_max_ms,  linear   (mean |Δ| between handshakes)
    loss    = 1 − handshake_loss_pct / loss_max_pct, floored at 0
    score   = 100 × (0.60·reach + 0.25·latency + 0.10·jitter + 0.05·loss)

    ready      every required stage passed and score ≥ 80
    degraded   every required stage passed and score < 80, or an optional stage failed
    not_ready  a required stage failed
"""

from __future__ import annotations

import json
import re
import socket
import ssl
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import config, probes
from .models import utc_now

WEIGHTS = {"reach": 0.60, "latency": 0.25, "jitter": 0.10, "loss": 0.05}
READY_SCORE = 80
MAX_ENDPOINTS = 8
TCP_SAMPLES = 4
_HOST = re.compile(r"^(?=.{1,253}$)([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$|"
                   r"^(\d{1,3}\.){3}\d{1,3}$")
_PATH = re.compile(r"^/[A-Za-z0-9._~/%-]*$")
PROFILE_KEYS = {"id", "name", "category", "description", "endpoints", "expectations", "limitations",
                "recommendations", "schema_version"}
ENDPOINT_KEYS = {"host", "port", "protocol", "path", "expect_status", "required", "label"}
EXPECT_KEYS = {"latency_good_ms", "latency_max_ms", "jitter_good_ms", "jitter_max_ms", "loss_max_pct"}


class ProfileError(ValueError):
    pass


def builtin_dir() -> Path:
    return Path(__file__).resolve().parent / "profiles" / "applications"


def user_dir() -> Path:
    return config.home() / "profiles" / "applications"


def validate_profile(p: dict) -> List[str]:
    """Strict validation: only known keys, hostnames (no URLs or credentials), safe paths, bounded numbers."""
    e: List[str] = []
    if not isinstance(p, dict):
        return ["profile must be a JSON object"]
    if set(p) - PROFILE_KEYS:
        e.append(f"unknown keys: {sorted(set(p) - PROFILE_KEYS)}")
    if not isinstance(p.get("id"), str) or not re.fullmatch(r"[a-z0-9_]{2,40}", p.get("id") or ""):
        e.append("'id' must be 2–40 lowercase letters, digits or _")
    if not isinstance(p.get("name"), str) or not p["name"].strip():
        e.append("'name' is required")
    eps = p.get("endpoints")
    if not isinstance(eps, list) or not 1 <= len(eps) <= MAX_ENDPOINTS:
        e.append(f"'endpoints' must list 1–{MAX_ENDPOINTS} endpoints")
        eps = []
    for i, ep in enumerate(eps):
        where = f"endpoints[{i}]"
        if not isinstance(ep, dict):
            e.append(f"{where} must be an object")
            continue
        if set(ep) - ENDPOINT_KEYS:
            e.append(f"{where}: unknown keys {sorted(set(ep) - ENDPOINT_KEYS)}")
        if not isinstance(ep.get("host"), str) or not _HOST.match(ep["host"]):
            e.append(f"{where}: 'host' must be a hostname or IPv4 address")
        port = ep.get("port", 443)
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            e.append(f"{where}: 'port' must be 1–65535")
        proto = ep.get("protocol", "https")
        if proto not in ("https", "tls", "tcp"):
            e.append(f"{where}: 'protocol' must be https, tls or tcp")
        if "path" in ep and (not isinstance(ep["path"], str) or not _PATH.match(ep["path"]) or len(ep["path"]) > 200):
            e.append(f"{where}: 'path' must start with / and contain only URL-safe characters")
        exp = ep.get("expect_status")
        if exp is not None and (not isinstance(exp, list) or not all(isinstance(x, int) and 100 <= x <= 599
                                                                     for x in exp)):
            e.append(f"{where}: 'expect_status' must be a list of HTTP status codes")
    ex = p.get("expectations", {})
    if not isinstance(ex, dict) or set(ex) - EXPECT_KEYS or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 100000 for v in ex.values()):
        e.append(f"'expectations' may only contain numbers for {sorted(EXPECT_KEYS)}")
    for key in ("limitations",):
        if key in p and (not isinstance(p[key], list) or not all(isinstance(x, str) for x in p[key])):
            e.append(f"'{key}' must be a list of strings")
    if "recommendations" in p and (not isinstance(p["recommendations"], dict) or
                                   not all(isinstance(v, str) for v in p["recommendations"].values())):
        e.append("'recommendations' must map stage names to text")
    return e


def load_profiles(include_user: bool = True) -> Dict[str, dict]:
    """Built-in profiles, then the user's (a user profile with the same id replaces the built-in one)."""
    out: Dict[str, dict] = {}
    dirs = [(builtin_dir(), "built-in")] + ([(user_dir(), "custom")] if include_user else [])
    for directory, origin in dirs:
        if not directory.is_dir():
            continue
        for f in sorted(directory.glob("*.json")):
            try:
                with open(f, encoding="utf-8") as fh:
                    p = json.load(fh)
            except (OSError, ValueError) as exc:
                out[f"invalid:{f.name}"] = {"id": f.stem, "invalid": True, "errors": [str(exc)], "origin": origin}
                continue
            errors = validate_profile(p)
            if errors:
                out[f"invalid:{f.name}"] = {"id": f.stem, "invalid": True, "errors": errors, "origin": origin}
                continue
            out[p["id"]] = dict(p, origin=origin)
    return out


# ── measurement ───────────────────────────────────────────────────

def tls_handshake(host: str, port: int, address: Optional[str] = None, timeout_s: float = 4.0) -> dict:
    """TCP connect + TLS handshake with certificate and hostname verification."""
    ctx = ssl.create_default_context()
    start = time.perf_counter()
    try:
        with socket.create_connection((address or host, port), timeout=timeout_s) as sock:
            t0 = time.perf_counter()
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                ms = round((time.perf_counter() - t0) * 1000, 1)
                return {"ok": True, "ms": ms, "version": tls.version()}
    except ssl.SSLCertVerificationError as exc:
        return {"ok": False, "error": f"certificate not valid for {host}: {exc.verify_message}"}
    except (ssl.SSLError, OSError) as exc:
        return {"ok": False, "error": str(exc) or type(exc).__name__,
                "ms_until_error": round((time.perf_counter() - start) * 1000, 1)}


class Probes:
    """Injection point for tests (no network in CI)."""

    def __init__(self, resolve=probes.resolve, tcp=probes.tcp_connect, tls=tls_handshake, https=probes.https_check):
        self.resolve, self.tcp, self.tls, self.https = resolve, tcp, tls, https


def check_endpoint(ep: dict, p: Probes, timeout_s: float = 4.0) -> dict:
    host, port = ep["host"], ep.get("port", 443)
    proto = ep.get("protocol", "https")
    stages: List[dict] = []
    r = {"host": host, "port": port, "protocol": proto, "label": ep.get("label") or f"{host}:{port}",
         "required": ep.get("required", True), "stages": stages}
    is_ip = bool(re.fullmatch(r"(\d{1,3}\.){3}\d{1,3}", host))
    address = host
    if not is_ip:
        d = p.resolve(host, timeout_s=timeout_s)
        stages.append({"stage": "dns", "ok": bool(d.get("ok")), "ms": d.get("ms"), "error": d.get("error")})
        if not d.get("ok"):
            return r
        address = d["addresses"][0]
    rtts, lost = [], 0
    for _ in range(TCP_SAMPLES):
        t = p.tcp(address, port, timeout_s)
        if t.get("open"):
            rtts.append(t["rtt_ms"])
        else:
            lost += 1
    tcp_ok = bool(rtts)
    jitter = round(statistics.fmean(abs(a - b) for a, b in zip(rtts, rtts[1:])), 1) if len(rtts) >= 2 else None
    stages.append({"stage": "tcp", "ok": tcp_ok, "ms": round(statistics.median(rtts), 1) if rtts else None,
                   "jitter_ms": jitter, "loss_pct": round(100 * lost / TCP_SAMPLES), "samples": TCP_SAMPLES,
                   "error": None if tcp_ok else "no TCP handshake succeeded"})
    if not tcp_ok or proto == "tcp":
        return r
    t = p.tls(host, port, address, timeout_s)
    stages.append({"stage": "tls", "ok": bool(t.get("ok")), "ms": t.get("ms"), "version": t.get("version"),
                   "error": t.get("error")})
    if not t.get("ok") or proto == "tls":
        return r
    url = f"https://{host}{'' if port == 443 else f':{port}'}{ep.get('path', '/')}"
    h = p.https(url, None, timeout_s + 2)
    status = h.get("status")
    expect = ep.get("expect_status")
    ok = status is not None and (status in expect if expect else status < 500)
    stages.append({"stage": "https", "ok": ok, "ms": h.get("ms"), "status": status,
                   "error": h.get("error") or (None if ok else f"unexpected HTTP status {status}")})
    return r


def _linear(value: Optional[float], good: Optional[float], bad: Optional[float]) -> Optional[float]:
    if value is None or good is None or bad is None:
        return None
    if value <= good:
        return 1.0
    if value >= bad:
        return 0.0
    return round(1 - (value - good) / (bad - good), 3)


def score(profile: dict, endpoints: List[dict]) -> dict:
    ex = profile.get("expectations", {})
    req_run = [s for e in endpoints if e["required"] for s in e["stages"]]
    req_failed = [f"{e['label']}: {s['stage']}" for e in endpoints if e["required"] for s in e["stages"] if not s["ok"]]
    opt_failed = [f"{e['label']}: {s['stage']}" for e in endpoints if not e["required"] for s in e["stages"]
                  if not s["ok"]]
    tcp = [s for e in endpoints if e["required"] for s in e["stages"] if s["stage"] == "tcp" and s["ok"]]
    lat = round(statistics.median([s["ms"] for s in tcp]), 1) if tcp else None
    jit_vals = [s["jitter_ms"] for s in tcp if s.get("jitter_ms") is not None]
    jit = round(max(jit_vals), 1) if jit_vals else None
    loss = max((s["loss_pct"] for e in endpoints if e["required"] for s in e["stages"] if s["stage"] == "tcp"),
               default=None)
    comp = {
        "reach": round(sum(s["ok"] for s in req_run) / len(req_run), 3) if req_run else None,
        "latency": _linear(lat, ex.get("latency_good_ms"), ex.get("latency_max_ms")),
        "jitter": _linear(jit, ex.get("jitter_good_ms"), ex.get("jitter_max_ms")),
        "loss": None if loss is None else max(0.0, round(1 - loss / max(1, ex.get("loss_max_pct", 25)), 3)),
    }
    # A component that cannot be computed (e.g. no jitter threshold) gives its weight to reach.
    weights = dict(WEIGHTS)
    for k in ("latency", "jitter", "loss"):
        if comp[k] is None:
            weights["reach"] += weights.pop(k)
    complete = all(e["stages"] for e in endpoints if e["required"]) and comp["reach"] is not None
    value = round(100 * sum(weights[k] * comp[k] for k in weights)) if complete else None
    if req_failed:
        status = "not_ready"
    elif value is None:
        status = "unknown"
    elif value >= READY_SCORE and not opt_failed:
        status = "ready"
    else:
        status = "degraded"
    return {"score": value, "status": status, "components": comp, "weights": weights,
            "measured": {"latency_ms": lat, "jitter_ms": jit, "loss_pct": loss},
            "failed_required": req_failed, "failed_optional": opt_failed,
            "formula": "100 × Σ weight·component; see readiness.py docstring"}


def _advice(profile: dict, result: dict) -> List[str]:
    rec = profile.get("recommendations", {})
    out = []
    stages = {f.split(": ")[-1] for f in result["failed_required"] + result["failed_optional"]}
    defaults = {
        "dns": "Name lookups failed: flush the DNS cache or try another DNS server.",
        "tcp": "The service did not accept connections: a firewall, proxy or outage may block it.",
        "tls": "The secure connection failed: check the system clock, antivirus HTTPS scanning or a proxy.",
        "https": "The service answered with an error: it may be having an outage (check its status page).",
    }
    for st in ("dns", "tcp", "tls", "https"):
        if st in stages:
            out.append(rec.get(st) or defaults[st])
    m = result["measured"]
    ex = profile.get("expectations", {})
    if m["latency_ms"] is not None and ex.get("latency_good_ms") and m["latency_ms"] > ex["latency_good_ms"]:
        out.append(rec.get("latency") or f"Latency {m['latency_ms']} ms is above the {ex['latency_good_ms']} ms this "
                                         "application prefers: pause large transfers or use a wired connection.")
    if m["jitter_ms"] is not None and ex.get("jitter_good_ms") and m["jitter_ms"] > ex["jitter_good_ms"]:
        out.append(rec.get("jitter") or "Latency varies a lot (jitter): Wi-Fi interference or a busy connection "
                                        "are common causes.")
    return out


def check_profile(profile: dict, p: Optional[Probes] = None, timeout_s: float = 4.0) -> dict:
    p = p or Probes()
    started = time.time()
    with ThreadPoolExecutor(max_workers=min(4, len(profile["endpoints"]))) as pool:
        endpoints = list(pool.map(lambda ep: check_endpoint(ep, p, timeout_s), profile["endpoints"]))
    res = score(profile, endpoints)
    return {"profile": profile["id"], "name": profile["name"], "category": profile.get("category"),
            "timestamp": utc_now(), "ts": started, "duration_ms": round((time.time() - started) * 1000),
            "kind": "synthetic endpoint checks", "mode": "live",
            **res, "endpoints": endpoints, "expectations": profile.get("expectations", {}),
            "limitations": profile.get("limitations", []), "advice": _advice(profile, res),
            "confidence": "medium" if res["score"] is not None else "low",
            "origin": profile.get("origin")}


def check(profile_ids: Optional[List[str]] = None, p: Optional[Probes] = None, store=None,
          profiles: Optional[Dict[str, dict]] = None, on_result: Optional[Callable[[dict], None]] = None) -> dict:
    profiles = profiles if profiles is not None else load_profiles()
    valid = {k: v for k, v in profiles.items() if not v.get("invalid")}
    ids = profile_ids or sorted(valid)
    unknown = [i for i in ids if i not in valid]
    if unknown:
        raise ProfileError(f"unknown profile(s): {', '.join(unknown)}")
    results = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for r in pool.map(lambda i: check_profile(valid[i], p), ids):
            results.append(r)
            if store is not None:
                store.add_readiness(r["ts"], r["profile"], r["status"], r["score"],
                                    {k: r[k] for k in ("measured", "components", "failed_required")})
            if on_result:
                on_result(r)
    return {"timestamp": utc_now(), "results": results,
            "invalid_profiles": [v for v in profiles.values() if v.get("invalid")],
            "note": "Synthetic checks of public endpoints. They show whether the services are reachable from "
                    "here and how fast; they do not measure the application's own audio, video or sync."}
