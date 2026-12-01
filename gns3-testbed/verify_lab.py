#!/usr/bin/env python3
"""
verify_lab.py - one-shot health check of the GNS3 testbed, run from your laptop.

Uses only the Python standard library (no pip install needed).
Runs ping, TCP port, HTTP and SNMP checks against every device in lab_targets.json
and labels each one HEALTHY / WARNING / CRITICAL using the proposal's Table 2 thresholds.

    python verify_lab.py                  # check everything once
    python verify_lab.py --watch 10       # repeat every 10 seconds (handy while injecting faults)
    python verify_lab.py --targets other.json

This is a lab-verification tool, not the project itself. Feel free to reuse
the probe functions as the starting point for your monitoring engine.
"""
import argparse
import json
import os
import platform
import random
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor

RANK = {"HEALTHY": 0, "WARNING": 1, "CRITICAL": 2}


# --------------------------------------------------------------------------- ping
# Packet loss is judged over a rolling window, as in the proposal (section 7.2):
# 10 echo requests per poll x last 10 polls = 100 probes, i.e. 1% resolution.
PINGS_PER_POLL = 10
LOSS_WINDOW_POLLS = 10
_loss_history = {}   # device name -> deque of (sent, lost) per poll


def ping(ip, count=PINGS_PER_POLL, timeout_s=1):
    """Return (loss_pct, avg_rtt_ms or None) using the OS ping command."""
    system = platform.system()
    if system == "Windows":
        cmd = ["ping", "-n", str(count), "-w", str(timeout_s * 1000), ip]
    elif system == "Darwin":
        cmd = ["ping", "-c", str(count), "-i", "0.2", "-W", str(timeout_s * 1000), ip]
    else:
        cmd = ["ping", "-c", str(count), "-i", "0.2", "-W", str(timeout_s), ip]
    try:
        # errors="replace": Windows prints ping output in the console code page,
        # which may not match Python's default encoding on non-English systems.
        out = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                             timeout=count * (timeout_s + 1) + 5).stdout
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return 100.0, None
    return parse_ping(out, count)


# One reply line per answered echo request. Every OS and every language prints "TTL"/"ttl"
# and a time in "ms" on these lines ("time=3ms", "Zeit<1ms", "temps=0,045 ms" ...), while
# the summary lines are translated. So count reply lines instead of parsing the summary.
_REPLY_TIME = re.compile(r"[=<]\s*(\d+(?:[.,]\d+)?)\s*ms", re.IGNORECASE)


def parse_ping(out, count):
    """Return (loss_pct, avg_rtt_ms or None) from ping output in any OS language."""
    rtts = []
    for line in out.splitlines():
        if "ttl" not in line.lower() or "DUP" in line:
            continue        # not an echo reply (e.g. "Destination host unreachable"), or a duplicate
        m = _REPLY_TIME.search(line)
        if m:
            rtts.append(float(m.group(1).replace(",", ".")))
    replies = min(len(rtts), count)
    loss = 100.0 * (count - replies) / count
    rtt = sum(rtts) / len(rtts) if rtts else None
    return loss, rtt


# ---------------------------------------------------------------------------- tcp
def tcp_check(ip, port, timeout_s):
    """Return connect time in ms, or None if closed / filtered."""
    start = time.perf_counter()
    try:
        with socket.create_connection((ip, port), timeout=timeout_s):
            return (time.perf_counter() - start) * 1000
    except OSError:
        return None


# --------------------------------------------------------------------------- http
# Ignore any system proxy settings: lab addresses must be reached directly.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_check(url, timeout_s):
    """Return (status_code or None, elapsed_ms)."""
    start = time.perf_counter()
    try:
        with _DIRECT.open(url, timeout=timeout_s) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except (urllib.error.URLError, OSError):
        code = None
    return code, (time.perf_counter() - start) * 1000


# --------------------------------------------------------------------------- snmp
# Minimal SNMPv2c GET written with the standard library so you don't need pysnmp
# just to verify the lab. Encodes/decodes the few BER types an SNMP GET uses.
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
    """Read one TLV at buf[i]; return (tag, value_bytes, next_index)."""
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


def snmp_get(ip, community, oids, timeout_s=2, port=161):
    """SNMPv2c GET. Returns a list of values (int / str / None), or None on timeout."""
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
        elif vtag in (0x02, 0x41, 0x42, 0x43, 0x46):   # int, counter, gauge, timeticks, c64
            values.append(int.from_bytes(vval, "big", signed=(vtag == 0x02)))
        else:                                          # noSuchObject / noSuchInstance / ...
            values.append(None)
    return values


SYS_NAME = "1.3.6.1.2.1.1.5.0"
SYS_UPTIME = "1.3.6.1.2.1.1.3.0"


def fmt_uptime(ticks):
    s = ticks // 100
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{d}d {h:02}:{m:02}:{s:02}" if d else f"{h:02}:{m:02}:{s:02}"


# ------------------------------------------------------------------------- checks
def check_target(t, th, community):
    status, notes = "HEALTHY", []

    def bump(level, note):
        nonlocal status
        if RANK[level] > RANK[status]:
            status = level
        notes.append(note)

    if t.get("ping"):
        poll_loss, rtt = ping(t["ip"])
        hist = _loss_history.setdefault(t["name"], deque(maxlen=LOSS_WINDOW_POLLS))
        hist.append((PINGS_PER_POLL, round(poll_loss * PINGS_PER_POLL / 100)))
        sent = sum(n for n, _ in hist)
        loss = 100.0 * sum(l for _, l in hist) / sent
        window = f"{sent} probes" + ("" if len(hist) == LOSS_WINDOW_POLLS else ", window filling")
        if poll_loss >= 100:
            bump("CRITICAL", "no ping reply")
        else:
            if loss > th["loss_crit_pct"]:
                bump("CRITICAL", f"loss {loss:.1f}% ({window})")
            elif loss > th["loss_warn_pct"]:
                bump("WARNING", f"loss {loss:.1f}% ({window})")
            else:
                notes.append(f"loss {loss:.1f}% ({window})")
            if rtt is not None:
                if rtt > th["latency_crit_ms"]:
                    bump("CRITICAL", f"rtt {rtt:.0f}ms")
                elif rtt > th["latency_warn_ms"]:
                    bump("WARNING", f"rtt {rtt:.0f}ms")
                else:
                    notes.append(f"rtt {rtt:.1f}ms")

    for port in t.get("tcp", []):
        ms = tcp_check(t["ip"], port, th["timeout_s"])
        if ms is None:
            bump("CRITICAL", f"tcp/{port} closed")
        elif ms > th["tcp_slow_ms"]:
            bump("WARNING", f"tcp/{port} slow {ms:.0f}ms")
        else:
            notes.append(f"tcp/{port} open")

    for url in t.get("http", []):
        code, ms = http_check(url, th["timeout_s"])
        if code is None:
            bump("CRITICAL", "http timeout")
        elif code >= 400:
            bump("CRITICAL", f"http {code}")
        elif ms > th["http_slow_ms"]:
            bump("WARNING", f"http {code} slow {ms:.0f}ms")
        else:
            notes.append(f"http {code} {ms:.0f}ms")

    if t.get("snmp"):
        vals = snmp_get(t["ip"], community, [SYS_NAME, SYS_UPTIME], th["timeout_s"])
        if not vals:
            bump("WARNING", "snmp no answer")
        else:
            name, ticks = vals
            notes.append(f"snmp {name} up {fmt_uptime(ticks) if ticks is not None else '?'}")

    return t, status, notes


def run_once(cfg):
    th, community = cfg["thresholds"], cfg.get("snmp_community", "public")
    targets = cfg["targets"]
    with ThreadPoolExecutor(max_workers=len(targets)) as pool:
        results = list(pool.map(lambda t: check_target(t, th, community), targets))

    by_name = {t["name"]: s for t, s, _ in results}
    color = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
    paint = {"HEALTHY": "\033[32m", "WARNING": "\033[33m", "CRITICAL": "\033[31m"}
    print(f"\n{time.strftime('%H:%M:%S')}  {'DEVICE':<9} {'IP':<13} {'STATUS':<9} DETAILS")
    for t, status, notes in results:
        parent = t.get("parent")
        if status == "CRITICAL" and parent and by_name.get(parent) == "CRITICAL":
            notes.append(f"(probably caused by {parent} being down)")
        label = f"{paint[status]}{status:<9}\033[0m" if color else f"{status:<9}"
        print(f"          {t['name']:<9} {t['ip']:<13} {label} {', '.join(notes)}")
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--targets", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                      "lab_targets.json"))
    ap.add_argument("--watch", type=int, metavar="SECONDS", help="repeat every N seconds")
    args = ap.parse_args()
    with open(args.targets) as f:
        cfg = json.load(f)
    try:
        while True:
            results = run_once(cfg)
            if not args.watch:
                bad = sum(1 for _, s, _ in results if s != "HEALTHY")
                print(f"\n{len(results) - bad}/{len(results)} healthy")
                sys.exit(1 if bad else 0)
            time.sleep(args.watch)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
