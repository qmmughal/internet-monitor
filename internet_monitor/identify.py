"""Best-effort device identification: names, open services and a device-type guess.

Identification is **opt-in** (it sends packets to each discovered device):

* reverse DNS through the system resolver (usually the router knows DHCP names),
* a unicast mDNS PTR query to the device (Apple, Android, printers, smart speakers),
* a NetBIOS node-status query (Windows PCs, Samba/NAS),
* TCP connects to a short list of well-known service ports, and
* the ``<title>`` of a plain-HTTP web page if one answers (routers, printers, cameras).

Only private (RFC 1918 / link-local) addresses are contacted, work is bounded by
a thread pool and an overall deadline, and nothing is sent anywhere else.

:func:`classify` needs no packets: it weighs everything known about a device
(gateway flag, vendor, hostname, services, private MAC) and returns a type with
a confidence and the reasons, so the guess can always be explained.
"""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import struct
import time
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Dict, List, Optional, Tuple

# port → service label shown to the user
SERVICE_PORTS: Dict[int, str] = {
    21: "FTP", 22: "SSH", 23: "Telnet", 53: "DNS", 80: "Web (HTTP)", 139: "NetBIOS", 443: "Web (HTTPS)",
    445: "File sharing (SMB)", 515: "Printer (LPD)", 548: "Apple file sharing", 554: "Video stream (RTSP)",
    631: "Printer (IPP)", 1883: "MQTT (smart home)", 3389: "Remote Desktop", 5000: "UPnP / NAS",
    5001: "NAS (HTTPS)", 7000: "AirPlay", 8008: "Chromecast", 8009: "Chromecast", 8080: "Web (alt)",
    8123: "Home Assistant", 8443: "Web (alt HTTPS)", 9100: "Printer (RAW)", 32400: "Plex", 62078: "Apple device sync",
}

DEVICE_TYPES = {
    "router": "Router / gateway",
    "network": "Network equipment",
    "computer": "Computer",
    "this_computer": "This computer",
    "phone": "Phone",
    "tablet": "Tablet",
    "tv": "TV / streaming",
    "speaker": "Smart speaker",
    "printer": "Printer",
    "camera": "Camera",
    "console": "Game console",
    "nas": "NAS / server",
    "iot": "Smart home / IoT",
    "vm": "Virtual machine",
    "unknown": "Unknown",
}

# Well-known prefixes that matter for classification even without an OUI database.
BUILTIN_OUI = {
    "00155D": "Microsoft Hyper-V (virtual)", "000C29": "VMware (virtual)", "005056": "VMware (virtual)",
    "000569": "VMware (virtual)", "080027": "VirtualBox (virtual)", "525400": "QEMU/KVM (virtual)",
    "0242AC": "Docker (virtual)", "B827EB": "Raspberry Pi Foundation", "DCA632": "Raspberry Pi Trading",
    "E45F01": "Raspberry Pi Trading", "2CCF67": "Raspberry Pi Trading", "D83ADD": "Raspberry Pi Trading",
}

_HOST_RULES: List[Tuple[str, str, int]] = [
    (r"iphone", "phone", 5), (r"ipad", "tablet", 5), (r"galaxy-?tab|\btab-?s\d|kindle|fire-?hd", "tablet", 5),
    (r"android|galaxy|pixel|redmi|oneplus|xiaomi|\bmi-|oppo|vivo|realme|huawei-p|motorola|moto-g|nokia", "phone", 4),
    (r"macbook|imac|mac-?mini|mac-?pro|desktop-|laptop-|-pc\b|\bpc-|thinkpad|surface|win-|workstation|notebook",
     "computer", 4),
    (r"raspberrypi|raspberry|ubuntu|debian|fedora|archlinux", "computer", 3),
    (r"printer|laserjet|officejet|deskjet|envy|epson|brother|canon|^npi[0-9a-f]|^hp[0-9a-f]{6}|xerox|kyocera",
     "printer", 5),
    (r"chromecast|roku|apple-?tv|fire-?tv|firestick|shield|bravia|lg-?tv|webos|tizen|samsung-?tv|android-?tv|\btv\b",
     "tv", 5),
    (r"echo|alexa|homepod|sonos|google-?home|nest-?(mini|audio|hub)", "speaker", 5),
    (r"cam\b|camera|ipcam|hikvision|dahua|reolink|wyze|ring-|doorbell|blink", "camera", 5),
    (r"playstation|\bps[345]\b|xbox|nintendo|switch", "console", 5),
    (r"\bnas\b|synology|diskstation|qnap|truenas|unraid|readynas|mycloud", "nas", 5),
    (r"\besp[-_]|esp32|esp8266|tasmota|shelly|tuya|sonoff|wled|smart-?plug|bulb|\bhue\b|homey|tado|netatmo",
     "iot", 5),
    (r"router|gateway|modem|repeater|extender|\bap-|access-?point|mesh|deco|orbi|eero|unifi", "network", 4),
]

_VENDOR_RULES: List[Tuple[str, str, int]] = [
    (r"\(virtual\)", "vm", 6),
    (r"raspberry pi", "computer", 3),
    (r"hewlett|\bhp inc|epson|brother|canon|xerox|lexmark|kyocera|ricoh|konica", "printer", 3),
    (r"espressif|tuya|shelly|allterco|itead|sonoff|signify|philips lighting|lifx|wiz |ecobee|nest labs|tado|netatmo",
     "iot", 4),
    (r"sonos|bose", "speaker", 4),
    (r"roku|vizio|tcl|hisense|sony visual|lg electronics", "tv", 3),
    (r"hikvision|dahua|reolink|wyze|axis comm|amcrest|ezviz|arlo", "camera", 5),
    (r"sony interactive|nintendo", "console", 5),
    (r"synology|qnap|western digital|seagate|buffalo", "nas", 4),
    (r"intel corp|realtek|liteon|lite-on|azurewave|hon hai|foxconn|dell|lenovo|asustek|micro-star|gigabyte|"
     r"quanta|wistron|compal|pegatron|chicony|microsoft", "computer", 2),
    (r"tp-link|netgear|ubiquiti|cisco|d-link|zyxel|arris|technicolor|sagemcom|mikrotik|aruba|ruckus|linksys|"
     r"huawei technologies|zte|nokia shanghai|eero|plume", "network", 2),
    (r"amazon", "speaker", 2), (r"google", "tv", 1),
    (r"apple", "phone", 1), (r"samsung|xiaomi|oneplus|oppo|vivo|motorola|huawei device|honor", "phone", 2),
]

_PORT_RULES: List[Tuple[int, str, int]] = [
    (9100, "printer", 4), (631, "printer", 3), (515, "printer", 3),
    (8008, "tv", 3), (8009, "tv", 3), (7000, "tv", 1),
    (62078, "phone", 3), (548, "computer", 2), (3389, "computer", 3), (445, "computer", 2), (139, "computer", 1),
    (554, "camera", 3), (32400, "nas", 2), (5000, "nas", 1), (5001, "nas", 2), (1883, "iot", 2), (8123, "iot", 2),
    (22, "computer", 1), (53, "network", 2),
]

_TITLE_RULES: List[Tuple[str, str, int]] = [
    (r"router|gateway|modem|archer|deco|orbi|nighthawk|fritz|airport|mesh|wireless|unifi|openwrt|dd-wrt|mikrotik",
     "network", 3),
    (r"printer|laserjet|officejet|deskjet|epson|brother|canon|ews\b", "printer", 4),
    (r"camera|nvr|dvr|ipcam|hikvision|dahua|reolink", "camera", 4),
    (r"synology|diskstation|qnap|truenas|nas", "nas", 4),
    (r"home assistant|tasmota|shelly|wled|esphome", "iot", 4),
]


# ── helpers ───────────────────────────────────────────────────────

def is_private(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return (addr.is_private or addr.is_link_local) and not addr.is_loopback and not addr.is_multicast


def _clean_name(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    name = "".join(ch for ch in name if ch.isprintable()).strip().rstrip(".")
    for suffix in (".local", ".lan", ".home", ".localdomain", ".home.arpa", ".router"):
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)]
    return name[:64] or None


def reverse_dns(ip: str) -> Optional[str]:
    try:
        name = socket.gethostbyaddr(ip)[0]
    except (OSError, UnicodeError):
        return None
    name = _clean_name(name)
    return None if not name or name == ip or re.fullmatch(r"[\d.\-]+", name) else name


# ── NetBIOS node status (UDP 137) ─────────────────────────────────

_NB_QUERY_NAME = b"\x20" + b"CK" + b"A" * 30 + b"\x00"  # first-level encoded "*"


def parse_netbios(data: bytes) -> Optional[str]:
    """Return the unique workstation name (suffix 0x00) from a node-status response."""
    offset = 12 + len(_NB_QUERY_NAME) + 10
    if len(data) <= offset:
        return None
    count = data[offset]
    pos = offset + 1
    for _ in range(count):
        if pos + 18 > len(data):
            break
        raw, suffix, flags = data[pos:pos + 15], data[pos + 15], struct.unpack(">H", data[pos + 16:pos + 18])[0]
        pos += 18
        if suffix == 0x00 and not flags & 0x8000:  # unique (not group) workstation name
            name = raw.decode("ascii", "replace").strip()
            return _clean_name(name)
    return None


def netbios_name(ip: str, timeout: float = 1.0) -> Optional[str]:
    packet = struct.pack(">HHHHHH", 0x4E4D, 0, 1, 0, 0, 0) + _NB_QUERY_NAME + struct.pack(">HH", 0x21, 0x01)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            s.sendto(packet, (ip, 137))
            data, _ = s.recvfrom(2048)
    except OSError:
        return None
    return parse_netbios(data)


# ── mDNS reverse lookup (legacy unicast query to UDP 5353) ────────

def _read_name(data: bytes, pos: int, depth: int = 0) -> Tuple[str, int]:
    labels, end = [], None
    while pos < len(data):
        length = data[pos]
        if length == 0:
            pos += 1
            break
        if length & 0xC0 == 0xC0:  # compression pointer
            if pos + 1 >= len(data) or depth > 10:
                raise ValueError("bad pointer")
            ptr = ((length & 0x3F) << 8) | data[pos + 1]
            if end is None:
                end = pos + 2
            name, _ = _read_name(data, ptr, depth + 1)
            labels.append(name)
            pos = end
            return ".".join(x for x in labels if x), end
        labels.append(data[pos + 1:pos + 1 + length].decode("utf-8", "replace"))
        pos += 1 + length
    return ".".join(labels), (end if end is not None else pos)


def mdns_query(ip: str) -> bytes:
    rev = ".".join(reversed(ip.split("."))) + ".in-addr.arpa"
    qname = b"".join(bytes([len(p)]) + p.encode() for p in rev.split(".")) + b"\x00"
    return struct.pack(">HHHHHH", 0x1D5A, 0, 1, 0, 0, 0) + qname + struct.pack(">HH", 12, 1)


def parse_mdns_ptr(data: bytes) -> Optional[str]:
    try:
        _, _, qd, an, _, _ = struct.unpack(">HHHHHH", data[:12])
        pos = 12
        for _ in range(qd):
            _, pos = _read_name(data, pos)
            pos += 4
        for _ in range(an):
            _, pos = _read_name(data, pos)
            rtype, _, _, rdlen = struct.unpack(">HHIH", data[pos:pos + 10])
            pos += 10
            if rtype == 12:
                name, _ = _read_name(data, pos)
                return _clean_name(name)
            pos += rdlen
    except (ValueError, struct.error, IndexError):
        return None
    return None


def mdns_name(ip: str, timeout: float = 1.0) -> Optional[str]:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            s.sendto(mdns_query(ip), (ip, 5353))
            data, _ = s.recvfrom(4096)
    except OSError:
        return None
    return parse_mdns_ptr(data)


# ── services ──────────────────────────────────────────────────────

def port_open(ip: str, port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def http_title(ip: str, port: int = 80, timeout: float = 2.0) -> Optional[str]:
    """Title of the device's own web page (plain HTTP only, first 64 KB)."""
    conn = http.client.HTTPConnection(ip, port, timeout=timeout)
    try:
        conn.request("GET", "/", headers={"User-Agent": "internet-monitor", "Connection": "close"})
        resp = conn.getresponse()
        body = resp.read(65536).decode("utf-8", "replace")
        server = resp.getheader("Server")
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        conn.close()
    m = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
    title = re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
    title = title or (server or "")
    title = "".join(ch for ch in title if ch.isprintable())[:80]
    return title or None


# ── orchestration ─────────────────────────────────────────────────

def identify_all(devices: list, deadline_s: float = 25.0, workers: int = 48,
                 ports: Optional[List[int]] = None, resolvers=None) -> dict:
    """Fill ``hostname``, ``hostname_source``, ``services`` and ``http_title`` on each device in place.

    ``resolvers`` lets tests replace the network calls: a dict with any of
    ``rdns``, ``mdns``, ``netbios``, ``port`` and ``title`` callables.
    """
    r = {"rdns": reverse_dns, "mdns": mdns_name, "netbios": netbios_name, "port": port_open, "title": http_title}
    r.update(resolvers or {})
    ports = ports if ports is not None else list(SERVICE_PORTS)
    targets = [d for d in devices if is_private(d.ip) and not getattr(d, "is_self", False)]
    start = time.monotonic()
    names: Dict[str, Dict[str, Optional[str]]] = {d.ip: {} for d in targets}
    open_ports: Dict[str, List[int]] = {d.ip: [] for d in targets}

    def name_job(kind, ip):
        names[ip][kind] = r[kind](ip)

    def port_job(ip, port):
        if r["port"](ip, port):
            open_ports[ip].append(port)

    with ThreadPoolExecutor(max_workers=max(1, min(workers, 96))) as pool:
        futures = [pool.submit(name_job, k, d.ip) for d in targets for k in ("rdns", "mdns", "netbios")]
        futures += [pool.submit(port_job, d.ip, p) for d in targets for p in ports]
        done, pending = wait(futures, timeout=max(1.0, deadline_s * 0.7))
        for f in pending:
            f.cancel()
        # Web titles only for devices that answered on plain HTTP.
        title_targets = [(d.ip, p) for d in targets for p in (80, 8080) if p in open_ports[d.ip]]
        titles: Dict[str, Optional[str]] = {}

        def title_job(ip, port):
            if titles.get(ip) is None:
                titles[ip] = r["title"](ip, port)

        remaining = deadline_s - (time.monotonic() - start)
        if title_targets and remaining > 1:
            tf = [pool.submit(title_job, ip, p) for ip, p in title_targets]
            _, tp = wait(tf, timeout=remaining)
            for f in tp:
                f.cancel()

    for d in targets:
        n = names[d.ip]
        for source, label in (("mdns", "mDNS"), ("netbios", "NetBIOS"), ("rdns", "DNS")):
            if n.get(source):
                d.hostname, d.hostname_source = n[source], label
                break
        d.netbios_name = n.get("netbios")
        d.services = [{"port": p, "name": SERVICE_PORTS.get(p, str(p))} for p in sorted(set(open_ports[d.ip]))]
        d.http_title = titles.get(d.ip)
    return {"devices": len(targets), "ports_checked": len(ports), "duration_s": round(time.monotonic() - start, 1),
            "timed_out": time.monotonic() - start >= deadline_s}


def classify(d: dict) -> Tuple[str, str, List[str]]:
    """Return (type, confidence, reasons) for a device dict. Pure function, no I/O."""
    if d.get("is_self"):
        return "this_computer", "high", ["this is the computer running Internet Monitor"]
    scores: Dict[str, int] = {}
    reasons: Dict[str, List[str]] = {}

    def add(kind: str, weight: int, why: str) -> None:
        scores[kind] = scores.get(kind, 0) + weight
        if why not in reasons.setdefault(kind, []):
            reasons[kind].append(why)

    if d.get("is_gateway"):
        add("router", 10, "it is your default gateway")
    host = (d.get("hostname") or "").lower()
    for pattern, kind, w in _HOST_RULES:
        if host and re.search(pattern, host):
            add(kind, w, f"name '{d.get('hostname')}'")
            break
    vendor = (d.get("vendor") or "").lower()
    for pattern, kind, w in _VENDOR_RULES:
        if vendor and re.search(pattern, vendor):
            add(kind, w, f"made by {d.get('vendor')}")
            break
    ports = {s["port"] for s in d.get("services") or []}
    for port, kind, w in _PORT_RULES:
        if port in ports:
            add(kind, w, f"offers {SERVICE_PORTS.get(port, port)}")
    title = (d.get("http_title") or "").lower()
    for pattern, kind, w in _TITLE_RULES:
        if title and re.search(pattern, title):
            add(kind, w, f"web page '{d.get('http_title')}'")
            break
    if d.get("netbios_name") and not d.get("is_gateway"):
        add("computer", 2, "answers Windows (NetBIOS) name queries")
    if d.get("randomized_mac") and not scores:
        add("phone", 1, "private (randomized) MAC address, typical of phones and laptops")
    if not scores:
        hint = ("it did not answer name or service checks (many phones and smart devices stay silent); "
                "set the type yourself" if d.get("identified_at")
                else "not enough information; scan with Identify, or set the type yourself")
        return "unknown", "low", [hint]
    kind = max(scores, key=lambda k: scores[k])
    score = scores[kind]
    confidence = "high" if score >= 5 else "medium" if score >= 3 else "low"
    return kind, confidence, reasons[kind]
