# netmon: Network Health Monitoring and Automated Fault Reporting System

SCI 450 project. Covers proposal Phase 3, parts (i)–(v).

| Iteration 1: monitoring core | Iteration 2: alerting and dashboard |
|---|---|
| Probes: ping (latency + loss), TCP port, HTTP, SNMP uptime | E-mail alerts over SMTP: one e-mail per polling cycle, sent in the background |
| Scheduler polling all devices in parallel | Web dashboard (Flask) with login |
| SQLite storage: devices, measurements, alerts, incidents | Live overview with the device tree |
| Health analysis with Table 2/3 thresholds | Per-device latency, loss and downtime graphs (Chart.js, bundled) |
| Hysteresis, flap detection, dependency-aware suppression | Searchable incident and alert logs, CSV export |
| Incident log (with root-cause links), alert CSV export | Availability reports (6 h to 30 days), CSV export |

**Requirements:** Python 3.8+. The monitor uses only the standard library; the dashboard needs Flask
(`pip install -r requirements.txt`). 49 automated tests.

## Quick start (against the GNS3 lab)

```bash
cp config.example.json config.json
python -m netmon run --config config.json
```

In a second window:

```bash
python -m netmon status --config config.json
```

## Web dashboard

```bash
pip install -r requirements.txt
python -m netmon add-user --config config.json admin
python -m netmon web --config config.json
```

Run the first two commands once. Then open http://localhost:8080/ and log in. Logins are stored in `users.db`
(setting `users_db_path`), separately from the monitoring data, so one account works for every config and every
test-run database. The dashboard runs alongside the
monitor (`run`) and only reads the database, so it can be stopped or restarted without interrupting monitoring.

| Page | Shows |
|---|---|
| Overview | Live status of every device as a tree (each device under its parent), counts, open incidents, recent alerts. Refreshes every poll. Warns if the monitor has stopped. |
| Device | Latency, packet-loss and downtime graphs (1 h to 30 days), availability, the device's incidents and alerts, its checks. |
| Incidents | Every fault, flapping period and unreachable period, with duration and root cause. Search, filters. |
| Alerts | Every alert sent. Search, filters, CSV export. |
| Reports | Availability, average and maximum latency, loss, incidents and downtime per device. CSV export for the report chapter. |

By default the dashboard only accepts connections from the same computer. `--host 0.0.0.0` opens it to the
network; it uses plain HTTP, so only do that on a trusted lab network. `add-user` with an existing name changes
that user's password.

## E-mail alerts

Add an `email` block to the `settings` in `config.json`:

```json
"email": {
  "enabled": true,
  "smtp_host": "smtp.gmail.com",
  "smtp_port": 587,
  "security": "starttls",
  "username": "you@gmail.com",
  "from": "you@gmail.com",
  "to": ["you@gmail.com"],
  "dashboard_url": "http://localhost:8080/"
}
```

The password is **never** stored in the config file. Put it in the `NETMON_SMTP_PASSWORD` environment variable
before starting the monitor (PowerShell: `$env:NETMON_SMTP_PASSWORD = "..."`). Then check the settings:

```bash
python -m netmon test-email --config config.json
```

For Gmail, turn on 2-step verification and create an **app password** (Google Account → Security → App
passwords); your normal password won't work. Your university's mail server works the same way: use its SMTP host
and port.

The monitor sends **one e-mail per polling cycle**. The subject names the most serious alert, for example
`[netmon] CRITICAL R2 (+1 more)`, and the body lists every alert, including the devices made unreachable by a
failure. E-mails are sent in a background thread, so a slow or unreachable mail server never delays polling.
If sending fails, the monitor retries once and logs the error. By default every alert type is e-mailed; set
`"events"` to a list such as `["CRITICAL", "RECOVERED", "FLAP_START"]` to send fewer.

`config.example.json` matches the GNS3 testbed (R1, R2, R3, three servers, pc1). Each device lists its checks
and its upstream `parent`. Any setting can be overridden in the `settings` block; defaults are in `netmon/config.py`.

## Running the ON/OFF comparison test

The easiest way is `tools/comparison_test.py`, which runs a whole test run unattended (see the user manual,
section 10). The individual steps it automates are:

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
| `netmon/db.py` | Database | SQLite schema, incident log, reports, users, CSV export |
| `netmon/alerts.py` | Outputs (§7.1), Phase 3 (iv) | Console and e-mail alert channels |
| `netmon/web.py`, `templates/`, `static/` | Application layer, Phase 3 (v) | Flask dashboard, reports, login |
| `netmon/config.py` | Inputs (§7.1) | Loads and validates the configuration; orders devices parents-first |
| `netmon/__main__.py` | Command line | `run`, `web`, `add-user`, `test-email`, `status`, `export-alerts` |

`analysis.py` is the part examiners will ask about. Its docstring walks through the six steps applied to every
device in every cycle.

## Tests

```bash
python -m unittest discover -s tests -v
```

`tests/test_email.py` runs the e-mail channel against a fake SMTP server; `tests/test_web.py` drives every
dashboard page with Flask's test client. `tests/test_analysis.py` replays every comparison-test scenario (blips, outage, flapping, latency boundary) poll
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
