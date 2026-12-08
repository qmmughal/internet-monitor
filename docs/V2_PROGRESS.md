# Internet Monitor 2.0: progress tracker

The persistent record of implementation state, kept up to date so that any session can resume. Plan:
[V2_IMPLEMENTATION_PLAN.md](V2_IMPLEMENTATION_PLAN.md) · design: [V2_ARCHITECTURE.md](V2_ARCHITECTURE.md) ·
decisions: [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md) · coverage of the brief:
[V2_FEATURE_MATRIX.md](V2_FEATURE_MATRIX.md).

## Current state (2026-12-04): 2.0.0 released

All four P0 milestones (2.0–2.3) are implemented, with automated tests, CLI, API, dashboard pages and
documentation. Version `2.0.0` is tagged `v2.0.0` and pushed to `main`, with a GitHub release, an updated
website and a refreshed dashboard demo. It is not published to PyPI.

### Test results for the release
- Windows 11, Python 3.12: `python -m pytest -q` → all passed (the SIGTERM test is skipped on Windows).
- Linux container (`python:3.9-slim` and `python:3.12-slim`, Docker): full suite → all passed, including the
  SIGTERM test that starts a real `serve` process. This run found and fixed a bug: repair preconditions checked
  the real OS instead of the planned platform.
- `node tests/unit.test.js`, `node --check` on every `src/js/*.js`, `npx html-validate@8 src/index.html`: ok.
- `systemd-analyze verify` (systemd 255, Ubuntu 24.04 container) on the generated user unit: ok.
- Real end-to-end on Windows 11 (temporary data folder, port 8799): history persistence and restart gaps,
  readiness checks (GitHub 91, PyPI 98, Teams 84–85), the trend chart rendered with those scores in headless
  Edge, settings-reset repair with a single-use token, Host and header protections, offline assets with CSP `'self'`.

### Milestone status

| Milestone | Status | Open items (2.0.x / 2.1) |
|---|---|---|
| 2.0 Foundation | done | Install the background service on real Windows, Linux and macOS machines and reboot; detect metered connections; review the remaining 1.x measurement providers |
| 2.1 Network Black Box | done | Incidents for application failures and security changes; the `investigating` state is defined in OIIF but not used |
| 2.2 Diagnostics / Readiness | done for readiness | Restructure `diagnose` into the full layered model (planned for 2.1) |
| 2.3 Verified Repairs | done | Run DNS flush, DHCP renew and adapter restart on real machines (they change the system, so they were not run unattended) |
| 2.4–2.5, 2.7–2.10 | not started | MCP server, community network, digital twin, IoT, plugin SDK, AI engineer: later 2.x releases |
| 2.6 Quality Passport (Performance Reports) | done | 24 h / 1d / 2d / 3d / weekly (7 d) / 30 d / 90 d reports combining real Cloudflare speed tests + continuous monitoring, peak-vs-normal hour analysis, exports (HTML/PDF/MD/CSV/JSON), opt-in scheduled speed tests, dashboard Reports page, CLI `report` |

### Validation still needed (cannot be done from the development machine)
1. `internet-monitor service install` on Windows, a Linux desktop with systemd, and macOS; log out and in (or
   reboot) and check `service status` and `/api/v1/health`; then `service uninstall`.
2. `internet-monitor repair run dns_flush`, then `repair verify`, on each OS; `dhcp_renew` and
   `adapter_restart` on a machine where a short disconnect is acceptable.
3. Open an exported PDF report in a PDF viewer.
4. A captive portal (hotel or guest Wi-Fi) and a VPN on real networks, to confirm the detectors in the field.

### Known limitations
- The Windows Startup-folder service does not restart after a crash (`--method task` does, but may need admin).
- `ipconfig /renew` may need administrator rights on some Windows setups; then the attempt is recorded as failed
  with the system's message, and nothing else is changed.
- Readiness measures service endpoints, not the applications themselves (UDP media is not tested).
- Incident detection needs `serve` running; the CLI reads what was recorded.
- `internet-monitor doctor` (run once during development, before it was fixed to only look) created an empty
  database in the development machine's configuration folder. Current `doctor` never creates files.

## How to resume
1. `python -m pytest -q` and `node tests/unit.test.js` must pass.
2. Work through "Validation still needed", recording results in the feature matrix.
3. Then milestone 2.4 (MCP server as the optional extra `.[mcp]`) or 2.5 / 2.7+.
