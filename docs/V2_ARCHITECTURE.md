# Internet Monitor 2.0: architecture

How the 2.0 features fit into the existing design. The 1.x design ([ARCHITECTURE.md](ARCHITECTURE.md)) still
applies: platform providers, probes, a standard-library HTTP server bound to 127.0.0.1, a zero-build dashboard.
Decisions and trade-offs: [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md).

## Data flow

```
providers (Wi-Fi) ─┐
traffic (psutil) ──┼─► Collector ──► History (ring buffer, hot cache)
probes (ping/TCP/  │      │  │            │ attach(store)
        DNS)      ─┘      │  │            ▼
                          │  │        Store (SQLite, WAL) ◄── readiness / repairs / security / devices
                          │  └─ gaps ──► IncidentEngine ──► incidents (memory + Store) ──► alerts
                          └─ samples ─►      │
                                             ▼
                          oiif.build ──► reports.render (JSON / Markdown / HTML / CSV)
```

- **Collector** (`collector.py`) samples every `interval_s` (default 10 s); router/internet/DNS probes run every
  `latency_every` samples and set `probed=True`. A pause longer than `gap_factor × interval` is reported to
  gap listeners and written as a monitoring gap.
- **History** (`history.py`) keeps the last ~24 h in memory, writes every sample, event, alert and gap to the store,
  reloads the last day on start, and reads from disk (`between`) for older windows.
- **Store** (`storage.py`): one writer thread, batched commits, per-call read connections. Roll-ups (minute, hour,
  day) and retention run every 10 minutes from the collector thread.
- **IncidentEngine** (`incidents.py`) evaluates per-sample conditions, applies hysteresis and layer suppression, and
  rebuilds hypotheses from the history around the incident whenever its state changes. Kinds that suppress others
  (Wi-Fi, router, captive portal, outage) are evaluated first, so problems that start on the same sample still
  give one incident.
- When the TCP or DNS probe fails, the collector makes one plain-HTTP request to a connectivity-check URL to tell a
  captive portal from an outage, and records a change of default gateway as a `routing_change` event. On battery
  power it samples `battery_factor` times less often.

## Modules added in 2.0

| Module | Responsibility | Depends on |
|---|---|---|
| `storage.py` | SQLite schema, migrations, writer thread, retention, roll-ups, size cap, backup, export/import | `config` |
| `incidents.py` | Conditions, hysteresis, lifecycle, suppression, hypotheses, timeline | `history` |
| `oiif.py` | OIIF build, validate (built-in validator), redact, import conversion | `incidents` |
| `reports.py` | Incident reports in four formats | `oiif` |
| `readiness.py` | Profile loading and validation, synthetic checks, scoring | `probes`, `config` |
| `repairs.py` | Repair catalog, prepare/execute/verify/rollback, verification measurements | `probes`, `runner`, `config` |
| `service.py` | Background service files and activation per OS | `runner`, `config` |
| `commands_v2.py` | CLI for the above, reading the database directly | all of the above |
| `performance.py` | Performance Reports, Peak-Hour Analysis, Quality Passport, opt-in speedtest scheduler | `storage`, `history`, `reports`, `collector` |
| `src/js/insights.js` | Black Box, Readiness and Repairs dashboard pages | local API |
| `src/js/reports.js` | Performance Reports & Peak-Hour Analysis dashboard page | local API |

## Database schema (migrations 1–3)

| Table | Contents | Retention |
|---|---|---|
| `samples` | One row per collector sample (Wi-Fi, latency, DNS, interface rates, `probed`, `link_mbps`) | `raw` (7 d) |
| `aggregates` | Per-bucket count, averages, minima/maxima for `minute`, `hour`, `day` | 30 / 180 / 365 d |
| `events` | Roam, network change, interface change, disconnect, reconnect, monitoring gap | `records` (365 d) |
| `alerts` | Alerts with acknowledgement state | `records` |
| `coverage` | Monitoring gaps (`start`, `end`, `reason`) | `records` |
| `incidents` | Incident JSON keyed by ID, with start, state and kind columns for queries | `records` |
| `readiness` | Readiness results per profile | `records` |
| `repairs` | Repair attempts with baseline and verification (tokens are never stored) | `records` |
| `security_runs`, `device_scans` | Security check reports and device scan results | `records` |
| `speedtests` | Real Cloudflare speed test runs (manual and opt-in scheduled) | `records` |
| `kv` | Roll-up watermarks and small preferences | — |

Migration 2 adds `samples.captive` (result of the captive-portal check, `NULL` when not checked). Migration 3 adds `speedtests` to persist real throughput test runs alongside continuous monitoring samples. New migrations
append to `storage.MIGRATIONS`; applied versions are recorded in `schema_migrations`. The column list of
migration 1 is frozen (`_SAMPLE_COLUMNS_V1`) so a new column is always added by its own migration.

## Security boundaries

- The API keeps its 1.x protections: loopback bind by default, Host-header check (DNS rebinding), custom header
  plus Origin check on every POST (CSRF), 16 KB bodies, no CORS.
- Incident IDs in URLs must match `[0-9a-fA-F-]{8,64}`; `kind`, `tier`, `format` are checked against fixed lists.
- Repairs: fixed argument lists only, no shell. The only substituted value is the active interface name from the
  OS, checked against `^[A-Za-z0-9 ._()\-]{1,64}$`. `execute` needs a single-use token from `prepare` (5 min,
  compared in constant time) and `confirm: true`. Admin-only repairs are guided, never elevated.
- Application profiles are data: strict key allowlists, host names only (no URLs or credentials), safe paths. They
  cannot contain commands.
- Imports (database export, OIIF) are validated and refuse unknown tables or columns.

## Performance

- Collector cost is unchanged from 1.x (a few hundred bytes of probes every 30 s by default).
- Storage, measured on this development machine (Windows 11, Python 3.12, SSD) with 20,000 realistic samples:
  **143 bytes per sample** on disk, about 113,000 inserts per second through the writer, roll-up and retention
  in 0.25 s, reading one day of samples (8,640) in 42 ms. At the 10-second default that is about 1.2 MB per day,
  roughly 9 MB for the 7 days of raw samples kept. Benchmarks on other hardware (Raspberry Pi, macOS) are pending.
- Readiness: about 10 KB of traffic per endpoint, only when requested.
