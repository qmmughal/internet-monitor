# Application Readiness

Application Readiness answers "can I use Teams / GitHub / PyPI / … from here right now, and how well?" by
checking the public endpoints each service depends on.

```bash
internet-monitor readiness                  # all profiles
internet-monitor readiness --profile github --profile pypi
internet-monitor readiness --list
internet-monitor readiness --json
```

Or open **App Readiness** in the dashboard and press **Check now**.

## What is measured, and what is not

For every endpoint in a profile, in order (a failed stage stops the later ones):

1. **DNS**: the system resolver looks up the host name.
2. **TCP**: four handshakes to the port. They give the median latency, the jitter (mean difference between
   consecutive handshakes) and the loss (handshakes that failed).
3. **TLS**: a handshake with certificate and host name verification (skipped for `"protocol": "tcp"`).
4. **HTTPS**: one GET request without credentials and without following redirects (only for `"protocol": "https"`).
   It passes when the status is below 500, or is in `expect_status` if the profile sets it.

About 10 KB of traffic per endpoint. Nothing signs in, nothing is uploaded.

These are **synthetic endpoint checks**. They show whether a service's endpoints answer from your network and
how fast. They do not measure the application itself: Teams, Zoom and Meet send audio and video over UDP to media
relays that are not tested, and a green result does not prove your account works. Every profile lists its own
limitations, and the dashboard shows them on each card.

## Score

```
reach   = required stages passed / required stages run
latency = 1 at ≤ latency_good_ms, 0 at ≥ latency_max_ms, linear in between
jitter  = 1 at ≤ jitter_good_ms,  0 at ≥ jitter_max_ms,  linear in between
loss    = 1 − loss_pct / loss_max_pct, at least 0
score   = 100 × (0.60·reach + 0.25·latency + 0.10·jitter + 0.05·loss)
```

When a profile has no threshold for a component (for example no jitter target), that component's weight is
added to `reach`. Every result includes the components and weights used, so you can recompute it.

| Status | Rule |
|---|---|
| ready | every required stage passed and score ≥ 80 |
| degraded | every required stage passed and score < 80, or an optional stage failed |
| not ready | a required stage failed |
| unknown | not every required check could run, so no score is given |

## Built-in profiles

`teams`, `zoom`, `google_meet`, `video_calls`, `github`, `gitlab`, `azure_devops`, `docker`, `pypi`, `npm`,
`nuget`, `ssh_remote`, `vpn`, `gaming`, `streaming`, `openai_api`, `anthropic_api`, `cloud_apis`. They live in
[`internet_monitor/profiles/applications/`](../internet_monitor/profiles/applications/).

## Writing your own profile

Put a JSON file in `<config folder>/profiles/applications/` (`%APPDATA%\internet-monitor` on Windows,
`~/.config/internet-monitor` elsewhere). A custom profile with the same `id` as a built-in one replaces it.

```json
{
  "id": "my_vpn",
  "name": "Company VPN",
  "category": "network",
  "description": "Our VPN gateway and intranet.",
  "endpoints": [
    {"host": "vpn.example.com", "port": 443, "protocol": "tls", "label": "VPN gateway"},
    {"host": "intranet.example.com", "path": "/health", "expect_status": [200], "label": "Intranet"},
    {"host": "git.example.com", "port": 22, "protocol": "tcp", "required": false, "label": "Git over SSH"}
  ],
  "expectations": {"latency_good_ms": 60, "latency_max_ms": 250, "jitter_good_ms": 15, "jitter_max_ms": 60,
                   "loss_max_pct": 25},
  "limitations": ["Tests the gateway's TLS port, not the tunnel itself."],
  "recommendations": {"tls": "If the gateway's certificate fails, check the system clock and any HTTPS-scanning antivirus."}
}
```

Rules, enforced when the profile loads (an invalid profile is listed with its errors and never run):

- `id`: 2–40 characters, lowercase letters, digits and `_`.
- 1–8 endpoints. `host` is a host name or IPv4 address (no URLs, no user names or passwords).
- `port` is 1–65535 (default 443). `protocol` is `https` (default), `tls` or `tcp`.
- `path` starts with `/` and uses URL-safe characters only. `expect_status` is a list of HTTP status codes.
- `required` defaults to `true`. Only the keys shown above are allowed. Profiles are data: they cannot contain
  commands or code.

`internet-monitor doctor` reports invalid profiles.
