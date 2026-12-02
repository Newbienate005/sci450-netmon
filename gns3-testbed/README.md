# GNS3 Testbed – Network Health Monitoring Project (SCI 450)

A small lab network that your monitoring system (running on your laptop) can really
ping, port-check, HTTP-check and SNMP-poll, and where you can cause faults on demand.

```
                 YOUR LAPTOP  10.10.99.1
          (monitoring app + verify_lab.py)
                       │  loopback / tap adapter
                  [ Cloud node ]
                       │ 10.10.99.0/24
                       │ eth0 .2
                   ┌───┴───┐
                   │  R1   │  core router
                   └┬─────┬┘
       eth1 .1      │     │      eth2 .1
   10.10.12.0/30    │     │    10.10.13.0/30
       eth0 .2      │     │      eth0 .2
               ┌────┴┐   ┌┴────┐
               │ R2  │   │ R3  │
               └──┬──┘   └──┬──┘
        eth1 .1   │         │   eth1 .1
     10.10.20.0/24│         │10.10.30.0/24
               [SW1]      [SW2]
          ┌──────┼──────┐    │
       srv-web srv-db srv-app pc1
        .10    .11    .12    .20
       nginx  postgres flaky  alpine
       :80    :5432   :8080
```

The hierarchy is deliberate: stopping **R2** knocks out three servers at once, which
is how you demonstrate **dependency-aware alerting** (one root-cause alert instead of
four). Each device's `parent` field in `lab_targets.json` describes this.

**Checking your progress:** from the repository root, `py tools/lab_check.py system` (after section 1),
`gns3` (after section 4), `network` (after section 2) and `lab` (after section 7), or with no argument to
check everything. Each problem is printed with its fix.

## What's in this folder

| File | Purpose |
|---|---|
| `configs/vyos/R1.txt`, `R2.txt`, `R3.txt` | Router configs to paste (free VyOS routers) |
| `configs/ios/R1-R2-R3.txt` | Same configs for Cisco IOSv, if your school provides the images |
| `docker/build-on-gns3-vm.sh` | Builds the `srv-app` test web server whose behaviour you can switch to healthy, slow, 500 or 404 |
| `lab_targets.json` | Device inventory with IPs, checks, parent device and the Table 2 thresholds from the proposal |
| `verify_lab.py` | Checks the whole lab from your laptop (standard-library Python only) |
| `fault_driver.py` | Runs fault scenarios on an exact schedule through the GNS3 API (section 9) |
| `compare_runs.py` | Scores a test run by matching your system's alerts against the faults that were injected (section 9) |

---

## 0. Requirements

- **RAM:** 16 GB recommended, 8 GB minimum. The lab uses about 3–4 GB.
- **CPU virtualization** (Intel VT-x / AMD-V) turned on in the BIOS/UEFI.
- **Python 3.8+** on your laptop.
- About 10 GB of free disk space.

## 1. Install GNS3 and the GNS3 VM

1. Download the **GNS3 all-in-one installer** and the matching **GNS3 VM** from gns3.com.
   The GUI and VM versions **must match exactly** (e.g. both 2.2.x). Mismatched versions are the most common source of errors.
2. Install **VMware Workstation Pro** (free for personal use) or VirtualBox. GNS3 works better with VMware.
3. Import the GNS3 VM into VMware. Give it **4–6 GB RAM and 2+ vCPUs**, and tick
   *Virtualize Intel VT-x/EPT or AMD-V/RVI* in the VM's processor settings.
4. In GNS3, go to **Edit → Preferences → GNS3 VM**, enable it, and select the VM. Restart GNS3.
   The VM should turn green in the *Servers Summary* pane.

> **Windows gotcha:** if the GNS3 VM reports *"KVM acceleration not available"*, Hyper-V
> is getting in the way. In an admin command prompt run
> `bcdedit /set hypervisorlaunchtype off`, then reboot. This disables WSL2 and Docker
> Desktop until you turn it back on with `bcdedit /set hypervisorlaunchtype auto`.

## 2. Connect your laptop to the lab

Your laptop needs its own network interface that GNS3 can attach to the lab.

### Windows: loopback adapter

1. Press Win+R, run `hdwwiz`, then choose **Install hardware manually → Network adapters →
   Microsoft → Microsoft KM-TEST Loopback Adapter**.
2. In *Network Connections*, open the new adapter's **IPv4** settings and set
   IP `10.10.99.1`, mask `255.255.255.0`, with **no gateway**. Rename the adapter `GNS3-LAB`.
3. Add a route to the lab subnets in an **admin** command prompt (`-p` makes it permanent):
   ```
   route -p add 10.10.0.0 mask 255.255.0.0 10.10.99.2
   ```
4. **Reboot**, or at least restart GNS3, so the Cloud node can see the adapter.

### Linux: tap interface

```bash
sudo ip tuntap add dev tap-lab mode tap user $USER
sudo ip addr add 10.10.99.1/24 dev tap-lab
sudo ip link set tap-lab up
sudo ip route add 10.10.0.0/16 via 10.10.99.2
```
(These commands don't survive a reboot. Put them in a script.)

### macOS
Modern macOS has no tap support. Use **Plan B** at the bottom of this guide.

## 3. Get the images

### VyOS routers (free)
1. Download a **VyOS rolling/nightly ISO** from vyos.net. LTS images need a subscription; rolling builds are free.
2. In GNS3, go to **File → New template → Install an appliance from the GNS3 server → Routers → VyOS**.
   Install it on the **GNS3 VM** and point it at your ISO when asked.

### Docker images (pulled automatically by the GNS3 VM)
For each image, go to **File → New template → Manually create a new template → Docker container
→ New image**, run it on the GNS3 VM, and use these settings:

| Template name | Image | Adapters | Extra setting |
|---|---|---|---|
| srv-web | `nginx:alpine` | 1 | – |
| srv-db | `postgres:16-alpine` | 1 | Environment: `POSTGRES_PASSWORD=lab` |
| pc1 | `alpine:3.20` | 1 | Console type: telnet |
| srv-app | `lab/flaky-http:1` | 1 | Build it first (below) |

**Build `srv-app`:** find the GNS3 VM's IP on its blue console screen, then from your laptop:
```bash
scp docker/build-on-gns3-vm.sh gns3@<GNS3-VM-IP>:
ssh gns3@<GNS3-VM-IP>        # password: gns3. Choose "Shell" if a menu appears.
sh build-on-gns3-vm.sh
```

## 4. Build the topology

Create a new project called `netmon-lab` and drag in the nodes:

1. **Cloud.** When asked where to run it, pick **your computer, not the GNS3 VM**.
   Right-click → Configure, and add only the `GNS3-LAB` loopback adapter (or `tap-lab` on Linux).
2. **3 × VyOS** named R1, R2 and R3. Right-click → Configure → Network, and give R1 **3 adapters**
   (R2 and R3 need 2). 1 GB RAM each is enough.
3. **2 × Ethernet switch** (built in) named SW1 and SW2.
4. **Docker nodes:** srv-web, srv-db and srv-app on SW1, and pc1 on SW2.

Cable it exactly as in the diagram:

| From | To |
|---|---|
| Cloud (GNS3-LAB) | R1 eth0 |
| R1 eth1 | R2 eth0 |
| R1 eth2 | R3 eth0 |
| R2 eth1 | SW1 port 0 |
| R3 eth1 | SW2 port 0 |
| srv-web, srv-db, srv-app eth0 | SW1 ports 1–3 |
| pc1 eth0 | SW2 port 1 |

## 5. Configure the routers

The VyOS template boots from the ISO, so you must **install VyOS to disk once per router**.
Otherwise its config is lost on every restart.

On each router:
1. Start it, open the console, and log in as `vyos` / `vyos`.
2. Run `install image` and accept all the defaults (use password `vyos` when asked).
3. Run `poweroff`. Then right-click the node → Configure → CD/DVD, and **remove the ISO**.
4. Start it again and log in. Type `configure`, paste the contents of `configs/vyos/R1.txt`
   (or R2 / R3), then type `exit`.

Quick check on R1:
```
show interfaces
ping 10.10.20.1 count 3
```

## 6. Configure the Docker nodes

Right-click each Docker node → **Edit config** (*Network configuration*), replace the
contents with its block below, then start the node.

```
# srv-web
auto eth0
iface eth0 inet static
	address 10.10.20.10
	netmask 255.255.255.0
	gateway 10.10.20.1
```
```
# srv-db
auto eth0
iface eth0 inet static
	address 10.10.20.11
	netmask 255.255.255.0
	gateway 10.10.20.1
```
```
# srv-app
auto eth0
iface eth0 inet static
	address 10.10.20.12
	netmask 255.255.255.0
	gateway 10.10.20.1
```
```
# pc1
auto eth0
iface eth0 inet static
	address 10.10.30.20
	netmask 255.255.255.0
	gateway 10.10.30.1
```

## 7. Verify from your laptop

```bash
python verify_lab.py
```

When everything is up, you should see `7/7 healthy`, and each router should report its SNMP
name and uptime. Keep a live view open in a second window while you test faults:

```bash
python verify_lab.py --watch 10
```

If it fails, work outwards one step at a time: `ping 10.10.99.2` (R1), then `ping 10.10.12.2` (R2),
then `ping 10.10.20.10` (srv-web). The first hop that fails is where the problem is (see Troubleshooting).

**Packet loss is measured over a rolling window**, as in section 7.2 of the proposal: 10 pings per poll, over the
last 10 polls (100 probes, 1% resolution). A single poll of 5 pings could only measure loss in 20% steps. Until 10
polls have run, the output says `window filling` and the loss figure is less reliable. On Windows, ping sends one
request per second, so each check takes about 10 seconds.

**Save a snapshot now** (Edit → Manage snapshots → `baseline`) so you can always get back to a working lab.

---

## 8. Fault-injection test plan

GNS3 can damage traffic on any link: **right-click the link → Packet filters**. The options are
*Delay* (latency + jitter), *Packet loss* (%), *Frequency drop*, *Corrupt* and *BPF* (drop traffic matching a filter expression).
Right-click a link → **Suspend** to cut it.

Each test maps to a row of **Table 2** in your proposal. Record **time-to-detect** and
**time-to-alert** for each one. These numbers become your evaluation chapter.

| # | Fault | How to cause it | Expected result |
|---|---|---|---|
| 1 | Server down | Stop node **srv-web** | srv-web goes Critical after 3 failed polls |
| 2 | Router down (dependency test) | Stop node **R2** | R2, srv-web, srv-db and srv-app all unreachable. Ideally **one** root-cause alert for R2 |
| 3 | Link down | Suspend link **R1–R3** | R3 goes Critical; pc1 is marked Unreachable with no separate alert |
| 4 | Latency Warning | Delay filter, **150 ms**, on link R1–R2 | Everything behind R2 shows Warning (100–300 ms) |
| 5 | Latency Critical | Delay filter, **400 ms**, on link R1–R2 | Critical (> 300 ms) |
| 6 | Loss Warning | Packet-loss filter, **5 %**, on link R1–R3 | Warning (2–10 %) once the 10-poll loss window has filled (about 2 minutes) |
| 7 | Loss Critical | Packet-loss filter, **25 %** | Critical (> 10 %), usually within a few polls |
| 8 | Service down, host still up | BPF filter `tcp port 5432` on the srv-db ↔ SW1 link | Ping is fine, port check fails → Critical |
| 9 | HTTP 5xx | Open `http://10.10.20.12:8080/set/error` in your browser | srv-app goes Critical (HTTP 500). Reset with `/set/ok` |
| 10 | HTTP slow | Open `http://10.10.20.12:8080/set/slow` | Warning (2 s response is above the 1 s limit) |
| 11 | Flapping | Suspend and resume link R1–R3 every ~20 s for 2 minutes | One flap-start alert for R3, none for pc1, no flood of up/down alerts |
| 12 | Router reboot | Reload R1 (`reboot` in its console) | SNMP sysUpTime drops back to zero, so you can detect the restart |

**Delay filter caveat:** depending on how the filter applies to each direction, ping RTT may go up by
the configured delay once or twice. Check with a manual ping first and write down the real RTT in
your test report.

**Repeat each test several times** (for example 5) and report the average and worst-case detection time.
Examiners value repeated measurements far more than a single run.

---

## 9. Comparison test: hysteresis and flap detection ON vs OFF

This is the experiment described in Phase 5 of the proposal. It measures how much alert noise
hysteresis and flap detection remove, and what they cost in detection time. The rule: **the only thing
that changes between runs is the ON/OFF switch.** Same faults, same timing, same poll interval.

Clicking links by hand can't give identical timing twice, so two scripts do the work:

- **`fault_driver.py`** suspends links and applies delay filters through the GNS3 API on an exact
  schedule, and logs each fault episode to a CSV file.
- **`compare_runs.py`** matches your system's alert log against that file and prints the metrics.

### What your system needs first

1. **An ON/OFF switch** in its configuration, for example:

   | Setting | ON | OFF |
   |---|---|---|
   | Consecutive polls to confirm a state change | 3 | 1 |
   | Separate clear thresholds (Table 3 of the proposal) | yes | no: clear at the trigger value |
   | Flap detection | enabled | disabled |
   | Dependency-aware suppression | **enabled** | **enabled** |

   Keep dependency-aware suppression **on in both runs**. It isn't what this test measures, and turning it off
   would mix its effect into the results.

   **Flap detection must count the raw result of every poll, before hysteresis is applied.** The flap scenario's
   15-second outages are shorter than the 3-poll confirmation window. If flap detection only counted confirmed
   state changes, it would see none, and the ON run would score the flapping as a missed fault.

2. **An alert export** as CSV with columns `timestamp_utc,device,event`, containing only alerts actually
   *sent* to the administrator:
   ```
   timestamp_utc,device,event
   2026-11-30T10:15:42Z,srv-web,CRITICAL
   2026-11-30T10:17:03Z,srv-web,RECOVERED
   2026-11-30T10:20:11Z,R3,FLAP_START
   ```
   The `device` values must match the names in `lab_targets.json` (R1, srv-web and so on). Use UTC
   timestamps. Both scripts run on your laptop, so they share the same clock.

3. **A fixed poll interval** of 10 seconds for every run.

### The scenarios

`--scenario all` runs these in order, with a 2-minute quiet gap between them (about 25 minutes in total). In each
fault, the first device listed is the **root cause** (R2 or R3); the others are its **children**:

| Scenario | What happens | Ideal behaviour | What it tests |
|---|---|---|---|
| `blip` | 3 × (R1–R3 link down 12 s), 220 s apart | **No alert** | Confirmation polls |
| `outage` | R1–R2 link down for 60 s | 1 problem + 1 recovery alert for R2; **none** for srv-web, srv-db, srv-app | A real fault still gets reported |
| `flap` | R1–R3 link down 15 s / up 15 s, 6 cycles | 1 flap-start + 1 flap-stop alert for R3; **none** for pc1 | Flap detection |
| `boundary` | Delay filter on R1–R2 holding RTT near 100 ms for 5 min | At most 1 warning + 1 recovery per device | Separate clear thresholds |

Each blip lasts **12 seconds**: long enough that at least one 10-second poll always catches it, so the OFF
result doesn't depend on luck, but too short for three polls in a row. The blips are **220 seconds apart**, more
than the 210-second flap window (21 polls), so each one is isolated. Two blips closer together are, correctly,
treated as flapping.

### Calibrate the boundary delay (once)

The delay filter may add its value to RTT once or twice, depending on direction (see section 8). Right-click
the R1–R2 link → Packet filters → Delay, try 50 ms with 15 ms jitter, and run `ping -n 20 10.10.20.10`
(Windows) or `ping -c 20 10.10.20.10` (Linux). Adjust until the **average RTT is about 100 ms**, note the value,
then **remove the filter**. Pass that value as `--delay-ms` on every run.

### Running one test

**Shortcut:** with netmon, `py tools/comparison_test.py --mode on --run 1 --delay-ms 50` (from the repository
root) does steps 2–5 for you, unattended, and saves the results in `results/run1_on/`. Then
`py tools/summarise_results.py` fills in the results table below. The manual steps are:

1. Restore the `baseline` snapshot and start all nodes. Wait until `python verify_lab.py` shows 7/7 healthy.
2. Set your system to **ON**, start it, and let it poll for at least 2 minutes so it has a clean history.
3. In a second window:
   ```bash
   python fault_driver.py --scenario all --delay-ms 50 --log faults_on_1.csv
   ```
4. When the driver finishes, wait 4 more minutes so flap-stop and recovery alerts can arrive, then export the
   alert log to `alerts_on_1.csv`.
5. Score it:
   ```bash
   python compare_runs.py --faults faults_on_1.csv --alerts alerts_on_1.csv
   ```
6. **Restart your system with a clean state** (empty alert and state tables), switch to **OFF**, and repeat
   steps 2–5 with `_off_1` file names.
7. Repeat the ON/OFF pair **3 times** (`_2`, `_3`). Alternate which goes first (ON, OFF / OFF, ON / ON, OFF)
   so neither setting always runs on a "fresher" lab.

The driver talks to the GNS3 controller on `http://localhost:3080` (GNS3 2.2) and finds links by node names.
If your GNS3 uses another port or a password, add `--server`, `--user` and `--password`. If you press Ctrl+C
mid-run, it restores all links before exiting. Every timing (blip length, flap cycles and so on) can be
changed with options; run `python fault_driver.py --help` to see them.

### Reading the output

`compare_runs.py` prints one line per episode and a summary:

| Metric | Meaning | Expected ON vs OFF |
|---|---|---|
| total alerts sent | Every alert in the export | Much lower with ON |
| alerts per fault/flap episode | Average alerts for each outage or flapping episode (ROOT + CHILD columns) | ON ≈ 2; OFF much higher, because of repeated up/down alerts while flapping |
| mean time to first alert, outages | Seconds from link failure to first alert | **Higher with ON**, by about 2 extra poll intervals |
| missed faults | Outage or flap episodes with no alert at all | Must be 0 for both |
| alerts caused by blips | Any alert during the blip scenario | ON = 0 |
| child alerts | Alerts for devices behind a failed parent | 0 for both: suppression is on in both runs. Anything else means suppression is broken |
| repeated alerts above the ideal 2 | Extra alerts for the same device in one episode (flapping, boundary) | Most of the difference between ON and OFF |
| unexplained alerts | Alerts matching no injected fault | Ideally 0 for both |
| **NOISE TOTAL** | Sum of the four noise lines above | **Main measure of noise removed** |

The higher detection time with ON is **expected and must be reported**. It's the price of fewer false alarms,
and stating the trade-off honestly is stronger than hiding it. If ON ever shows a missed fault, the
confirmation settings are too strict.

### Results table for your report

Fill in the mean of the 3 runs, with the range in brackets:

| Metric | Hysteresis + flap ON | OFF | Change |
|---|---|---|---|
| Total alerts sent | | | |
| Alerts per fault/flap episode | | | |
| Noise total | | | |
| of which: blip alerts / child alerts / repeated alerts | | | |
| Mean time to first alert, outages (s) | | | |
| Missed faults | | | |

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| Cloud node doesn't list `GNS3-LAB` | Reboot after creating the adapter. Make sure the Cloud is running on *your computer*, not the GNS3 VM |
| Can't ping R1 (10.10.99.2) | Check the adapter IP is 10.10.99.1/24, the Cloud is cabled to R1 **eth0**, and R1 has committed and saved its config (`show interfaces`) |
| Can ping R1 but not R2 | The laptop route is missing (`route print` on Windows, `ip route` on Linux), or R1's static routes or R2's default route are missing |
| Can ping R2 but not the servers | The Docker node's network config is wrong or missing a gateway. Edit it and restart the node |
| Router config disappears after restart | You skipped `install image`, or the ISO is still attached and the router boots the live CD |
| Docker template fails to create | The GNS3 VM has no internet access. Check it with `ping 8.8.8.8` in the VM shell |
| SNMP "no answer" but ping works | Run `show configuration commands \| match snmp` on the router. Your laptop must be in 10.10.99.0/24 |
| Everything is slow or nodes won't start | The GNS3 VM is short of RAM. Give it more, or reduce each router to 512 MB |

## Plan B (macOS, or the Cloud node won't cooperate)

Run your monitoring system **inside** the lab instead. Add an Ubuntu Docker or Qemu node on a fourth R1 port
(e.g. 10.10.40.10/24, gateway 10.10.40.1), add `set interfaces ethernet eth3 address 10.10.40.1/24`
to R1, and copy your code onto that node. Connect a GNS3 **NAT** node to it if it needs internet access
(for example to send email alerts).

## Tips for the report

- Screenshot the GNS3 topology, and the `verify_lab.py --watch` output during each fault.
- Export the project (**File → Export portable project**) and keep it in your Git repo, so the lab can be rebuilt.
- Put a copy of the fault table above in your Testing chapter, with your measured times filled in.
