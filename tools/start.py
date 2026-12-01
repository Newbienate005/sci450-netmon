#!/usr/bin/env python3
"""
Start the monitor and the dashboard together, and open the dashboard.

    py tools/start.py local-test        # your own network (configs/local-test.json)
    py tools/start.py lab               # the GNS3 lab (config.example.json)
    py tools/start.py path/to/my.json   # any config file (relative to the netmon folder)

Press Ctrl+C to stop both.
"""
import argparse
import subprocess
import sys
import time
import webbrowser

from _common import NETMON, netmon_cmd, new_process_group, resolve_config, say, stop


def main():
    ap = argparse.ArgumentParser(description="Start the monitor and the dashboard together.")
    ap.add_argument("config", nargs="?", help="'local-test', 'lab' or a config file path")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--noise-reduction", choices=["on", "off"])
    a = ap.parse_args()

    config = resolve_config(a.config)
    say(f"config: {config}")
    run_args = ["run", "--config", config, "--quiet"]
    if a.noise_reduction:
        run_args += ["--noise-reduction", a.noise_reduction]

    monitor = subprocess.Popen(netmon_cmd(*run_args), cwd=NETMON, **new_process_group())
    web = subprocess.Popen(netmon_cmd("web", "--config", config, "--port", a.port), cwd=NETMON,
                           **new_process_group())
    url = f"http://localhost:{a.port}/"
    time.sleep(2.5)
    if web.poll() is not None:
        stop(monitor)
        sys.exit("The dashboard didn't start (see the message above). Is something else using port "
                 f"{a.port}? Try: py tools/start.py --port 8081")
    say(f"dashboard: {url}  (alerts appear in this window; press Ctrl+C to stop everything)")
    if not a.no_browser:
        webbrowser.open(url)
    try:
        while True:
            for name, p in (("monitor", monitor), ("dashboard", web)):
                if p.poll() is not None:
                    say(f"the {name} stopped (exit code {p.returncode}); stopping the other one too")
                    return
            time.sleep(1)
    except KeyboardInterrupt:
        say("stopping")
    finally:
        stop(monitor)
        stop(web)


if __name__ == "__main__":
    main()
