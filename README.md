<p align="center">
  <img src="https://raw.githubusercontent.com/qmmughal/internet-monitor/main/src/assets/logo.svg" alt="Internet Monitor logo" width="80" />
</p>

<h1 align="center">📡 Internet Monitor</h1>

<p align="center">
  <strong>Free, open-source network monitor and home-network security scanner for Windows, Linux and macOS.</strong><br/>
  See which apps use your internet, analyze your Wi-Fi, discover every device on your network, find open ports
  and risky services, and fix connection problems. Local-first, no account, no telemetry.
</p>

<p align="center">
  <a href="https://github.com/qmmughal/internet-monitor/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/qmmughal/internet-monitor/ci.yml?branch=main&style=flat-square&label=tests" alt="Tests"/></a>
  <a href="https://github.com/qmmughal/internet-monitor/stargazers"><img src="https://img.shields.io/github/stars/qmmughal/internet-monitor?style=flat-square&color=38bdf8" alt="GitHub stars"/></a>
  <img src="https://img.shields.io/badge/python-3.9%2B-3776ab?style=flat-square&logo=python&logoColor=white" alt="Python 3.9+"/>
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-475569?style=flat-square" alt="Windows, Linux, macOS"/>
  <a href="https://github.com/qmmughal/internet-monitor/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-green?style=flat-square" alt="MIT license"/></a>
  <a href="https://github.com/qmmughal/internet-monitor/issues"><img src="https://img.shields.io/github/issues/qmmughal/internet-monitor?style=flat-square&color=f59e0b" alt="Issues"/></a>
</p>

<p align="center">
  <a href="https://qmmughal.github.io/internet-monitor/">Website</a> ·
  <a href="https://qmmughal.github.io/internet-monitor/demo/">Live demo</a> ·
  <a href="https://github.com/qmmughal/internet-monitor/blob/main/docs/USAGE.md">Usage guide</a> ·
  <a href="https://github.com/qmmughal/internet-monitor/blob/main/docs/INSTALLATION.md">Install</a> ·
  <a href="#-faq">FAQ</a>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/qmmughal/internet-monitor/main/docs/images/dashboard.png" alt="Internet Monitor dashboard: Wi-Fi signal strength, signal history, gauge and connection info" width="900"/>
</p>

---

## Contents

- [Why Internet Monitor](#-why-internet-monitor)
- [Features](#-features)
- [Screenshots](#-screenshots)
- [Quick start](#-quick-start)
- [Commands](#-commands)
- [Use cases](#-use-cases)
- [Platform support](#-platform-support)
- [Privacy and safety](#-privacy-and-safety)
- [FAQ](#-faq)
- [Architecture](#-architecture) · [Development](#-development) · [License](#-license)

## 💡 Why Internet Monitor

Most network tools do one job: a bandwidth meter, a Wi-Fi analyzer, a LAN scanner or a port
checker. Internet Monitor brings them together in **one dashboard and one command-line tool** that runs
entirely on your own computer:

- **Any connection:** Wi-Fi, Ethernet, VPN, mobile tethering and virtual adapters.
- **Explainable:** every finding shows its evidence. Every value is labelled `live` (read from the
  OS), `estimated`, `simulated` (demo mode only) or `unavailable` with the reason. It never fills a
  gap with made-up numbers.
- **Safe by default:** passive unless you ask. Device identification and network sweeps are opt-in,
  and the dashboard API listens on `127.0.0.1` only.
- **No install hassle:** pure Python (3.9+) plus `psutil`. No admin rights, no build step, no account.

## ✨ Features

### 🗃️ Network Black Box, readiness and verified repairs (new in 2.0)
- **Network Black Box**: every outage, slowdown, captive portal (hotel or guest Wi-Fi sign-in page) and VPN problem
  becomes an incident with its measurements, the normal values
  before it, and suspected causes listed with the evidence for and against each. Replay it on a timeline,
  compare incidents, and export a report for your ISP (PDF, HTML, Markdown, CSV or
  [OIIF](https://github.com/qmmughal/internet-monitor/blob/main/docs/OIIF.md) JSON, with network names and addresses removed). Sleep and shutdown are recorded as
  monitoring gaps, never as outages.
- **Application Readiness**: can Teams, Zoom, Meet, GitHub, GitLab, Azure DevOps, Docker, PyPI, npm, NuGet, SSH,
  OpenAI or Anthropic APIs be reached from here, and how fast? Transparent scores from DNS, TCP, TLS and HTTPS
  checks, with each profile's limits stated. Add your own services as JSON ([guide](https://github.com/qmmughal/internet-monitor/blob/main/docs/READINESS.md)). Scores are kept so you can see the trend.
- **Verified Repairs**: safe fixes (clear the DNS cache, renew DHCP, …) that run only after you confirm, then
  measure before and after to show whether they helped. Admin-level fixes are shown as steps, never run for you.
- **History on disk**: measurements are kept in a local SQLite database (7 days of detail, up to a year of
  summaries, capped at 500 MB) and survive restarts. `internet-monitor service install` runs it at login
  without admin rights.
- **Works offline**: the dashboard no longer loads anything from the internet. On battery power it samples less
  often.

### 📶 Internet & bandwidth monitoring
- Live **download/upload speed** for any connection type, per network interface.
- **Which apps use the most internet**: data per app for right now, 5 minutes, 1 hour, 24 hours or 7 days
  (Windows without admin, Linux via `ss`, macOS via `nettop`).
- **Live connections per app**: which programs are talking to which servers right now.
- **Speed test**: download/upload throughput against Cloudflare, with a data cap.

### 📊 Performance Reports & Peak-Hour Analysis
- **24-hour, multi-day (1d / 2d / 3d) and weekly (7d / 30d / 90d) reports** combining **real Cloudflare download/upload speed tests** with **continuous ongoing monitoring** (adapter download/upload rates, router/internet latency, DNS lookup time, packet loss and Wi-Fi signal).
- **Peak time vs. normal time**: groups measurements by hour of day (`00:00–23:00`) to highlight peak usage hours, peak congestion / slowest speed hours, normal median baselines and quiet off-peak hours, with interactive overlay charts and daily breakdowns.
- **Opt-in scheduled real speed tests**: disabled by default so no background data is used without consent; configurable interval, data budget and battery-skip rule (`POST /api/v1/speedtest/schedule`).
- **Offline exports & CLI**: export reports in HTML, PDF, Markdown, CSV or JSON from the dashboard or via `internet-monitor report --period 7d`.

### 📡 Wi-Fi analyzer
- Signal strength (dBm, RSSI), SSID, BSSID, band, channel, frequency, link rate, security, and
  Wi-Fi generation (Wi-Fi 4/5/6/6E/7) with channel width.
- Nearby access points, **channel congestion analysis** and a transparent best-channel recommendation.
- **Signal survey**: walk from room to room to find weak spots.
- Wi-Fi adapter health on Windows (broken driver, adapter disabled, radio off).

### 🖥️ Device discovery (LAN scanner)
- Lists every device on your local network from the neighbour (ARP) table. An active ping sweep is opt-in.
- **Identify** works out what each device is. It finds names (mDNS, NetBIOS, DNS), open services
  (printer, Chromecast, AirPlay, SMB, RDP, SSH…) and web-page titles, then guesses the **device type**
  (router, phone, tablet, computer, TV, speaker, printer, camera, console, NAS, smart home / IoT, virtual
  machine) with a confidence level and the reasons.
- MAC vendor lookup (one-click download of the public IEEE list), known-device names, your own type
  overrides, and **new-device alerts**.

### 🛡️ Security Center (home-network security scanner)
- **Attack signs:** ARP spoofing indicators (router MAC changed, one MAC claiming several addresses),
  open **evil-twin** look-alikes of your Wi-Fi, and **DNS redirection / hijacking** of non-existent names.
- **Internet exposure:** detects **UPnP** on the router and lists every **port forward** it reports
  (a configured forward is shown as *potentially* reachable, never as verified). Also detects **public IP, double NAT or carrier-grade NAT (CGNAT)**.
- **Risky services** on your devices and this computer: Telnet, FTP, Remote Desktop (RDP), VNC,
  unencrypted router admin pages, IP camera streams (RTSP), MQTT, exposed databases.
- **This computer:** firewall state and every service accepting network connections, with process names.
- **Wi-Fi & DNS:** encryption (Open/WEP/WPA/WPA2/WPA3) and unrecognised DNS servers (DNS changers).
- Each issue comes with **evidence, why it matters and step-by-step fixes**. Fix commands can be copied,
  and one click removes an unwanted UPnP port forward. You also get a security score and alerts.

### 🩺 Diagnostics, history & alerts
- **Connectivity troubleshooter:** link → router → DNS → HTTPS → latency, with findings, evidence,
  likely cause, next step and confidence.
- History with percentiles and baselines, **explainable anomaly alerts** (signal drops, latency spikes,
  slow DNS, packet loss, disconnects), roaming and disconnect events, CSV/JSON export.
- Plain-language answers to "why is my internet slow?". Rule-based by default; AI (Claude or any
  OpenAI-compatible or local model) is optional and off by default.

### 🎛️ Dashboard & integrations
- Browser dashboard with **7 themes** (System, Dark, Light, Midnight, Ocean, Arctic, Sand) and a
  one-screen **Live view** for a second monitor or wall display.
- **Prometheus `/metrics`**, **MQTT with Home Assistant discovery**, and a multi-machine **hub + agents**
  with token authentication.
- Every command supports `--json` for scripts.

## 📸 Screenshots

| Live view (one screen, Midnight theme) | Device discovery with types |
|---|---|
| <img src="https://raw.githubusercontent.com/qmmughal/internet-monitor/main/docs/images/liveview.png" alt="Live view: the whole internet monitor dashboard on one screen" /> | <img src="https://raw.githubusercontent.com/qmmughal/internet-monitor/main/docs/images/devices.png" alt="Device discovery: network devices with type, vendor, services and actions" /> |

| Security Center | Dashboard |
|---|---|
| <img src="https://raw.githubusercontent.com/qmmughal/internet-monitor/main/docs/images/security.png" alt="Security Center: open ports, UPnP port forwards, Telnet and evil-twin findings with fixes" /> | <img src="https://raw.githubusercontent.com/qmmughal/internet-monitor/main/docs/images/dashboard.png" alt="Dashboard with Wi-Fi signal strength history and gauge" /> |

| Performance Reports & Peak-Hour Analysis | 24-Hour Peak vs. Normal Profile |
|---|---|
| <img src="https://raw.githubusercontent.com/qmmughal/internet-monitor/main/docs/images/reports-overview.png" alt="Performance Reports: 24h and multi-day real speed tests, ongoing adapter traffic and peak vs. normal cards" /> | <img src="https://raw.githubusercontent.com/qmmughal/internet-monitor/main/docs/images/reports-peak-hours.png" alt="24-Hour Peak vs. Normal Profile comparing hourly real speed tests, ongoing download traffic and latency" /> |

<p align="center">
  <img src="https://raw.githubusercontent.com/qmmughal/internet-monitor/main/docs/images/performance-reports-demo.gif" alt="Animated walkthrough of Performance Reports & Peak-Hour Analysis over 24 hours and 7 days" width="900" />
</p>

<sub>The screenshots and walkthrough use demo mode and sample data.</sub>

## 🚀 Quick start

Requires **Python 3.9+**. No administrator rights are needed.

**Windows (PowerShell)**

```powershell
git clone https://github.com/qmmughal/internet-monitor.git
cd internet-monitor
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install ".[rich]"
internet-monitor serve               # then open http://127.0.0.1:8765
```

After installing, you can double-click **`start.bat`** to start the app and open the dashboard, and
**`stop.bat`** to stop it.

**Linux / macOS**

```bash
git clone https://github.com/qmmughal/internet-monitor.git
cd internet-monitor
python3 -m venv .venv && source .venv/bin/activate
pip install ".[rich]"
internet-monitor serve               # then open http://127.0.0.1:8765
```

Everyday tasks are in the **[usage guide](https://github.com/qmmughal/internet-monitor/blob/main/docs/USAGE.md)**: "why is it slow?", "which app is using my
internet?", "is my network safe?" and "where is my Wi-Fi weak?". Full install options are in
[INSTALLATION.md](https://github.com/qmmughal/internet-monitor/blob/main/docs/INSTALLATION.md).

### Example: troubleshoot your connection

```console
$ internet-monitor diagnose
Overall: HEALTHY  (6916 ms)

OK       No connectivity problems detected  (confidence: high)
           evidence: Router answered in 1.0 ms median with 0.0% loss.
           evidence: 3/3 DNS lookups succeeded.
           evidence: 3/3 HTTPS endpoints responded.
           evidence: Best internet handshake latency 30.6 ms.
```

When something is wrong you get, for example, *"DNS resolution is failing: none of 3 hostnames resolved,
but direct TCP connections to 1.1.1.1 succeeded, so the internet path works"*, with a suggested next step.

### Example: security check

```console
$ internet-monitor security --identify
Security score 22/100 · 2 critical · 2 warning · 4 info · 5 passed

Internet exposure
CRITICAL Port 3389/TCP is forwarded to 192.168.1.23
           · Internet port 3389 → 192.168.1.23:3389 (TCP)
           · This forward is configured on the router, which has a public address: potentially reachable
             from the internet if a program is listening (not tested from outside).
           fix 1: Remove the forward below if you do not know what opened it.
           fix 2: Then find the program on 192.168.1.23 that requested it and turn off its UPnP option.
```

## ⌨️ Commands

```bash
internet-monitor status              # active connection (any type), Wi-Fi link, gateway and local IP
internet-monitor traffic -n 10       # live download/upload per interface
internet-monitor apps --window 1h    # which apps used the most data (or --live for right now)
internet-monitor connections         # which apps are connected to where, right now
internet-monitor scan                # nearby Wi-Fi access points
internet-monitor channels            # channel congestion + recommendation
internet-monitor diagnose            # connectivity troubleshooter
internet-monitor speedtest           # download/upload throughput (uses up to 50 MB)
internet-monitor report --period 7d  # 24h / 1-3d / weekly speed & peak-hour report (--format pdf|html|md|csv|json)
internet-monitor devices --identify  # devices on your network with type, name, vendor and services
internet-monitor devices --type MAC tv | --name MAC "Living room TV" | --update-vendors
internet-monitor security --identify # security check: attacks, internet exposure, risky services, fixes
internet-monitor survey add Kitchen  # record signal here; `survey report` lists weak spots
internet-monitor ask "why are my calls unstable?"   # plain-language explanation
internet-monitor monitor -o log.csv  # live signal monitor, saved to CSV (or .json)
internet-monitor capabilities        # what this platform can measure

internet-monitor serve [--demo] [--mqtt]   # dashboard + local API + background history
internet-monitor history | alerts          # read history/alerts from a running `serve`
internet-monitor hub serve | hub token …   # central hub for other machines
internet-monitor agent --hub https://…     # report this machine to a hub

# --json for machine-readable output; --demo for clearly labelled simulated data
```

Exit codes: `0` ok · `1` diagnostics found a problem · `2` usage error · `3` data unavailable on this system.

## 🎯 Use cases

- **"My internet is slow."** Run the connectivity check to see whether the problem is the Wi-Fi, the
  router, DNS or the ISP, then find the app eating your bandwidth.
- **"Who is on my Wi-Fi?"** List every device with its type and vendor, and get an alert when a new one joins.
- **"Is my home network secure?"** Find open ports, UPnP port forwards, Telnet on the router, exposed
  cameras, a disabled firewall or a hijacked DNS, and fix each one step by step.
- **"Where is my Wi-Fi weak?"** Run a signal survey per room and get a channel recommendation.
- **Home lab / self-hosting:** export Prometheus metrics, publish to MQTT / Home Assistant, or monitor
  several machines from one hub.
- **IT support / help desk:** get a quick, evidence-based connection report with `--json`.

## 🌐 Platform support

| | Windows 10/11 | Linux (NetworkManager) | macOS 13+ |
|---|---|---|---|
| Bandwidth, apps, connections | ✅ | ✅ (`ss`) | ✅ (`nettop`) |
| Signal (dBm) | live `Rssi` on newer builds, otherwise estimated from % | live with `iw`, otherwise estimated from % | live |
| SSID / BSSID | ✅ / ✅ | ✅ / ✅ | needs Location permission / ❌ |
| Access point list | ✅ (cached by Windows) | ✅ | ✅ (slow) |
| Devices, security check, diagnostics | ✅ | ✅ | ✅ |
| Notes | 24H2+ needs **Location** access for Wi-Fi details | — | not yet verified on hardware |

Full details: [docs/CAPABILITIES.md](https://github.com/qmmughal/internet-monitor/blob/main/docs/CAPABILITIES.md). Problems: [docs/TROUBLESHOOTING.md](https://github.com/qmmughal/internet-monitor/blob/main/docs/TROUBLESHOOTING.md).

**Tested on real hardware:** Windows 11 over Ethernet and Wi-Fi, including a failed internal adapter.
Linux and macOS are covered by CI with captured command output.

## 🔒 Privacy and safety

- Monitoring data stays on your machine. History lives in the `serve` process's memory. No account, no telemetry.
- **Network requests the tool makes:** diagnostics and the background collector contact public test endpoints
  (`www.google.com`, `cp.cloudflare.com`, `www.microsoft.com`, `www.cloudflare.com`, `1.1.1.1`, `8.8.8.8`);
  `speedtest` uses `speed.cloudflare.com`. The dashboard loads Chart.js and fonts from public CDNs.
- **Opt-in only:** device identification and sweeps contact only private (local) addresses. Use them on
  networks you own or may scan. Also opt-in: the vendor-list download, AI explanations (a redacted
  summary goes to the provider you configure), the hub/agents, and MQTT.
- `serve` binds to `127.0.0.1`, rejects foreign `Host` headers (DNS rebinding), sends no CORS headers and
  requires a custom header on every POST. No request value ever reaches an OS command. The tool changes nothing on its own: removing a UPnP
  port forward and the repairs (DNS flush, DHCP renew, adapter restart) run only after you confirm each one,
  and repairs that need administrator rights are shown as steps for you to follow, never run elevated.

See [docs/PRIVACY.md](https://github.com/qmmughal/internet-monitor/blob/main/docs/PRIVACY.md), [docs/AI.md](https://github.com/qmmughal/internet-monitor/blob/main/docs/AI.md), [docs/DISTRIBUTED.md](https://github.com/qmmughal/internet-monitor/blob/main/docs/DISTRIBUTED.md) and
[SECURITY.md](https://github.com/qmmughal/internet-monitor/blob/main/SECURITY.md). Settings: [docs/CONFIG.md](https://github.com/qmmughal/internet-monitor/blob/main/docs/CONFIG.md).

## ❓ FAQ

**How do I see which app is using my internet on Windows?**
Run `internet-monitor apps --window 1h`, or open **Apps & Traffic** in the dashboard. You see data
downloaded and uploaded per app, with no admin rights. Use `--live` for right now.

**How can I see all devices connected to my Wi-Fi?**
Open **Devices** and click **Discover** with **Identify** ticked, or run `internet-monitor devices --identify`.
Each device shows its type (phone, TV, printer, camera…), name, vendor, open services and when it was first seen.

**How do I check if my router has open ports or UPnP enabled?**
Open the **Security** page, or run `internet-monitor security`. It asks the router (via UPnP) for every port
forward, tells you which ones are potentially reachable from the internet (configured, not tested from
outside), and lets you remove one with a click.

**Can it tell if someone is attacking my network or hacking my Wi-Fi?**
It looks for common signs: ARP spoofing (the router's MAC address changing or being claimed by another
device), an open look-alike "evil twin" Wi-Fi, DNS hijacking, and unknown new devices. These are signs,
not proof, and each one comes with steps to check and fix it.

**Is it a Wi-Fi analyzer?**
Yes. It shows signal strength in dBm, channel, band, Wi-Fi generation, nearby networks, channel
congestion and a recommended channel, plus a room-by-room signal survey.

**Does it send my data anywhere?**
No. Everything runs locally. The only outside contacts are listed under [Privacy and safety](#-privacy-and-safety).

**Does it work over Ethernet or VPN?**
Yes. Bandwidth, apps, diagnostics, devices and the security check work on any connection. Wi-Fi details
appear when you are on Wi-Fi.

**Do I need admin or root rights?**
No. Everything works as a normal user.

**Is it free for commercial use?**
Yes, under the MIT license.

## 🏗️ Architecture

```text
internet_monitor/            Python package (standard library + psutil; rich/anthropic/paho-mqtt optional)
  models.py              Measurement / provenance data model
  providers/             windows.py · linux.py · macos.py · demo.py
  netinfo.py, probes.py  gateway/local IP; bounded ping / TCP / DNS / HTTPS probes
  diagnostics.py         staged troubleshooter + explainable rules
  history.py             in-memory history, stats, anomaly rules, alerts, roaming events
  collector.py           background sampler used by serve and agent
  apps.py, traffic.py    per-app usage, connections, interface rates
  channels.py            channel analysis and recommendations
  standards.py           Wi-Fi generation / width reporting
  devices.py             neighbour-table discovery, known devices, vendor list
  identify.py            device names (mDNS, NetBIOS, DNS), service ports and type classification
  audit.py               security check: attack signs, UPnP exposure, firewall, services, DNS, fixes
  speedtest.py, survey.py, ai.py, metrics.py, hub.py, mqtt.py
  cli.py, commands.py    command-line interface
  server.py              local dashboard server + /api/v1
src/                     dashboard (vanilla JS, no build step)
site/                    project website (GitHub Pages)
tests/python/            pytest suite with captured OS output fixtures
tests/unit.test.js       dashboard tests (loads the shipped JS)
```

More: [docs/ARCHITECTURE.md](https://github.com/qmmughal/internet-monitor/blob/main/docs/ARCHITECTURE.md).

## 🧪 Development

```bash
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest -q          # Python tests (no Wi-Fi hardware needed)
npm test                     # dashboard tests (Node 18+, no npm install needed)
```

Contributions are welcome. Please read [CONTRIBUTING.md](https://github.com/qmmughal/internet-monitor/blob/main/CONTRIBUTING.md). Sample OS output from non-English
locales or other hardware is especially useful for improving the parsers. If Internet Monitor helps you,
**a ⭐ on GitHub helps others find it.**

Roadmap and completed work: [docs/IMPLEMENTATION_PLAN.md](https://github.com/qmmughal/internet-monitor/blob/main/docs/IMPLEMENTATION_PLAN.md).

## 📄 License

MIT © 2025 Internet Monitor Contributors. See [`LICENSE`](https://github.com/qmmughal/internet-monitor/blob/main/LICENSE).

<sub>Keywords: network monitor, internet monitor, bandwidth monitor, per-app data usage, Wi-Fi analyzer, WiFi
signal strength, network scanner, LAN scanner, device discovery, who is on my wifi, home network security,
open port checker, UPnP scanner, ARP spoofing detection, evil twin detection, DNS hijack check, network
diagnostics, speed test, Prometheus, Home Assistant, Python, Windows, Linux, macOS.</sub>
