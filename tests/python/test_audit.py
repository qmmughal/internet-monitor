"""Security check: UPnP parsing, findings, fixes and the API."""

from collections import namedtuple

from internet_monitor import audit
from internet_monitor.models import AccessPoint, WifiInterface

IGD_XML = b"""<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
 <device><friendlyName>Home Router</friendlyName><manufacturer>Acme</manufacturer><modelName>AX1000</modelName>
  <deviceList><device><deviceList><device><serviceList><service>
   <serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType>
   <controlURL>/ctl/IPConn</controlURL>
  </service></serviceList></device></deviceList></device></deviceList>
 </device>
</root>"""


def soap_reply(fields):
    body = "".join(f"<{k}>{v}</{k}>" for k, v in fields.items())
    return (f'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
            f'<u:R xmlns:u="x">{body}</u:R></s:Body></s:Envelope>').encode()


FAULT = (b'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><s:Fault>'
         b'<faultcode>s:Client</faultcode><detail><UPnPError><errorCode>713</errorCode></UPnPError></detail>'
         b'</s:Fault></s:Body></s:Envelope>')


class FakeRouter:
    def __init__(self, mappings, external_ip="203.0.113.7"):
        self.mappings, self.external_ip, self.deleted = list(mappings), external_ip, []

    def __call__(self, url, data=None, headers=None):
        if data is None:
            return IGD_XML
        action = headers["SOAPAction"].split("#")[1].strip('"')
        text = data.decode()
        if action == "GetExternalIPAddress":
            return soap_reply({"NewExternalIPAddress": self.external_ip})
        if action == "GetGenericPortMappingEntry":
            i = int(text.split("<NewPortMappingIndex>")[1].split("<")[0])
            return soap_reply(self.mappings[i]) if i < len(self.mappings) else FAULT
        if action == "DeletePortMapping":
            self.deleted.append(text)
            return soap_reply({})
        raise AssertionError(action)


RDP_MAP = {"NewRemoteHost": "", "NewExternalPort": "3389", "NewProtocol": "TCP", "NewInternalPort": "3389",
           "NewInternalClient": "192.168.1.50", "NewEnabled": "1", "NewPortMappingDescription": "RemoteApp",
           "NewLeaseDuration": "0"}


def test_parse_igd_resolves_control_url():
    igd = audit.parse_igd(IGD_XML, "http://192.168.1.1:5000/rootDesc.xml")
    assert igd["control_url"] == "http://192.168.1.1:5000/ctl/IPConn"
    assert igd["service_type"].startswith("urn:schemas-upnp-org:service:WANIPConnection")
    assert igd["model"] == "AX1000"


def test_upnp_status_lists_mappings_and_external_ip():
    router = FakeRouter([RDP_MAP])
    st = audit.upnp_status(search=lambda: ["http://192.168.1.1:5000/rootDesc.xml"], http=router)
    assert st["enabled"] and st["external_ip"] == "203.0.113.7"
    [m] = st["mappings"]
    assert m == {"remote_host": "", "external_port": 3389, "protocol": "TCP", "internal_client": "192.168.1.50",
                 "internal_port": 3389, "description": "RemoteApp", "enabled": True, "lease_s": 0}
    assert audit.upnp_delete(st["control_url"], st["service_type"], m, http=router)["ok"]
    assert "<NewExternalPort>3389</NewExternalPort>" in router.deleted[0]


def test_upnp_off_and_only_local_urls():
    assert audit.upnp_status(search=lambda: [])["enabled"] is False
    try:
        audit._http("http://8.8.8.8/x")
    except ValueError:
        pass
    else:
        raise AssertionError("public address must be refused")


def test_nat_kind():
    assert audit.nat_kind("100.70.1.2") == "cgnat"
    assert audit.nat_kind("192.168.0.2") == "double_nat"
    assert audit.nat_kind("81.2.69.160") == "public"


Conn = namedtuple("Conn", "status laddr pid")


def test_listening_services_skips_loopback():
    conns = [Conn("LISTEN", ("0.0.0.0", 3389), None), Conn("LISTEN", ("127.0.0.1", 8765), None),
             Conn("ESTABLISHED", ("192.168.1.5", 50000), None), Conn("LISTEN", ("::", 3389), None)]
    assert [s["port"] for s in audit.listening_services(lambda: conns)] == [3389]


def _quiet(**over):
    kw = dict(upnp_fn=lambda: {"enabled": False, "note": "off"}, firewall_fn=lambda: {"available": True, "profiles": {"Public": True}},
              dns_fn=lambda: ["192.168.1.1"], listen_fn=lambda: [], redirect_fn=lambda: {"name": "x", "redirected": False, "addresses": []})
    kw.update(over)
    return kw


def test_clean_audit_scores_high():
    r = audit.run_audit(**_quiet())
    assert r["summary"]["critical"] == 0 and r["summary"]["warning"] == 0 and r["level"] == "good"
    assert r["score"] >= 90


def test_risky_audit_findings_and_fixes():
    router = FakeRouter([RDP_MAP], external_ip="81.2.69.160")
    upnp = audit.upnp_status(search=lambda: ["http://192.168.1.1:5000/rootDesc.xml"], http=router)
    devs = {"result": {"data": [
        {"ip": "192.168.1.1", "mac": "aa:aa:aa:00:00:01", "is_gateway": True, "randomized_mac": False,
         "identified_at": "t", "services": [{"port": 23}, {"port": 80}], "type_label": "Router"},
        {"ip": "192.168.1.66", "mac": "aa:aa:aa:00:00:01", "is_gateway": False, "randomized_mac": False}]}}
    wifi = WifiInterface(name="w", connected=True, ssid="Home", bssid="02:00:00:00:00:01", security="WPA2-Personal")
    twin = AccessPoint(ssid="Home", bssid="02:00:00:00:00:99", security="Open")
    r = audit.run_audit(
        wifi_iface=wifi, access_points=[twin], device_scan=devs, local_ip="192.168.1.10",
        gateway_history={"192.168.1.1": "bb:bb:bb:00:00:02"},
        **_quiet(upnp_fn=lambda: upnp, firewall_fn=lambda: {"available": True, "profiles": {"Public": False}},
                 dns_fn=lambda: ["45.11.45.11"], listen_fn=lambda: [{"port": 3389, "address": "0.0.0.0", "process": "svchost.exe"}],
                 redirect_fn=lambda: {"name": "x.com", "redirected": True, "addresses": ["1.2.3.4"]}))
    by_id = {f["id"]: f for f in r["findings"]}
    assert by_id["upnp-map:TCP:3389"]["severity"] == "critical"
    assert by_id["upnp-map:TCP:3389"]["action"]["mapping"] == {"remote_host": "", "external_port": 3389, "protocol": "TCP"}
    assert "potentially reachable" in " ".join(by_id["upnp-map:TCP:3389"]["evidence"])
    assert by_id["upnp-map:TCP:3389"]["exposure"] == "potential"  # configured, never claimed as verified
    assert by_id["fw:off"]["severity"] == "critical" and by_id["fw:off"]["fix"]
    assert by_id["evil-twin"]["severity"] == "warning"
    assert by_id["dns-redirect"]["severity"] == "warning"
    assert by_id["dns:unknown"]["severity"] == "warning"
    assert by_id["dev:aa:aa:aa:00:00:01:23"]["severity"] == "critical"  # Telnet on the router
    assert "dev:aa:aa:aa:00:00:01:http-admin" in by_id
    assert any(f["category"] == "attacks" and "MAC" in f["title"] for f in r["findings"])
    assert by_id["me:3389"]["category"] == "computer"
    assert r["level"] == "at_risk" and r["score"] < 50
    assert r["findings"][0]["severity"] == "critical"  # sorted most severe first
    assert all(f["fix"] for f in r["findings"] if f["severity"] in ("critical", "warning"))


def test_cgnat_downgrades_forward_severity():
    router = FakeRouter([RDP_MAP], external_ip="100.72.0.9")
    upnp = audit.upnp_status(search=lambda: ["http://192.168.1.1:5000/rootDesc.xml"], http=router)
    r = audit.run_audit(**_quiet(upnp_fn=lambda: upnp))
    by_id = {f["id"]: f for f in r["findings"]}
    assert by_id["upnp-map:TCP:3389"]["severity"] == "info" and by_id["nat:cgnat"]["severity"] == "ok"
