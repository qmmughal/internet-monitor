"""User configuration and small local state files (JSON).

Measurements, incidents and repairs live in a SQLite file next to these files
(see ``storage.py``); this module holds settings only.

Location: ``$INTERNET_MONITOR_HOME`` if set, else ``%APPDATA%\\internet-monitor`` on
Windows and ``~/.config/internet-monitor`` elsewhere.

Secrets (AI API keys, agent tokens) are never written here in plain text:
API keys come from environment variables, agent tokens are stored as SHA-256.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULTS: Dict[str, Any] = {
    "collector": {
        "interval_s": 10,          # signal sampling interval for `serve`
        "latency_every": 3,        # gateway/internet latency every N samples
        "retention_samples": 8640,  # ~24 h at 10 s kept in memory (all of it is also stored on disk)
        "gap_factor": 3.0,          # a pause longer than this × interval is a monitoring gap, not an outage
        "battery_factor": 2.0,      # on battery power sample this many times less often (1 = never slow down)
    },
    "storage": {
        "enabled": True,            # SQLite history; False = memory only (the 1.x behaviour)
        "path": None,               # default: <config folder>/internet-monitor.db
        "max_mb": 500,
        "retention_days": {"raw": 7, "minute": 30, "hour": 180, "day": 365, "records": 365},
    },
    "incidents": {
        "open_after": 2,            # consecutive bad samples before an incident opens
        "close_after": 3,           # consecutive good samples before it is marked recovered
        "resolve_after_s": 300,     # recovered this long without relapse = resolved
        "pre_window_s": 300,        # evidence kept from before the start…
        "post_window_s": 300,       # …and after the end
        "high_latency_ms": 150,
        "high_dns_ms": 500,
        "packet_loss_pct": 10,
        "weak_signal_dbm": -78,
        "saturation_fraction": 0.85,  # of link speed, when the adapter reports one
    },
    "thresholds": {
        "weak_signal_dbm": -75,
        "signal_drop_db": 10,       # sudden drop vs rolling median
        "latency_spike_factor": 3.0,
        "latency_min_ms": 50,
        "disconnects_per_hour": 3,
        "dns_slow_ms": 300,
    },
    "ai": {
        "enabled": False,
        "provider": "anthropic",    # "anthropic" | "openai-compatible"
        "model": "claude-opus-5-5",
        "base_url": None,           # for openai-compatible (e.g. http://localhost:11434/v1)
        "api_key_env": None,        # env var holding the key; default per provider
        "send_identifiers": False,  # SSIDs/BSSIDs/IPs are redacted unless True
        "timeout_s": 120,
    },
    "mqtt": {
        "host": None,
        "port": 1883,
        "username": None,
        "password_env": "INTERNET_MONITOR_MQTT_PASSWORD",
        "topic_prefix": "internet_monitor",
        "home_assistant_discovery": True,
        "tls": False,
    },
    "speedtest": {
        "scheduled_enabled": False,   # opt-in only: never consumes data in the background without user consent
        "interval_minutes": 60,       # run every N minutes when enabled (15..1440)
        "max_mb": 25,                 # data cap per scheduled run (5..200 MB)
        "skip_on_battery": True,      # pause scheduled speed tests on battery power
    },
}


LEGACY_PREFIX = "WIFI_MONITOR_"  # the project was called WiFi Monitor before 1.3


def env(name: str, default: Optional[str] = None) -> Optional[str]:
    """Read INTERNET_MONITOR_<name>, falling back to the legacy WIFI_MONITOR_<name>."""
    val = os.environ.get(f"INTERNET_MONITOR_{name}")
    if val is None:
        val = os.environ.get(f"{LEGACY_PREFIX}{name}")
    return default if val is None else val


def env_var(full_name: Optional[str]) -> Optional[str]:
    """Read an environment variable named in config/CLI; INTERNET_MONITOR_* names fall back to legacy names."""
    if not full_name:
        return None
    val = os.environ.get(full_name)
    if val is None and full_name.startswith("INTERNET_MONITOR_"):
        val = os.environ.get(LEGACY_PREFIX + full_name[len("INTERNET_MONITOR_"):])
    return val


def home() -> Path:
    override = env("HOME")
    if override:
        return Path(override)
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        base = Path(os.environ["APPDATA"])
    else:
        base = Path.home() / ".config"
    current, legacy = base / "internet-monitor", base / "wifi-monitor"
    if not current.exists() and legacy.exists():  # keep using settings created before the rename
        return legacy
    return current


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _merge(out[k], v)
        elif k in out and (out[k] is None or v is None or isinstance(v, type(out[k]))
                           or (isinstance(out[k], float) and isinstance(v, int))):
            out[k] = v
        # unknown keys and wrongly-typed values are ignored
    return out


def load() -> dict:
    data = read_json("config.json", {})
    return _merge(DEFAULTS, data if isinstance(data, dict) else {})


def update_section(section: str, values: dict) -> dict:
    """Persist validated updates to one top-level config section and return the merged config."""
    if section not in DEFAULTS or not isinstance(DEFAULTS[section], dict):
        raise ValueError(f"unknown config section: {section}")
    existing = read_json("config.json", {})
    if not isinstance(existing, dict):
        existing = {}
    cur = existing.get(section)
    if not isinstance(cur, dict):
        cur = {}
    allowed = DEFAULTS[section]
    updated = dict(cur)
    for k, v in (values or {}).items():
        if k not in allowed:
            continue
        tmpl = allowed[k]
        if isinstance(tmpl, bool):
            if isinstance(v, bool):
                updated[k] = v
        elif isinstance(tmpl, int):
            if isinstance(v, int) and not isinstance(v, bool):
                updated[k] = v
        elif isinstance(tmpl, float):
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                updated[k] = v
        elif tmpl is None or isinstance(v, type(tmpl)):
            updated[k] = v
    existing[section] = updated
    write_json("config.json", existing)
    return _merge(DEFAULTS, existing)


def read_json(name: str, default: Any) -> Any:
    path = home() / name
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json(name: str, data: Any) -> Path:
    """Atomic write so a crash never leaves a half-written file."""
    if "/" in name or "\\" in name or name.startswith("."):
        raise ValueError("invalid state file name")
    directory = home()
    directory.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, directory / name)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return directory / name
