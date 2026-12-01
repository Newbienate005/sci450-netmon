"""
Command-line interface.

    python -m netmon run    --config config.json [--noise-reduction on|off] [--cycles N]
    python -m netmon status --config config.json
    python -m netmon export-alerts --config config.json --out alerts.csv [--since ISO-TIME]
"""
import argparse
import sys

from .config import ConfigError, load_config
from .db import Database
from .monitor import Monitor


def main(argv=None):
    ap = argparse.ArgumentParser(prog="netmon", description="Network health monitoring and fault reporting")
    sub = ap.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="start monitoring")
    run.add_argument("--config", required=True)
    run.add_argument("--noise-reduction", choices=["on", "off"],
                     help="override the config: off = no hysteresis or flap detection (comparison test)")
    run.add_argument("--db", help="override the database path (e.g. one file per test run)")
    run.add_argument("--cycles", type=int, help="stop after N polling cycles")
    run.add_argument("--quiet", action="store_true", help="print alerts only, no per-cycle status line")

    status = sub.add_parser("status", help="show the latest state of every device and open incidents")
    status.add_argument("--config", required=True)
    status.add_argument("--db")

    exp = sub.add_parser("export-alerts", help="export sent alerts as CSV (for compare_runs.py)")
    exp.add_argument("--config", required=True)
    exp.add_argument("--db")
    exp.add_argument("--out", required=True)
    exp.add_argument("--since", help="only alerts at or after this UTC time, e.g. 2026-11-30T10:00:00")

    a = ap.parse_args(argv)
    try:
        settings, devices = load_config(a.config)
    except (ConfigError, OSError, ValueError) as e:
        sys.exit(f"config error: {e}")
    if getattr(a, "db", None):
        settings.values["db_path"] = a.db

    if a.cmd == "run":
        if a.noise_reduction:
            settings.values["noise_reduction"] = a.noise_reduction == "on"
        eff = settings.effective()
        print(f"monitoring {len(devices)} devices every {settings.poll_interval_s}s | "
              f"noise reduction {'ON' if settings.noise_reduction else 'OFF'} "
              f"(confirm {eff.confirm_polls} polls, flap detection "
              f"{'on' if eff.flap_detection else 'off'}) | "
              f"dependency suppression {'on' if eff.dependency_suppression else 'off'} | "
              f"database {settings.db_path}")
        try:
            Monitor(settings, devices).run_forever(cycles=a.cycles, status_line=not a.quiet)
        except KeyboardInterrupt:
            print("\nstopped")
    elif a.cmd == "status":
        db = Database(settings.db_path)
        rows = db.latest_status()
        if not rows:
            print("no measurements yet: start monitoring with 'python -m netmon run'")
        for r in rows:
            print(f"{r['ts']}  {r['device']:<10} {r['status']:<11} {r['details']}")
        incidents = db.open_incidents()
        print(f"\nopen incidents: {len(incidents)}")
        for i in incidents:
            root = f" (caused by {i['root_device']})" if i["root_device"] else ""
            print(f"  #{i['id']} {i['device']:<10} {i['kind']:<11} since {i['start_ts']}{root}")
    elif a.cmd == "export-alerts":
        n = Database(settings.db_path).export_alerts_csv(a.out, a.since)
        print(f"wrote {n} alerts to {a.out}")


if __name__ == "__main__":
    main()
