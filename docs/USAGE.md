# Using Internet Monitor

A practical guide for everyday use. Install it first ([INSTALLATION.md](INSTALLATION.md)).

## Start it

**Windows, by double-click:** run `start.bat` in the project folder. It starts the server in a
minimized window and opens the dashboard. Run `stop.bat` to stop it.

**Windows (PowerShell)**

```powershell
cd path\to\internet-monitor
.\.venv\Scripts\Activate.ps1
internet-monitor serve
```

**Linux / macOS**

```bash
cd path/to/internet-monitor
source .venv/bin/activate
internet-monitor serve
```

Open **http://127.0.0.1:8765** in your browser. Keep the terminal open while you use it and
press **Ctrl+C** to stop. While it runs it samples your connection every 10 seconds to build
history and alerts.

> If you installed it with `pip install --user …` (see INSTALLATION.md) you can skip the `cd`
> and activate steps and run `internet-monitor` from any terminal.

## The dashboard

| Page | What you see |
|---|---|
| **Dashboard** | Active connection (Wi-Fi, Ethernet, VPN…), Wi-Fi signal and gauge, live download/upload chart, the busiest apps, and **Run check** — a step-by-step connectivity test with an explanation |
| **Network Scanner** | Nearby Wi-Fi networks and a channel recommendation |
| **Apps & Traffic** | Which apps used the most data (right now, 5 min … 7 days), live rate per network interface, and which apps are connected to where |
| **Devices** | Devices on your local network with their type, name, vendor and services; rename them, set their type, forget them |
| **Security** | Security Center: a score, signs of attacks (ARP spoofing, look-alike Wi-Fi, DNS redirection), what is exposed to the internet (router port forwards via UPnP, NAT type), risky services on your devices and this computer, firewall and DNS, each with fix steps |
| **Speed Test** | Download/upload speed, latency and jitter |
| **History** | Signal, router and internet latency, DNS time and throughput over time, roaming and disconnect events, CSV/JSON export, and the signal survey |
| **Alerts** | Problems detected automatically (weak signal, latency spikes, slow DNS, disconnects, new devices), with the evidence |

**Themes.** Pick a colour theme from the top bar: System (follows your OS), Dark, Light,
Midnight (true black), Ocean, Arctic or Sand. Your choice is remembered.

**Live view.** Click **Live view** in the top bar to fit the whole dashboard on one screen with
no scrolling: the sidebar shrinks to icons and signal, traffic, busiest apps, channels,
connectivity check and connection info sit side by side. It suits a second monitor or a
wall display. Click **Exit live view** to go back. You can also bookmark
`http://127.0.0.1:8765/?view=live&theme=midnight`; `view` takes `live` or `normal` and `theme`
takes any theme name in lower case.

Every value says where it came from: *measured*, *estimated* (for example dBm derived from a
percentage), or *simulated* (demo mode only). Missing data is shown as missing, never invented.

## Common tasks

### "Why is my internet slow?"

```powershell
internet-monitor diagnose
```

It tests your connection, router, DNS, websites and latency, and tells you what it found, why,
and what to try next — including whether another app was using the connection heavily. Or use
**Run check** on the dashboard. To ask in your own words:

```powershell
internet-monitor ask "why are my video calls unstable?"
```

(Rule-based answers by default; AI explanations are optional — see [AI.md](AI.md).)

### "Which app is using my internet?"

```powershell
internet-monitor apps --window 1h       # most data in the last hour (also 5m, 1d, 7d)
internet-monitor apps --live            # what is downloading/uploading right now (~60 s)
internet-monitor connections            # which apps are connected to where, right now
internet-monitor connections --app chrome
```

On Windows the per-app numbers come from Windows' own data-usage records and appear 30–60
seconds after the traffic. The live total for the whole connection is instant:

```powershell
internet-monitor traffic -n 10          # ten one-second readings per interface
```

### "Is my Wi-Fi signal good, and where is it weak?"

```powershell
internet-monitor status                 # signal, band, channel, Wi-Fi generation, link rate
internet-monitor monitor                # live signal meter (Ctrl+C to stop)
internet-monitor survey add "Kitchen"   # walk to a spot, record it; repeat per room
internet-monitor survey report          # lists weak spots and what to do about them
```

Rough guide: −50 dBm or better excellent, −60 good, −70 fair, below −75 weak.

### "Which Wi-Fi channel should my router use?"

```powershell
internet-monitor channels
```

It scores each channel by how many neighbouring networks overlap it and how strong they are.
Networks that use the same router brand as yours are treated as probably your own, and their
channels are never suggested. It only recommends — change the channel in your router's settings.

### "How fast is my connection?"

```powershell
internet-monitor speedtest              # uses up to ~50 MB of data
```

### "What is on my network?"

```powershell
internet-monitor devices                         # passive: sends nothing
internet-monitor devices --identify              # names, services and device type (opt-in, ~5-25 s)
internet-monitor devices --update-vendors        # download the MAC vendor list once (~5 MB)
internet-monitor devices --name 70:f1:96:00:00:01 "Router"
internet-monitor devices --type 8c:7a:b3:61:fc:f9 tv   # fix a guess; "auto" undoes it
internet-monitor devices --probe                 # pings your local network first (opt-in)
internet-monitor security                        # security check with fixes (add --identify, --all)
```

On the **Devices** page, **Identify** (on by default) works out what each device is. It looks up
the device's name (mDNS, NetBIOS, or your router's DNS), checks about 25 common service ports
(printer, Chromecast, AirPlay, file sharing, remote desktop and so on), and reads the title of
the device's own web page. Each card then shows:

- the device type, with a confidence level and a **Why?** list of the evidence behind the guess
- the name, IP and MAC address, vendor, services and web-page title, and when the device was first seen and last identified
- **Rename**, a **Type** menu to correct the guess, **Open** for devices with a web page, and **Forget**

Use the chips above the cards or the **All types** menu to filter by type, and **Sort** to change
the order. Names and services found by Identify are remembered, so later scans without it still
show them. If vendors show as "Unknown", click **Download vendor list** below the cards. It
downloads the public MAC vendor list once (from IEEE, with Wireshark's copy as a fallback).

Identify only contacts private (local) addresses. Use it, and `--probe`, only on networks you
own or are allowed to scan. Phones with private MAC addresses often answer nothing; set their
type yourself.

### "Is my network safe? Is anything exposed to the internet?"

Open **Security** in the menu, or run `internet-monitor security --identify`. The check looks for:

- **Attacks & spoofing**: the router's MAC address changing or one MAC answering for several
  addresses (ARP spoofing signs), an open look-alike of your Wi-Fi (evil twin), and DNS
  answering for names that do not exist (DNS redirection).
- **Internet exposure**: whether UPnP is on, every port forward your router reports, and whether
  you have a public address, double NAT or carrier-grade NAT. A forward is labelled by its
  *exposure*: `potential` (public address: reachable if a program listens and nothing upstream
  filters it), `unlikely` (carrier-grade NAT), `upstream` (double NAT) or `unknown`. The check does
  not test ports from outside, so it never claims a forward is verified as reachable.
- **Devices on your network**: Telnet, FTP, unencrypted router admin pages, cameras, MQTT and
  remote desktop (tick **Check devices too**).
- **This computer**: the firewall state and the services that accept connections from the network.
- **Wi-Fi & DNS**: encryption and the DNS servers in use.

Each finding comes with its evidence, why it matters and numbered steps to fix it. Some also
have a command to copy, or a **Remove this port forward** button that asks the router to close a
UPnP port forward. That is the only change the page can make. Critical and warning findings
also appear under **Alerts**. Findings are signs, not proof of an attack. No scan is run from the
internet, and port forwards set by hand in the router are not always reported.

### Keep a record

History lives in the running `serve` process's memory and is lost when it stops. Before
stopping, export it from **History → Export CSV/JSON**, or:

```powershell
internet-monitor history --export csv -o my-history.csv
```

For a simple log without the dashboard:

```powershell
internet-monitor monitor -o signal-log.csv
```

### "My internet dropped last night. What happened?" (Network Black Box)

While `serve` (or the background service) runs, every outage and slowdown becomes an **incident**: when it
started and ended, what was measured, the normal values from the hour before, and a list of suspected causes
with the evidence for and against each one.

```bash
internet-monitor incidents list --window 7d
internet-monitor incidents show 3f6c2a1e            # an ID prefix is enough
internet-monitor incidents replay 3f6c2a1e          # the measurements, second by second
internet-monitor incidents export 3f6c2a1e --format html -o outage.html   # for your ISP
internet-monitor incidents export 3f6c2a1e --format pdf -o outage.pdf     # same report as a PDF
```

In the dashboard, **Black Box** lists incidents, replays one on a synchronized chart (latency, DNS, router and
signal, with the incident shaded), and compares several side by side.

Detected: internet unreachable beyond the router, router unreachable, Wi-Fi disconnects, DNS failures and slow
DNS, packet loss, high latency, weak signal, a full connection, a captive portal (a sign-in page on hotel or
guest Wi-Fi) and a slow VPN. A change of default gateway is recorded as a routing-change event. A lower-level problem hides the ones it causes
(no separate "DNS failure" while the internet is down). If the computer was asleep, that time is a *monitoring
gap*, never an outage. Exports use the [Open Internet Incident Format](OIIF.md) and remove network names and
addresses by default.

### "Will Teams, GitHub or PyPI work from here?" (Application Readiness)

```bash
internet-monitor readiness
internet-monitor readiness --profile teams
```

See [READINESS.md](READINESS.md) for what is checked, how the score is calculated and how to add your own services.

### "Fix it, and prove the fix worked" (Verified Repairs)

```bash
internet-monitor repair list
internet-monitor repair run dns_flush      # shows the impact and asks before changing anything
internet-monitor repair history
```

Each repair measures the router, internet and DNS before, applies the fix only after you confirm, measures again
and records whether things improved, stayed the same or got worse. Repairs that need administrator rights, or
that the app should not do for you (restarting the router, changing DNS servers), are **guided**: you get the
steps, and `repair verify ID` measures the effect afterwards. The app never runs a repair on its own.

### Keep it running

`internet-monitor service install` starts the monitor at login without administrator rights
(see [INSTALLATION.md](INSTALLATION.md#run-in-the-background-optional)). `internet-monitor doctor` checks the
installation. History is kept in a local database: `internet-monitor db status|backup FILE|export FILE|import FILE`.

## Tips

- Add `--json` to most commands for machine-readable output.
- `internet-monitor --help` and `internet-monitor <command> --help` list every option.
- Exit codes: `0` ok · `1` a problem was found · `2` usage error · `3` data unavailable here.
- Nothing ever changes your router, Wi-Fi, DNS, firewall or Windows settings.
- Settings (alert thresholds, AI, MQTT) are optional: [CONFIG.md](CONFIG.md).
- Monitoring several computers, Prometheus/Grafana, Home Assistant: [DISTRIBUTED.md](DISTRIBUTED.md).
- Something not working? [TROUBLESHOOTING.md](TROUBLESHOOTING.md).
