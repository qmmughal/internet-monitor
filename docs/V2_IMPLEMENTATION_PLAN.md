# Internet Monitor 2.0: implementation plan

This plan covers the move from v1.3 to the 2.x line. Status is tracked in
[V2_PROGRESS.md](V2_PROGRESS.md), feature coverage in [V2_FEATURE_MATRIX.md](V2_FEATURE_MATRIX.md),
design in [V2_ARCHITECTURE.md](V2_ARCHITECTURE.md) and decisions in
[ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md).

## Baseline assessment (v1.3.0 + Live Speed, commit `890e442`)

**Tests at baseline:** 346 Python tests pass (`python -m pytest -q`, Windows, Python 3.12), all JavaScript
unit tests pass (`node tests/unit.test.js`), and `src/index.html` validates. No linter is configured.

**What already exists and is reused, not rewritten:**

| Area | Module | Reuse in 2.x |
|---|---|---|
| Platform providers (Wi-Fi) | `providers/{windows,linux,macos,demo}.py` | Unchanged |
| Probes (ping, TCP, DNS, HTTPS) | `probes.py` | Basis of readiness checks and repair verification |
| Staged troubleshooter | `diagnostics.py` | Kept; layered hypotheses are built on its evidence |
| Sample ring buffer, anomaly rules, alerts | `history.py` | Kept as the hot cache; now backed by SQLite |
| Background sampler | `collector.py` | Extended with gap detection and incident feed |
| Interface rates | `traffic.py` | Unchanged |
| Security check and UPnP removal | `audit.py` | Exposure wording fixed; UPnP removal becomes a catalogued repair |
| Local API with Host/Origin/header checks | `server.py` | Extended with new endpoints; protections unchanged |
| Hub and agents | `hub.py` | Candidate transport for the later community network |
| Optional AI explanations | `ai.py` | Unchanged in P0 |

**Weaknesses found:**

1. History is in memory only and is lost when `serve` stops (by design in 1.x).
2. The dashboard needs `cdn.jsdelivr.net` (Chart.js) and Google Fonts, so it breaks when the internet is down,
   which is exactly when a monitor is needed.
3. The security check says every UPnP port forward "is reachable from the internet". A configured forward is not
   proof of reachability: the service may not be listening, the ISP may filter, or the router may be behind
   another NAT.
4. A gap in sampling (sleep, shutdown) is indistinguishable from an outage in the history.
5. Alerts are per-sample events with cooldowns. There is no incident object with a start, end and evidence.
6. There is no background-service installer; `serve` runs only in a terminal.
7. No checks show whether specific services (Teams, GitHub, PyPI…) are reachable.
8. There is no structured repair workflow; the only change the app can make is deleting a UPnP forward.

## Milestones and order

| Milestone | Scope | Priority | Status |
|---|---|---|---|
| 2.0 Foundation | SQLite store, offline dashboard, background service, gap detection, UPnP exposure accuracy | P0 | See progress |
| 2.1 Black Box | Incident engine, incident replay, OIIF schema, reports | P0 | See progress |
| 2.2 Diagnostics | Layered hypotheses, application profiles, Application Readiness | P0 | See progress |
| 2.3 Verified Repairs | Repair catalog, prepare/execute/verify, history | P0 | See progress |
| 2.4 MCP | Read-only MCP server (optional extra) | P1 | Not started |
| 2.5 Community Network | Opt-in ingestion and aggregation server | P1 | Not started |
| 2.6 Quality Passport | Reliability report over 24 h to 90 d (Performance Reports & Peak-Hour Analysis) | P1 | Done |
| 2.7 Digital Twin | Topology and device history | P1 | Not started |
| 2.8 IoT Security | Device baselines and change history | P1 | Not started |
| 2.9 Ecosystem | Community profiles and plugin SDK | P2 | Not started |
| 2.10 AI Engineer | Tool-using assistant | P2 | Not started |

Version numbering: the P0 work ships as **2.0.0** (a major version because history now persists on disk and the
default dashboard fonts change). Later milestones ship as 2.x minor releases.

## P0 work breakdown

### 2.0 Foundation
- `storage.py`: SQLite in WAL mode, numbered migrations, a single writer thread with batched commits, retention
  tiers (raw 7 d, minute 30 d, hourly 180 d, daily 365 d), roll-ups, a size cap, online backup, JSON-lines
  export/import, integrity check on open with recovery to a fresh file.
- `History` keeps its ring buffer; when a store is attached it persists samples, events, alerts and coverage, and
  reloads the last 24 h on start.
- Collector: detects sampling gaps (sleep/resume, shutdown) and records them as *monitoring gaps*, never as
  outages. Detects interface changes.
- `service.py` + `internet-monitor service install|uninstall|status|print`: systemd user unit, macOS
  LaunchAgent, Windows per-user scheduled task at logon. All user-level, no admin.
- Offline dashboard: Chart.js vendored into `src/vendor/`, Google Fonts removed in favour of a system font stack,
  CSP tightened to `'self'`.
- Accuracy: UPnP forwards report `exposure: configured | potential | unknown`, never "reachable".

### 2.1 Network Black Box
- `incidents.py`: deterministic detectors with hysteresis (open after N bad samples, close after M good),
  lifecycle `detected → ongoing → recovered → resolved`, one record per ongoing problem, evidence, hypotheses
  with supporting/contradicting evidence, confidence, pre/post windows, coverage.
- `oiif.py` + `schemas/incident/oiif-1.0.schema.json`: Open Internet Incident Format, a small built-in
  validator, redaction, import/export, examples.
- `reports.py`: incident reports in JSON, Markdown, HTML and CSV with facts kept apart from suspected causes.
- API, CLI (`incidents list|show|export|replay|import|validate`), dashboard section with a synchronized timeline.

### 2.2 Diagnostics and Application Readiness
- `layers.py`: maps diagnostic evidence onto the 12-layer model and produces hypotheses.
- `readiness.py` + `profiles/applications/*.json`: declarative profiles, synthetic DNS/TCP/TLS/HTTPS checks
  against approved endpoints only, transparent scoring, limitations stated, history persisted.
- API, CLI (`readiness`), dashboard section.

### 2.3 Verified Repairs
- `repairs.py`: catalog entries with fixed argument lists (no shell), preconditions, disruption, permissions,
  verification, rollback notes. Workflow: prepare (baseline, single-use token) → execute (explicit confirm) →
  verify (re-measure, compare) → record.
- API (`/repairs`, `/repairs/history`, `/repairs/prepare|execute|verify`), CLI (`repair list|prepare|run|verify`),
  dashboard section with before/after.

## Blockers and limits known up front
- **Hardware validation:** service installers and repairs are unit-tested with mocked runners on every OS in CI,
  but only exercised for real on this Windows 11 machine. macOS/Linux real-world runs are pending.
- **MCP SDK and FastAPI** are not installed here. P1 work must add them as optional extras only.
- Nothing is pushed, published or released without maintainer approval.
