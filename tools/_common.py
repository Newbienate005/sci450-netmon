"""Shared paths and helpers for the tools/ scripts. Standard library only."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NETMON = ROOT / "netmon"
TESTBED = ROOT / "gns3-testbed"
RESULTS = ROOT / "results"
PY = sys.executable


def resolve_config(name):
    """Accept 'lab', 'local-test', or a path. Paths are relative to the netmon folder."""
    shortcuts = {"lab": "config.example.json", "local-test": "configs/local-test.json"}
    if name is None:
        name = "config.json" if (NETMON / "config.json").exists() else "config.example.json"
    name = shortcuts.get(name, name)
    path = Path(name)
    if not path.is_absolute():
        path = NETMON / path
    if not path.exists():
        sys.exit(f"config file not found: {path}")
    return path


def netmon_cmd(*args):
    """Command line for 'python -m netmon ...', to run with cwd=NETMON."""
    return [PY, "-m", "netmon", *[str(a) for a in args]]


def run_netmon(*args, **kw):
    return subprocess.run(netmon_cmd(*args), cwd=NETMON, **kw)


def say(msg):
    print(f"[netmon] {msg}", flush=True)


def git_commit():
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, timeout=5).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def new_process_group():
    """Popen kwargs so Ctrl+C in this window doesn't reach the children directly."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def stop(proc, timeout=10):
    """Ask a child process to stop, then force it."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
