#!/usr/bin/env python3
"""
Combine every scored comparison-test run in results/ into the table for the
report: mean and range of each metric with noise reduction ON and OFF.

    py tools/summarise_results.py

Writes results/summary.md (paste into the report) and results/summary.csv.
"""
import csv
import json
import statistics
import sys

from _common import RESULTS, say

METRICS = [  # key, label, lower is better?
    ("total_alerts", "Total alerts sent", True),
    ("alerts_per_fault_episode", "Alerts per outage/flap episode (ideal 2)", True),
    ("noise_total", "Noise total", True),
    ("blip_alerts", "Noise: blip alerts", True),
    ("child_alerts", "Noise: child alerts", True),
    ("repeated_alerts", "Noise: repeated alerts", True),
    ("unexplained_alerts", "Noise: unexplained alerts", True),
    ("mean_time_to_first_alert_s", "Mean time to first alert, outages (s)", True),
    ("missed_faults", "Missed faults (must be 0)", True),
]


def fmt(v):
    if v is None:
        return "–"
    return f"{v:.0f}" if float(v).is_integer() else f"{v:.1f}"


def cell(values):
    vals = [v for v in values if v is not None]
    if not vals:
        return "–"
    mean = statistics.mean(vals)
    if len(vals) == 1 or min(vals) == max(vals):
        return fmt(mean)
    return f"{fmt(mean)} ({fmt(min(vals))}–{fmt(max(vals))})"


def change(on, off, unit=None):
    on = [v for v in on if v is not None]
    off = [v for v in off if v is not None]
    if not on or not off:
        return "–"
    m_on, m_off = statistics.mean(on), statistics.mean(off)
    if unit:                                  # times: an absolute difference reads better than %
        return f"{m_on - m_off:+.0f} {unit}"
    if m_off == 0:
        return "no change" if m_on == 0 else f"+{fmt(m_on)}"
    pct = 100 * (m_on - m_off) / m_off
    return f"{pct:+.0f}%"


def main():
    runs = {"on": [], "off": []}
    for score in sorted(RESULTS.glob("run*_*/score.json")):
        meta_file = score.parent / "metadata.json"
        meta = json.loads(meta_file.read_text()) if meta_file.exists() else {}
        mode = meta.get("mode") or score.parent.name.rsplit("_", 1)[-1]
        if mode in runs:
            runs[mode].append((score.parent.name, json.loads(score.read_text())["summary"], meta))
    if not runs["on"] and not runs["off"]:
        sys.exit(f"no scored runs found in {RESULTS}. Run tools/comparison_test.py first.")

    lines = [
        "| Metric | Noise reduction ON | OFF | Change (ON vs OFF) |",
        "|---|---|---|---|",
    ]
    rows = []
    for key, label, _ in METRICS:
        on = [s.get(key) for _, s, _ in runs["on"]]
        off = [s.get(key) for _, s, _ in runs["off"]]
        ch = change(on, off, "s" if key.endswith("_s") else None)
        lines.append(f"| {label} | {cell(on)} | {cell(off)} | {ch} |")
        rows.append([label, cell(on), cell(off), ch])

    n_on, n_off = len(runs["on"]), len(runs["off"])
    delays = sorted({m.get("delay_ms") for _, _, m in runs["on"] + runs["off"] if m.get("delay_ms")})
    notes = [
        f"Runs: {n_on} with noise reduction ON, {n_off} OFF. Values are the mean, with the range in brackets.",
        f"Boundary-scenario delay filter: {', '.join(map(str, delays)) or '?'} ms.",
        "Runs included: " + ", ".join(name for name, _, _ in runs["on"] + runs["off"]) + ".",
    ]
    if n_on != n_off:
        notes.append("Warning: the number of ON and OFF runs differs; the comparison is unbalanced.")
    md = "# Comparison test results\n\n" + "\n".join(lines) + "\n\n" + "\n\n".join(notes) + "\n"
    (RESULTS / "summary.md").write_text(md, encoding="utf-8")
    with open(RESULTS / "summary.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["metric", "on", "off", "change"])
        w.writerows(rows)
        w.writerow([])
        w.writerow(["run", "mode"] + [k for k, _, _ in METRICS])
        for mode in ("on", "off"):
            for name, s, _ in runs[mode]:
                w.writerow([name, mode] + [s.get(k) for k, _, _ in METRICS])
    print(md)
    say(f"written: {RESULTS / 'summary.md'} and {RESULTS / 'summary.csv'}")


if __name__ == "__main__":
    main()
