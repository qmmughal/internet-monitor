"""Device identification, type classification and the related device options."""

import struct

from internet_monitor import config, devices, identify
from internet_monitor.models import ProviderResult
from internet_monitor.runner import CommandResult

ARP = """
Interface: 192.168.1.10 --- 0xb
  Internet Address      Physical Address      Type
  192.168.1.1           70-f1-96-00-00-01     dynamic
  192.168.1.20          3c-22-fb-00-00-02     dynamic
  192.168.1.30          00-15-5d-00-00-03     dynamic
"""


def _route():
    return ProviderResult(mode="live", source="t", data={"gateway": "192.168.1.1", "local_ip": "192.168.1.10"})


def _discover(**kw):
    kw.setdefault("self_fn", None)
    return devices.discover(runner=lambda a, timeout=10: CommandResult(a, 0, stdout=ARP), oui=devices.OuiDatabase(paths=[]),
                            route=_route, system="Windows", **kw)


# ── wire formats ──────────────────────────────────────────────────

def test_parse_netbios_picks_unique_workstation_name():
    header = b"\x00" * 12 + identify._NB_QUERY_NAME + b"\x00" * 10
    names = [(b"WORKGROUP      ", 0x00, 0x8400), (b"DESKTOP-ABC123 ", 0x00, 0x0400), (b"DESKTOP-ABC123 ", 0x20, 0x0400)]
    body = bytes([len(names)]) + b"".join(n + bytes([s]) + struct.pack(">H", f) for n, s, f in names)
    assert identify.parse_netbios(header + body) == "DESKTOP-ABC123"
    assert identify.parse_netbios(b"short") is None


def test_parse_mdns_ptr_with_compression():
    query = identify.mdns_query("192.168.1.20")
    rdata = b"\x0bLiving-Room\x05local\x00"
    answer = b"\xc0\x0c" + struct.pack(">HHIH", 12, 1, 120, len(rdata)) + rdata  # name points at the question
    response = struct.pack(">HHHHHH", 0x1D5A, 0x8400, 1, 1, 0, 0) + query[12:] + answer
    assert identify.parse_mdns_ptr(response) == "Living-Room"
    assert identify.parse_mdns_ptr(b"\x00" * 5) is None


def test_clean_name_strips_local_suffixes():
    assert identify._clean_name("Johns-iPhone.local.") == "Johns-iPhone"
    assert identify._clean_name("printer.lan") == "printer"
    assert identify._clean_name("") is None


def test_only_private_addresses_are_contacted():
    assert identify.is_private("192.168.1.5") and identify.is_private("10.0.0.1") and identify.is_private("fe80::1")
    assert not identify.is_private("8.8.8.8") and not identify.is_private("127.0.0.1")


# ── classification ────────────────────────────────────────────────

def test_classify_rules():
    assert identify.classify({"is_gateway": True})[0] == "router"
    assert identify.classify({"hostname": "Johns-iPhone"})[:2] == ("phone", "high")
    assert identify.classify({"services": [{"port": 9100}, {"port": 631}]})[0] == "printer"
    assert identify.classify({"services": [{"port": 8008}, {"port": 8009}]})[0] == "tv"
    assert identify.classify({"vendor": "Microsoft Hyper-V (virtual)"})[0] == "vm"
    assert identify.classify({"vendor": "Espressif Inc."})[0] == "iot"
    assert identify.classify({"netbios_name": "DESKTOP-1", "services": [{"port": 445}]})[0] == "computer"
    assert identify.classify({"is_self": True})[0] == "this_computer"
    kind, confidence, reasons = identify.classify({"randomized_mac": True})
    assert (kind, confidence) == ("phone", "low") and "private" in reasons[0]
    assert identify.classify({})[0] == "unknown"


def test_classify_explains_itself():
    _, _, reasons = identify.classify({"hostname": "HP123ABC", "vendor": "HP Inc.", "services": [{"port": 9100}]})
    assert any("9100" in r or "Printer" in r for r in reasons)


# ── orchestration ─────────────────────────────────────────────────

def test_identify_all_uses_resolvers_and_skips_public(monkeypatch):
    calls = []
    ds = [devices.Device(ip="192.168.1.20", mac="3c:22:fb:00:00:02"), devices.Device(ip="8.8.8.8", mac="aa:bb:cc:00:00:01")]
    resolvers = {
        "rdns": lambda ip: calls.append(("rdns", ip)) or "living-room-tv",
        "mdns": lambda ip: None,
        "netbios": lambda ip: None,
        "port": lambda ip, port: port in (80, 8009),
        "title": lambda ip, port: "Bravia",
    }
    info = identify.identify_all(ds, ports=[22, 80, 8009], resolvers=resolvers)
    assert info["devices"] == 1 and ("rdns", "8.8.8.8") not in calls
    tv = ds[0]
    assert tv.hostname == "living-room-tv" and tv.hostname_source == "DNS"
    assert [s["port"] for s in tv.services] == [80, 8009] and tv.http_title == "Bravia"
    assert ds[1].hostname is None and ds[1].services == []


def test_discover_classifies_and_identifies():
    def fake_identify(ds):
        for d in ds:
            if d.ip == "192.168.1.20":
                d.hostname, d.hostname_source = "Johns-iPhone", "mDNS"
        return {"devices": len(ds)}

    res = _discover(identify_devices=True, identify_fn=fake_identify)
    by_ip = {d["ip"]: d for d in res["result"]["data"]}
    assert by_ip["192.168.1.1"]["type"] == "router"
    assert by_ip["192.168.1.20"]["type"] == "phone" and by_ip["192.168.1.20"]["identified_at"]
    assert by_ip["192.168.1.30"]["type"] == "vm"  # built-in prefix even without an OUI database
    assert "identification" in res["method"] and res["device_types"]["tv"]


def test_passive_scan_remembers_identified_names():
    _discover(identify_devices=True, identify_fn=lambda ds: [setattr(d, "hostname", "nas-box") for d in ds
                                                              if d.ip == "192.168.1.20"])
    res = _discover()
    d = next(x for x in res["result"]["data"] if x["ip"] == "192.168.1.20")
    assert d["hostname"] == "nas-box" and d["hostname_source"] == "remembered"
    assert "no packets sent" in res["method"]


def test_user_type_overrides_guess():
    known = devices.KnownDevices()
    known.set_type("00:15:5d:00:00:03", "nas")
    d = next(x for x in _discover()["result"]["data"] if x["ip"] == "192.168.1.30")
    assert d["type"] == "nas" and d["type_source"] == "user" and d["type_label"] == "NAS / server"
    devices.KnownDevices().set_type("00:15:5d:00:00:03", None)
    d = next(x for x in _discover()["result"]["data"] if x["ip"] == "192.168.1.30")
    assert d["type"] == "vm" and d["type_source"] == "auto"


def test_set_type_validates():
    known = devices.KnownDevices()
    for mac, kind in (("nope", "tv"), ("aa:bb:cc:dd:ee:ff", "spaceship")):
        try:
            known.set_type(mac, kind)
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


def test_self_device_is_listed_but_never_new():
    me = devices.Device(ip="192.168.1.10", mac="11:22:33:44:55:66", is_self=True, hostname="my-pc")
    _discover(self_fn=lambda ip: me)  # baseline
    res = _discover(self_fn=lambda ip: devices.Device(ip="192.168.1.10", mac="66:55:44:33:22:11", is_self=True))
    d = next(x for x in res["result"]["data"] if x["is_self"])
    assert d["type"] == "this_computer" and not d["new"] and "66:55:44:33:22:11" not in res["new_devices"]


def test_update_vendor_database(tmp_path):
    good = "\n".join(f"{i:06X}     (base 16)\t\tVendor {i}" for i in range(1500)).encode()
    res = devices.update_vendor_database(sources=["https://x/bad", "https://x/good"],
                                         fetch=lambda url: b"<html>blocked</html>" if "bad" in url else good)
    assert res["ok"] and res["entries"] == 1500 and res["source"].endswith("good")
    assert (config.home() / "oui.txt").is_file()
    assert devices.OuiDatabase().lookup("00:00:05:aa:bb:cc") == "Vendor 5"
    failed = devices.update_vendor_database(sources=["https://x/bad"], fetch=lambda url: (_ for _ in ()).throw(OSError("down")))
    assert not failed["ok"] and "down" in failed["errors"][0]
