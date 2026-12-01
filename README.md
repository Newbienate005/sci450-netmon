# SCI 450: Network Health Monitoring and Automated Fault Reporting System

| Folder | Contents |
|---|---|
| [`netmon/`](netmon/) | The monitoring system: probes, polling, SQLite storage, health analysis, alerts. Start with [`netmon/README.md`](netmon/README.md). |
| [`gns3-testbed/`](gns3-testbed/) | The GNS3 test lab: setup guide, router configs, fault-injection and scoring scripts. Start with [`gns3-testbed/README.md`](gns3-testbed/README.md). |
| [`docs/`](docs/) | The project proposal. |

## Quick start

```bash
cd netmon
python -m unittest discover -s tests
python -m netmon run --config config.example.json
```

On Windows, use `py` in place of `python` if `python` is not found. No third-party packages are needed.

## Status

- [x] Proposal, related work, GNS3 testbed design
- [x] Iteration 1: monitoring core (probes, scheduler, storage, analysis, incidents)
- [ ] Iteration 2: e-mail alerts and Flask dashboard
- [ ] Lab testing and the ON/OFF comparison test
- [ ] Final report
