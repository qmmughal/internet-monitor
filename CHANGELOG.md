# Changelog

All notable changes to Internet Monitor are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Added
- **Performance Reports & Peak-Hour Analysis** (`performance.py`, Milestone 2.6 / Quality Passport):
  - **24 h / 1d / 2d / 3d / Weekly (7d) / 30d / 90d reports** combining **real Cloudflare download/upload speed tests** with **continuous ongoing adapter download/upload monitoring, latency, DNS, packet loss and Wi-Fi signal**.
  - **Peak time vs. normal time analysis**: 24-hour-of-day profile comparing peak usage hours, peak congestion / slowest speed hours, normal median baselines and best off-peak hours, plus multi-day daily breakdowns and Quality Passport reliability scores/grades (with monitoring gaps excluded).
  - **Persistent speed test history** (SQLite migration 3: `speedtests` table) and **opt-in scheduled real speed tests** (`speedtest.scheduled_enabled`, off by default, configurable interval/budget and battery-skip).
  - **API & CLI**: `GET /api/v1/reports/performance`, `GET /api/v1/reports/performance/export` (HTML, PDF, Markdown, CSV, JSON), `GET /api/v1/speedtest/history`, `GET/POST /api/v1/speedtest/schedule`, and `internet-monitor report --period 24h|2d|3d|7d`.
  - **Dashboard page**: new **Reports** section (`src/js/reports.js`) with period switcher, interactive dual-axis speed + network parameter timeline chart, 24-hour peak-vs-normal chart, daily table, speed test log, exports and schedule controls.

## [2.0.0] — 2026-12-04

Internet Monitor 2.0 keeps a durable record of your connection, explains incidents with evidence, checks
whether the services you rely on are reachable, and applies repairs only after you confirm, then measures whether
they helped. Existing 1.x commands, API routes and configuration keep working.

### Added
- **Live Speed** view: the real download and upload rate on your adapter, updated every second, from
  the OS byte counters. It sends no test traffic. It shows peak, a 1-minute average, data used this
  session, the share of the adapter's link speed and a 2-minute chart. You can pick the active
  connection, all adapters or one adapter, and switch between Mbps and MB/s.
- `GET /api/v1/traffic/live`: interface rates with their own counter baseline, so polling every second
  does not change the rates in `/api/v1/status`.
- **Persistent history** (`storage.py`): SQLite in WAL mode with migrations, batched writes, retention tiers
  (raw 7 days, minute 30, hourly 180, daily 365), roll-ups, a 500 MB cap, online backup, export/import and
  recovery from a corrupt file. History, events and alerts survive restarts. `internet-monitor db
  status|backup|export|import|maintain`.
- **Monitoring gaps**: sleep, shutdown or a stopped monitor are recorded as gaps (`/api/v1/coverage`), never as
  outages. Interface changes (Wi-Fi ↔ Ethernet ↔ VPN) are recorded as events.
- **Network Black Box** (`incidents.py`): deterministic incident detection with hysteresis, a lifecycle,
  suppression of symptoms caused by a lower layer, and hypotheses with supporting and contradicting evidence.
  API `/api/v1/incidents…`, CLI `internet-monitor incidents list|show|replay|export|validate|import`, dashboard
  page with a synchronized replay chart and incident comparison.
- **Open Internet Incident Format (OIIF) 1.0**: JSON Schema, example, built-in validator, redaction by default
  ([docs/OIIF.md](docs/OIIF.md)). Incident reports in JSON, Markdown, HTML and CSV.
- **Application Readiness** (`readiness.py`): 18 declarative profiles, synthetic DNS → TCP → TLS → HTTPS checks,
  transparent scoring, custom profiles, history. API `/api/v1/applications/…`, CLI `internet-monitor
  readiness`, dashboard page ([docs/READINESS.md](docs/READINESS.md)).
- **Verified Repairs** (`repairs.py`): fixed catalog, prepare → confirm with a single-use token → execute →
  re-measure → compare → record, with rollback where possible. Admin-only and router-level repairs are
  guided steps. API `/api/v1/repairs…`, CLI `internet-monitor repair`, dashboard page.
- **Background service**: `internet-monitor service install|uninstall|status` (systemd user unit, macOS
  LaunchAgent, Windows Startup folder or Task Scheduler), no admin rights. `serve --log-file`.
- `internet-monitor doctor` checks the installation. `GET /api/v1/health`, `/api/v1/storage`,
  `/api/v1/history/aggregates`.
- **Captive portal incidents**: when the TCP or DNS probe fails, one plain-HTTP request to a connectivity-check
  URL tells a sign-in page (hotel, airport, guest Wi-Fi) from a real outage. A portal opens one `captive_portal`
  incident instead of outage and DNS incidents.
- **VPN degradation incidents**: high latency while the active interface is a VPN is reported as
  `vpn_degradation`, with VPN-specific hypotheses.
- **Routing change events**: a change of default gateway is recorded as a `routing_change` event and appears in
  incident timelines.
- **PDF incident reports** (`--format pdf`, and a PDF link on the Black Box page), written without extra
  dependencies, with the same facts and causes sections as the other formats.
- **Readiness trend chart**: score per check over the last 7 days, per profile.
- UPnP forwards removed from Security Center are recorded in the repair history, verified against the router's
  own list of forwards.
- **Battery-aware sampling**: on battery power the collector samples half as often (`collector.battery_factor`,
  default 2; 1 turns it off). The monitoring-gap threshold follows the interval in use.
- Database migration 2 adds the `captive` column to `samples`; databases created by pre-releases upgrade on start.

### Changed
- **The dashboard works offline**: Chart.js 4.4.0 is bundled in `src/vendor/` (MIT licence included) and web
  fonts were replaced by a system font stack. The Content Security Policy no longer allows any CDN.
- **UPnP exposure wording**: a port forward is reported as *configured* with an `exposure` of `potential`,
  `unlikely`, `upstream` or `unknown`. It is no longer described as reachable from the internet, since the check
  does not test that from outside.
- `serve` stops cleanly on SIGTERM, so service managers do not corrupt the database (tested on Linux in CI).

### Fixed
- Repair preconditions checked the real operating system instead of the platform being planned for, so Linux
  checks could run during Windows or macOS planning.

### Known limitations
- Installing the background service and the DNS flush, DHCP renew and adapter restart repairs are covered by
  automated tests but have not yet been run on real machines. The generated systemd unit passes
  `systemd-analyze verify`.
- The troubleshooter (`diagnose`) keeps its 1.x stages; the full layered model is planned for 2.1.
- Metered connections are not detected yet; only battery power slows sampling.

---

## [1.3.0] — 2026-11-29

**Renamed from WiFi Monitor to Internet Monitor.** The command is now `internet-monitor` and the Python
package `internet_monitor`. `wifi-monitor`, `cli/wifi-monitor.py`, `WIFI_MONITOR_*` environment variables
and an existing `wifi-monitor` config folder keep working. Prometheus metrics are now `internet_monitor_*`,
the API header is `X-Internet-Monitor` and MQTT topics default to `internet_monitor/…`.

Focus: monitor internet of any kind, and show which apps use it.

### Added
- **Security Center** (Security page, `security`): attack signs (ARP-spoofing indicators, open evil-twin
  Wi-Fi, DNS redirection of non-existent names), internet exposure (UPnP status and every router port
  forward, public IP / double NAT / CGNAT), risky services on devices and this computer (Telnet, FTP, RDP,
  VNC, RTSP cameras, MQTT, databases, unencrypted router admin), firewall state and DNS servers. Every
  finding has evidence, why it matters and fix steps; copyable fix commands; one-click removal of a listed
  UPnP port forward; score, category tabs, nav badge and alerts.
- **Device identification** (`devices --identify`, Devices page): names via mDNS, NetBIOS and reverse DNS,
  ~25 common service ports and web-page titles; device type (router, phone, tablet, computer, TV, speaker,
  printer, camera, console, NAS, IoT, VM) with confidence and reasons; set the type yourself (`--type`);
  Rename / Type / Open / Forget on each card; type filter chips and sorting; "This computer" listed;
  one-click MAC vendor list download (`--update-vendors`).
- **Themes**: System, Dark, Light, Midnight, Ocean, Arctic and Sand; charts recolour with the theme.
- **Live view**: the whole dashboard on one screen; `?view=live&theme=…` for bookmarks and wall displays.
- **start.bat / stop.bat** to start and stop the app by double-click on Windows.
- Project website with a live demo, detailed README with screenshots and FAQ, `llms.txt`, `CITATION.cff`.
- **Any connection type**: live download/upload per interface (Wi-Fi, Ethernet, VPN, mobile, virtual),
  primary-interface detection; throughput recorded in history, stats, CSV, Prometheus, MQTT and hub.
- **Per-app usage** (`apps`, Apps & Traffic page): bytes downloaded/uploaded per app over any period and
  per-app rates now — Windows via the system usage records (no admin), Linux via `ss`, macOS via `nettop`.
- **Live connections per app** (`connections`): remote addresses, services, states, listening ports.
- **Wi-Fi adapter health** on Windows: broken driver (Device Manager code), disabled adapter, Wi-Fi off.
- Diagnostics report network activity and the busiest apps, and link heavy traffic to latency problems.
- Dashboard: Network Activity card with live chart; new Apps & Traffic page; status shows the active
  connection of any type.

### Fixed
- `pip install .` (non-editable) did not include the dashboard files, so the dashboard answered
  "not found"; they now ship inside the package.
- Page titles no longer include the sidebar badge count.

### Fixed (from testing on real Wi-Fi hardware)
- Windows: request a fresh Wi-Fi scan before listing access points; some USB adapters do not
  scan in the background, so the cached list held only the connected network.
- Channel advice no longer suggests moving onto a channel used by access points that are probably
  your own (same router brand); a 1/6/11 layout across your access points is recognised.
- `security` confirms WPA2 is fine instead of saying nothing; healthy diagnostics include the Wi-Fi link.
- Dashboard fills the channel map automatically in live mode.

### Changed
- `psutil` is now a dependency.
- `status` exits 0 when online through any connection, even without Wi-Fi.

## [1.2.0] — unreleased (shipped as part of 1.3.0)

Focus: everything beyond the core, except a database and an MCP server (deliberately out of scope).

### Added
- **History & anomalies** (`serve`, `history`, `alerts`): background collector, in-memory history
  with retention, rolling stats/percentiles, baseline vs previous hour, explainable rules (sudden
  signal drop, sustained weak signal, latency spikes, router packet loss, slow DNS, disconnects,
  repeated disconnects), alert acknowledge/clear, roaming and network-change events, CSV/JSON export.
- **Throughput test** (`speedtest`, dashboard): real download/upload against Cloudflare with a data cap.
- **Channel analysis** (`channels`, scanner page): weighted neighbour scores and transparent
  recommendations; withheld for simulated data.
- **Wi-Fi generation** (Wi-Fi 4/5/6/6E/7) and channel width from OS evidence; MLO reported as unavailable.
- **Device discovery** (`devices`, devices page): passive neighbour table, opt-in bounded /24 sweep,
  known devices with friendly names, new-device alerts, randomized-MAC detection, local OUI lookup.
- **Security observations** (`security`): open/WEP/TKIP networks, router MAC change, ARP anomalies.
- **Signal survey** (`survey`, history page): record signal per location and list weak spots.
- **Explanations** (`ask`, dashboard): rule-based by default; optional AI via the Anthropic SDK
  (`claude-opus-5-5`, structured output, refusal fallbacks) or any OpenAI-compatible/local model,
  with redaction, prompt-injection defences, schema validation and preview.
- **Distributed monitoring**: `hub` with hashed, revocable, role-separated tokens and TLS; `agent`
  with identifier stripping and bounded queue; Prometheus `/metrics`; MQTT with Home Assistant discovery.
- Docs: AI, DISTRIBUTED, CONFIG; `.env.example`.

### Fixed
- TCP latency to a hostname re-resolved DNS on every sample, inflating latency and jitter.
- Opening the dashboard directly on `#history`/`#alerts` loaded before the data source was known.
- HTML validation: button types, accessible names for icon buttons, table header scopes, `rel="noopener"`.

## Unreleased — trustworthy core (PR #1)

Focus: trustworthy measurements. Every value now carries its provenance
(`live` / `estimated` / `simulated` / `unavailable`) and nothing is fabricated.

### Added
- `internet_monitor` Python package (standard library only; Rich optional) with per-OS providers:
  Windows `netsh` (multi-interface, `Rssi`, Location-permission and locale detection),
  Linux `nmcli` + `iw`, macOS `system_profiler` (replaces the removed `airport`).
- Connectivity troubleshooter (`internet-monitor diagnose`): link → router (ICMP + TCP fallback)
  → DNS → HTTPS (captive-portal detection) → TCP latency/jitter, with findings that state
  evidence, likely cause, next step and confidence.
- CLI subcommands `status`, `scan`, `diagnose`, `monitor`, `capabilities`, `serve`;
  `--json` output, `--demo` mode, exit codes. v1.0 flags still work.
- `internet-monitor serve`: loopback-only dashboard server and read-only `/api/v1` API
  (DNS-rebinding protection, no CORS, CSP, path-traversal protection).
- Dashboard: live data via the local API, demo-mode banner, Connectivity Check card,
  provenance column in history and exports, crowded-channel alert (AP count).
- pytest suite (OS output fixtures, diagnostics scenarios, CLI, server) and JS tests that load
  the shipped modules, including XSS regression tests.
- Docs: CAPABILITIES, INSTALLATION, TROUBLESHOOTING, PRIVACY, IMPLEMENTATION_PLAN.

### Fixed
- CLI silently showed simulated signal and the fabricated SSID `WiFi_Network` when no
  Wi-Fi reading was available; it now reports the reason.
- CLI `--export` always reported "no data" (it ran in a fresh process).
- CLI `--scan` printed a hard-coded fake network list; it now reads the OS scan list.
- Dashboard showed random IP, MAC and gateway as if real.
- Latency test substituted random numbers when requests failed; jitter was random.
- 5 GHz channel→frequency conversion was wrong (ch 36 showed 5.000 GHz instead of 5.180 GHz).
- SSIDs, device names and alert text were inserted as raw HTML (XSS once real SSIDs are shown).
- CSV export did not escape quotes and allowed spreadsheet formula injection.
- Signal charts grew without bound because they had no fixed height.
- CI could not pass (`npm ci` without a lockfile, ESLint without a config).

### Changed
- Download/upload "speed test" numbers were always random. They are now shown only in
  demo mode, labelled *simulated*; with live data throughput is reported as not measured.
- Device discovery was always simulated. Demo mode still shows labelled simulated devices;
  live mode states that the feature is not implemented yet.
- Dashboard history uses a new storage key; v1 history (no provenance) is discarded.
- Python 3.9+ required (was 3.8).

---

## [1.0.0] — 2025-01-01

### Added
- 🎉 Initial release
- Real-time signal dashboard with animated RSSI gauge
- Signal history chart with configurable time range (1 min – 1 hr)
- Network scanner: SSID, BSSID, band, channel, security, signal quality
- Channel heatmap with interference detection
- Device discovery with MAC vendor lookup
- Speed test: download, upload, latency, jitter with animated speedometer
- Smart alert engine: weak signal, new device, congestion, high latency rules
- Signal history export: CSV and JSON formats
- Dark / Light mode with system preference detection
- LocalStorage-based history persistence (up to 500 entries)
- Python CLI tool with rich terminal output
- Toast notification system
- Responsive layout for mobile, tablet, and desktop
- GitHub community files: CONTRIBUTING, CODE_OF_CONDUCT, SECURITY, issue templates
- GitHub Actions CI workflow
- Unit test foundation

### Technical Details
- Zero runtime dependencies in production (Chart.js loaded via CDN)
- Modular JavaScript architecture (6 modules + main app controller)
- CSS custom properties design system with full dark/light theme support
- EventBus publish/subscribe for loose module coupling

---

[Unreleased]: https://github.com/qmmughal/internet-monitor/compare/v2.0.0...HEAD
[2.0.0]: https://github.com/qmmughal/internet-monitor/compare/v1.3.0...v2.0.0
[1.3.0]: https://github.com/qmmughal/internet-monitor/releases/tag/v1.3.0
[1.0.0]: https://github.com/qmmughal/internet-monitor/releases/tag/v1.0.0
