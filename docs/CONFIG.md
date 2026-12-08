# Configuration

Internet Monitor works without any configuration. Optional settings live in `config.json` in the
config directory:

| Platform | Directory |
|---|---|
| Windows | `%APPDATA%\internet-monitor` |
| Linux / macOS | `~/.config/internet-monitor` |
| Any | `$INTERNET_MONITOR_HOME` overrides the above |

Unknown keys and values of the wrong type are ignored. Defaults:

```json
{
  "collector": {
    "interval_s": 10,
    "latency_every": 3,
    "retention_samples": 8640
  },
  "thresholds": {
    "weak_signal_dbm": -75,
    "signal_drop_db": 10,
    "latency_spike_factor": 3.0,
    "latency_min_ms": 50,
    "disconnects_per_hour": 3,
    "dns_slow_ms": 300
  },
  "ai": {
    "enabled": false,
    "provider": "anthropic",
    "model": "claude-opus-5-5",
    "base_url": null,
    "api_key_env": null,
    "send_identifiers": false,
    "timeout_s": 120
  },
  "mqtt": {
    "host": null,
    "port": 1883,
    "username": null,
    "password_env": "INTERNET_MONITOR_MQTT_PASSWORD",
    "topic_prefix": "internet_monitor",
    "home_assistant_discovery": true,
    "tls": false
  }
}
```

- `collector` — used by `serve`: how often to sample, how often to run the latency probes
  (every N samples) and how many samples to keep **in memory** (8640 ≈ 24 h at 10 s).
- `thresholds` — alert rules (see [ARCHITECTURE.md](ARCHITECTURE.md#alerts-and-anomalies)).
- `ai` — see [AI.md](AI.md). Keys are never stored here; `api_key_env` names an environment variable.
- `mqtt` — see [DISTRIBUTED.md](DISTRIBUTED.md).

Other files in the same directory (all plain JSON, safe to delete):

| File | Contents |
|---|---|
| `known_devices.json` | MAC → friendly name, first/last seen (device discovery) |
| `gateway_macs.json` | Router IP → MAC, to notice a changed router |
| `survey.json` | Signal survey points |
| `hub_tokens.json` | Hub token **hashes** (hub machine only) |
| `oui.txt` | Optional IEEE OUI list you can add for vendor names |

Environment variables: see [`.env.example`](../.env.example).

## Storage (since 2.0)

```json
"storage": {
  "enabled": true,
  "path": null,
  "max_mb": 500,
  "retention_days": {"raw": 7, "minute": 30, "hour": 180, "day": 365, "records": 365}
}
```

- `enabled`: `false` keeps history in memory only (the 1.x behaviour).
- `path`: database file; default `<config folder>/internet-monitor.db`.
- `max_mb`: when exceeded, the oldest raw samples and then minute summaries are deleted.
- `retention_days.records`: incidents, events, gaps, repairs, readiness, security and device results.

`collector.gap_factor` (default 3): a pause longer than this many sampling intervals is recorded as a monitoring
gap (sleep, shutdown), never as an outage.

`collector.battery_factor` (default 2): on battery power, sample this many times less often to save energy;
`1` keeps the normal interval. The gap threshold uses the interval in use, so the slower sampling is not
mistaken for gaps. Battery state comes from the OS through `psutil`; a computer without a battery is treated
as on mains power.

## Incidents (Network Black Box)

```json
"incidents": {
  "open_after": 2, "close_after": 3, "resolve_after_s": 300,
  "pre_window_s": 300, "post_window_s": 300,
  "high_latency_ms": 150, "high_dns_ms": 500, "packet_loss_pct": 10,
  "weak_signal_dbm": -78, "saturation_fraction": 0.85
}
```

An incident opens after `open_after` consecutive bad samples and is marked recovered after `close_after` good
ones; it becomes resolved after `resolve_after_s` without a relapse. Exports include `pre_window_s` before and
`post_window_s` after the incident. The *Reset alert and incident thresholds* repair restores these defaults and
can be undone.

## Application profiles

Custom profiles are JSON files in `<config folder>/profiles/applications/`. See [READINESS.md](READINESS.md).

## Scheduled speed tests (opt-in)

Disabled by default so no background data is used without user consent:

```json
"speedtest": {
  "scheduled_enabled": false,
  "interval_minutes": 60,
  "max_mb": 25,
  "skip_on_battery": true
}
```

- `scheduled_enabled`: set `true` (or toggle in the dashboard **Reports** tab) to run periodic real speed tests against `speed.cloudflare.com`.
- `interval_minutes`: `15`–`1440` minutes between tests.
- `max_mb`: `5`–`200` MB data budget per scheduled test.
- `skip_on_battery`: `true` pauses scheduled speed tests while running on battery power.
