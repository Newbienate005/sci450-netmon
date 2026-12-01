"""
Database layer (Figure 1): SQLite storage for devices, measurements, alerts
and incidents. SQLite needs no server and ships with Python.
"""
import csv
import json
import secrets
import sqlite3
from datetime import datetime, timezone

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
CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts);
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_ts    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=10)
        self.conn.row_factory = sqlite3.Row
        # WAL lets the dashboard read while the monitor writes.
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=10000")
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

    # ------------------------------------------------------------------ maintenance
    def prune_measurements(self, cutoff_ts):
        with self.conn:
            return self.conn.execute("DELETE FROM measurements WHERE ts < ?", (cutoff_ts,)).rowcount

    def secret_key(self):
        """A random key for signing dashboard sessions, created on first use."""
        row = self.conn.execute("SELECT value FROM meta WHERE key='secret_key'").fetchone()
        if row:
            return row["value"]
        key = secrets.token_hex(32)
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('secret_key', ?)", (key,))
        return self.conn.execute("SELECT value FROM meta WHERE key='secret_key'").fetchone()["value"]

    # ------------------------------------------------------------------------ users
    def set_user(self, username, password_hash):
        """Create a user, or change the password of an existing one."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.conn:
            self.conn.execute(
                "INSERT INTO users(username, password_hash, created_ts) VALUES (?,?,?) "
                "ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash",
                (username, password_hash, now))

    def get_user(self, username):
        return self.conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()

    def user_count(self):
        return self.conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    # -------------------------------------------------------------- dashboard reads
    def devices(self):
        return self.conn.execute("SELECT * FROM devices").fetchall()

    def series(self, device, since_ts, bucket_s):
        """Measurements for one device averaged into time buckets, for graphs."""
        return self.conn.execute(
            """SELECT CAST(strftime('%s', substr(ts, 1, 19)) AS INTEGER) / :b * :b AS t,
                      AVG(rtt_ms) AS rtt_ms,
                      AVG(window_loss_pct) AS loss_pct,
                      SUM(CASE WHEN ping_sent > 0 AND ping_received = 0 THEN 1 ELSE 0 END) AS failed,
                      SUM(CASE WHEN status IN ('CRITICAL', 'UNREACHABLE') THEN 1 ELSE 0 END) AS down,
                      COUNT(*) AS polls
               FROM measurements WHERE device = :d AND ts >= :since
               GROUP BY t ORDER BY t""",
            {"b": bucket_s, "d": device, "since": since_ts}).fetchall()

    def _filtered(self, table, where, args, q, q_cols, order, limit, offset, count):
        if q:
            where += " AND (" + " OR ".join(f"{c} LIKE ?" for c in q_cols) + ")"
            args += [f"%{q}%"] * len(q_cols)
        if count:
            return self.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", args).fetchone()[0]
        return self.conn.execute(f"SELECT * FROM {table} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
                                 args + [limit, offset]).fetchall()

    def alerts(self, device=None, event=None, since_ts=None, q=None, limit=200, offset=0, count=False):
        """Alerts sent to the administrator, newest first."""
        where, args = "notified=1", []
        for col, val in (("device", device), ("event", event)):
            if val:
                where += f" AND {col}=?"
                args.append(val)
        if since_ts:
            where += " AND ts >= ?"
            args.append(since_ts)
        return self._filtered("alerts", where, args, q, ["device", "event", "details"],
                              "id DESC", limit, offset, count)

    def incidents(self, device=None, open_only=False, since_ts=None, kind=None, q=None,
                  limit=200, offset=0, count=False):
        """Incident log, newest first."""
        where, args = "1=1", []
        if device:
            where += " AND device=?"
            args.append(device)
        if kind:
            where += " AND kind=?"
            args.append(kind)
        if open_only:
            where += " AND end_ts IS NULL"
        if since_ts:
            where += " AND (end_ts IS NULL OR end_ts >= ?)"
            args.append(since_ts)
        return self._filtered("incidents", where, args, q, ["device", "kind", "details", "root_device"],
                              "start_ts DESC, id DESC", limit, offset, count)

    def report(self, since_ts, now_ts):
        """Per-device availability report for the period [since_ts, now_ts]."""
        stats = {r["device"]: r for r in self.conn.execute(
            """SELECT device,
                      COUNT(*) AS polls,
                      SUM(CASE WHEN ping_sent > 0 THEN 1 ELSE 0 END) AS pinged,
                      SUM(CASE WHEN ping_sent > 0 AND ping_received > 0 THEN 1 ELSE 0 END) AS answered,
                      SUM(CASE WHEN status IN ('CRITICAL', 'UNREACHABLE') THEN 1 ELSE 0 END) AS down,
                      AVG(rtt_ms) AS avg_rtt, MAX(rtt_ms) AS max_rtt,
                      AVG(window_loss_pct) AS avg_loss
               FROM measurements WHERE ts >= ? AND ts <= ? GROUP BY device""",
            (since_ts, now_ts))}
        start = datetime.fromisoformat(since_ts)
        end = datetime.fromisoformat(now_ts)
        out = []
        for d in self.devices():
            s = stats.get(d["name"])
            downtime = 0.0
            n_incidents = 0
            for inc in self.incidents(device=d["name"], since_ts=since_ts, limit=10000):
                if inc["start_ts"] > now_ts:
                    continue
                if inc["kind"] in ("FAULT", "FLAPPING") and inc["start_ts"] >= since_ts:
                    n_incidents += 1
                if inc["kind"] == "FAULT" and inc["severity"] == "CRITICAL":
                    a = max(datetime.fromisoformat(inc["start_ts"]), start)
                    b = min(datetime.fromisoformat(inc["end_ts"]) if inc["end_ts"] else end, end)
                    downtime += max(0.0, (b - a).total_seconds())
            if s and s["pinged"]:
                availability = 100.0 * s["answered"] / s["pinged"]
            elif s and s["polls"]:
                availability = 100.0 * (s["polls"] - s["down"]) / s["polls"]
            else:
                availability = None
            out.append({
                "device": d["name"], "ip": d["ip"], "type": d["type"], "parent": d["parent"],
                "polls": s["polls"] if s else 0,
                "availability_pct": availability,
                "avg_rtt_ms": s["avg_rtt"] if s else None,
                "max_rtt_ms": s["max_rtt"] if s else None,
                "avg_loss_pct": s["avg_loss"] if s else None,
                "incidents": n_incidents,
                "downtime_s": downtime,
            })
        return out
