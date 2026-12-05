"""Frames out of the router's packet sniffer, decoded and summed up.

``/tool sniffer quick`` captures into the sniffer's own buffer, and
``/tool sniffer packet print terse`` hands every frame back as a hex dump:

    0 time=0.751 num=1 direction=tx src-mac=.. dst-mac=.. interface=ether1
      data=0000: ff ff ff ff ff ff 52 54  00 4c 41 01 81 00 00 64  ......RT .LA....d
      n0010: 08 06 ...

(one line per frame; the dump's rows are run together, each new row behind an
``n``). Measured on firmware 7.23.3: a frame keeps its 802.1Q tag in the dump,
the line is never wrapped, and the buffer is the sniffer's ``memory-limit``
(100KiB unless someone changed it), scrolling the oldest frames away.

Nothing here talks to a router. The point is the summary a person (or a
model) can act on: which VLANs arrive, who announces itself (LLDP, CDP, MNDP,
STP, LACP), who is looking for something (ARP, DHCP, IPv6 RS/NS, PPPoE), and
who talks most -- plus a pcap of the same frames for Wireshark.
"""

from __future__ import annotations

import ipaddress
import re
import struct
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

_FIELD_RE = re.compile(r"([a-z][a-z0-9-]*)=(\S*)")
_HEX_BYTE_RE = re.compile(r"[0-9a-fA-F]{2}")
#: A dump row is 16 bytes: two groups of eight "xx " with two spaces between.
_ROW_HEX_CHARS = 48


@dataclass
class Frame:
    num: int
    time: float
    direction: str  # "rx", "tx" or what the router said
    interface: str
    data: bytes
    # Filled by decode():
    src: str = ""
    dst: str = ""
    vlans: list[int] = field(default_factory=list)
    ethertype: int = 0
    proto: str = ""
    summary: str = ""
    src_ip: str = ""
    dst_ip: str = ""
    #: (kind, key, text) of an announcement or a request, see decode().
    notes: list[tuple[str, str, str]] = field(default_factory=list)


# --- reading the print ----------------------------------------------------------

def hex_dump_bytes(text: str) -> bytes:
    """The bytes of one ``data=`` dump. Rows are found by their offsets in
    order (0000, 0010, ...), so ASCII that happens to look like hex is never
    read as data."""
    out = bytearray()
    pos = 0
    offset = 0
    while True:
        marker = f"{offset:04x}: "
        # Every row after the first follows its 'n' separator.
        at = text.find(marker) if offset == 0 else _row_start(text, marker, pos)
        if at < 0:
            break
        start = at + len(marker)
        row = _HEX_BYTE_RE.findall(text[start:start + _ROW_HEX_CHARS])
        if not row:
            break
        out.extend(bytes.fromhex("".join(row[:16])))
        if len(row) < 16:
            break
        pos = start + _ROW_HEX_CHARS
        offset += 16
    return bytes(out)


def _row_start(text: str, marker: str, pos: int) -> int:
    """Where ``marker`` starts, if it follows a row separator at ``pos`` or
    just after the previous row's ASCII column (at most 17 characters)."""
    for sep in ("n", "\\n", "\n"):
        at = text.find(sep + marker, pos)
        if 0 <= at <= pos + 24:
            return at + len(sep)
    return -1


def parse_packets(text: str) -> list[Frame]:
    """Frames from ``/tool sniffer packet print terse without-paging``."""
    frames: list[Frame] = []
    for line in text.splitlines():
        if " data=" not in line and not line.lstrip().startswith("data="):
            continue
        head, _, dump = line.partition("data=")
        fields = dict(_FIELD_RE.findall(head))
        try:
            num = int(fields.get("num", "0"))
            when = float(fields.get("time", "0") or 0)
        except ValueError:
            continue
        data = hex_dump_bytes(dump)
        if len(data) < 14:
            continue
        frames.append(Frame(num=num, time=when, direction=fields.get("direction", ""),
                            interface=fields.get("interface", ""), data=data))
    return frames


# --- decoding ---------------------------------------------------------------------

def mac(b: bytes) -> str:
    return ":".join(f"{x:02X}" for x in b)


def locally_administered(addr: str) -> bool:
    """Bit 1 of the first octet: set on random, VM and container MACs."""
    try:
        return bool(int(addr[:2], 16) & 0x02) and not int(addr[:2], 16) & 0x01
    except ValueError:
        return False


def _ip4(b: bytes) -> str:
    return str(ipaddress.IPv4Address(b))


def _ip6(b: bytes) -> str:
    return str(ipaddress.IPv6Address(b))


def _text(b: bytes) -> str:
    s = b.decode("utf-8", "replace").strip("\x00").strip()
    return "".join(ch if ch.isprintable() else "?" for ch in s)[:80]


ETHERTYPES = {
    0x0800: "ipv4", 0x0806: "arp", 0x86DD: "ipv6", 0x8100: "vlan", 0x88A8: "qinq",
    0x88CC: "lldp", 0x8809: "slow-protocols", 0x8863: "pppoe-discovery",
    0x8864: "pppoe-session", 0x8847: "mpls", 0x8848: "mpls-multicast",
    0x888E: "eapol (802.1X)", 0x88E5: "macsec", 0x88F7: "ptp", 0x893A: "ieee1905",
    0x8899: "realtek-rrcp/rldp", 0x9000: "loopback (keepalive)", 0x0842: "wake-on-lan",
    0x88E1: "homeplug", 0x8035: "rarp", 0x88B5: "local-experimental",
    0x88B6: "local-experimental", 0x8892: "profinet", 0x88A4: "ethercat",
}
IP_PROTOCOLS = {1: "icmp", 2: "igmp", 6: "tcp", 17: "udp", 47: "gre", 50: "esp",
                51: "ah", 58: "icmpv6", 89: "ospf", 103: "pim", 112: "vrrp", 4: "ipip"}
_DHCP_TYPES = {1: "DISCOVER", 2: "OFFER", 3: "REQUEST", 4: "DECLINE", 5: "ACK",
               6: "NAK", 7: "RELEASE", 8: "INFORM"}
_PPPOE_CODES = {0x09: "PADI (looking for a PPPoE server)", 0x07: "PADO (server offer)",
                0x19: "PADR", 0x65: "PADS", 0xA7: "PADT"}


def decode(f: Frame) -> Frame:
    d = f.data
    f.dst, f.src = mac(d[0:6]), mac(d[6:12])
    i = 12
    etype = struct.unpack_from("!H", d, i)[0]
    while etype in (0x8100, 0x88A8, 0x9100) and len(d) >= i + 6:
        f.vlans.append(struct.unpack_from("!H", d, i + 2)[0] & 0x0FFF)
        i += 4
        etype = struct.unpack_from("!H", d, i)[0]
    i += 2
    f.ethertype = etype
    body = d[i:]
    try:
        if etype <= 1500:
            _llc(f, body[:etype])
        elif etype == 0x0806:
            _arp(f, body)
        elif etype == 0x0800:
            _ipv4(f, body)
        elif etype == 0x86DD:
            _ipv6(f, body)
        elif etype == 0x88CC:
            _lldp(f, body)
        elif etype == 0x8809:
            _slow(f, body)
        elif etype in (0x8863, 0x8864):
            _pppoe(f, etype, body)
        else:
            f.proto = ETHERTYPES.get(etype, f"ethertype 0x{etype:04x}")
            if etype not in ETHERTYPES:
                f.notes.append(("other", f"0x{etype:04x}",
                                f"unknown ethertype 0x{etype:04x}"))
    except (struct.error, IndexError, ValueError):
        f.proto = f.proto or ETHERTYPES.get(etype, f"0x{etype:04x}")
        f.summary = f.summary or "(truncated or malformed)"
    if not f.summary:
        f.summary = f.proto
    return f


def _llc(f: Frame, b: bytes) -> None:
    if len(b) >= 3 and b[0] == 0x42 and b[1] == 0x42:
        _stp(f, b[3:], "stp")
    elif len(b) >= 8 and b[0:3] == b"\xaa\xaa\x03":
        oui, pid = b[3:6], struct.unpack_from("!H", b, 6)[0]
        if oui == b"\x00\x00\x0c" and pid == 0x2000:
            _cdp(f, b[8:])
        elif oui == b"\x00\x00\x0c" and pid == 0x010B:
            _stp(f, b[8:], "pvst+")
        elif oui == b"\x00\x00\x0c" and pid == 0x2004:
            f.proto, f.summary = "dtp", "Cisco DTP (trunk negotiation)"
            f.notes.append(("announce", f.src, "Cisco DTP: a Cisco port negotiating a trunk"))
        elif oui == b"\x00\x00\x0c" and pid == 0x0111:
            f.proto, f.summary = "udld", "Cisco UDLD"
            f.notes.append(("announce", f.src, "Cisco UDLD"))
        else:
            f.proto = f"snap {oui.hex()}/0x{pid:04x}"
    elif len(b) >= 3 and b[0] == 0xE0 and b[1] == 0xE0:
        f.proto = "ipx"
    else:
        f.proto = f"802.3 llc {b[:3].hex()}" if b else "802.3"


def _bridge_id(b: bytes) -> str:
    prio = struct.unpack_from("!H", b, 0)[0]
    return f"{prio >> 12 << 12}/{mac(b[2:8])}" + (f" (vlan {prio & 0xFFF})" if prio & 0xFFF else "")


def _stp(f: Frame, b: bytes, kind: str) -> None:
    version, btype = b[2], b[3]
    name = {0: "STP", 2: "RSTP", 3: "MSTP"}.get(version, f"STP v{version}")
    if kind == "pvst+":
        name = "Cisco PVST+ " + name
    f.proto = kind
    if btype == 0x80:
        f.summary = f"{name} topology change notification"
        f.notes.append(("announce", f.src, f"{name} TCN: a topology change on that side"))
        return
    root, cost, bridge, port = b[5:13], struct.unpack_from("!I", b, 13)[0], b[17:25], b[25:27]
    tc = " TOPOLOGY-CHANGE" if b[4] & 0x01 else ""
    f.summary = (f"{name} root {_bridge_id(root)} cost {cost} bridge {_bridge_id(bridge)} "
                 f"port 0x{port.hex()}{tc}")
    f.notes.append(("announce", f.src, f"{name}: bridge {_bridge_id(bridge)}, root "
                    f"{_bridge_id(root)}, root cost {cost}, port 0x{port.hex()}{tc}"))


def _tlvs16(b: bytes, header_counts: bool) -> list[tuple[int, bytes]]:
    out, i = [], 0
    while i + 4 <= len(b):
        t, ln = struct.unpack_from("!HH", b, i)
        size = ln if header_counts else ln + 4
        if size < 4:
            break
        out.append((t, b[i + 4:i + size]))
        i += size
    return out


def _cdp(f: Frame, b: bytes) -> None:
    f.proto = "cdp"
    info: OrderedDict[str, str] = OrderedDict()
    for t, v in _tlvs16(b[4:], header_counts=True):
        if t == 0x01:
            info["device"] = _text(v)
        elif t == 0x03:
            info["port"] = _text(v)
        elif t == 0x06:
            info["platform"] = _text(v)
        elif t == 0x05:
            info["software"] = _text(v).splitlines()[0] if v else ""
        elif t == 0x0A and len(v) >= 2:
            info["native-vlan"] = str(struct.unpack_from("!H", v)[0])
        elif t in (0x02, 0x16):
            addrs = _cdp_addresses(v)
            if addrs:
                info.setdefault("address", ", ".join(addrs))
    text = " ".join(f"{k}={v}" for k, v in info.items())
    f.summary = f"CDP {text}"
    f.notes.append(("announce", f.src, f"CDP: {text}"))


def _cdp_addresses(v: bytes) -> list[str]:
    out = []
    try:
        n, i = struct.unpack_from("!I", v)[0], 4
        for _ in range(min(n, 8)):
            plen = v[i + 1]
            proto = v[i + 2:i + 2 + plen]
            alen = struct.unpack_from("!H", v, i + 2 + plen)[0]
            addr = v[i + 4 + plen:i + 4 + plen + alen]
            if proto == b"\xcc" and alen == 4:
                out.append(_ip4(addr))
            i += 4 + plen + alen
    except (struct.error, IndexError):
        pass
    return out


def _lldp(f: Frame, b: bytes) -> None:
    f.proto = "lldp"
    info: OrderedDict[str, str] = OrderedDict()
    i = 0
    while i + 2 <= len(b):
        hdr = struct.unpack_from("!H", b, i)[0]
        t, ln = hdr >> 9, hdr & 0x1FF
        v = b[i + 2:i + 2 + ln]
        i += 2 + ln
        if t == 0:
            break
        if t in (1, 2) and v:
            sub, val = v[0], v[1:]
            shown = mac(val) if sub in (3, 4) and t == 1 or sub == 3 and t == 2 and len(val) == 6 \
                else _text(val)
            info["chassis" if t == 1 else "port"] = shown
        elif t == 4:
            info["port-descr"] = _text(v)
        elif t == 5:
            info["name"] = _text(v)
        elif t == 6:
            info["descr"] = _text(v)[:60]
        elif t == 8 and len(v) >= 2:
            alen, sub = v[0], v[1]
            if sub == 1 and alen == 5:
                info["mgmt"] = _ip4(v[2:6])
            elif sub == 2 and alen == 17:
                info["mgmt6"] = _ip6(v[2:18])
        elif t == 127 and len(v) >= 4:
            oui, sub = v[0:3], v[3]
            if oui == b"\x00\x80\xc2" and sub == 1 and len(v) >= 6:
                info["pvid"] = str(struct.unpack_from("!H", v, 4)[0])
            elif oui == b"\x00\x80\xc2" and sub == 3 and len(v) >= 7:
                vid, nlen = struct.unpack_from("!HB", v, 4)
                names = info.get("vlans", "")
                info["vlans"] = (names + "," if names else "") + f"{vid}:{_text(v[7:7 + nlen])}"
    text = " ".join(f"{k}={v}" for k, v in info.items())
    f.summary = f"LLDP {text}"
    f.notes.append(("announce", f.src, f"LLDP: {text}"))


def _slow(f: Frame, b: bytes) -> None:
    sub = b[0]
    if sub == 1 and len(b) >= 20:
        prio, sysmac, key, pprio, port = struct.unpack_from("!H6sHHH", b, 4)
        f.proto = "lacp"
        f.summary = f"LACP actor {mac(sysmac)} key {key} port {port}"
        f.notes.append(("announce", f.src, f"LACP: a bonded/LAG port, actor system "
                        f"{mac(sysmac)} key {key} port {port}"))
    elif sub == 3:
        f.proto, f.summary = "oam", "802.3ah link OAM"
    else:
        f.proto = f"slow-protocol {sub}"


def _pppoe(f: Frame, etype: int, b: bytes) -> None:
    code = b[1]
    f.proto = "pppoe"
    if etype == 0x8863:
        what = _PPPOE_CODES.get(code, f"code 0x{code:02x}")
        f.summary = f"PPPoE {what}"
        kind = "request" if code in (0x09, 0x19) else "announce"
        f.notes.append((kind, f.src, f"PPPoE {what}"))
    else:
        f.summary = "PPPoE session"


def _arp(f: Frame, b: bytes) -> None:
    op = struct.unpack_from("!H", b, 6)[0]
    sha, spa, tha, tpa = b[8:14], _ip4(b[14:18]), b[18:24], _ip4(b[24:28])
    f.proto, f.src_ip = "arp", spa
    if op == 1:
        if spa == tpa:
            f.summary = f"ARP announce {spa} is at {mac(sha)} (gratuitous)"
            f.notes.append(("announce", f.src, f"gratuitous ARP: {spa} is at {mac(sha)}"))
        elif spa == "0.0.0.0":
            f.summary = f"ARP probe: is anyone using {tpa}?"
            f.notes.append(("request", f.src, f"ARP probe for {tpa} (checking before taking it)"))
        else:
            f.summary = f"ARP who has {tpa}? tell {spa}"
            f.notes.append(("request", f.src, f"ARP: {spa} asks who has {tpa}"))
    elif op == 2:
        f.summary = f"ARP reply {spa} is at {mac(sha)}"
        f.dst_ip = tpa
    else:
        f.summary = f"ARP op {op}"


def _ipv4(f: Frame, b: bytes) -> None:
    ihl = (b[0] & 0x0F) * 4
    proto = b[9]
    f.src_ip, f.dst_ip = _ip4(b[12:16]), _ip4(b[16:20])
    payload = b[ihl:]
    _transport(f, proto, payload)


def _ipv6(f: Frame, b: bytes) -> None:
    nxt = b[6]
    f.src_ip, f.dst_ip = _ip6(b[8:24]), _ip6(b[24:40])
    payload = b[40:]
    # Hop-by-hop (MLD reports carry one); other extension headers are rare here.
    if nxt == 0 and len(payload) >= 2:
        nxt, payload = payload[0], payload[(payload[1] + 1) * 8:]
    _transport(f, nxt, payload)


def _transport(f: Frame, proto: int, p: bytes) -> None:
    name = IP_PROTOCOLS.get(proto, f"ip-proto {proto}")
    v6 = ":" in f.src_ip
    f.proto = ("ipv6:" if v6 else "ip:") + name
    pair = f"{f.src_ip} > {f.dst_ip}"
    if proto in (6, 17) and len(p) >= 4:
        sport, dport = struct.unpack_from("!HH", p)
        pair = f"{f.src_ip}:{sport} > {f.dst_ip}:{dport}"
        f.summary = f"{name} {pair}"
        if proto == 17:
            _udp(f, sport, dport, p[8:])
        return
    if proto == 112 and len(p) >= 8:
        vrid, prio, count = p[1], p[2], p[3]
        addrs = [_ip4(p[8 + 4 * k:12 + 4 * k]) for k in range(min(count, 8))
                 if len(p) >= 12 + 4 * k] if not v6 else []
        f.summary = f"VRRP vrid {vrid} prio {prio} {', '.join(addrs)} from {f.src_ip}"
        f.notes.append(("announce", f.src, f"VRRP: vrid {vrid} priority {prio} for "
                        f"{', '.join(addrs) or '?'} from {f.src_ip}"))
        return
    if proto == 58 and p:
        t = p[0]
        if t == 133:
            f.summary = f"ICMPv6 router solicitation from {f.src_ip}"
            f.notes.append(("request", f.src, "IPv6 router solicitation (looking for a router)"))
        elif t == 134:
            f.summary = f"ICMPv6 router advertisement from {f.src_ip}"
            f.notes.append(("announce", f.src, f"IPv6 router advertisement from {f.src_ip}"))
        elif t == 135 and len(p) >= 24:
            target = _ip6(p[8:24])
            f.summary = f"ICMPv6 neighbor solicitation for {target}"
            if f.src_ip == "::":
                f.notes.append(("request", f.src, f"IPv6 DAD probe for {target}"))
        elif t == 136 and len(p) >= 24:
            f.summary = f"ICMPv6 neighbor advertisement {_ip6(p[8:24])}"
        elif t in (130, 131, 143):
            f.summary = f"MLD report/query from {f.src_ip}"
        else:
            f.summary = f"ICMPv6 type {t} {pair}"
        return
    if proto == 2:
        f.summary = f"IGMP {pair}"
        return
    if proto == 89:
        f.summary = f"OSPF {pair}"
        f.notes.append(("announce", f.src, f"OSPF hello/packet from {f.src_ip}"))
        return
    f.summary = f"{name} {pair}"


def _udp(f: Frame, sport: int, dport: int, p: bytes) -> None:
    if {sport, dport} & {67, 68} and len(p) >= 240 and p[236:240] == b"\x63\x82\x53\x63":
        _dhcp(f, p)
    elif dport == 5678 or sport == 5678:
        _mndp(f, p)
    elif dport == 547 or dport == 546:
        f.summary = f"DHCPv6 {f.src_ip} > {f.dst_ip}"
        if dport == 547:
            f.notes.append(("request", f.src, f"DHCPv6 from {f.src_ip} (looking for a server)"))
    elif dport == 5353:
        f.summary = f"mDNS from {f.src_ip}"
    elif dport == 1900:
        f.summary = f"SSDP from {f.src_ip}"
    elif dport == 137 or dport == 138:
        f.summary = f"NetBIOS from {f.src_ip}"
    elif dport == 5246 or dport == 5247:
        f.summary = f"CAPWAP from {f.src_ip}"
        f.notes.append(("announce", f.src, f"CAPWAP (wireless controller/AP) from {f.src_ip}"))
    elif dport == 520 or dport == 521:
        f.summary = f"RIP from {f.src_ip}"
        f.notes.append(("announce", f.src, f"RIP from {f.src_ip}"))


def _dhcp(f: Frame, p: bytes) -> None:
    op, ciaddr, yiaddr = p[0], _ip4(p[12:16]), _ip4(p[16:20])
    chaddr = mac(p[28:34])
    opts: dict[int, bytes] = {}
    i = 240
    while i < len(p) and p[i] != 255:
        if p[i] == 0:
            i += 1
            continue
        if i + 1 >= len(p):
            break
        opts[p[i]] = p[i + 2:i + 2 + p[i + 1]]
        i += 2 + p[i + 1]
    mtype = _DHCP_TYPES.get(opts.get(53, b"\x00")[0], "?")
    bits = [f"client {chaddr}"]
    if 12 in opts:
        bits.append(f"host {_text(opts[12])}")
    if 50 in opts and len(opts[50]) == 4:
        bits.append(f"wants {_ip4(opts[50])}")
    if yiaddr != "0.0.0.0":
        bits.append(f"offered {yiaddr}")
    if 54 in opts and len(opts[54]) == 4:
        bits.append(f"server {_ip4(opts[54])}")
    if 3 in opts and len(opts[3]) >= 4:
        bits.append(f"gateway {_ip4(opts[3][:4])}")
    if 60 in opts:
        bits.append(f"vendor {_text(opts[60])}")
    if ciaddr != "0.0.0.0":
        bits.append(f"ciaddr {ciaddr}")
    text = f"DHCP {mtype} " + " ".join(bits)
    f.proto, f.summary = "dhcp", text
    kind = "request" if op == 1 else "announce"
    if mtype in ("OFFER", "ACK", "NAK"):
        text += f" (a DHCP server at {f.src_ip})"
    f.notes.append((kind, f.src, text))


_MNDP_FIELDS = {1: "mac", 5: "identity", 7: "version", 8: "platform", 11: "software-id",
                12: "board", 16: "interface", 17: "address"}


def _mndp(f: Frame, p: bytes) -> None:
    info: OrderedDict[str, str] = OrderedDict()
    i = 4
    while i + 4 <= len(p):
        t, ln = struct.unpack_from("!HH", p, i)
        v = p[i + 4:i + 4 + ln]
        i += 4 + ln
        name = _MNDP_FIELDS.get(t)
        if not name:
            continue
        if t == 1 and len(v) == 6:
            info[name] = mac(v)
        elif t == 17 and len(v) == 4:
            info[name] = _ip4(v)
        else:
            info[name] = _text(v)
    info.pop("mac", None)
    text = " ".join(f"{k}={v}" for k, v in info.items())
    f.proto, f.summary = "mndp", f"MNDP {text}"
    f.notes.append(("announce", f.src, f"MNDP: {text}"))


# --- filtering and summing up --------------------------------------------------------

def _in_any(ip: str, nets: list[ipaddress._BaseNetwork]) -> bool:
    if not ip or not nets:
        return False
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a.version == n.version and a in n for n in nets)


def keep(frames: list[Frame], *, exclude_src_macs: set[str],
         exclude_src_nets: list[ipaddress._BaseNetwork]) -> list[Frame]:
    """Drop frames whose source MAC is listed, or whose source IP (an ARP
    sender included) lies in a listed network."""
    return [f for f in frames
            if f.src not in exclude_src_macs and not _in_any(f.src_ip, exclude_src_nets)]


def _ago(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def summarize(frames: list[Frame], *, packets: int, known_ips: dict[str, str] | None = None
              ) -> list[str]:
    """What the frames say, most useful first."""
    out: list[str] = []
    if not frames:
        return ["No frames left to show."]

    # Who is who: a MAC's addresses, from IP/ARP sources it sent.
    ips: dict[str, set[str]] = {}
    for f in frames:
        if f.src_ip and f.src_ip not in ("0.0.0.0", "::") and not f.src_ip.startswith("fe80"):
            ips.setdefault(f.src, set()).add(f.src_ip)
    for m, ip in (known_ips or {}).items():
        ips.setdefault(m, set()).add(ip)

    def who(m: str) -> str:
        bits = sorted(ips.get(m, ()))[:3]
        tag = " (locally administered)" if locally_administered(m) else ""
        return m + (f" [{', '.join(bits)}]" if bits else "") + tag

    # VLANs
    vlan_frames: dict[tuple[int, ...], Counter] = {}
    for f in frames:
        if f.vlans:
            vlan_frames.setdefault(tuple(f.vlans), Counter())[f.src] += 1
    if vlan_frames:
        out.append("VLAN-tagged frames:")
        for vids, by_src in sorted(vlan_frames.items()):
            label = "/".join(str(v) for v in vids)
            talkers = ", ".join(f"{who(m)} x{n}" for m, n in by_src.most_common(5))
            more = f" (+{len(by_src) - 5} more sources)" if len(by_src) > 5 else ""
            out.append(f"  vlan {label}: {sum(by_src.values())} frames from {talkers}{more}")
    else:
        out.append("VLAN-tagged frames: none.")

    for kind, title in (("announce", "Announcing themselves"),
                        ("request", "Looking for something"),
                        ("other", "Unusual frame types")):
        seen: OrderedDict[tuple[str, str, tuple[int, ...]], int] = OrderedDict()
        for f in frames:
            for k, src, text in f.notes:
                if k == kind:
                    key = (src, text, tuple(f.vlans))
                    seen[key] = seen.get(key, 0) + 1
        if seen:
            out.append(f"{title}:")
            for (src, text, vids), n in list(seen.items())[:40]:
                v = f" vlan {'/'.join(map(str, vids))}" if vids else ""
                out.append(f"  {who(src)}{v}: {text}" + (f" (x{n})" if n > 1 else ""))
            if len(seen) > 40:
                out.append(f"  ... {len(seen) - 40} more")

    # Talkers by source MAC
    stats: dict[str, dict] = {}
    for f in frames:
        s = stats.setdefault(f.src, {"n": 0, "bytes": 0, "dirs": Counter(), "protos": Counter(),
                                     "vlans": set()})
        s["n"] += 1
        s["bytes"] += len(f.data)
        s["dirs"][f.direction] += 1
        s["protos"][f.proto] += 1
        s["vlans"].update(f.vlans or [0])
    out.append(f"Sources ({len(stats)}), busiest first:")
    for m, s in sorted(stats.items(), key=lambda kv: -kv[1]["n"])[:25]:
        protos = ", ".join(f"{p} {n}" for p, n in s["protos"].most_common(4))
        vl = ",".join("untagged" if v == 0 else str(v) for v in sorted(s["vlans"]))
        dirs = "/".join(f"{d} {n}" for d, n in s["dirs"].most_common())
        out.append(f"  {who(m)}: {_ago(s['n'], 'frame')}, {s['bytes']} B, {dirs}, "
                   f"vlan {vl}; {protos}")
    if len(stats) > 25:
        out.append(f"  ... {len(stats) - 25} more sources")

    if packets > 0:
        shown = frames[-packets:]
        out.append(f"Frames ({'last ' + str(len(shown)) + ' of ' if len(shown) < len(frames) else ''}"
                   f"{len(frames)}):")
        for f in shown:
            v = f" vlan {'/'.join(map(str, f.vlans))}" if f.vlans else ""
            out.append(f"  {f.time:8.3f} {f.direction or '?':2} {f.interface}{v} "
                       f"{f.src} > {f.dst} {f.summary}")
    return out


# --- pcap ----------------------------------------------------------------------------

def write_pcap(path: Path, frames: list[Frame], start_epoch: float) -> None:
    """Classic libpcap, Ethernet link type: what Wireshark and tcpdump read.
    Times are the router's offsets from the start of the capture, laid on the
    local clock at the moment the capture was asked for."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        for f in frames:
            ts = start_epoch + f.time
            sec = int(ts)
            usec = int(round((ts - sec) * 1_000_000))
            if usec >= 1_000_000:
                sec, usec = sec + 1, usec - 1_000_000
            fh.write(struct.pack("<IIII", sec, usec, len(f.data), len(f.data)))
            fh.write(f.data)
