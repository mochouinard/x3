"""Offline tests for the x3 MCP sniff tool (x3/mcp/frames.py + sniff):

    python tests/test_mcp_sniff.py

No router. Three frames are exactly as a 7.23.3 lab router printed them;
the rest are built here in the sniffer's dump layout. Pins:

  * the dump reads back to whole frames, 802.1Q tags kept, and ASCII that
    looks like hex is never taken for data;
  * ARP, DHCP, RSTP, LACP, CDP and LLDP decode to what a person acts on;
  * excluded sources are left out and the summary says how many;
  * the console sees only built commands: state check, capture, read back;
  * a sniffer someone else is running is never taken over;
  * a scrolled buffer is told, and a pcap is one Wireshark can open.
"""

import ipaddress
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="x3-mcp-sniff-")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP, "data")

from x3.proto.configexport import ConfigExport  # noqa: E402
from x3.mcp import frames as FR  # noqa: E402
from x3.mcp import tools as T  # noqa: E402
from x3.mcp.protocol import ToolError  # noqa: E402

failures: list[str] = []


def check(label, got, want):
    if got == want:
        print(f"ok  {label}")
    else:
        failures.append(label)
        print(f"FAIL {label}\n     got:  {got!r}\n     want: {want!r}")


def ok(label, cond, detail=""):
    if cond:
        print(f"ok  {label}")
    else:
        failures.append(label)
        print(f"FAIL {label}" + (f"\n     {detail}" if detail else ""))


#: As a 7.23.3 lab router printed them (its platform name swapped for ExampleX): a VLAN 100 ARP request, then CDP
#: and LLDP from ether1.
LAB_FRAMES = [
    '0 time=0.907 num=3 direction=tx src-mac=52:54:00:4C:41:01 dst-mac=FF:FF:FF:FF:FF:FF interface=ether1 data=0000: ff ff ff ff ff ff 52 54  00 4c 41 01 81 00 00 64  ......RT .LA....dn0010: 08 06 00 01 08 00 06 04  00 01 52 54 00 4c 41 01  ........ ..RT.LA.n0020: c0 00 02 01 00 00 00 00  00 00 c0 00 02 4f        ........ .....O',
    "1 time=5.517 num=14 direction=tx src-mac=52:54:00:4C:41:01 dst-mac=01:00:0C:CC:CC:CC interface=ether1 data=0000: 01 00 0c cc cc cc 52 54  00 4c 41 01 00 6c aa aa  ......RT .LA..l..n0010: 03 00 00 0c 20 00 01 79  53 5d 00 01 00 0a 78 33  .... ..y S]....x3n0020: 2d 6c 61 62 00 02 00 11  00 00 00 01 01 01 cc 00  -lab.... ........n0030: 04 0a 00 02 0f 00 03 00  0a 65 74 68 65 72 31 00  ........ .ether1.n0040: 04 00 08 00 00 00 01 00  05 00 27 37 2e 32 33 2e  ........ ..'7.23.n0050: 33 20 28 73 74 61 62 6c  65 29 20 32 30 32 36 2d  3 (stabl e) 2026-n0060: 30 37 2d 33 30 20 31 31  3a 31 37 3a 31 32 00 06  07-30 11 :17:12..n0070: 00 0c 45 78 61 6d 70 6c  65 58                    ..Exampl eX",
    '2 time=5.517 num=15 direction=tx src-mac=52:54:00:4C:41:01 dst-mac=01:80:C2:00:00:0E interface=ether1 data=0000: 01 80 c2 00 00 0e 52 54  00 4c 41 01 88 cc 02 07  ......RT .LA.....n0010: 04 52 54 00 4c 41 01 04  07 05 65 74 68 65 72 31  .RT.LA.. ..ether1n0020: 06 02 00 79 0a 06 78 33  2d 6c 61 62 0c 39 45 78  ...y..x3 -lab.9Exn0030: 61 6d 70 6c 65 58 20 46  69 72 6d 77 61 72 65 20  ampleX F irmware n0040: 37 2e 32 33 2e 33 20 28  73 74 61 62 6c 65 29 20  7.23.3 ( stable) n0050: 32 30 32 36 2d 30 37 2d  33 30 20 31 31 3a 31 37  2026-07- 30 11:17n0060: 3a 31 32 20 43 48 52 10  0c 05 01 0a 00 02 0f 02  :12 CHR. ........n0070: 00 00 00 02 00 10 18 11  02 fe 80 00 00 00 00 00  ........ ........n0080: 00 50 54 00 ff fe 4c 41  01 02 00 00 00 02 00 0e  .PT...LA ........n0090: 04 00 14 00 10 08 06 65  74 68 65 72 31 fe 07 00  .......e ther1...n00a0: 12 bb 01 00 01 04 00 00                           ........ ',
]


def dump(data: bytes) -> str:
    """Bytes in the sniffer's own dump layout, rows joined by 'n'."""
    rows = []
    for off in range(0, len(data), 16):
        chunk = data[off:off + 16]
        hx = " ".join(f"{b:02x}" for b in chunk[:8])
        if len(chunk) > 8:
            hx += "  " + " ".join(f"{b:02x}" for b in chunk[8:])
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        rows.append(f"{off:04x}: {hx:<48}  {asc[:8]} {asc[8:]}")
    return "n".join(rows)


def frame_line(num, data, direction="rx", iface="ether5"):
    return (f"{num - 1} time={num * 0.5} num={num} direction={direction} "
            f"src-mac=x dst-mac=y interface={iface} data={dump(data)}")


SERVER = bytes.fromhex("ecf4bbc58594")
UNKNOWN = bytes.fromhex("46b6cff2c4d1")
BCAST = b"\xff" * 6


def tag(vlan):
    return b"\x81\x00" + vlan.to_bytes(2, "big") if vlan else b""


def dhcp_discover(src, host=b"fs-switch"):
    bootp = bytearray(240)
    bootp[0:3] = bytes([1, 1, 6])
    bootp[28:34] = src
    bootp[236:240] = b"\x63\x82\x53\x63"
    opts = bytes([53, 1, 1, 12, len(host)]) + host + bytes([255])
    udp = ((68).to_bytes(2, "big") + (67).to_bytes(2, "big")
           + (8 + 240 + len(opts)).to_bytes(2, "big") + bytes(2))
    ip = bytes([0x45, 0, 0, 0, 0, 0, 0, 0, 64, 17, 0, 0]) + bytes(4) + b"\xff" * 4
    return BCAST + src + b"\x08\x00" + ip + udp + bytes(bootp) + opts


def rstp_bpdu(src, vlan=None):
    bpdu = (b"\x00\x00\x02\x02\x3c" + b"\x80\x00" + src + (20000).to_bytes(4, "big")
            + b"\x80\x00" + src + b"\x80\x05" + bytes(8))
    payload = b"\x42\x42\x03" + bpdu
    return (bytes.fromhex("0180c2000000") + src + tag(vlan)
            + len(payload).to_bytes(2, "big") + payload)


def arp_request(src, spa, tpa, vlan=None):
    body = b"\x00\x01\x08\x00\x06\x04\x00\x01" + src + spa + bytes(6) + tpa
    return BCAST + src + tag(vlan) + b"\x08\x06" + body


def lacp(src):
    body = (bytes([1, 1, 1, 20]) + (32768).to_bytes(2, "big") + src + (7).to_bytes(2, "big")
            + bytes(2) + (3).to_bytes(2, "big") + bytes(40))
    return bytes.fromhex("0180c2000002") + src + b"\x88\x09" + body


# --- decoding -------------------------------------------------------------------

lab = [FR.decode(f) for f in FR.parse_packets("\n".join(LAB_FRAMES))]
check("the lab's dumps read back to whole frames", [len(f.data) for f in lab], [46, 122, 168])
check("an 802.1Q tag is kept", [f.vlans for f in lab], [[100], [], []])
check("the tagged ARP is a who-has", lab[0].summary, "ARP who has 192.0.2.79? tell 192.0.2.1")
ok("CDP names the device, port and address",
   all(s in lab[1].summary for s in ("device=x3-lab", "port=ether1", "address=10.0.2.15")),
   lab[1].summary)
ok("LLDP names the system, port and management address",
   all(s in lab[2].summary for s in ("name=x3-lab", "port=ether1", "mgmt=10.0.2.15")),
   lab[2].summary)
check("ASCII that looks like a dump row is not read as data",
      FR.hex_dump_bytes(dump(b"0010: ab cd ef 01 n0010: 99")), b"0010: ab cd ef 01 n0010: 99")
check("a frame of exactly 32 bytes ends where it should",
      FR.hex_dump_bytes(dump(bytes(range(32)))), bytes(range(32)))

synthetic = [
    dhcp_discover(UNKNOWN),
    rstp_bpdu(UNKNOWN, vlan=2000),
    arp_request(UNKNOWN, bytes([10, 0, 0, 5]), bytes([10, 0, 0, 1]), vlan=55),
    lacp(UNKNOWN),
    arp_request(SERVER, bytes([192, 168, 192, 21]), bytes([192, 168, 192, 1])),
]
SYNTH_TEXT = "\n".join(frame_line(i + 1, d) for i, d in enumerate(synthetic))
dec = [FR.decode(f) for f in FR.parse_packets(SYNTH_TEXT)]
ok("DHCP DISCOVER names the client and its host name",
   dec[0].summary.startswith("DHCP DISCOVER client 46:B6:CF:F2:C4:D1 host fs-switch"),
   dec[0].summary)
ok("an RSTP BPDU names the root and its cost",
   dec[1].summary.startswith("RSTP root 32768/46:B6:CF:F2:C4:D1 cost 20000"), dec[1].summary)
check("and keeps its VLAN", dec[1].vlans, [2000])
ok("LACP is told as a LAG port", "LACP" in dec[3].summary and "key 7" in dec[3].summary,
   dec[3].summary)
ok("a random-looking MAC is marked locally administered",
   FR.locally_administered("46:B6:CF:F2:C4:D1") and not FR.locally_administered("EC:F4:BB:C5:85:94"))

check("excluded source MACs are left out",
      len(FR.keep(dec, exclude_src_macs={"EC:F4:BB:C5:85:94"}, exclude_src_nets=[])), 4)
check("so is an ARP sender inside an excluded network",
      len(FR.keep(dec, exclude_src_macs=set(),
                  exclude_src_nets=[ipaddress.ip_network("192.168.192.0/24")])), 4)

text = "\n".join(FR.summarize(dec, packets=2))
ok("the summary lists each VLAN with its source",
   "vlan 55: 1 frames from 46:B6:CF:F2:C4:D1 [10.0.0.5] (locally administered)" in text
   and "vlan 2000:" in text, text)
ok("and who is looking for a gateway", "ARP: 10.0.0.5 asks who has 10.0.0.1" in text, text)
ok("and who announces itself", "Announcing themselves:" in text and "RSTP:" in text, text)
check("and only as many frame lines as asked",
      text.split("Frames (last 2 of 5):")[1].count("\n  "), 2)
check("no VLANs is said, not left silent",
      FR.summarize([dec[0]], packets=0)[0], "VLAN-tagged frames: none.")

with tempfile.TemporaryDirectory() as tmp:
    pcap = Path(tmp) / "c.pcap"
    FR.write_pcap(pcap, dec, 1_700_000_000.25)
    raw = pcap.read_bytes()
    check("the pcap has the libpcap magic and the Ethernet link type",
          (raw[:4], raw[20:24]), (bytes.fromhex("d4c3b2a1"), (1).to_bytes(4, "little")))
    check("and every frame, whole", len(raw), 24 + sum(16 + len(d) for d in synthetic))


# --- the tool: what reaches the console ---------------------------------------------

STATUS = ':put ([/tool sniffer get running] . " " . [/ip service get winbox port])'


class SniffClient:
    """Answers each console command the sniff tool types, in turn."""

    def __init__(self, running="false", packets="", quick_error=""):
        self.typed: list[str] = []
        self.running, self.packets, self.quick_error = running, packets, quick_error

    def interface_choices(self):
        return [(1, "ether5", "Ethernet")]

    def run_console(self, command, *, timeout):
        self.typed.append(command)
        text, err = "", ""
        if command.startswith(":put"):
            text = f"{self.running} 8291"
        elif command.startswith("/tool sniffer quick"):
            err = self.quick_error
        elif command.startswith("/tool sniffer packet print"):
            text = self.packets
        return ConfigExport(text=text, complete=True, console_error=err, command=command)


def on(client):
    class Src:
        def devices(self):
            return []

        def run(self, device, fn):
            return fn(client)

        def close(self):
            pass

    return T.ToolBox(Src())


sc = SniffClient(packets=SYNTH_TEXT)
out = on(sc).sniff({"device": "taxi-rt1", "interface": "ETHER5", "seconds": 20,
                    "direction": "rx", "only": "broadcast",
                    "exclude_src_macs": ["ec:f4:bb:c5:85:94", "F8:BC:12:4D:B3:30"],
                    "exclude_src_networks": ["192.168.192.0/24"], "save_pcap": True})
check("sniff checks the state, captures with built filters, then reads the buffer", sc.typed, [
    STATUS,
    '/tool sniffer quick interface="ether5" duration=20s direction=rx '
    "dst-mac-address=01:00:00:00:00:00/01:00:00:00:00:00 "
    "src-mac-address=!EC:F4:BB:C5:85:94 port=!8291",
    "/tool sniffer packet print terse without-paging"])
ok("and says what it left out", "1 from excluded sources left out, 4 kept" in out, out)
ok("and whose frames those were", "Left out: EC:F4:BB:C5:85:94 x1" in out, out)
ok("and that its own Winbox port was left out", "port 8291, Winbox, left out" in out, out)
pcap_line = [ln for ln in out.splitlines() if ln.startswith("pcap: ")]
ok("save_pcap writes under x3's data dir and says where",
   len(pcap_line) == 1 and pcap_line[0].split()[1].startswith(os.environ["XDG_DATA_HOME"])
   and Path(pcap_line[0].split()[1]).is_file(), out)

sc = SniffClient(running="true")
try:
    on(sc).sniff({"device": "x", "interface": "ether5"})
    ok("sniff refuses while someone else runs the sniffer", False)
except ToolError as e:
    ok("sniff refuses while someone else runs the sniffer",
       sc.typed == [STATUS] and "already running" in str(e), str(e))

sc = SniffClient(quick_error="not enough permissions (9)")
try:
    on(sc).sniff({"device": "x", "interface": "ether5"})
    ok("a refused capture is an error, and nothing is read back", False)
except ToolError as e:
    ok("a refused capture is an error, and nothing is read back",
       len(sc.typed) == 2 and "not enough permissions" in str(e), str(e))

scrolled = "\n".join(frame_line(i + 40, d) for i, d in enumerate(synthetic))
out = on(SniffClient(packets=scrolled)).sniff({"device": "x", "interface": "ether5",
                                               "port": 443, "vlan": 55, "mac_address": "!" + "AA:BB:CC:DD:EE:FF",
                                               "ip_address": "!10.0.0.0/8",
                                               "mac_protocol": "lldp", "ip_protocol": "udp"})
ok("a scrolled buffer is told", "kept only the last 5 of 44 frames" in out, out)
ok("a port filter replaces the Winbox exclusion", "Winbox, left out" not in out, out)
check("and every filter is typed in the router's spelling", out.splitlines()[0],
      '# /tool sniffer quick interface="ether5" duration=15s vlan=55 '
      "mac-address=!AA:BB:CC:DD:EE:FF ip-address=!10.0.0.0/8 port=443 "
      "ip-protocol=udp mac-protocol=0x88cc")
out = on(SniffClient()).sniff({"device": "x", "interface": "ether5"})
ok("an empty capture says so", out.endswith("No frames captured in 15s."), out)

for bad in [{"mac_address": "AA:BB:CC:DD:EE:FF port=1"}, {"ip_address": "10.0.0.0/8;x"},
            {"exclude_src_macs": ["nope"]}, {"seconds": 500}, {"mac_protocol": "0x1234"},
            {"ip_protocol": "tcp port=1"}, {"vlan": 5000}, {"interface": "ether9"},
            {"exclude_src_networks": ["10.0.0.0/8 x"]}, {"direction": "both"}]:
    sc = SniffClient()
    try:
        on(sc).sniff({"device": "x", "interface": "ether5", **bad})
        ok(f"sniff refuses {bad}", False)
    except ToolError:
        ok(f"sniff refuses {bad}, typing no capture",
           not any(c.startswith("/tool sniffer quick") for c in sc.typed), str(sc.typed))


print()
if failures:
    print(f"{len(failures)} failure(s)")
    for f in failures:
        print(" -", f)
    sys.exit(1)
print("all sniff checks passed")
