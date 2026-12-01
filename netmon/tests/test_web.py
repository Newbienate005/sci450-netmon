"""Dashboard tests with Flask's test client, on data produced by the real monitor."""
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

try:
    import flask  # noqa: F401
    HAVE_FLASK = True
except ImportError:
    HAVE_FLASK = False

from netmon.config import parse_config
from netmon.db import Database
from netmon.monitor import Monitor
from netmon.probes import PollResult

LAB = {"devices": [
    {"name": "R1", "ip": "10.0.0.1"},
    {"name": "R2", "ip": "10.0.1.1", "parent": "R1"},
    {"name": "srv-web", "ip": "10.0.2.10", "parent": "R2", "tcp": [80]},
]}


@unittest.skipUnless(HAVE_FLASK, "Flask not installed")
class TestDashboard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from werkzeug.security import generate_password_hash
        from netmon.web import create_app
        cls.tmp = tempfile.TemporaryDirectory()
        db_path = os.path.join(cls.tmp.name, "web.db")
        cls.settings, cls.devices = parse_config({"settings": {"db_path": db_path, "users_db_path":
                                                               os.path.join(cls.tmp.name, "users.db")}, **LAB})

        # 30 polls ending now; R2 (and everything behind it) down for polls 10-17.
        state = {"i": 0}

        def prober(d, s):
            down = 10 <= state["i"] < 18 and d.name in ("R2", "srv-web")
            r = PollResult(d.name, ping_sent=10, ping_received=0 if down else 10,
                           rtt_ms=None if down else 4.0 + state["i"] % 3)
            for p in d.tcp:
                r.tcp[p] = None if down else 1.5
            return r

        m = Monitor(cls.settings, cls.devices, prober=prober, alert_channels=[])
        start = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=300)
        for i in range(30):
            state["i"] = i
            m.run_cycle(start + timedelta(seconds=10 * i))
        m.db.close()
        users = Database(cls.settings.users_db_path)
        users.set_user("admin", generate_password_hash("correct horse"))
        users.close()
        cls.app = create_app(cls.settings, cls.devices)
        cls.app.testing = True

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def login(self, client, password="correct horse"):
        html = client.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf" value="([0-9a-f]+)"', html).group(1)
        return client.post("/login", data={"username": "admin", "password": password, "csrf": token})

    def client(self):
        c = self.app.test_client()
        self.assertEqual(self.login(c).status_code, 302)
        return c

    def test_pages_require_login(self):
        c = self.app.test_client()
        for path in ["/", "/incidents", "/alerts", "/reports", "/device/R2", "/reports.csv"]:
            r = c.get(path)
            self.assertEqual(r.status_code, 302, path)
            self.assertIn("/login", r.headers["Location"])
        self.assertEqual(c.get("/api/status").status_code, 401)

    def test_wrong_password_and_missing_csrf(self):
        c = self.app.test_client()
        r = self.login(c, password="wrong")
        self.assertEqual(r.status_code, 200)
        self.assertIn("don&#39;t match", r.get_data(as_text=True))
        self.assertEqual(c.post("/login", data={"username": "admin", "password": "correct horse"}).status_code, 400)

    def test_overview_and_status_api(self):
        c = self.client()
        html = c.get("/").get_data(as_text=True)
        self.assertIn("Network overview", html)
        self.assertIn('data-device="srv-web"', html)
        data = c.get("/api/status").get_json()
        self.assertEqual([d["name"] for d in data["devices"]], ["R1", "R2", "srv-web"])
        self.assertEqual([d["depth"] for d in data["devices"]], [0, 1, 2])
        self.assertTrue(all(d["status"] == "OK" for d in data["devices"]))
        self.assertTrue(data["monitor_running"])
        self.assertEqual(data["open_incidents"], 0)

    def test_incidents_list_filters_and_search(self):
        c = self.client()
        html = c.get("/incidents").get_data(as_text=True)
        self.assertIn("Unreachable because R2 failed", html)
        self.assertIn("1–2 of 2 incidents", html)
        html = c.get("/incidents?kind=FAULT").get_data(as_text=True)
        self.assertIn("1–1 of 1 incidents", html)
        self.assertIn("Type: FAULT", html)                     # filter chip
        html = c.get("/incidents?q=nomatch").get_data(as_text=True)
        self.assertIn("No incidents match", html)

    def test_alerts_list_and_csv(self):
        c = self.client()
        html = c.get("/alerts").get_data(as_text=True)
        self.assertIn("1–2 of 2 alerts", html)
        csv_text = c.get("/alerts.csv?event=CRITICAL").get_data(as_text=True)
        lines = csv_text.strip().splitlines()
        self.assertEqual(lines[0], "timestamp_utc,device,event,details")
        self.assertEqual(len(lines), 2)
        self.assertIn(",R2,CRITICAL,", lines[1])

    def test_device_page_series_and_tabs(self):
        c = self.client()
        html = c.get("/device/R2").get_data(as_text=True)
        self.assertIn("Availability 73.33% · 1 incident · downtime", html)   # 8 of 30 polls down
        self.assertIn("behind <a", html)
        series = c.get("/api/device/R2/series?range=1h").get_json()
        self.assertEqual(series["bucket_s"], 10)
        self.assertEqual(sum(1 for p in series["points"] if p["rtt_ms"] is None), 8)
        for tab in ("incidents", "alerts", "checks"):
            self.assertEqual(c.get(f"/device/R2?tab={tab}").status_code, 200)
        self.assertEqual(c.get("/device/nope").status_code, 404)

    def test_report_numbers(self):
        c = self.client()
        rows = {}
        csv_text = c.get("/reports.csv?range=24h").get_data(as_text=True).strip().splitlines()
        header = csv_text[0].split(",")
        for line in csv_text[1:]:
            rec = dict(zip(header, line.split(",")))
            rows[rec["device"]] = rec
        self.assertEqual(rows["R1"]["availability_pct"], "100.00")
        self.assertEqual(rows["R2"]["availability_pct"], f"{100 * 22 / 30:.2f}")   # 8 of 30 polls failed
        self.assertEqual(rows["R2"]["incidents"], "1")
        self.assertGreater(int(rows["R2"]["downtime_s"]), 0)
        self.assertEqual(rows["srv-web"]["downtime_s"], "0")       # unreachable, not its own fault
        self.assertIn("Availability report", c.get("/reports?range=7d").get_data(as_text=True))

    def test_logout(self):
        c = self.client()
        html = c.get("/").get_data(as_text=True)
        token = re.search(r'name="csrf" value="([0-9a-f]+)"', html).group(1)
        self.assertEqual(c.post("/logout", data={"csrf": token}).status_code, 302)
        self.assertEqual(c.get("/").status_code, 302)


class TestNoUsers(unittest.TestCase):
    @unittest.skipUnless(HAVE_FLASK, "Flask not installed")
    def test_setup_page_when_no_users(self):
        from netmon.web import create_app
        with tempfile.TemporaryDirectory() as tmp:
            settings, devices = parse_config({"settings": {"db_path": os.path.join(tmp, "x.db"),
                                                           "users_db_path": os.path.join(tmp, "u.db")}, **LAB})
            Database(settings.db_path).close()
            r = create_app(settings, devices).test_client().get("/login")
            self.assertEqual(r.status_code, 503)
            self.assertIn("add-user", r.get_data(as_text=True))


class TestPrune(unittest.TestCase):
    def test_prune(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(os.path.join(tmp, "p.db"))
            db.conn.execute("INSERT INTO measurements(ts, device) VALUES ('2020-01-01T00:00:00+00:00', 'a')")
            db.conn.execute("INSERT INTO measurements(ts, device) VALUES ('2030-01-01T00:00:00+00:00', 'a')")
            self.assertEqual(db.prune_measurements("2026-01-01T00:00:00+00:00"), 1)
            db.close()


if __name__ == "__main__":
    unittest.main()
