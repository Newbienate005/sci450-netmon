#!/usr/bin/env python3
"""
Run ONE complete run of the noise-reduction comparison test (README section 9
of gns3-testbed), unattended, and save everything in results/run<N>_<mode>/.

    py tools/comparison_test.py --mode on  --run 1 --delay-ms 50
    py tools/comparison_test.py --mode off --run 1 --delay-ms 50
    ... repeat for runs 2 and 3, then:
    py tools/summarise_results.py

Needs: the GNS3 lab running with the project open, all devices healthy
(py ../gns3-testbed/verify_lab.py), and --delay-ms calibrated once.
One run takes about 31 minutes: 2 min warm-up, ~25 min of faults, 4 min settle.

What it does:
  1. starts the monitor with its own fresh database and the chosen mode
  2. waits for the warm-up so the monitor has a clean history
  3. runs fault_driver.py (all scenarios)
  4. waits for late recovery / flap-stop alerts, then stops the monitor
  5. exports the alerts and scores them with compare_runs.py
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone

from _common import (NETMON, PY, RESULTS, TESTBED, git_commit, netmon_cmd, new_process_group,
                     resolve_config, say, stop)


def countdown(seconds, what, monitor):
    end = time.monotonic() + seconds
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return
        if monitor.poll() is not None:
            sys.exit(f"the monitor stopped unexpectedly during {what}; see monitor.log in the run folder")
        print(f"\r[netmon] {what}: {int(left) // 60}:{int(left) % 60:02d} left   ", end="", flush=True)
        time.sleep(min(1, left))
    print()


def main():
    ap = argparse.ArgumentParser(description="Run one comparison-test run and score it.")
    ap.add_argument("--mode", choices=["on", "off"], required=True, help="noise reduction on or off")
    ap.add_argument("--run", type=int, required=True, help="run number (1, 2, 3 ...)")
    ap.add_argument("--delay-ms", type=int, required=True,
                    help="boundary-scenario delay, calibrated so RTT to srv-web averages about 100 ms")
    ap.add_argument("--config", default="lab", help="default: the GNS3 lab config")
    ap.add_argument("--scenario", default="all", help="fault scenario (default all)")
    ap.add_argument("--warmup-s", type=int, default=120)
    ap.add_argument("--settle-s", type=int, default=240)
    ap.add_argument("--gns3-server", default="http://localhost:3080")
    ap.add_argument("--gns3-project", default="netmon-lab")
    ap.add_argument("--gns3-user", help="only if GNS3 asks for a login and it isn't found automatically")
    ap.add_argument("--gns3-password")
    ap.add_argument("--driver-arg", action="append", default=[],
                    help="extra option for fault_driver.py, e.g. --driver-arg=--gap-s=60 (repeatable)")
    ap.add_argument("--force", action="store_true", help="overwrite an existing run folder")
    a = ap.parse_args()

    config = resolve_config(a.config)
    out = RESULTS / f"run{a.run}_{a.mode}"
    if out.exists():
        if not a.force:
            sys.exit(f"{out} already exists. Use a new --run number, or --force to overwrite it.")
        shutil.rmtree(out)
    out.mkdir(parents=True)
    started = datetime.now(timezone.utc).replace(microsecond=0)
    meta = {"mode": a.mode, "run": a.run, "delay_ms": a.delay_ms, "scenario": a.scenario,
            "config": str(config), "started_utc": started.isoformat(), "git_commit": git_commit(),
            "warmup_s": a.warmup_s, "settle_s": a.settle_s, "driver_args": a.driver_arg}
    (out / "metadata.json").write_text(json.dumps(meta, indent=2))
    say(f"run {a.run}, noise reduction {a.mode.upper()}, results in {out}")

    # 1. monitor with a fresh database
    log = open(out / "monitor.log", "w")
    monitor = subprocess.Popen(netmon_cmd("run", "--config", config, "--db", out / "monitor.db",
                                          "--noise-reduction", a.mode, "--quiet"),
                               cwd=NETMON, stdout=log, stderr=subprocess.STDOUT, **new_process_group())
    try:
        # 2. warm-up
        countdown(a.warmup_s, "warm-up", monitor)

        # 3. faults
        say("injecting faults (fault_driver.py)")
        driver = subprocess.run([PY, str(TESTBED / "fault_driver.py"), "--scenario", a.scenario,
                                 "--delay-ms", str(a.delay_ms), "--log", str(out / "faults.csv"),
                                 "--server", a.gns3_server, "--project", a.gns3_project,
                                 *(["--user", a.gns3_user, "--password", a.gns3_password or ""] if a.gns3_user else []),
                                 *a.driver_arg])
        if driver.returncode:
            sys.exit("fault_driver.py failed (see above); the run is incomplete. "
                     "Fix the problem and run again with --force.")

        # 4. settle
        countdown(a.settle_s, "waiting for late recovery alerts", monitor)
    except KeyboardInterrupt:
        say("interrupted; this run is incomplete")
        raise
    finally:
        stop(monitor)
        log.close()

    # 5. export and score
    subprocess.run(netmon_cmd("export-alerts", "--config", config, "--db", out / "monitor.db",
                              "--out", out / "alerts.csv", "--since", started.isoformat()),
                   cwd=NETMON, check=True)
    score = subprocess.run([PY, str(TESTBED / "compare_runs.py"), "--faults", str(out / "faults.csv"),
                            "--alerts", str(out / "alerts.csv"), "--json", str(out / "score.json")],
                           capture_output=True, text=True)
    (out / "score.txt").write_text(score.stdout + score.stderr)
    print(score.stdout, score.stderr, sep="")
    meta["finished_utc"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    (out / "metadata.json").write_text(json.dumps(meta, indent=2))
    if score.returncode:
        sys.exit("scoring failed; see score.txt")
    say(f"done. Results saved in {out}")


if __name__ == "__main__":
    main()
