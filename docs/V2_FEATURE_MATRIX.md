# Internet Monitor 2.0: feature matrix

Status of every area of the 2.0 brief. **Done** means implemented, tested and documented; **partial** names
the gap; **existing** means present since 1.x and reused; **not started** means no code yet.
Platform column: W = Windows, L = Linux, M = macOS. "Unit" = covered by automated tests with mocked OS
output; "real" = also run on real hardware (only Windows 11 so far); "Linux container" = the full test suite
run in Docker (`python:3.9-slim`, `python:3.12-slim`), which is real Linux but not a desktop with Wi-Fi.

## Phase 1: Foundation

| Feature | Status | Platforms | Validation |
|---|---|---|---|
| SQLite storage (WAL, migrations, batched writes, thread safety) | done | W L M | unit; real on W; Linux container |
| Retention tiers 7/30/180/365 d, roll-ups, size cap | done | W L M | unit |
| Backup, export/import, corrupt-file recovery | done | W L M | unit; CLI real on W |
| History survives restarts | done | W L M | real on W (hard kill + restart) |
| Monitoring gaps (sleep/shutdown ≠ outage) | done | W L M | unit; real on W (restart gap) |
| Interface change events (Wi-Fi/Ethernet/VPN) | done | W L M | unit |
| Background service (systemd user, LaunchAgent, Startup folder / Task Scheduler) | partial: never installed for real | W L M | unit; dry run on W; unit file passes `systemd-analyze verify`; plist parses |
| Graceful SIGTERM shutdown | done | L M (W: Ctrl+C) | real server process in Linux container (Python 3.9 and 3.12); CI on macOS |
| Offline dashboard (vendored Chart.js, no web fonts, CSP `'self'`) | done | all | real on W |
| UPnP exposure: configured vs potential vs unknown (never "verified") | done | W L M | unit |
| Measurement accuracy review of all providers | partial: UPnP wording fixed; other providers unchanged from 1.x | | |
| Adaptive sampling | partial: battery done; metered connections not detected | W L M | unit |

## Phase 2: Network Black Box

| Feature | Status | Validation |
|---|---|---|
| Detection: internet outage, router unreachable, Wi-Fi disconnect, DNS failure, slow DNS, packet loss, high latency, weak signal, saturation | done | unit (fault simulation with synthetic samples) |
| Detection: captive portal, VPN degradation | done | unit (fault simulation) |
| Routing change (default gateway change) | done as an event, not an incident | unit |
| Detection: app-specific failures, security changes | not started (readiness and Security Center report these, but they do not open incidents) | |
| Hysteresis, one incident per problem, relapse handling, layer suppression | done | unit |
| Lifecycle detected → ongoing → recovered → resolved / unknown | done (`investigating` is defined in OIIF but not used) | unit |
| Hypotheses with supporting/contradicting evidence, rule-based confidence | done | unit |
| Pre/post windows, baseline, peak, coverage | done | unit |
| Replay timeline (API, CLI, dashboard chart) and comparison | done | API unit; dashboard checked in headless-Edge screenshots |
| OIIF 1.0 schema, validator, example, redaction, import/export | done | unit |
| Reports: JSON, Markdown, HTML, CSV, PDF | done | unit (PDF structure and cross-reference table checked; not yet opened in a PDF viewer) |

## Phase 3: Root-cause analysis

| Feature | Status |
|---|---|
| Staged troubleshooter (link, gateway, DNS, HTTPS, latency) | existing (`diagnostics.py`) |
| Multiple hypotheses for incidents | done (`incidents._hypotheses`) |
| Full 12-layer model with TLS/TCP layers and community layer in `diagnose` | partial: TCP/TLS/HTTPS layers exist in readiness checks; `diagnose` itself not yet restructured |

## Phase 4: Application Readiness

| Feature | Status | Validation |
|---|---|---|
| 18 built-in profiles (Teams, Zoom, Meet, video calls, GitHub, GitLab, Azure DevOps, Docker, PyPI, npm, NuGet, SSH, VPN, gaming, streaming, OpenAI, Anthropic, cloud APIs) | done | unit; 5 profiles (GitHub, Teams, PyPI, Docker, Anthropic API) run for real on W |
| Custom profiles with strict validation | done | unit |
| Transparent, reproducible scoring | done | unit |
| History and trends | done (7-day trend chart) | unit; headless-Edge screenshot with real scores on W |
| Dashboard page | done | headless-Edge screenshot on W |

## Phase 5: Verified Repairs

| Feature | Status | Validation |
|---|---|---|
| Catalog: DNS flush, DHCP renew, adapter restart, settings reset, DNS change (guided), router restart (guided), UPnP removal (Security Center, recorded in repair history) | done | unit |
| Prepare → confirm (single-use token) → execute → verify → record → rollback | done | unit; settings-reset repair real on W |
| Admin-only repairs offered as guided steps, never elevated | done | unit |
| Dashboard page with before/after | done | headless-Edge screenshot on W |
| Real execution of DNS flush / DHCP renew / adapter restart | pending: not run on real machines (they change the system) | |

## Phases 6–12

| Phase | Status | Notes |
|---|---|---|
| 6 MCP server | not started | Planned as optional extra `.[mcp]`; the `mcp` SDK is not installed here |
| 7 Community Network | not started | Existing `hub.py` is the starting point |
| 8 Internet Quality Passport | done | Performance Reports & Peak-Hour Analysis (`performance.py`) over 24 h–90 d combining real Cloudflare speed tests + continuous ongoing monitoring, exports (HTML/PDF/MD/CSV/JSON), opt-in scheduler, dashboard Reports page, CLI `report` |
| 9 Network Digital Twin | not started | Device scans are now stored (`device_scans`) |
| 10 IoT security intelligence | not started | Security runs are now stored (`security_runs`) |
| 11 Community profiles and plugin SDK | partial | Declarative application profiles exist; no plugin SDK |
| 12 AI Network Engineer | not started | Existing optional `ai.py` unchanged |
| Performance profiles (Lightweight / Balanced / Deep) | not started | |
| Dashboard simplified/advanced modes | not started | |

## API, CLI

New API endpoints are listed in [ARCHITECTURE.md](ARCHITECTURE.md#local-api-internet-monitor-serve). New CLI
commands: `incidents`, `readiness`, `repair`, `service`, `db`, `doctor`, plus `serve --log-file`.
