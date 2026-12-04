# Architecture decisions

Short records of decisions made for Internet Monitor 2.x. Each states the context, the decision and what it
costs. Newest last.

## ADR-001: SQLite from the standard library, no ORM
**Context.** History must survive restarts, and the core dependency list is one package (psutil).
**Decision.** Use `sqlite3` from the standard library with hand-written SQL, WAL journal mode and numbered
migrations stored in a `schema_migrations` table.
**Cost.** Queries are written by hand. Acceptable: the schema is small and append-mostly.

## ADR-002: One writer thread with batched commits
**Context.** The collector, the HTTP handler threads and the incident engine all write.
**Decision.** Writes go through a queue to a single writer thread that commits in batches (every 2 s or 200
rows). Reads use short-lived per-thread connections. `flush()` exists for tests and for shutdown.
**Cost.** A crash can lose up to about 2 seconds of measurements. The ring buffer still holds them for the
running process.

## ADR-003: Keep the flat module layout
**Context.** The brief suggests many subpackages. The existing package is a flat set of small modules.
**Decision.** New features are new flat modules (`storage.py`, `incidents.py`, `oiif.py`, `readiness.py`,
`repairs.py`, `service.py`, `reports.py`, `layers.py`). Declarative data lives in `internet_monitor/profiles/`.
A module is promoted to a subpackage only when it outgrows one file.
**Cost.** The tree does not match the brief's proposed layout; it matches the existing code.

## ADR-004: No `jsonschema` dependency for OIIF
**Context.** OIIF needs a published JSON Schema, but adding a validator package for one format is heavy.
**Decision.** Publish a standard Draft 2020-12 schema in `schemas/incident/` for third parties, and validate in
the app with a small built-in validator that covers the keywords the schema uses (type, required, enum,
properties, items, additionalProperties, minimum, pattern). A test checks that the schema uses only those
keywords.
**Cost.** The built-in validator is not a general JSON Schema implementation.

## ADR-005: The dashboard works offline
**Context.** A network monitor must load when the network is down.
**Decision.** Vendor Chart.js 4.4.0 (MIT) into `src/vendor/`, drop Google Fonts in favour of a system font
stack (Inter and JetBrains Mono are still used when installed locally), and remove external hosts from the CSP
`script-src`, `style-src` and `font-src`.
**Cost.** About 200 KB more in the package. Fonts look slightly different on machines without Inter.

## ADR-006: Gaps are not outages
**Context.** A laptop that sleeps for 8 hours must not report an 8-hour outage.
**Decision.** The collector records a monitoring gap whenever the time between samples exceeds 3× the interval
(sleep, suspend, stopped process). Gaps are stored in `coverage`, shown in timelines, and excluded from uptime
and incident durations. An incident open when a gap starts is closed as `unknown` at the gap start.
**Cost.** A real outage that coincides with sleep is not counted. That is the honest result.

## ADR-007: Deterministic incident detection with hysteresis
**Context.** Per-sample alerts flap and repeat.
**Decision.** Each detector has an open condition (N consecutive bad samples) and a close condition (M
consecutive good samples). One record exists per ongoing problem; evidence is appended, not re-alerted. Root
cause is a list of hypotheses, each with supporting and contradicting evidence and a rule-based confidence. No
model is involved.
**Cost.** Thresholds need tuning; they are configurable.

## ADR-008: Repairs are a fixed catalog with a two-step, token-guarded flow
**Context.** Repairs change the system. The API must never become a remote shell.
**Decision.** Each repair is a Python entry with a fixed argument list per OS. `prepare` returns a single-use
token valid for 5 minutes plus the baseline and impact; `execute` needs the token and `confirm: true`. Repairs
never run automatically. Every attempt is recorded with before and after measurements. Repairs that need
admin rights say so and are not attempted with elevation by the app.
**Cost.** Users who want more repairs must wait for catalog entries; there is no free-form command.

## ADR-009: Application readiness measures endpoints, not applications
**Context.** The app cannot measure a Teams call or a git push without credentials.
**Decision.** Profiles list public endpoints and the checks to run (DNS, TCP connect, TLS handshake, HTTPS
status). Results are labelled *synthetic endpoint checks*, each profile states its limitations, and a score is
only shown when every required check ran.
**Cost.** A green score does not prove the application works, and the UI says so.

## ADR-010: P1/P2 integrations are optional extras
**Context.** MCP, FastAPI/PostgreSQL and AI SDKs are large.
**Decision.** They go behind optional extras (`.[mcp]`, a separate `community_server/` project) and are imported
lazily. The core install stays at one dependency.
