"""
Database layer (Figure 1): SQLite storage for devices, measurements, alerts
and incidents. SQLite needs no server and ships with Python.
"""
import csv
import json
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    name    TEXT PRIMARY KEY,
    ip      TEXT NOT NULL,
    type    TEXT,
    parent  TEXT
);
CREATE TABLE IF NOT EXISTS measurements (
    id              INTEGER PRIMARY KEY,
    ts              TEXT NOT NULL,
    device          TEXT NOT NULL,
    ping_sent       INTEGER,
    ping_received   INTEGER,
    rtt_ms          REAL,
    window_loss_pct REAL,
    checks          TEXT,      -- JSON: tcp, http and snmp results
    confirmed       TEXT,      -- OK / WARNING / CRITICAL
    status          TEXT,      -- as above, or FLAPPING / UNREACHABLE
    details         TEXT
);
CREATE INDEX IF NOT EXISTS idx_meas_device_ts ON measurements(device, ts);
CREATE TABLE IF NOT EXISTS alerts (
    id        INTEGER PRIMARY KEY,
    ts        TEXT NOT NULL,
    device    TEXT NOT NULL,
    event     TEXT NOT NULL,
    details   TEXT,
    notified  INTEGER NOT NULL   -- 1 = sent to the administrator, 0 = recorded only
);
CREATE TABLE IF NOT EXISTS incidents (
    id          INTEGER PRIMARY KEY,
    device      TEXT NOT NULL,
    kind        TEXT NOT NULL,   -- FAULT, FLAPPING or UNREACHABLE
    severity    TEXT,
    start_ts    TEXT NOT NULL,
    end_ts      TEXT,            -- NULL while open
    details     TEXT,
    root_device TEXT             -- for UNREACHABLE: the failed upstream device
);
"""


class Database:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self):
        self.conn.close()

    def sync_devices(self, devices):
        with self.conn:
            self.conn.execute("DELETE FROM devices")
            self.conn.executemany(
                "INSERT INTO devices(name, ip, type, parent) VALUES (?,?,?,?)",
                [(d.name, d.ip, d.type, d.parent) for d in devices])

    def save_measurements(self, ts, results, states):
        rows = []
        for name, r in results.items():
            st = states[name]
            checks = {"tcp": r.tcp, "http": {u: list(v) for u, v in r.http.items()},
                      "snmp_uptime": r.snmp_uptime}
            rows.append((ts, name, r.ping_sent, r.ping_received, r.rtt_ms, st.window_loss_pct,
                         json.dumps(checks), ["OK", "WARNING", "CRITICAL"][st.confirmed],
                         st.status, st.details))
        with self.conn:
            self.conn.executemany(
                "INSERT INTO measurements(ts, device, ping_sent, ping_received, rtt_ms, window_loss_pct,"
                " checks, confirmed, status, details) VALUES (?,?,?,?,?,?,?,?,?,?)", rows)

    # ----------------------------------------------------------- alerts + incidents
    def _open_incident(self, device, kind):
        return self.conn.execute(
            "SELECT * FROM incidents WHERE device=? AND kind=? AND end_ts IS NULL "
            "ORDER BY id DESC LIMIT 1", (device, kind)).fetchone()

    def _close(self, device, kind, ts):
        self.conn.execute("UPDATE incidents SET end_ts=? WHERE device=? AND kind=? AND end_ts IS NULL",
                          (ts, device, kind))

    def record_events(self, events):
        with self.conn:
            for e in events:
                self.conn.execute(
                    "INSERT INTO alerts(ts, device, event, details, notified) VALUES (?,?,?,?,?)",
                    (e.ts, e.device, e.event, e.details, int(e.notify)))
                if e.event in ("WARNING", "CRITICAL"):
                    inc = self._open_incident(e.device, "FAULT")
                    if inc is None:
                        self.conn.execute(
                            "INSERT INTO incidents(device, kind, severity, start_ts, details) "
                            "VALUES (?,?,?,?,?)", (e.device, "FAULT", e.event, e.ts, e.details))
                    elif e.event == "CRITICAL":
                        self.conn.execute("UPDATE incidents SET severity='CRITICAL' WHERE id=?", (inc["id"],))
                elif e.event == "RECOVERED":
                    self._close(e.device, "FAULT", e.ts)
                elif e.event == "FLAP_START":
                    self.conn.execute(
                        "INSERT INTO incidents(device, kind, severity, start_ts, details) VALUES (?,?,?,?,?)",
                        (e.device, "FLAPPING", "WARNING", e.ts, e.details))
                elif e.event == "FLAP_STOP":
                    self._close(e.device, "FLAPPING", e.ts)
                    if e.details.startswith("stable again, now OK"):
                        self._close(e.device, "FAULT", e.ts)
                elif e.event == "UNREACHABLE":
                    self.conn.execute(
                        "INSERT INTO incidents(device, kind, severity, start_ts, details, root_device) "
                        "VALUES (?,?,?,?,?,?)", (e.device, "UNREACHABLE", None, e.ts, e.details, e.root))
                elif e.event == "REACHABLE":
                    self._close(e.device, "UNREACHABLE", e.ts)

    # ---------------------------------------------------------------------- queries
    def latest_status(self):
        return self.conn.execute(
            "SELECT m.* FROM measurements m JOIN (SELECT device, MAX(id) AS id FROM measurements "
            "GROUP BY device) last ON m.id = last.id ORDER BY m.device").fetchall()

    def open_incidents(self):
        return self.conn.execute(
            "SELECT * FROM incidents WHERE end_ts IS NULL ORDER BY start_ts").fetchall()

    def export_alerts_csv(self, path, since=None):
        """Write notified alerts in the format compare_runs.py expects."""
        q = "SELECT ts, device, event, details FROM alerts WHERE notified=1"
        args = ()
        if since:
            q += " AND ts >= ?"
            args = (since,)
        rows = self.conn.execute(q + " ORDER BY id", args).fetchall()
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["timestamp_utc", "device", "event", "details"])
            w.writerows([tuple(r) for r in rows])
        return len(rows)
