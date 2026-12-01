# netmon User Manual

**Network Health Monitoring and Automated Fault Reporting System**: SCI 450 project.

This manual is for the network administrator who installs and runs netmon. It covers installation,
configuration, everyday use, alerts, and troubleshooting.

---

## 1. What netmon does

netmon checks every device on your network every 10 seconds and tells you when something goes wrong.

- **It measures** whether each device answers ping, its latency and packet loss, whether its services
  (TCP ports, web pages) respond, and, for routers, their uptime over SNMP.
- **It decides** whether each device is Healthy, Warning or Critical, using thresholds you can change.
- **It avoids false alarms.** A problem must last for 3 polls before you're told. A device that keeps going up
  and down is reported once as *flapping*. When a router fails, you get **one** alert for the router, not one for
  every device behind it.
- **It tells you** on screen and, optionally, by e-mail.
- **It records** everything in a database: measurements, alerts and incidents, so you can see history, graphs
  and availability reports in the web dashboard.

---

## 2. Requirements

| Item | Requirement |
|---|---|
| Computer | Windows 10/11, macOS or Linux, connected to the network to be monitored |
| Python | 3.8 or newer (python.org). On Windows, tick "Add python.exe to PATH" when installing |
| Git | Git for Windows (git-scm.com), to download and update netmon |
| Internet | Only for installation (to download Flask). Monitoring and the dashboard work offline |
| Permissions | None special: netmon uses the system `ping` command, which needs no administrator rights |

---

## 3. Installation

Open **PowerShell** (Windows) or a terminal, go to the folder where you want netmon, and run:

```bash
git clone https://github.com/Newbienate005/sci450-netmon.git
```
```bash
cd sci450-netmon
```
```bash
py tools/setup_laptop.py
```

On macOS or Linux use `python3` in place of `py`. The setup script:

1. checks your Python version;
2. installs Flask (needed by the dashboard);
3. runs the automated tests (all should pass);
4. checks the `ping` command is available;
5. asks you to choose a **dashboard username and password** (at least 8 characters).

It is safe to run again at any time.

**To update netmon later**, run `git pull` inside the `sci450-netmon` folder.

---

## 4. Quick start

To try netmon on the network you're connected to now:

```bash
py tools/start.py local-test
```

This starts the monitor and the dashboard together and opens http://localhost:8080/ in your browser. Log in
with the account you created during setup. Alerts are also printed in the PowerShell window. Press **Ctrl+C**
in that window to stop everything.

`local-test` uses `netmon/configs/local-test.json`, which monitors your router, your own computer and two public
servers. If your router's address isn't `10.15.0.1`, edit that file first (find the address with `ipconfig`,
under "Default Gateway").

To monitor the GNS3 lab network instead:

```bash
py tools/start.py lab
```

---

## 5. Configuring the devices to monitor

netmon reads a **configuration file** in JSON format. `netmon/config.example.json` describes the GNS3 lab; copy
it to `netmon/config.json` to make your own (`config.json` is used automatically when it exists).

### 5.1 Devices

```json
{
  "settings": { "poll_interval_s": 10 },
  "devices": [
    {"name": "R1",      "ip": "10.10.99.2",  "type": "router", "snmp": true},
    {"name": "R2",      "ip": "10.10.12.2",  "type": "router", "parent": "R1", "snmp": true},
    {"name": "srv-web", "ip": "10.10.20.10", "type": "server", "parent": "R2",
     "tcp": [80], "http": ["http://10.10.20.10/"]}
  ]
}
```

| Field | Required | Meaning |
|---|---|---|
| `name` | yes | Short unique name shown everywhere |
| `ip` | yes | IP address (or host name) |
| `type` | no | Label only: `router`, `switch`, `server`, `pc`, … |
| `parent` | no | The device **through which netmon reaches this one** (usually its router). Used to report one root-cause alert instead of many. Leave it out for devices connected directly |
| `ping` | no | `true` (default) to check availability, latency and packet loss |
| `tcp` | no | List of TCP ports that must be open, e.g. `[22, 443]` |
| `http` | no | List of web addresses that must answer with a 2xx/3xx status |
| `snmp` | no | `true` to read the device's uptime over SNMP v2c and detect reboots |

Devices must not form a loop of parents, and every `parent` must be another device in the file. netmon checks
this when it starts and explains any mistake.

### 5.2 Settings

All settings are optional; the defaults follow the project proposal. The most useful:

| Setting | Default | Meaning |
|---|---|---|
| `poll_interval_s` | 10 | Seconds between checks |
| `db_path` | `netmon.db` | Where measurements, alerts and incidents are stored |
| `users_db_path` | `users.db` | Where dashboard logins are stored (shared by all configs) |
| `retention_days` | 30 | Measurements older than this are deleted |
| `snmp_community` | `public` | SNMP v2c read community |
| `noise_reduction` | `true` | Hysteresis and flap detection. `false` only for the comparison test |
| `dependency_suppression` | `true` | One root-cause alert when a parent device fails |
| `confirm_polls` | 3 | Polls a change must last before it counts |
| `thresholds` | see below | Health thresholds |
| `email` | off | E-mail alerts (section 8) |

Default thresholds (you can override any of them, e.g. `"thresholds": {"latency_warn_ms": 150}`):

| Indicator | Warning above | Warning clears below | Critical above | Critical clears below |
|---|---|---|---|---|
| Latency | 100 ms | 80 ms | 300 ms | 250 ms |
| Packet loss (over the last 10 polls) | 2% | 1% | 10% | 8% |
| TCP connect time | 500 ms | | port closed | |
| HTTP response time | 1 s | | 4xx/5xx or no answer | |

A device with no reply to ping for 3 polls in a row is **Critical**.

---

## 6. Running netmon

`tools/start.py` is the easiest way (section 4). The underlying commands, run from the `netmon` folder, are:

| Task | Command |
|---|---|
| Start monitoring | `py -m netmon run --config config.json` |
| Start the dashboard | `py -m netmon web --config config.json` |
| Show current status in the terminal | `py -m netmon status --config config.json` |
| Add a dashboard user / change a password | `py -m netmon add-user --config config.json NAME` |
| Send a test e-mail | `py -m netmon test-email --config config.json` |
| Export alerts to CSV | `py -m netmon export-alerts --config config.json --out alerts.csv` |

The monitor and the dashboard are separate programs. The dashboard only reads the database, so you can stop or
restart it at any time without interrupting monitoring.

To let other computers open the dashboard, start it with `--host 0.0.0.0` and browse to
`http://<this computer's IP>:8080/`. The dashboard uses plain HTTP, so only do this on a trusted network.

---

## 7. Using the dashboard

| Page | What it shows | Typical use |
|---|---|---|
| **Overview** | Every device as a tree under its parent, with status, latency, loss and details; counts by status; open incidents; recent alerts. Refreshes automatically. | Keep it open to watch the network. A red banner appears if the monitor has stopped. |
| **Device** (click a device) | Latency, packet-loss and downtime graphs for 1 hour to 30 days; availability; the device's incidents, alerts and checks. | Investigate one device or find when a problem started. |
| **Incidents** | Every fault, flapping period and unreachable period, with start, end, duration and cause. Search (press `/`) and Filters. | Review what went wrong and for how long. |
| **Alerts** | Every alert that was sent. Search, Filters, **Export CSV**. | See exactly what the administrator was told. |
| **Reports** | Availability, average/maximum latency, average loss, incidents and downtime per device, for the last 6 hours to 30 days. **Export CSV**. | Weekly or monthly availability reporting. |

Times are shown in your computer's local time zone; hover over a time to see it in UTC.

### Device statuses

| Status | Meaning |
|---|---|
| **OK** | All checks are within thresholds |
| **WARNING** | Something is degraded (latency, loss, slow service, SNMP not answering) but the device works |
| **CRITICAL** | The device doesn't answer, a required port is closed, or a web page fails |
| **FLAPPING** | The device keeps changing state; it is reported once instead of on every change |
| **UNREACHABLE** | The device can't be checked because its parent has failed. It gets no alerts of its own |
| **NO DATA** | The monitor hasn't polled the device yet |

---

## 8. Alerts

### 8.1 When alerts are sent

| Alert | Sent when |
|---|---|
| `CRITICAL`, `WARNING` | A device's confirmed state becomes worse |
| `RECOVERED` | A device returns to OK |
| `FLAP_START`, `FLAP_STOP` | A device starts or stops flapping (no up/down alerts in between) |
| `REBOOT` | A router's SNMP uptime goes backwards |

A partial improvement (Critical to Warning) is recorded but not alerted. When a parent device fails, its alert
lists the devices that became unreachable behind it.

### 8.2 E-mail alerts

Add an `email` block to `settings` in your config file:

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

The password is **not** kept in the file. Set it in the PowerShell window before starting netmon:

```bash
$env:NETMON_SMTP_PASSWORD = "your-app-password"
```

Then check the settings with `py -m netmon test-email --config config.json`.

- **Gmail:** turn on 2-step verification, then create an *app password* (Google Account → Security →
  App passwords). Your normal Gmail password won't work.
- **University or company mail:** ask for the SMTP server name and port. Use `"security": "ssl"` for port 465.
- netmon sends **one e-mail per polling cycle** with every alert from that cycle. To e-mail only some alert
  types, add e.g. `"events": ["CRITICAL", "RECOVERED", "FLAP_START"]`.
- If the mail server can't be reached, netmon retries once, prints an error, and carries on monitoring.

---

## 9. Maintenance

| Task | How |
|---|---|
| Back up history | Stop the monitor and copy the `.db` file named in `db_path` |
| Start with an empty history | Stop the monitor and delete the `.db` file (and any `-wal`/`-shm` files next to it) |
| Change how long history is kept | Set `retention_days` |
| Add or remove devices | Edit the config file and restart the monitor |
| Reset a forgotten password | `py -m netmon add-user --config config.json NAME` with the existing name |

**OneDrive:** if your project folder is inside OneDrive and you see "database is locked" errors, put the
database outside OneDrive, e.g. `"db_path": "C:/netmon-data/netmon.db"` (create the folder first).

---

## 10. Running the comparison test

The project's evaluation compares alert noise with noise reduction ON and OFF in the GNS3 lab. With the lab
running and all devices healthy (`py gns3-testbed/verify_lab.py` shows 7/7), and the boundary delay calibrated
once (see `gns3-testbed/README.md` section 9):

```bash
py tools/comparison_test.py --mode on --run 1 --delay-ms 50
```
```bash
py tools/comparison_test.py --mode off --run 1 --delay-ms 50
```

Each run takes about 31 minutes, runs by itself, and saves everything in `results/run<N>_<mode>/`. Do three
ON/OFF pairs, alternating which goes first, then:

```bash
py tools/summarise_results.py
```

This writes `results/summary.md`, the results table for the report, and `results/summary.csv`.

---

## 11. Troubleshooting

| Problem | Cause and fix |
|---|---|
| `config error: … No such file or directory` | The config path is wrong. Paths are relative to the `netmon` folder, or use `local-test` / `lab` with `tools/start.py` |
| `config error: unknown setting …` / `unknown field …` | A spelling mistake in the config file; the message names it |
| A device is CRITICAL but works | It may not answer ping (many firewalls block it). Check with `ping <ip>`. If ping is blocked, set `"ping": false` and use `tcp` checks instead |
| Every device behind a router is UNREACHABLE | Expected when that router is down: fix the router |
| Dashboard shows "No recent measurements" | The monitor isn't running. Start it, or use `tools/start.py` |
| Dashboard won't start: address in use | Another program uses port 8080. Use `--port 8081` |
| Login page says to create a user | Run `py -m netmon add-user --config config.json admin` |
| `test-email` fails | Check `smtp_host`, `smtp_port`, `security`, `username` and the `NETMON_SMTP_PASSWORD` variable; for Gmail, use an app password |
| "database is locked" | See OneDrive in section 9 |
| Latency and loss are always blank | The system `ping` output wasn't understood. Copy the output of `ping -n 2 8.8.8.8` and report it |
