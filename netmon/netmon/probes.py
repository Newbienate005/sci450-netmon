"""
Probes: the monitoring layer (Figure 1). Each probe measures one thing and
returns raw numbers; judging those numbers is the job of analysis.py.

Only the Python standard library is used:
  - ping  : the operating system's ping command (no root privileges needed)
  - tcp   : socket.create_connection
  - http  : urllib
  - snmp  : a minimal SNMPv2c GET client (sysUpTime), so pysnmp is not required
"""
import platform
import random
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field


@dataclass
class PollResult:
    """Everything measured for one device in one polling cycle."""
    device: str
    ping_sent: int = 0
    ping_received: int = 0
    rtt_ms: float = None                         # average of the replies in this poll
    tcp: dict = field(default_factory=dict)      # port -> connect ms, or None if closed
    http: dict = field(default_factory=dict)     # url -> (status or None, elapsed ms)
    snmp_uptime: int = None                      # sysUpTime in 1/100 s, None if no answer
    snmp_checked: bool = False


# ----------------------------------------------------------------------------- ping
# Reply lines contain "TTL"/"ttl" and a time in "ms" in every OS language,
# while summary lines are translated, so we count reply lines.
_REPLY_TIME = re.compile(r"[=<]\s*(\d+(?:[.,]\d+)?)\s*ms", re.IGNORECASE)


def parse_ping(output, count):
    """Return (replies, avg_rtt_ms or None) from ping output."""
    rtts = []
    for line in output.splitlines():
        if "ttl" not in line.lower() or "DUP" in line:
            continue
        m = _REPLY_TIME.search(line)
        if m:
            rtts.append(float(m.group(1).replace(",", ".")))
    replies = min(len(rtts), count)
    return replies, (sum(rtts) / len(rtts) if rtts else None)


def ping(ip, count, timeout_s=1):
    """Return (replies, avg_rtt_ms) using the OS ping command."""
    system = platform.system()
    if system == "Windows":
        cmd = ["ping", "-n", str(count), "-w", str(timeout_s * 1000), ip]
    elif system == "Darwin":
        cmd = ["ping", "-c", str(count), "-i", "0.2", "-W", str(timeout_s * 1000), ip]
    else:
        cmd = ["ping", "-c", str(count), "-i", "0.2", "-W", str(timeout_s), ip]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                             timeout=count * (timeout_s + 1) + 5).stdout
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return 0, None
    return parse_ping(out, count)


# ------------------------------------------------------------------------------ tcp
def tcp_check(ip, port, timeout_s):
    """Return connect time in ms, or None if the port is closed or filtered."""
    start = time.perf_counter()
    try:
        with socket.create_connection((ip, port), timeout=timeout_s):
            return (time.perf_counter() - start) * 1000
    except OSError:
        return None


# ----------------------------------------------------------------------------- http
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # ignore system proxies


def http_check(url, timeout_s):
    """Return (status code or None on timeout/connection error, elapsed ms)."""
    start = time.perf_counter()
    try:
        with _DIRECT.open(url, timeout=timeout_s) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except (urllib.error.URLError, OSError):
        code = None
    return code, (time.perf_counter() - start) * 1000


# ----------------------------------------------------------------------------- snmp
def _ber_len(n):
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _tlv(tag, value):
    return bytes([tag]) + _ber_len(len(value)) + value


def _ber_int(i):
    return _tlv(0x02, i.to_bytes(max(1, (i.bit_length() + 8) // 8), "big", signed=True))


def _ber_oid(oid):
    parts = [int(x) for x in oid.split(".")]
    out = bytearray([40 * parts[0] + parts[1]])
    for n in parts[2:]:
        chunk = [n & 0x7F]
        n >>= 7
        while n:
            chunk.append(0x80 | (n & 0x7F))
            n >>= 7
        out += bytes(reversed(chunk))
    return _tlv(0x06, bytes(out))


def _ber_read(buf, i):
    tag, length = buf[i], buf[i + 1]
    i += 2
    if length & 0x80:
        n = length & 0x7F
        length = int.from_bytes(buf[i:i + n], "big")
        i += n
    return tag, buf[i:i + length], i + length


def _ber_children(value):
    i, items = 0, []
    while i < len(value):
        tag, v, i = _ber_read(value, i)
        items.append((tag, v))
    return items


SYS_UPTIME = "1.3.6.1.2.1.1.3.0"
SYS_NAME = "1.3.6.1.2.1.1.5.0"


def snmp_get(ip, community, oids, timeout_s=2, port=161):
    """SNMPv2c GET. Returns a list of values (int / str / None), or None on no answer."""
    req_id = random.randint(1, 2**31 - 1)
    varbinds = b"".join(_tlv(0x30, _ber_oid(o) + b"\x05\x00") for o in oids)
    pdu = _tlv(0xA0, _ber_int(req_id) + _ber_int(0) + _ber_int(0) + _tlv(0x30, varbinds))
    msg = _tlv(0x30, _ber_int(1) + _tlv(0x04, community.encode()) + pdu)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout_s)
        try:
            s.sendto(msg, (ip, port))
            data, _ = s.recvfrom(65535)
        except OSError:
            return None
    try:
        _, top, _ = _ber_read(data, 0)
        _version, _community, (pdu_tag, pdu_val) = _ber_children(top)
        if pdu_tag != 0xA2:
            return None
        _rid, (_, err_status), _err_idx, (_, vb_list) = _ber_children(pdu_val)
        if int.from_bytes(err_status, "big"):
            return None
        values = []
        for _, vb in _ber_children(vb_list):
            _oid, (vtag, vval) = _ber_children(vb)
            if vtag == 0x04:
                values.append(vval.decode("utf-8", "replace"))
            elif vtag in (0x02, 0x41, 0x42, 0x43, 0x46):
                values.append(int.from_bytes(vval, "big", signed=(vtag == 0x02)))
            else:
                values.append(None)
        return values
    except (ValueError, IndexError):   # malformed reply
        return None


# ------------------------------------------------------------------------- one device
def poll_device(device, settings):
    """Run every check configured for one device and return a PollResult."""
    r = PollResult(device=device.name)
    t = settings.timeout_s
    if device.ping:
        r.ping_sent = settings.pings_per_poll
        r.ping_received, r.rtt_ms = ping(device.ip, settings.pings_per_poll)
    for port in device.tcp:
        r.tcp[port] = tcp_check(device.ip, port, t)
    for url in device.http:
        r.http[url] = http_check(url, t)
    if device.snmp:
        r.snmp_checked = True
        vals = snmp_get(device.ip, settings.snmp_community, [SYS_UPTIME], t)
        r.snmp_uptime = vals[0] if vals else None
    return r
