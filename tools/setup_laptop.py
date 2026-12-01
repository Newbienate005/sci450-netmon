#!/usr/bin/env python3
"""
One-time setup on a new computer.

    py tools/setup_laptop.py

Checks Python, installs Flask, runs the automated tests, checks that the
ping command works, and creates your dashboard login if there isn't one.
Safe to run again.
"""
import shutil
import subprocess
import sys

from _common import NETMON, PY, run_netmon, say


def step(title):
    print(f"\n=== {title}", flush=True)


def main():
    ok = True

    step("Python version")
    if sys.version_info < (3, 8):
        sys.exit(f"Python 3.8 or newer is needed; this is {sys.version.split()[0]}. "
                 "Install a newer Python from python.org.")
    say(f"Python {sys.version.split()[0]}: OK")

    step("Installing the dashboard's dependency (Flask)")
    r = subprocess.run([PY, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r",
                        str(NETMON / "requirements.txt")])
    if r.returncode:
        ok = False
        say("Flask didn't install. Check your internet connection and run this script again. "
            "The monitor still works without it; only the dashboard needs Flask.")
    else:
        say("Flask installed: OK")

    step("Running the automated tests")
    r = subprocess.run([PY, "-m", "unittest", "discover", "-s", "tests"], cwd=NETMON,
                       capture_output=True, text=True)
    last = (r.stderr.strip().splitlines() or ["?"])
    summary = next((l for l in reversed(last) if l.startswith(("OK", "FAILED"))), last[-1])
    ran = next((l for l in last if l.startswith("Ran ")), "")
    if r.returncode:
        ok = False
        print(r.stderr[-3000:])
        say(f"Some tests failed ({summary}). Copy the output above into the chat so it can be fixed.")
    else:
        say(f"{ran}: {summary}")

    step("Ping command")
    if shutil.which("ping"):
        say("ping found: OK")
    else:
        ok = False
        say("The ping command wasn't found. On Windows it is part of the system, so check your PATH.")

    step("Dashboard login")
    from_db = subprocess.run([PY, "-c", "from netmon.config import load_config; from netmon.db import Database;"
                              "s,_=load_config('config.example.json');"
                              "print(Database(s.users_db_path).user_count())"],
                             cwd=NETMON, capture_output=True, text=True)
    count = from_db.stdout.strip()
    if count == "0":
        say("No dashboard user yet. Choose a username and password (8+ characters).")
        name = input("username [admin]: ").strip() or "admin"
        r = run_netmon("add-user", "--config", "config.example.json", name)
        if r.returncode:
            ok = False
    elif count.isdigit():
        say(f"{count} dashboard user(s) already exist: OK "
            "(add another with: py -m netmon add-user --config config.example.json NAME)")
    else:
        ok = False
        say(f"couldn't check users: {from_db.stderr.strip()[-300:]}")

    print()
    if ok:
        say("Setup complete. Next:")
        print("    py tools/start.py local-test     # try it on your own network")
        print("    py tools/start.py lab            # once the GNS3 lab is running")
    else:
        say("Setup finished with problems; see the messages above.")
        sys.exit(1)


if __name__ == "__main__":
    main()
