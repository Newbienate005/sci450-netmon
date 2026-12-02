#!/usr/bin/env python3
"""
fault_driver.py - inject the same faults into the GNS3 lab on an exact schedule,
so that runs with hysteresis/flap detection ON and OFF see identical conditions.

It controls links through the GNS3 controller's REST API (GNS3 2.2, /v2 API) and
writes every fault episode to a CSV file for compare_runs.py.

    python fault_driver.py --scenario flap      --log faults_on_run1.csv
    python fault_driver.py --scenario boundary  --delay-ms 50 --log faults_on_run1.csv
    python fault_driver.py --scenario all       --log faults_off_run1.csv

Scenarios (see README section 9):
    blip      3 x (R1-R3 link down 12 s), 220 s apart          -> ideally NO alert
    outage    R1-R2 link down for 60 s (a real fault)           -> 1 problem + 1 recovery alert for R2,
                                                                   none for the devices behind it
    flap      R1-R3 link down 15 s / up 15 s, 6 cycles          -> 1 flap-start + 1 flap-stop for R3,
                                                                   none for pc1
    boundary  delay filter on R1-R2 holding RTT near 100 ms     -> at most 1 warning + 1 recovery per device
    all       blip, outage, flap, boundary with 2-minute gaps

Standard library only. The GNS3 GUI must be running with the project open.
"""
import argparse
import base64
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

# Which monitored devices sit behind each link (matches lab_targets.json).
# The FIRST device is the root cause seen by the monitor; the rest are its children,
# whose alerts dependency-aware suppression should hold back.
AFFECTED = {
    ("R1", "R2"): ["R2", "srv-web", "srv-db", "srv-app"],
    ("R1", "R3"): ["R3", "pc1"],
}


def credentials_from_gns3_settings():
    """GNS3 2.2 can require a login for its API. If it does, GNS3 keeps the user
    and password in gns3_server.ini; read them so nobody has to type them."""
    import configparser
    from pathlib import Path
    candidates = []
    if os.environ.get("APPDATA"):
        candidates += sorted(Path(os.environ["APPDATA"], "GNS3").glob("*/gns3_server.ini"), reverse=True)
    candidates += sorted(Path.home().glob(".config/GNS3/*/gns3_server.ini"), reverse=True)
    for ini in candidates:
        cp = configparser.ConfigParser()
        try:
            cp.read(ini, encoding="utf-8")
        except (configparser.Error, OSError):
            continue
        if cp.has_section("Server") and cp.getboolean("Server", "auth", fallback=False):
            return cp.get("Server", "user", fallback=""), cp.get("Server", "password", fallback="")
    return None, None


class GNS3:
    def __init__(self, server, project_name, user=None, password=None):
        self.base = server.rstrip("/") + "/v2"
        self.headers = {"Content-Type": "application/json"}
        if not user:
            user, password = credentials_from_gns3_settings()
        if user:
            token = base64.b64encode(f"{user}:{password or ''}".encode()).decode()
            self.headers["Authorization"] = "Basic " + token
        # Talk to GNS3 directly, never through a system proxy.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        projects = self._req("GET", "/projects")
        match = [p for p in projects if p["name"] == project_name]
        if not match:
            sys.exit(f"Project '{project_name}' not found. Open projects: "
                     f"{[p['name'] for p in projects]}")
        self.pid = match[0]["project_id"]
        if match[0].get("status") != "opened":
            sys.exit(f"Project '{project_name}' is not open in GNS3. Open it first.")
        nodes = {n["node_id"]: n["name"] for n in self._req("GET", f"/projects/{self.pid}/nodes")}
        self.links = {}
        for link in self._req("GET", f"/projects/{self.pid}/links"):
            names = tuple(sorted(nodes.get(n["node_id"], "?") for n in link["nodes"]))
            self.links[names] = link["link_id"]

    def _req(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=self.headers)
        try:
            with self.opener.open(req, timeout=10) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            if e.code == 401:
                sys.exit("GNS3 asked for a login. Find the user and password in GNS3 > Edit > Preferences > "
                         "Server and pass them with --user and --password.")
            sys.exit(f"GNS3 API error {e.code} on {method} {path}: {e.read().decode(errors='replace')}")
        except urllib.error.URLError as e:
            sys.exit(f"Cannot reach GNS3 at {self.base} ({e.reason}). Is the GNS3 GUI running? "
                     "Check the port under Edit > Preferences > Server.")

    def link_id(self, a, b):
        key = tuple(sorted((a, b)))
        if key not in self.links:
            sys.exit(f"No link between {a} and {b}. Links found: {sorted(self.links)}")
        return self.links[key]

    def suspend(self, a, b, on):
        self._req("PUT", f"/projects/{self.pid}/links/{self.link_id(a, b)}", {"suspend": on})

    def set_filters(self, a, b, filters):
        self._req("PUT", f"/projects/{self.pid}/links/{self.link_id(a, b)}", {"filters": filters})


def now():
    return datetime.now(timezone.utc)


def say(msg):
    print(f"{datetime.now().strftime('%H:%M:%S')}  {msg}", flush=True)


class EpisodeLog:
    FIELDS = ["episode", "scenario", "kind", "link", "affected", "start_utc", "end_utc", "notes"]

    def __init__(self, path):
        new = not os.path.exists(path)
        self.f = open(path, "a", newline="")
        self.w = csv.DictWriter(self.f, fieldnames=self.FIELDS)
        if new:
            self.w.writeheader()
        self.count = 0

    def add(self, scenario, kind, link, start, end, notes=""):
        self.count += 1
        self.w.writerow({
            "episode": f"{scenario}-{start.strftime('%H%M%S')}",
            "scenario": scenario, "kind": kind, "link": "-".join(link),
            "affected": ";".join(AFFECTED[tuple(sorted(link))]),
            "start_utc": start.isoformat(timespec="seconds"),
            "end_utc": end.isoformat(timespec="seconds"), "notes": notes,
        })
        self.f.flush()


def down_for(g, link, seconds):
    g.suspend(*link, True)
    say(f"link {'-'.join(link)} DOWN for {seconds}s")
    time.sleep(seconds)
    g.suspend(*link, False)
    say(f"link {'-'.join(link)} UP")


def scenario_blip(g, log, a):
    # Each blip lasts 12 s: long enough that at least one 10 s poll always sees it
    # (so OFF results are not down to luck), short enough that three consecutive
    # polls never do. Blips are 220 s apart, more than the 21-poll (210 s) flap
    # window, so each one is isolated rather than part of a flapping pattern.
    link = ("R1", "R3")
    start = now()
    for i in range(a.blip_count):
        say(f"blip {i + 1}/{a.blip_count}")
        down_for(g, link, a.blip_s)
        if i < a.blip_count - 1:
            time.sleep(a.blip_gap_s)
    log.add("blip", "transient", link, start, now(),
            f"{a.blip_count} blips of {a.blip_s}s, {a.blip_gap_s}s apart")


def scenario_outage(g, log, a):
    link = ("R1", "R2")
    start = now()
    down_for(g, link, a.outage_s)
    log.add("outage", "fault", link, start, now(), f"{a.outage_s}s outage")


def scenario_flap(g, log, a):
    link = ("R1", "R3")
    start = now()
    for i in range(a.flap_cycles):
        say(f"flap cycle {i + 1}/{a.flap_cycles}")
        down_for(g, link, a.flap_down_s)
        time.sleep(a.flap_up_s)
    log.add("flap", "flapping", link, start, now(),
            f"{a.flap_cycles} cycles of {a.flap_down_s}s down / {a.flap_up_s}s up")


def scenario_boundary(g, log, a):
    link = ("R1", "R2")
    filters = {"delay": [a.delay_ms, a.jitter_ms]}
    g.set_filters(*link, filters)
    say(f"delay filter {a.delay_ms} ms +/- {a.jitter_ms} ms on R1-R2 for {a.boundary_s}s")
    start = now()
    try:
        time.sleep(a.boundary_s)
    finally:
        g.set_filters(*link, {})
        say("delay filter removed")
    log.add("boundary", "degraded", link, start, now(),
            f"delay {a.delay_ms}ms jitter {a.jitter_ms}ms")


SCENARIOS = {"blip": scenario_blip, "outage": scenario_outage,
             "flap": scenario_flap, "boundary": scenario_boundary}


def main():
    ap = argparse.ArgumentParser(description="Inject scheduled faults into the GNS3 lab.")
    ap.add_argument("--scenario", choices=list(SCENARIOS) + ["all"], required=True)
    ap.add_argument("--log", required=True, help="CSV file to append fault episodes to")
    ap.add_argument("--project", default="netmon-lab")
    ap.add_argument("--server", default="http://localhost:3080")
    ap.add_argument("--user")
    ap.add_argument("--password")
    ap.add_argument("--gap-s", type=int, default=120, help="quiet time between scenarios in 'all'")
    ap.add_argument("--blip-s", type=int, default=12)
    ap.add_argument("--blip-count", type=int, default=3)
    ap.add_argument("--blip-gap-s", type=int, default=220)
    ap.add_argument("--outage-s", type=int, default=60)
    ap.add_argument("--flap-cycles", type=int, default=6)
    ap.add_argument("--flap-down-s", type=int, default=15)
    ap.add_argument("--flap-up-s", type=int, default=15)
    ap.add_argument("--delay-ms", type=int, default=50,
                    help="calibrate so ping RTT to srv-web averages about 100 ms")
    ap.add_argument("--jitter-ms", type=int, default=15)
    ap.add_argument("--boundary-s", type=int, default=300)
    a = ap.parse_args()

    g = GNS3(a.server, a.project, a.user, a.password)
    log = EpisodeLog(a.log)
    names = list(SCENARIOS) if a.scenario == "all" else [a.scenario]
    try:
        for i, name in enumerate(names):
            if i:
                say(f"quiet gap {a.gap_s}s")
                time.sleep(a.gap_s)
            say(f"=== scenario: {name}")
            SCENARIOS[name](g, log, a)
    except KeyboardInterrupt:
        say("interrupted: restoring links")
        for link in AFFECTED:
            g.suspend(*link, False)
            g.set_filters(*link, {})
        sys.exit(1)
    say(f"done: {log.count} episode(s) appended to {a.log}")


if __name__ == "__main__":
    main()
