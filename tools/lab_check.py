#!/usr/bin/env python3
"""
Check the GNS3 lab build, phase by phase, and say what to fix.

    py tools/lab_check.py            # run every check
    py tools/lab_check.py system     # only one phase: system | gns3 | network | lab

Phases (they follow gns3-testbed/README.md):
  system   RAM, CPU, disk, virtualization, Hyper-V, installed software
  gns3     GNS3 running, GNS3 VM connected, netmon-lab project, its nodes and links
  network  laptop adapter 10.10.99.1 and the route to the lab
  lab      every lab device answers (runs verify_lab.py)

Standard library only. Every check prints OK, WARN, FAIL or SKIP, and a fix.
"""
import argparse
import base64
import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from _common import PY, TESTBED

IS_WIN = platform.system() == "Windows"
EXPECTED_NODES = {"R1", "R2", "R3", "SW1", "SW2", "srv-web", "srv-db", "srv-app", "pc1"}
results = []


def report(status, title, detail="", fix=""):
    results.append(status)
    print(f"  [{status:<4}] {title}" + (f": {detail}" if detail else ""))
    if fix and status in ("FAIL", "WARN"):
        for line in fix.splitlines():
            print(f"          -> {line}")


def powershell(command):
    """Run a PowerShell command; return stdout text, or None if it failed."""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                           capture_output=True, text=True, timeout=60, errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


# ------------------------------------------------------------------------ system
def total_ram_gb():
    if IS_WIN:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.ullTotalPhys / 2**30
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    except (ValueError, OSError, AttributeError):
        return None


def check_system():
    print("\nSYSTEM")
    report("OK" if IS_WIN else "WARN", "Operating system", f"{platform.system()} {platform.release()}",
           "These checks are written for Windows; some are skipped elsewhere.")

    ram = total_ram_gb()
    if ram is None:
        report("SKIP", "RAM", "couldn't read")
    elif ram >= 15:
        report("OK", "RAM", f"{ram:.0f} GB")
    elif ram >= 7.5:
        report("WARN", "RAM", f"{ram:.0f} GB",
               "Enough, but tight. Give the GNS3 VM 4 GB, the routers 512 MB each, and close other apps.")
    else:
        report("FAIL", "RAM", f"{ram:.0f} GB", "At least 8 GB is needed to run the lab.")

    cpus = os.cpu_count() or 0
    report("OK" if cpus >= 4 else "WARN", "CPU threads", str(cpus),
           "With fewer than 4, give the GNS3 VM 2 vCPUs and expect it to be slow.")

    free = shutil.disk_usage(Path.home()).free / 2**30
    report("OK" if free >= 15 else "WARN", "Free disk space", f"{free:.0f} GB",
           "Free up space: GNS3, its VM and the images need about 10-15 GB.")

    if not IS_WIN:
        return
    cim = powershell("$p=Get-CimInstance Win32_Processor | Select-Object -First 1;"
                     "$c=Get-CimInstance Win32_ComputerSystem;"
                     "@{vt=$p.VirtualizationFirmwareEnabled; hv=$c.HypervisorPresent; cpu=$p.Name}"
                     " | ConvertTo-Json")
    try:
        info = json.loads(cim) if cim else None
    except ValueError:
        info = None
    if info is None:
        report("SKIP", "Virtualization", "couldn't query Windows")
    else:
        report("OK", "CPU", info.get("cpu", "?").strip())
        if info.get("hv"):
            report("WARN", "Hyper-V / Windows hypervisor", "running",
                   "The GNS3 VM may report 'KVM acceleration not available'. If it does, run in an\n"
                   "ADMIN PowerShell:  bcdedit /set hypervisorlaunchtype off   then restart.\n"
                   "(This disables WSL2 and Docker Desktop until you set it back to 'auto'.)")
        elif info.get("vt"):
            report("OK", "Virtualization (VT-x / AMD-V)", "enabled in firmware")
        else:
            report("FAIL", "Virtualization (VT-x / AMD-V)", "disabled",
                   "Enable 'Intel Virtualization Technology' or 'SVM Mode' in the BIOS/UEFI setup\n"
                   "(restart, press the setup key, usually F2, F10, Del or Esc).")

    pf = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
          Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))]
    def installed(*rel):
        return any((base / r).exists() for base in pf for r in rel)
    vmware = installed(r"VMware\VMware Workstation\vmware.exe", r"VMware\VMware Player\vmplayer.exe")
    vbox = installed(r"Oracle\VirtualBox\VBoxManage.exe")
    gns3 = installed(r"GNS3\gns3.exe")
    report("OK" if vmware else ("WARN" if vbox else "FAIL"), "Hypervisor for the GNS3 VM",
           "VMware Workstation" if vmware else ("VirtualBox only" if vbox else "none found"),
           "Install VMware Workstation Pro (free for personal use); GNS3 works best with it.\n"
           "VirtualBox also works: in GNS3 choose VirtualBox in Preferences > GNS3 VM.")
    report("OK" if gns3 else "FAIL", "GNS3 installed", "yes" if gns3 else "not found",
           "Download the GNS3 all-in-one installer for Windows from gns3.com and install it.")


# -------------------------------------------------------------------------- gns3
def gns3_credentials():
    """User/password from GNS3's own settings file, if authentication is on."""
    candidates = []
    if IS_WIN and os.environ.get("APPDATA"):
        candidates += sorted(Path(os.environ["APPDATA"], "GNS3").glob("*/gns3_server.ini"), reverse=True)
    candidates += sorted(Path.home().glob(".config/GNS3/*/gns3_server.ini"), reverse=True)
    import configparser
    for ini in candidates:
        cp = configparser.ConfigParser()
        try:
            cp.read(ini, encoding="utf-8")
        except (configparser.Error, OSError):
            continue
        if cp.has_section("Server") and cp.getboolean("Server", "auth", fallback=False):
            return cp.get("Server", "user", fallback=""), cp.get("Server", "password", fallback="")
    return None


def gns3_get(server, path, creds):
    req = urllib.request.Request(server.rstrip("/") + "/v2" + path)
    if creds:
        req.add_header("Authorization", "Basic " + base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=5) as r:
        return json.loads(r.read() or b"null")


def check_gns3(server, project):
    print("\nGNS3")
    creds = gns3_credentials()
    try:
        ver = gns3_get(server, "/version", creds)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            report("FAIL", "GNS3 API", "needs a username and password",
                   "Open GNS3 > Edit > Preferences > Server, note the user and password, and pass them:\n"
                   "py tools/lab_check.py gns3 --user USER --password PASSWORD")
        else:
            report("FAIL", "GNS3 API", f"HTTP {e.code}")
        return False
    except (urllib.error.URLError, OSError, ValueError):
        report("FAIL", "GNS3 running", f"nothing answering at {server}",
               "Start the GNS3 program and wait for it to finish loading, then run this again.\n"
               "If GNS3 uses another port, see Edit > Preferences > Server and pass --server.")
        return False
    report("OK", "GNS3 running", f"version {ver.get('version', '?')}" + (" (with login)" if creds else ""))
    if not str(ver.get("version", "")).startswith("2."):
        report("WARN", "GNS3 version", ver.get("version", "?"),
               "The testbed scripts use the GNS3 2.2 API. GNS3 3.x changed it; fault_driver.py won't work.")

    try:
        computes = gns3_get(server, "/computes", creds)
    except (urllib.error.URLError, OSError, ValueError):
        computes = []
    vm = next((c for c in computes if c.get("compute_id") == "vm"), None)
    if vm and vm.get("connected"):
        report("OK", "GNS3 VM", f"connected ({vm.get('host', '?')})")
    else:
        report("FAIL", "GNS3 VM", "not connected" if vm else "not configured",
               "GNS3 > Edit > Preferences > GNS3 VM: tick 'Enable the GNS3 VM', pick VMware or VirtualBox and\n"
               "the 'GNS3 VM', give it 4-6 GB RAM, then restart GNS3. The GNS3 and GNS3 VM versions must match.")

    try:
        projects = gns3_get(server, "/projects", creds)
    except (urllib.error.URLError, OSError, ValueError):
        projects = []
    proj = next((p for p in projects if p.get("name") == project), None)
    if not proj:
        report("FAIL", f"Project '{project}'", "not found",
               f"In GNS3: File > New blank project, name it {project} (README section 4).")
        return True
    if proj.get("status") != "opened":
        report("FAIL", f"Project '{project}'", "exists but is closed", "Open it in GNS3 (File > Open project).")
        return True
    report("OK", f"Project '{project}'", "open")
    pid = proj["project_id"]
    nodes = gns3_get(server, f"/projects/{pid}/nodes", creds)
    names = {n["name"] for n in nodes}
    missing = sorted(EXPECTED_NODES - names)
    report("OK" if not missing else "FAIL", "Nodes", f"{len(nodes)} found" + (f"; missing {', '.join(missing)}" if missing else ""),
           "Add the missing nodes with exactly these names (README section 4).")
    stopped = sorted(n["name"] for n in nodes if n.get("status") != "started" and n.get("node_type") not in ("cloud", "ethernet_switch"))
    report("OK" if not stopped else "WARN", "Nodes started", "all" if not stopped else f"stopped: {', '.join(stopped)}",
           "Press the green Start button in GNS3 to start all nodes.")
    clouds = [n for n in nodes if n.get("node_type") == "cloud"]
    if not clouds:
        report("FAIL", "Cloud node", "missing", "Add a Cloud node on YOUR computer bound to the GNS3-LAB adapter (README sections 2 and 4).")
    else:
        on_local = [c for c in clouds if c.get("compute_id") == "local"]
        report("OK" if on_local else "FAIL", "Cloud node", "runs on your computer" if on_local else "runs on the GNS3 VM",
               "Delete it and add it again, choosing your computer (not the GNS3 VM) as the server.")
    links = gns3_get(server, f"/projects/{pid}/links", creds)
    by_id = {n["node_id"]: n["name"] for n in nodes}
    pairs = {tuple(sorted(by_id.get(e["node_id"], "?") for e in l["nodes"])) for l in links}
    need = {("R1", "R2"), ("R1", "R3"), ("R2", "SW1"), ("R3", "SW2"), ("SW1", "srv-web"),
            ("SW1", "srv-db"), ("SW1", "srv-app"), ("SW2", "pc1")}
    miss = sorted("-".join(p) for p in need - pairs)
    cloud_r1 = any("R1" in p and any(c["name"] in p for c in clouds) for p in pairs)
    report("OK" if not miss and cloud_r1 else "FAIL", "Links",
           f"{len(links)} found" + (f"; missing {', '.join(miss)}" if miss else "") + ("" if cloud_r1 else "; Cloud-R1 missing"),
           "Cable it exactly as in README section 4 (Cloud to R1 eth0, R1 eth1 to R2, R1 eth2 to R3 ...).")
    suspended = [l for l in links if l.get("suspend")]
    filtered = [l for l in links if l.get("filters")]
    if suspended or filtered:
        report("WARN", "Link faults left over", f"{len(suspended)} suspended, {len(filtered)} with filters",
               "Right-click those links: Resume, and remove packet filters, before testing.")
    return True


# ----------------------------------------------------------------------- network
def check_network():
    print("\nNETWORK (laptop <-> lab)")
    if IS_WIN:
        alias = powershell("(Get-NetIPAddress -IPAddress 10.10.99.1 -ErrorAction SilentlyContinue).InterfaceAlias")
        if alias:
            report("OK", "Lab adapter", f"10.10.99.1 on '{alias}'")
        else:
            report("FAIL", "Lab adapter", "no adapter has 10.10.99.1",
                   "Create the KM-TEST Loopback adapter and give it 10.10.99.1 / 255.255.255.0, no gateway\n"
                   "(README section 2), then RESTART the laptop so GNS3 can see it.")
        hop = powershell("(Get-NetRoute -DestinationPrefix 10.10.0.0/16 -ErrorAction SilentlyContinue).NextHop")
        if hop and "10.10.99.2" in hop:
            report("OK", "Route to the lab", "10.10.0.0/16 via 10.10.99.2")
        else:
            report("FAIL", "Route to the lab", "missing" if not hop else f"goes via {hop}",
                   "In an ADMIN PowerShell:  route -p add 10.10.0.0 mask 255.255.0.0 10.10.99.2")
    else:
        try:
            addr = subprocess.run(["ip", "-4", "addr"], capture_output=True, text=True).stdout
            route = subprocess.run(["ip", "route"], capture_output=True, text=True).stdout
        except OSError:
            report("SKIP", "Lab adapter and route", "couldn't run 'ip'")
            return
        report("OK" if "10.10.99.1/24" in addr else "FAIL", "Lab adapter", "10.10.99.1",
               "Create the tap-lab interface (README section 2, Linux).")
        report("OK" if "10.10.0.0/16 via 10.10.99.2" in route else "FAIL", "Route to the lab", "",
               "sudo ip route add 10.10.0.0/16 via 10.10.99.2")


# --------------------------------------------------------------------------- lab
def check_lab():
    print("\nLAB DEVICES (verify_lab.py)")
    r = subprocess.run([PY, str(TESTBED / "verify_lab.py")], capture_output=True, text=True, errors="replace")
    for line in r.stdout.strip().splitlines():
        print("    " + line)
    if r.returncode == 0:
        report("OK", "All lab devices healthy")
    else:
        report("FAIL", "Lab devices", "not all healthy",
               "Work outwards: ping 10.10.99.2 (R1), then 10.10.12.2 (R2), then 10.10.20.10 (srv-web).\n"
               "The first that fails is where to look (README Troubleshooting table).")


def main():
    ap = argparse.ArgumentParser(description="Check the GNS3 lab build.")
    ap.add_argument("phase", nargs="?", choices=["system", "gns3", "network", "lab"])
    ap.add_argument("--server", default="http://localhost:3080")
    ap.add_argument("--project", default="netmon-lab")
    ap.add_argument("--user")
    ap.add_argument("--password")
    a = ap.parse_args()
    if a.user:
        global gns3_credentials
        gns3_credentials = lambda: (a.user, a.password or "")
    phases = [a.phase] if a.phase else ["system", "gns3", "network", "lab"]
    if "system" in phases:
        check_system()
    if "gns3" in phases:
        check_gns3(a.server, a.project)
    if "network" in phases:
        check_network()
    if "lab" in phases:
        if a.phase is None and "FAIL" in results:
            print("\nLAB DEVICES\n  [SKIP] fix the failures above first")
        else:
            check_lab()
    fails, warns = results.count("FAIL"), results.count("WARN")
    print(f"\n{'All checks passed.' if not fails and not warns else f'{fails} failed, {warns} warnings.'}"
          " Paste this output into the chat if you need help.")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
