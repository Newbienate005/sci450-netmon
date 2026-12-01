# netmon: Network Health Monitoring and Automated Fault Reporting System

SCI 450 project. **Iteration 1** delivers the monitoring core: proposal Phase 3, parts (i)–(iii).

| Built (iteration 1) | Next iterations |
|---|---|
| Probes: ping (latency + loss), TCP port, HTTP, SNMP uptime | E-mail alerts (SMTP), phase 3 (iv) |
| Scheduler polling all devices in parallel | Flask web dashboard and reports, phase 3 (v) |
| SQLite storage: devices, measurements, alerts, incidents | Trend graphs (Chart.js) |
| Health analysis with Table 2/3 thresholds | User accounts |
| Hysteresis, flap detection, dependency-aware suppression | |
| Incident log (with root-cause links), alert CSV export | |
| Command-line interface, 31 automated tests | |

It needs only **Python 3.8+** and has no third-party dependencies yet. Flask arrives with the dashboard.

## Quick start (against the GNS3 lab)

```bash
cp config.example.json config.json
python -m netmon run --config config.json
```

In a second window:

```bash
python -m netmon status --config config.json
```

`config.example.json` matches the GNS3 testbed (R1, R2, R3, three servers, pc1). Each device lists its checks
and its upstream `parent`. Any setting can be overridden in the `settings` block; defaults are in `netmon/config.py`.

## Running the ON/OFF comparison test

The testbed kit's `fault_driver.py` and `compare_runs.py` work with this system directly:

```bash
python -m netmon run --config config.json --noise-reduction on  --db run_on_1.db
python ../gns3-testbed/fault_driver.py --scenario all --delay-ms 50 --log faults_on_1.csv
python -m netmon export-alerts --config config.json --db run_on_1.db --out alerts_on_1.csv
python ../gns3-testbed/compare_runs.py --faults faults_on_1.csv --alerts alerts_on_1.csv
```

Run the first command in its own window and leave it running. Run the next three in a second window once it has
polled for 2 minutes; wait 4 minutes after the driver finishes before exporting. Then repeat with
`--noise-reduction off` and `_off_` file names. A fresh `--db` file per run gives each run a clean state.

## How it's organised

| Module | Proposal | Job |
|---|---|---|
| `netmon/probes.py` | Monitoring layer (Fig. 1) | Runs ping / TCP / HTTP / SNMP checks and returns raw numbers |
| `netmon/monitor.py` | Data collection, scheduler | Polls every device in parallel each cycle, stores results, sends alerts |
| `netmon/analysis.py` | Health analysis layer, §7.2, §8.2, §8.3 | Thresholds, hysteresis, flap detection, dependency suppression, alert decisions |
| `netmon/db.py` | Database | SQLite schema, incident log, CSV export |
| `netmon/config.py` | Inputs (§7.1) | Loads and validates the configuration; orders devices parents-first |
| `netmon/__main__.py` | Application layer | `run`, `status` and `export-alerts` commands |

`analysis.py` is the part examiners will ask about. Its docstring walks through the six steps applied to every
device in every cycle.

## Tests

```bash
python -m unittest discover -s tests -v
```

`tests/test_analysis.py` replays every comparison-test scenario (blips, outage, flapping, latency boundary) poll
by poll, with noise reduction ON and OFF, and checks the exact alerts produced. These tests found a real design
problem before any lab time was spent (see decision 5 below).

## Design decisions that differ from the proposal

Writing and testing the engine showed where the proposal text needs refining. The proposal should be updated to match:

1. **"Intermittent replies" (Table 2, Warning) was dropped as a separate rule.** Warning on 1–2 failed polls in
   the last 5 made every brief blip raise a warning, and made flapping send a warning *and* a flap alert.
   Intermittent connectivity is now covered by flap detection (repeated changes) and the packet-loss indicator
   (sustained loss).
2. **Packet loss must be sustained.** Loss only counts towards a warning when it appears in at least 3 of the last
   10 polls, which follows the same confirmation principle as hysteresis. Polls with no reply at all count towards
   availability, not loss.
3. **Flap detection uses raw verdicts after the clear-threshold bands.** It runs before the 3-poll confirmation
   (as §8.2 says), but after the separate clear thresholds. Otherwise latency wobbling around 100 ms would look
   like flapping.
4. **Standard library instead of ping3, pysnmp and APScheduler (§8.4).** The OS `ping` command needs no root
   privileges, a small built-in SNMP client avoids pysnmp's frequent API changes, and a simple timed loop is enough
   for one polling interval. Fewer dependencies also support the "lightweight" claim.
5. **The blip test was changed.** The simulation showed that blips 150 s apart fall inside the 21-poll flap
   window and are (correctly) treated as flapping. The testbed now uses 3 blips of 12 s, 220 s apart.

## Alert rules in short

- **What gets alerted:** a device is alerted when its *confirmed* state gets worse (WARNING or CRITICAL), and
  again when it fully recovers.
- **Partial recovery is silent:** a move from CRITICAL to WARNING is recorded in the database but not alerted.
- **While flapping:** only FLAP_START and FLAP_STOP are sent; FLAP_STOP reports the state the device settled in.
- **Devices behind a failed or flapping parent** are marked UNREACHABLE and get no alerts. The parent's alert
  lists them.
- **After a parent recovers:** its children get a grace period of 4 polls to recover too; any child still down
  after that gets its own alert.
- **SNMP:** an SNMP sysUpTime that goes backwards raises a REBOOT alert.
