"""Security check: attack signals, internet exposure, risky services and fixes.

Every finding carries evidence, why it matters and how to fix it. Checks only
observe; the single change this module can make is deleting a UPnP port
forward, and only when the user asks for one that this check listed.

What is checked (each part degrades to "unavailable" rather than failing):

* **Attacks & spoofing** – router MAC changes, one MAC answering for several
  addresses (ARP spoofing signs), look-alike Wi-Fi networks (evil twin), DNS
  answers for names that do not exist (DNS redirection).
* **Internet exposure** – UPnP on the router and the port forwards it reports,
  and the router's external address (public, double NAT or carrier-grade NAT).
  A configured forward is *not* proof that the port is reachable from the
  internet: each forward carries ``exposure`` = ``potential`` (public address:
  reachable if something listens and nothing upstream filters it), ``unlikely``
  (carrier-grade NAT), ``upstream`` (double NAT) or ``unknown``. Nothing here
  tests reachability from outside, so ``verified`` is never claimed.
* **Devices on your network** – risky services found by device identification
  (Telnet, FTP, unencrypted router admin, remote desktop, cameras, MQTT).
* **This computer** – firewall state and services listening on the network.
* **Wi-Fi & DNS** – encryption, DNS servers in use.

Nothing is sent outside the local network except one DNS lookup of a random
non-existent name through your own resolver.
"""

from __future__ import annotations

import ipaddress
import platform
import re
import secrets
import socket
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from typing import Callable, Dict, List, Optional
from urllib.parse import urljoin, urlparse

from . import devices as devices_mod
from . import probes, pwsh
from .runner import run

CATEGORIES = [
    {"id": "attacks", "title": "Attacks & spoofing"},
    {"id": "exposure", "title": "Internet exposure"},
    {"id": "devices", "title": "Devices on your network"},
    {"id": "computer", "title": "This computer"},
    {"id": "network", "title": "Wi-Fi & DNS"},
]
SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2, "ok": 3}

KNOWN_DNS = {
    "1.1.1.1": "Cloudflare", "1.0.0.1": "Cloudflare", "1.1.1.2": "Cloudflare (malware blocking)",
    "1.1.1.3": "Cloudflare (family)", "8.8.8.8": "Google", "8.8.4.4": "Google", "9.9.9.9": "Quad9",
    "149.112.112.112": "Quad9", "208.67.222.222": "OpenDNS", "208.67.220.220": "OpenDNS",
    "94.140.14.14": "AdGuard", "94.140.15.15": "AdGuard", "185.228.168.9": "CleanBrowsing",
    "76.76.2.0": "Control D", "76.76.10.0": "Control D",
}

# port → (severity, title, why, fixes) for services found on this computer or on LAN devices
RISKY_PORTS: Dict[int, tuple] = {
    23: ("critical", "Telnet is open", "Telnet sends passwords unencrypted and is the most attacked service "
         "on home routers and cameras (Mirai-style botnets log in with default passwords).",
         ["Turn off Telnet in the device's admin settings.", "Change the device's admin password if it is still the default.",
          "Update the device's firmware."]),
    21: ("warning", "FTP is open", "FTP sends passwords and files unencrypted.",
         ["Turn off FTP if you do not use it, or use SFTP instead.", "Never forward FTP to the internet."]),
    3389: ("warning", "Remote Desktop is reachable", "Remote Desktop is a common target of password guessing "
           "and ransomware when it is reachable from other machines.",
           ["Turn off Remote Desktop if you do not use it (Settings → System → Remote Desktop).",
            "If you need it, require Network Level Authentication and a strong password, and never forward port 3389."]),
    5900: ("warning", "VNC screen sharing is open", "VNC often uses weak or no passwords.",
           ["Turn off screen sharing if unused, or require a strong password."]),
    5985: ("info", "Windows Remote Management is listening", "WinRM allows remote administration.",
           ["Disable it if you do not manage this computer remotely: Disable-PSRemoting -Force (admin PowerShell)."]),
    1883: ("info", "MQTT broker without encryption", "Plain MQTT usually has no password; anyone on your "
           "network can read or control smart-home devices.",
           ["Enable a username/password on the broker, or use MQTT over TLS (port 8883)."]),
    554: ("info", "Camera video stream (RTSP) is open", "Cameras are often left with default passwords.",
          ["Change the camera's default password.", "Keep the camera's firmware up to date.",
           "Do not forward the camera's ports to the internet; use the vendor's app instead."]),
    3306: ("warning", "MySQL database is reachable", "A database listening on the network can leak data.",
           ["Bind the database to 127.0.0.1 unless other machines need it, and use strong passwords."]),
    5432: ("warning", "PostgreSQL database is reachable", "A database listening on the network can leak data.",
           ["Bind the database to 127.0.0.1 unless other machines need it, and use strong passwords."]),
    6379: ("warning", "Redis is reachable", "Redis has no password by default and can be taken over.",
           ["Bind Redis to 127.0.0.1 and set requirepass."]),
    27017: ("warning", "MongoDB is reachable", "MongoDB instances without authentication are a frequent data-leak cause.",
            ["Bind MongoDB to 127.0.0.1 and enable authentication."]),
    9200: ("warning", "Elasticsearch is reachable", "Elasticsearch without security exposes all its data.",
           ["Bind it to 127.0.0.1 and enable security features."]),
}
COMPUTER_INFO_PORTS = {445: "File sharing (SMB)", 139: "NetBIOS", 22: "SSH", 80: "Web server", 443: "Web server",
                       8080: "Web server", 5357: "Network discovery (WSD)"}


def _finding(id_: str, category: str, severity: str, title: str, evidence: List[str], why: Optional[str] = None,
             fix: Optional[List[str]] = None, fix_command: Optional[dict] = None, action: Optional[dict] = None) -> dict:
    return {"id": id_, "category": category, "severity": severity, "title": title, "evidence": evidence,
            "why": why, "fix": fix or [], "fix_command": fix_command, "action": action}


def _private(ip: Optional[str]) -> bool:
    try:
        a = ipaddress.ip_address(ip or "")
    except ValueError:
        return False
    return a.is_private and not a.is_loopback


def nat_kind(ip: Optional[str]) -> Optional[str]:
    try:
        a = ipaddress.ip_address(ip or "")
    except ValueError:
        return None
    if a in ipaddress.ip_network("100.64.0.0/10"):
        return "cgnat"
    if a.is_private:
        return "double_nat"
    return "public" if a.is_global else None


# ── UPnP (router port forwards) ───────────────────────────────────

SSDP_ADDR = ("239.255.255.250", 1900)
IGD_TYPES = ("urn:schemas-upnp-org:service:WANIPConnection:", "urn:schemas-upnp-org:service:WANPPPConnection:")


def ssdp_search(timeout: float = 2.5) -> List[str]:
    """LOCATION URLs of Internet Gateway Devices that answered (local addresses only)."""
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\n"
           "ST: urn:schemas-upnp-org:device:InternetGatewayDevice:1\r\n\r\n").encode()
    found: List[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as s:
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            s.settimeout(0.5)
            s.sendto(msg, SSDP_ADDR)
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                try:
                    data, _ = s.recvfrom(4096)
                except socket.timeout:
                    continue
                m = re.search(rb"(?im)^location:\s*(\S+)", data)
                if m:
                    loc = m.group(1).decode("ascii", "replace")
                    if _private(urlparse(loc).hostname) and loc not in found:
                        found.append(loc)
    except OSError:
        pass
    return found


def _http(url: str, data: Optional[bytes] = None, headers: Optional[dict] = None, timeout: float = 4.0) -> bytes:
    if not _private(urlparse(url).hostname):
        raise ValueError("only local addresses are contacted")
    req = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (local router only)
            return resp.read(262144)
    except urllib.error.HTTPError as exc:  # SOAP faults come back as HTTP 500 with a body
        return exc.read(262144)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_igd(xml: bytes, location: str) -> Optional[dict]:
    root = ET.fromstring(xml)
    base = next((e.text for e in root.iter() if _local(e.tag) == "URLBase" and e.text), None) or location
    info = {"name": next((e.text for e in root.iter() if _local(e.tag) == "friendlyName"), None),
            "model": next((e.text for e in root.iter() if _local(e.tag) == "modelName"), None),
            "manufacturer": next((e.text for e in root.iter() if _local(e.tag) == "manufacturer"), None)}
    for svc in root.iter():
        if _local(svc.tag) != "service":
            continue
        fields = {_local(c.tag): (c.text or "").strip() for c in svc}
        stype = fields.get("serviceType", "")
        if stype.startswith(IGD_TYPES) and fields.get("controlURL"):
            return {**info, "service_type": stype, "control_url": urljoin(base, fields["controlURL"])}
    return None


def soap(control_url: str, service_type: str, action: str, args: Optional[dict] = None, http=_http) -> Dict[str, str]:
    body = "".join(f"<{k}>{_xml_escape(str(v))}</{k}>" for k, v in (args or {}).items())
    envelope = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                f'<u:{action} xmlns:u="{service_type}">{body}</u:{action}></s:Body></s:Envelope>').encode()
    raw = http(control_url, envelope, {"Content-Type": 'text/xml; charset="utf-8"',
                                       "SOAPAction": f'"{service_type}#{action}"'})
    root = ET.fromstring(raw)
    out = {}
    for e in root.iter():
        name = _local(e.tag)
        if name in ("faultcode", "errorCode", "errorDescription"):
            out["_fault"] = (out.get("_fault", "") + " " + (e.text or "")).strip()
        elif len(e) == 0 and name not in ("Envelope", "Body"):
            out[name] = (e.text or "").strip()
    return out


def _xml_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def upnp_status(search=ssdp_search, http=_http, max_entries: int = 64) -> dict:
    locations = search()
    if not locations:
        return {"enabled": False, "note": "No router answered UPnP discovery (UPnP is off, or blocked)."}
    for loc in locations:
        try:
            igd = parse_igd(http(loc), loc)
        except (OSError, ValueError, ET.ParseError):
            continue
        if not igd:
            continue
        st, url = igd["service_type"], igd["control_url"]
        result = {"enabled": True, "location": loc, "router": {k: igd[k] for k in ("name", "model", "manufacturer")},
                  "service_type": st, "control_url": url, "mappings": [], "external_ip": None}
        try:
            result["external_ip"] = soap(url, st, "GetExternalIPAddress", http=http).get("NewExternalIPAddress") or None
        except (OSError, ValueError, ET.ParseError):
            pass
        for i in range(max_entries):
            try:
                r = soap(url, st, "GetGenericPortMappingEntry", {"NewPortMappingIndex": i}, http=http)
            except (OSError, ValueError, ET.ParseError):
                break
            if "_fault" in r or not r.get("NewExternalPort"):
                break
            result["mappings"].append({
                "remote_host": r.get("NewRemoteHost") or "", "external_port": int(r["NewExternalPort"]),
                "protocol": (r.get("NewProtocol") or "").upper(), "internal_client": r.get("NewInternalClient"),
                "internal_port": int(r.get("NewInternalPort") or 0) or None,
                "description": r.get("NewPortMappingDescription") or "", "enabled": r.get("NewEnabled") in ("1", "true"),
                "lease_s": int(r.get("NewLeaseDuration") or 0)})
        return result
    return {"enabled": False, "note": "A UPnP device answered but it is not an internet gateway."}


def upnp_delete(control_url: str, service_type: str, mapping: dict, http=_http) -> dict:
    r = soap(control_url, service_type, "DeletePortMapping",
             {"NewRemoteHost": mapping.get("remote_host") or "", "NewExternalPort": mapping["external_port"],
              "NewProtocol": mapping["protocol"]}, http=http)
    if "_fault" in r:
        return {"ok": False, "error": f"router refused: {r['_fault']}"}
    return {"ok": True}


# ── this computer ─────────────────────────────────────────────────

FIREWALL_PS = ("Get-NetFirewallProfile | ForEach-Object { [pscustomobject]@{ name = [string]$_.Name; "
               "enabled = [bool]($_.Enabled -eq $true -or [string]$_.Enabled -eq 'True' -or [string]$_.Enabled -eq '1') } } "
               "| ConvertTo-Json -Compress")
DNS_PS = ("Get-DnsClientServerAddress -AddressFamily IPv4 | Where-Object { $_.ServerAddresses } | ForEach-Object { "
          "[pscustomobject]@{ iface = [string]$_.InterfaceAlias; servers = @($_.ServerAddresses) } } | ConvertTo-Json -Compress")


def _as_list(v):
    return v if isinstance(v, list) else ([v] if v else [])


def firewall_state(system: Optional[str] = None, runner=run, ps=pwsh.run_json) -> dict:
    system = system or platform.system()
    if system == "Windows":
        data, err = ps(FIREWALL_PS)
        if err:
            return {"available": False, "error": err}
        return {"available": True, "profiles": {p["name"]: bool(p["enabled"]) for p in _as_list(data)}}
    if system == "Darwin":
        res = runner(["/usr/libexec/ApplicationFirewall/socketfilterfw", "--getglobalstate"], timeout=5)
        if res.error:
            return {"available": False, "error": res.error}
        return {"available": True, "profiles": {"Application firewall": "enabled" in (res.stdout or "").lower()}}
    if system == "Linux":
        res = runner(["ufw", "status"], timeout=5)
        if res.error or res.returncode not in (0, None):
            return {"available": False, "error": "ufw not installed or needs root (other firewalls are not checked)"}
        return {"available": True, "profiles": {"ufw": "status: active" in (res.stdout or "").lower()}}
    return {"available": False, "error": f"platform '{system}' is not supported"}


def dns_servers(system: Optional[str] = None, runner=run, ps=pwsh.run_json) -> List[str]:
    system = system or platform.system()
    servers: List[str] = []
    if system == "Windows":
        data, err = ps(DNS_PS)
        for entry in ([] if err else _as_list(data)):
            if re.search(r"vEthernet|WSL|VirtualBox|VMware|Loopback", entry.get("iface") or "", re.I):
                continue
            servers += [s for s in _as_list(entry.get("servers")) if isinstance(s, str)]
    elif system == "Darwin":
        res = runner(["scutil", "--dns"], timeout=5)
        servers = re.findall(r"nameserver\[\d+\]\s*:\s*(\S+)", res.stdout or "")
    else:
        try:
            with open("/etc/resolv.conf", encoding="utf-8") as fh:
                servers = re.findall(r"(?m)^\s*nameserver\s+(\S+)", fh.read())
        except OSError:
            pass
    seen, unique = set(), []
    for s in servers:
        if s not in seen and re.fullmatch(r"[\d.]+", s):
            seen.add(s)
            unique.append(s)
    return unique


def listening_services(conn_fn=None) -> Optional[List[dict]]:
    """Sockets listening on non-loopback addresses (reachable from other machines), with process names."""
    try:
        import psutil
    except ImportError:
        return None
    try:
        conns = (conn_fn or (lambda: psutil.net_connections(kind="tcp")))()
    except Exception:
        return None
    out: Dict[int, dict] = {}
    for c in conns:
        if c.status != "LISTEN" or not c.laddr:
            continue
        ip, port = c.laddr[0], c.laddr[1]
        try:
            if ipaddress.ip_address(ip.split("%")[0]).is_loopback:
                continue
        except ValueError:
            continue
        if port in out:
            continue
        name = None
        if c.pid:
            try:
                name = psutil.Process(c.pid).name()
            except Exception:
                name = None
        out[port] = {"port": port, "address": ip, "process": name, "pid": c.pid}
    return sorted(out.values(), key=lambda x: x["port"])


def dns_redirection(resolve=probes.resolve) -> dict:
    name = f"im-check-{secrets.token_hex(8)}.com"
    r = resolve(name)
    return {"name": name, "redirected": bool(r.get("ok")), "addresses": r.get("addresses") or []}


# ── the check ─────────────────────────────────────────────────────

def run_audit(wifi_iface=None, access_points: Optional[list] = None, device_scan: Optional[dict] = None,
              gateway: Optional[str] = None, local_ip: Optional[str] = None, gateway_history: Optional[dict] = None,
              upnp_fn: Callable[[], dict] = upnp_status, firewall_fn: Callable[[], dict] = firewall_state,
              dns_fn: Callable[[], List[str]] = dns_servers, listen_fn=listening_services,
              redirect_fn: Callable[[], dict] = dns_redirection) -> dict:
    start = time.monotonic()
    findings: List[dict] = []
    devs = ((device_scan or {}).get("result") or {}).get("data") or []

    # Attacks & spoofing ------------------------------------------------
    for f in devices_mod.security_posture(None, devs, gateway_history):
        if "MAC" in f["title"] and ("changed" in f["title"] or "claims" in f["title"]):
            findings.append(_finding(
                "arp:" + f["title"], "attacks", f["severity"], f["title"], [f["evidence"]],
                "Another device may be pretending to be your router (ARP spoofing) to read or change your traffic.",
                ["If you replaced or reset your router recently, this is expected.",
                 "Otherwise, disconnect unknown devices, restart the router and run this check again.",
                 "Use HTTPS sites and a VPN on networks you do not trust."]))
    if devs and not any("arp:" in f["id"] for f in findings):
        findings.append(_finding("arp:ok", "attacks", "ok", "No signs of ARP spoofing",
                                 ["Router MAC address is unchanged and unique in the neighbour table."]))
    if wifi_iface is not None and getattr(wifi_iface, "ssid", None) and access_points:
        mine = (wifi_iface.security or "").lower()
        twins = [ap for ap in access_points if ap.ssid == wifi_iface.ssid and ap.bssid != wifi_iface.bssid
                 and (ap.security or "").lower() not in ("", mine) and "open" in (ap.security or "").lower()]
        if twins:
            findings.append(_finding(
                "evil-twin", "attacks", "warning", f"Open look-alike of '{wifi_iface.ssid}' nearby",
                [f"{ap.bssid or '?'} advertises '{ap.ssid}' with security '{ap.security}'" for ap in twins[:4]],
                "An 'evil twin' copies your network's name without a password to lure devices onto it.",
                ["Make sure your devices do not auto-join open networks with your network's name.",
                 "Forget any open network with the same name on your phones and laptops.",
                 "If it persists, it may be a neighbour's guest network; check your router's guest settings."]))
        else:
            findings.append(_finding("evil-twin:ok", "attacks", "ok", "No look-alike Wi-Fi networks",
                                     [f"No open network named '{wifi_iface.ssid}' is visible."]))
    try:
        red = redirect_fn()
    except Exception:
        red = None
    if red and red["redirected"]:
        findings.append(_finding(
            "dns-redirect", "attacks", "warning", "DNS answers for names that do not exist",
            [f"'{red['name']}' (random, non-existent) resolved to {', '.join(red['addresses'])}"],
            "Your DNS resolver rewrites failed lookups. ISPs do this for ads, but DNS-changer malware and "
            "compromised routers do it to send you to fake sites.",
            ["Set your router's DNS to a trusted resolver (e.g. 1.1.1.1 or 9.9.9.9).",
             "If your router's DNS settings were changed without you, change its admin password and update firmware."]))
    elif red:
        findings.append(_finding("dns-redirect:ok", "attacks", "ok", "DNS is not redirected",
                                 ["A random non-existent name correctly failed to resolve."]))

    # Internet exposure --------------------------------------------------
    try:
        upnp = upnp_fn()
    except Exception as exc:
        upnp = {"enabled": False, "note": f"UPnP check failed: {exc}"}
    ext = upnp.get("external_ip")
    kind = nat_kind(ext)
    if upnp.get("enabled"):
        maps = upnp.get("mappings") or []
        router = " ".join(x for x in (upnp["router"].get("manufacturer"), upnp["router"].get("model")) if x)
        findings.append(_finding(
            "upnp", "exposure", "warning" if maps else "info", "UPnP is enabled on your router",
            [f"Router: {router or upnp['router'].get('name') or 'unknown'}",
             f"{len(maps)} port forward(s) currently open through UPnP"],
            "UPnP lets any program or device on your network open ports to the internet without asking. "
            "Malware uses it to make infected devices reachable.",
            ["If no game console or app needs it, turn UPnP off in the router's admin page "
             f"(usually http://{gateway or '192.168.1.1'} → Advanced / NAT / UPnP).",
             "Review the port forwards below and remove the ones you do not recognise."]))
        exposure, reach = {
            "public": ("potential", "configured on the router, which has a public address: potentially reachable "
                                    "from the internet if a program is listening and nothing upstream filters it "
                                    "(not tested from outside)"),
            "cgnat": ("unlikely", "configured, but your connection is behind carrier-grade NAT, so it is normally not "
                                  "reachable from the internet"),
            "double_nat": ("upstream", "forwarded only to an upstream router (double NAT); reachable from the internet "
                                       "only if that router forwards it too"),
        }.get(kind, ("unknown", "configured on the router; whether it is reachable from the internet is unknown "
                                "(the router did not report its external address)"))
        for m in maps:
            target = m.get("internal_client") or "?"
            risky = RISKY_PORTS.get(m.get("internal_port") or m["external_port"])
            sev = "critical" if risky and risky[0] in ("critical", "warning") else "warning"
            if kind == "cgnat":
                sev = "info"
            on_me = target == local_ip
            findings.append(_finding(
                f"upnp-map:{m['protocol']}:{m['external_port']}", "exposure", sev,
                f"Port {m['external_port']}/{m['protocol']} is forwarded to {'this computer' if on_me else target}",
                [f"Internet port {m['external_port']} → {target}:{m.get('internal_port')} ({m['protocol']})",
                 f"Opened by: {m.get('description') or 'unnamed program'}"
                 + (f" · expires in {m['lease_s'] // 60} min" if m.get("lease_s") else " · permanent"),
                 f"This forward is {reach}."] + ([f"Service: {risky[1]}"] if risky else []),
                "If a program is listening on that port, it can be attacked directly from the internet.",
                ["Remove the forward below if you do not know what opened it.",
                 f"Then find the program on {target} that requested it (its name: '{m.get('description') or '?'}') "
                 "and turn off its UPnP / port-forwarding option.",
                 "Turn off UPnP on the router so it cannot be reopened silently."],
                action={"type": "upnp_delete", "label": "Remove this port forward",
                        "mapping": {k: m[k] for k in ("remote_host", "external_port", "protocol")}}))
            findings[-1]["exposure"] = exposure
    else:
        findings.append(_finding("upnp:off", "exposure", "ok", "UPnP port forwarding not detected",
                                 [upnp.get("note") or "No router answered UPnP discovery."],
                                 fix=["Port forwards set by hand in the router's admin page are not visible to this "
                                      "check; review them there."]))
    if kind == "cgnat":
        findings.append(_finding("nat:cgnat", "exposure", "ok", "Behind carrier-grade NAT",
                                 [f"Router's internet address {ext} is a shared ISP address (100.64.0.0/10)."],
                                 "Devices on your network cannot be reached from the internet directly, even with "
                                 "port forwards. Good for safety; it only matters if you want to host services."))
    elif kind == "double_nat":
        findings.append(_finding("nat:double", "exposure", "info", "Double NAT",
                                 [f"Router's internet address {ext} is private: another router sits in front of it."],
                                 "Port forwards on this router do not reach the internet unless the upstream router "
                                 "forwards too."))
    elif kind == "public":
        findings.append(_finding("nat:public", "exposure", "info", "Your router has a public internet address",
                                 [f"External address {ext}."],
                                 "A port forward on the router can be reached from the internet if a program "
                                 "listens on it and your ISP does not filter it.",
                                 ["Keep port forwards to the minimum and turn off remote (WAN) administration "
                                  "in the router settings."]))

    # Devices on your network ---------------------------------------------
    identified = [d for d in devs if d.get("identified_at")]
    for d in identified:
        ports = {s["port"] for s in d.get("services") or []}
        label = d.get("name") or d.get("hostname") or d.get("type_label") or "device"
        who = f"{label} ({d['ip']})"
        if d.get("is_self"):
            continue
        for port in sorted(ports):
            if port not in RISKY_PORTS or port in (3306, 5432, 6379, 27017, 9200, 5985):
                continue
            sev, title, why, fix = RISKY_PORTS[port]
            if port == 3389:
                sev = "info"
            findings.append(_finding(f"dev:{d['mac']}:{port}", "devices", sev, f"{title} on {who}",
                                     [f"TCP port {port} answered on {d['ip']}"], why, fix))
        if d.get("is_gateway") and 80 in ports and 443 not in ports:
            findings.append(_finding(
                f"dev:{d['mac']}:http-admin", "devices", "info", f"Router admin page is unencrypted ({d['ip']})",
                ["Router answers on HTTP (port 80) but not HTTPS (443)."],
                "The router password is sent in clear text over your network when you log in.",
                ["Log in to the router only over a wired or trusted connection.",
                 "Enable HTTPS admin if your router offers it, and change the default admin password.",
                 "Install firmware updates from the router's admin page."]))
        if d.get("is_gateway") and 22 in ports:
            findings.append(_finding(
                f"dev:{d['mac']}:ssh", "devices", "info", f"Router accepts SSH logins ({d['ip']})",
                ["TCP port 22 answered on the router."],
                "Fine if you use it; otherwise it is one more door to guess passwords on.",
                ["Disable SSH on the router if you do not use it, and make sure the admin password is not the default."]))
    if devs and not identified:
        findings.append(_finding("dev:not-identified", "devices", "info", "Device services not checked yet",
                                 ["The last device scan ran without Identify."],
                                 fix=["Open Devices, tick Identify and click Discover, then run this check again."]))
    elif identified and not any(f["category"] == "devices" for f in findings):
        findings.append(_finding("dev:ok", "devices", "ok", "No risky services on your devices",
                                 [f"{len(identified)} identified device(s) checked."]))
    elif not devs:
        findings.append(_finding("dev:no-scan", "devices", "info", "No device scan yet",
                                 ["Devices on your network have not been scanned."],
                                 fix=["Open Devices, tick Identify and click Discover, then run this check again."]))
    new = [d for d in devs if d.get("new")]
    if new:
        findings.append(_finding(
            "dev:new", "devices", "info", f"{len(new)} new device(s) joined your network",
            [f"{d.get('type_label') or 'Device'} {d['ip']} ({d['mac']}){' · ' + d['vendor'] if d.get('vendor') else ''}"
             for d in new[:6]],
            "New devices are usually yours (a new phone, a visitor). An unknown one may be using your Wi-Fi.",
            ["Name the devices you recognise on the Devices page.",
             "If one is unknown, change your Wi-Fi password and turn off WPS on the router."]))

    # This computer ---------------------------------------------------------
    try:
        fw = firewall_fn()
    except Exception as exc:
        fw = {"available": False, "error": str(exc)}
    if fw.get("available"):
        off = [n for n, on in fw["profiles"].items() if not on]
        if off:
            findings.append(_finding(
                "fw:off", "computer", "critical" if len(off) == len(fw["profiles"]) else "warning",
                "Firewall is turned off", [f"Off for: {', '.join(off)}"],
                "Without a firewall, every service on this computer is reachable by other devices on the network.",
                ["Turn the firewall back on: Windows Security → Firewall & network protection."
                 if platform.system() == "Windows" else "Turn the firewall on in your system settings."],
                fix_command={"shell": "PowerShell (as administrator)", "command": "Set-NetFirewallProfile -All -Enabled True"}
                if platform.system() == "Windows" else None))
        else:
            findings.append(_finding("fw:on", "computer", "ok", "Firewall is on",
                                     [f"On for: {', '.join(fw['profiles']) or 'all profiles'}"]))
    else:
        findings.append(_finding("fw:unknown", "computer", "info", "Firewall state unknown",
                                 [fw.get("error") or "not available"]))
    services = listen_fn() if listen_fn else None
    if services is not None:
        flagged = False
        for s in services:
            risky = RISKY_PORTS.get(s["port"])
            if not risky:
                continue
            flagged = True
            sev, title, why, fix = risky
            findings.append(_finding(f"me:{s['port']}", "computer", sev, f"{title} on this computer",
                                     [f"Port {s['port']} listening on {s['address']}"
                                      + (f" by {s['process']}" if s.get("process") else "")], why, fix))
        others = [f"{s['port']} ({COMPUTER_INFO_PORTS.get(s['port']) or s.get('process') or 'unknown'})"
                  for s in services if s["port"] not in RISKY_PORTS]
        findings.append(_finding(
            "me:listening", "computer", "info" if others else "ok",
            f"{len(services)} service(s) on this computer accept network connections" if services
            else "No services on this computer accept network connections",
            [", ".join(others[:20]) + (" …" if len(others) > 20 else "")] if others else
            (["Only the risky services listed above."] if flagged else ["Nothing listens beyond this computer."]),
            "Other devices on your network can connect to these. That is normal for file sharing and system "
            "services; the firewall decides which are actually allowed." if others else None))

    # Wi-Fi & DNS -------------------------------------------------------------
    for f in devices_mod.security_posture(wifi_iface, None):
        findings.append(_finding("wifi:" + f["title"], "network", f["severity"], f["title"], [f["evidence"]],
                                 None, [f["advice"]] if f.get("advice") else [],
                                 ))
    try:
        servers = dns_fn()
    except Exception:
        servers = []
    if servers:
        unknown = [s for s in servers if not _private(s) and s not in KNOWN_DNS]
        named = [f"{s} ({KNOWN_DNS.get(s) or ('your router / local' if _private(s) else 'unrecognised')})" for s in servers]
        if unknown:
            findings.append(_finding(
                "dns:unknown", "network", "warning", "Unrecognised public DNS server in use", named,
                "Your DNS server sees every site you visit and decides where names point. DNS-changer malware "
                "switches it to attacker-run servers. It may also simply be your ISP's server.",
                ["Check the server belongs to your ISP (look the address up) or set a trusted one, e.g. 1.1.1.1 / 9.9.9.9.",
                 "If you did not set it, scan this computer for malware and check the router's DNS settings."]))
        else:
            findings.append(_finding("dns:ok", "network", "ok", "DNS servers look normal", named))

    findings.sort(key=lambda f: (SEVERITY_ORDER.get(f["severity"], 9), f["category"]))
    counts = {k: sum(1 for f in findings if f["severity"] == k) for k in SEVERITY_ORDER}
    score = max(0, 100 - 25 * counts["critical"] - 10 * counts["warning"] - 2 * counts["info"])
    level = "at_risk" if counts["critical"] else "needs_attention" if counts["warning"] else "good"
    return {
        "findings": findings, "summary": counts, "score": score, "level": level, "categories": CATEGORIES,
        "upnp": {k: v for k, v in upnp.items() if k not in ("control_url", "service_type")},
        "duration_s": round(time.monotonic() - start, 1),
        "limitations": [
            "Observations only: a finding is a risk or a sign, not proof of an attack.",
            "Internet exposure is read from the router (UPnP). Port forwards set by hand in the router are not "
            "always reported, and no scan from the internet is performed.",
            "Device services come from the last Devices scan with Identify.",
            "The only change this check can make is removing a UPnP port forward you choose.",
        ],
    }
