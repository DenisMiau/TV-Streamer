"""DLNA renderer discovery (SSDP) and control (UPnP AVTransport / RenderingControl)."""
import ipaddress
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

SSDP_ADDR = ("239.255.255.250", 1900)
AVT = "urn:schemas-upnp-org:service:AVTransport:1"
RC = "urn:schemas-upnp-org:service:RenderingControl:1"

_LAN_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


def is_lan_ip(ip_str: str) -> bool:
    """Allow only loopback, RFC1918 private, link-local, or IPv6 ULA/link-local addresses."""
    try:
        addr = ipaddress.ip_address((ip_str or "").strip().split("%")[0])
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return any(addr in net for net in _LAN_NETWORKS)
    except ValueError:
        return False


def _validate_lan_url(url: str) -> str:
    """Validate that a UPnP/DLNA URL uses http(s) and points to a local LAN IP."""
    parsed = urllib.parse.urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported DLNA URL scheme: {parsed.scheme!r}")
    host = (parsed.hostname or "").strip()
    if not host or not is_lan_ip(host):
        raise ValueError(f"Refusing non-LAN DLNA URL host: {host!r}")
    return url


def local_ip_towards(target="8.8.8.8"):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target, 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def _strip_ns(tag):
    return tag.split("}", 1)[-1]


@dataclass
class Renderer:
    name: str
    ip: str
    location: str
    services: dict = field(default_factory=dict)

    @property
    def avt(self):
        return self.services.get(AVT)

    @property
    def rc(self):
        return self.services.get(RC)

    # ---------------------------------------------------------- SOAP
    def _soap(self, url, service, action, args, timeout=10):
        if not url:
            raise RuntimeError(f"TV does not support {service.split(':')[-2]}")
        url = _validate_lan_url(url)
        arg_xml = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in args.items())
        body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{service}">{arg_xml}</u:{action}>'
            "</s:Body></s:Envelope>"
        ).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPACTION": f'"{service}#{action}"',
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                resp = r.read(2 * 1024 * 1024)
        except urllib.error.HTTPError as e:
            detail = e.read()[:500].decode("utf-8", "replace")
            m = re.search(r"<errorDescription>(.*?)</errorDescription>", detail)
            c = re.search(r"<errorCode>(.*?)</errorCode>", detail)
            info = " ".join(x for x in (c.group(1) if c else "", m.group(1) if m else "") if x)
            raise RuntimeError(f"{action} failed (HTTP {e.code}) {info or detail[:160]}") from None
        out = {}
        for el in ET.fromstring(resp).iter():
            if len(el) == 0 and el.text is not None:
                out[_strip_ns(el.tag)] = el.text
        return out

    def avt_call(self, action, timeout=10, **args):
        return self._soap(self.avt, AVT, action, {"InstanceID": 0, **args}, timeout)

    def rc_call(self, action, timeout=10, **args):
        return self._soap(self.rc, RC, action, {"InstanceID": 0, **args}, timeout)

    # ---------------------------------------------------------- commands
    def load(self, url, metadata):
        try:
            self.avt_call("Stop")
        except Exception:  # noqa: BLE001
            pass
        # Long timeout: the TV may show an "allow device" prompt the first time.
        self.avt_call("SetAVTransportURI", timeout=60, CurrentURI=url, CurrentURIMetaData=metadata)
        self.avt_call("Play", Speed=1)

    def play(self):
        self.avt_call("Play", Speed=1)

    def pause(self):
        self.avt_call("Pause")

    def stop(self):
        self.avt_call("Stop")

    def seek(self, seconds):
        self.avt_call("Seek", timeout=30, Unit="REL_TIME", Target=format_time(seconds))

    def status(self):
        st = self.avt_call("GetTransportInfo", timeout=5)
        pos = self.avt_call("GetPositionInfo", timeout=5)
        return {
            "state": st.get("CurrentTransportState", "UNKNOWN"),
            "position": parse_time(pos.get("RelTime")),
            "duration": parse_time(pos.get("TrackDuration")),
        }

    def get_volume(self):
        return int(self.rc_call("GetVolume", timeout=5, Channel="Master").get("CurrentVolume", 0))

    def set_volume(self, value):
        vol = max(0, min(100, int(value)))
        self.rc_call("SetVolume", Channel="Master", DesiredVolume=vol)

    def get_mute(self):
        return self.rc_call("GetMute", timeout=5, Channel="Master").get("CurrentMute") in ("1", "true")

    def set_mute(self, mute):
        self.rc_call("SetMute", Channel="Master", DesiredMute=1 if mute else 0)


def format_time(seconds):
    seconds = max(0, int(seconds))
    return f"{seconds // 3600:02}:{seconds % 3600 // 60:02}:{seconds % 60:02}"


def parse_time(value):
    if not value or value in ("NOT_IMPLEMENTED", ""):
        return 0
    try:
        parts = [int(p) for p in value.split(".")[0].split(":")]
        if len(parts) >= 3:
            h, m, s = parts[-3:]
            return max(0, h * 3600 + m * 60 + s)
        if len(parts) == 2:
            m, s = parts
            return max(0, m * 60 + s)
        if len(parts) == 1:
            return max(0, parts[0])
        return 0
    except ValueError:
        return 0


def describe(location, ip):
    location = _validate_lan_url(location)
    with urllib.request.urlopen(location, timeout=5) as r:
        root = ET.fromstring(r.read(2 * 1024 * 1024))
    base = location
    for el in root.iter():
        if _strip_ns(el.tag) == "URLBase" and el.text:
            cand = el.text.strip()
            try:
                base = _validate_lan_url(cand)
            except ValueError:
                pass
    name, services = None, {}
    for el in root.iter():
        t = _strip_ns(el.tag)
        if t == "friendlyName" and name is None:
            name = el.text
        if t == "service":
            info = {_strip_ns(c.tag): (c.text or "").strip() for c in el}
            if info.get("serviceType") in (AVT, RC):
                ctrl_url = urllib.parse.urljoin(base, info.get("controlURL", ""))
                try:
                    services[info["serviceType"]] = _validate_lan_url(ctrl_url)
                except ValueError:
                    pass
    return Renderer(name or ip, ip, location, services)


def discover(timeout=4.0, local_ip=None):
    """Return a list of Renderer objects that support AVTransport."""
    local_ip = local_ip or local_ip_towards()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local_ip))
        sock.bind((local_ip, 0))
        sock.settimeout(0.5)
        for st in (AVT, "urn:schemas-upnp-org:device:MediaRenderer:1"):
            msg = (
                "M-SEARCH * HTTP/1.1\r\n"
                f"HOST: {SSDP_ADDR[0]}:{SSDP_ADDR[1]}\r\n"
                'MAN: "ssdp:discover"\r\nMX: 2\r\n'
                f"ST: {st}\r\n\r\n"
            ).encode()
            for _ in range(2):
                sock.sendto(msg, SSDP_ADDR)
        locations = {}
        end = time.time() + timeout
        while time.time() < end:
            try:
                data, addr = sock.recvfrom(65507)
            except socket.timeout:
                continue
            m = re.search(rb"(?im)^location:\s*(\S+)", data)
            if m:
                locations.setdefault(m.group(1).decode(), addr[0])
    finally:
        sock.close()

    found, seen = [], set()
    for loc, ip in locations.items():
        try:
            r = describe(loc, ip)
        except Exception:  # noqa: BLE001
            continue
        if r.avt and (r.name, r.ip) not in seen:
            seen.add((r.name, r.ip))
            found.append(r)
    try:
        from . import chromecast
        for cc in chromecast.discover(timeout=min(3.5, timeout)):
            if (cc.name, cc.ip) not in seen:
                seen.add((cc.name, cc.ip))
                found.append(cc)
    except Exception:  # noqa: BLE001
        pass
    return found


def probe_ip(ip):
    """Manual fallback: try well-known Samsung DLNA description URLs."""
    ip = (ip or "").strip()
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if not is_lan_ip(str(addr)):
        return None
    ip_host = f"[{addr}]" if addr.version == 6 else str(addr)
    for port, path in ((9197, "/dmr"), (7676, "/smp_4_"), (9197, "/description.xml")):
        try:
            r = describe(f"http://{ip_host}:{port}{path}", str(addr))
            if r.avt:
                return r
        except Exception:  # noqa: BLE001
            continue
    # Try direct Google Chromecast probe (port 8009)
    try:
        from . import chromecast
        cc = chromecast.probe_ip(str(addr))
        if cc:
            return cc
    except Exception:  # noqa: BLE001
        pass
    # Fall back to SSDP / mDNS discovery and filter by IP
    for r in discover(local_ip=local_ip_towards(str(addr))):
        if r.ip == str(addr):
            return r
    return None
