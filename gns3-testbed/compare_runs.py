#!/usr/bin/env python3
"""
compare_runs.py - score one test run: match your monitoring system's alert log
against the fault episodes recorded by fault_driver.py.

    python compare_runs.py --faults faults_on_run1.csv  --alerts alerts_on_run1.csv
    python compare_runs.py --faults faults_off_run1.csv --alerts alerts_off_run1.csv

Your system must export its alerts as CSV with (at least) these columns:

    timestamp_utc,device,event
    2026-11-30T10:15:42+00:00,srv-web,CRITICAL
    2026-11-30T10:17:03+00:00,srv-web,RECOVERED
    2026-11-30T10:20:11+00:00,R3,FLAP_START

timestamp_utc is ISO 8601 (a trailing Z or a +00:00 offset both work; times
without an offset are treated as UTC). event is free text, e.g. WARNING, CRITICAL,
RECOVERED, FLAP_START, FLAP_STOP. Count only alerts that were actually SENT to
the administrator, not every internal state evaluation.

An alert belongs to an episode if its device is in the episode's 'affected' list
and it was raised between the episode start and (end + grace). Alerts that belong
to no episode are counted as unexplained (false alarms).

Standard library only.
"""
import argparse
import csv
import statistics
from datetime import datetime, timedelta, timezone

# What a well-behaved system should do for each episode kind.
# The first device in an episode's 'affected' list is the root cause; the rest sit behind it.
EXPECTED = {
    "transient": "0 alerts (each blip is shorter than the confirmation window)",
    "fault": "2 root alerts (problem + recovery), 0 child alerts",
    "flapping": "2 root alerts (flap start + stop), 0 child alerts",
    "degraded": "at most 2 alerts per device (warning + recovery)",
}
IDEAL_PER_EPISODE = 2   # problem + recovery, or flap start + flap stop


def parse_time(s):
    t = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def load(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--faults", required=True, help="CSV written by fault_driver.py")
    ap.add_argument("--alerts", required=True, help="CSV exported from your monitoring system")
    ap.add_argument("--grace-s", type=int, default=240,
                    help="time after an episode ends during which its recovery alerts still count "
                         "(default 240 s; use at least 21 x poll interval + 30 s)")
    ap.add_argument("--json", metavar="FILE", help="also write the results as JSON (for summarise_results.py)")
    a = ap.parse_args()
    grace = timedelta(seconds=a.grace_s)

    episodes = load(a.faults)
    alerts = load(a.alerts)
    for al in alerts:
        al["_t"] = parse_time(al["timestamp_utc"])
        al["_used"] = False

    print(f"{'EPISODE':<18} {'KIND':<10} {'ALERTS':>6} {'ROOT':>5} {'CHILD':>5} {'FIRST ALERT':>11}  EXPECTED")
    delays, fault_counts, missed = [], [], []
    episode_results = []
    blip_alerts = child_alerts = excess_alerts = 0
    for ep in episodes:
        start, end = parse_time(ep["start_utc"]), parse_time(ep["end_utc"])
        devices = ep["affected"].split(";")
        root = devices[0]
        mine = [al for al in alerts
                if al["device"] in devices and start <= al["_t"] <= end + grace]
        for al in mine:
            al["_used"] = True
        n_root = sum(1 for al in mine if al["device"] == root)
        n_child = len(mine) - n_root
        first = min((al["_t"] for al in mine), default=None)
        delay = (first - start).total_seconds() if first else None

        if ep["kind"] == "transient":
            blip_alerts += len(mine)
        elif ep["kind"] in ("fault", "flapping"):
            fault_counts.append(len(mine))
            child_alerts += n_child
            excess_alerts += max(0, n_root - IDEAL_PER_EPISODE)
            if delay is None:
                missed.append(ep["episode"])
            elif ep["kind"] == "fault":
                delays.append(delay)
        elif ep["kind"] == "degraded":
            for d in devices:
                n = sum(1 for al in mine if al["device"] == d)
                excess_alerts += max(0, n - IDEAL_PER_EPISODE)

        episode_results.append({"episode": ep["episode"], "kind": ep["kind"], "alerts": len(mine),
                                "root_alerts": n_root, "child_alerts": n_child, "first_alert_s": delay})
        delay_txt = f"{delay:.0f} s" if delay is not None else "none"
        rc = ("-", "-") if ep["kind"] == "degraded" else (n_root, n_child)
        print(f"{ep['episode']:<18} {ep['kind']:<10} {len(mine):>6} {rc[0]:>5} {rc[1]:>5} {delay_txt:>11}  "
              f"{EXPECTED.get(ep['kind'], '')}")

    unexplained = [al for al in alerts if not al["_used"]]
    noise = blip_alerts + child_alerts + excess_alerts + len(unexplained)

    def line(label, value):
        print(f"  {label:<44}{value}")

    print("\nSUMMARY")
    line("total alerts sent", len(alerts))
    line("alerts per fault/flap episode (ideal 2)",
         f"{statistics.mean(fault_counts):.1f}" if fault_counts else "n/a")
    line("mean time to first alert, outages", f"{statistics.mean(delays):.0f} s" if delays else "n/a")
    line("missed faults (must be 0)", f"{len(missed)}{'  ' + ', '.join(missed) if missed else ''}")
    print("  noise breakdown:")
    line("  alerts caused by blips", blip_alerts)
    line("  child alerts (suppression failed)", child_alerts)
    line("  repeated alerts above the ideal 2", excess_alerts)
    line("  unexplained alerts (false alarms)", len(unexplained))
    line("NOISE TOTAL", noise)
    for al in unexplained[:10]:
        print(f"    unexplained: {al['timestamp_utc']} {al['device']} {al['event']}")

    if a.json:
        import json
        summary = {
            "total_alerts": len(alerts),
            "alerts_per_fault_episode": statistics.mean(fault_counts) if fault_counts else None,
            "mean_time_to_first_alert_s": statistics.mean(delays) if delays else None,
            "missed_faults": len(missed),
            "blip_alerts": blip_alerts,
            "child_alerts": child_alerts,
            "repeated_alerts": excess_alerts,
            "unexplained_alerts": len(unexplained),
            "noise_total": noise,
        }
        with open(a.json, "w") as f:
            json.dump({"faults_file": a.faults, "alerts_file": a.alerts, "summary": summary,
                       "episodes": episode_results}, f, indent=2)


if __name__ == "__main__":
    main()
