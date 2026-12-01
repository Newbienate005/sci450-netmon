# SCI 450: Network Health Monitoring and Automated Fault Reporting System

A lightweight system that monitors network devices and services, detects faults with hysteresis, flap detection
and root-cause (dependency-aware) alerting, stores history in SQLite, and reports through a web dashboard and
e-mail.

## Getting started (Windows)

```bash
git clone https://github.com/Newbienate005/sci450-netmon.git
cd sci450-netmon
py tools/setup_laptop.py
py tools/start.py local-test
```

The setup script installs Flask, runs the tests and creates your dashboard login. `start.py` launches the monitor
and the dashboard and opens http://localhost:8080/. Full instructions: **[docs/user-manual.md](docs/user-manual.md)**.

## What's in the repository

| Folder | Contents |
|---|---|
| [`netmon/`](netmon/) | The system: probes, polling, analysis, SQLite storage, e-mail alerts, Flask dashboard, 50 tests. Developer notes in [`netmon/README.md`](netmon/README.md) |
| [`netmon/configs/`](netmon/configs/) | Extra configurations: `local-test.json` for your own network. The GNS3 lab config is `netmon/config.example.json` |
| [`tools/`](tools/) | One-command scripts: `setup_laptop.py`, `start.py`, `comparison_test.py`, `summarise_results.py` |
| [`gns3-testbed/`](gns3-testbed/) | The GNS3 test lab: setup guide, router configs, fault injection and scoring. See [`gns3-testbed/README.md`](gns3-testbed/README.md) |
| [`docs/`](docs/) | Project proposal and user manual |
| `results/` | Created by `comparison_test.py`: one folder per test run, plus `summary.md` for the report |

## Status

- [x] Proposal, related work, GNS3 testbed design
- [x] Iteration 1: monitoring core (probes, scheduler, storage, analysis, incidents)
- [x] Iteration 2: e-mail alerts and Flask dashboard
- [x] User manual, setup and test-automation scripts
- [ ] Build the GNS3 lab and run the ON/OFF comparison test (3 pairs)
- [ ] Final report and presentation
