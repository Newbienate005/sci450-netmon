"""Tests for probe parsing, configuration validation and the database layer."""
import csv
import os
import tempfile
import unittest
from datetime import datetime, timezone

from netmon.config import ConfigError, parse_config
from netmon.monitor import Monitor
from netmon.probes import PollResult, _ber_oid, parse_ping


class TestPingParsing(unittest.TestCase):
    def test_windows_english_counts_unreachable_as_lost(self):
        out = ("Reply from 10.0.0.1: bytes=32 time=3ms TTL=64\n"
               "Reply from 10.0.0.1: bytes=32 time<1ms TTL=64\n"
               "Request timed out.\n"
               "Reply from 10.0.0.9: Destination host unreachable.\n")
        self.assertEqual(parse_ping(out, 4), (2, 2.0))

    def test_windows_german(self):
        out = "Antwort von 10.0.0.1: Bytes=32 Zeit=2ms TTL=64\nAntwort von 10.0.0.1: Bytes=32 Zeit=4ms TTL=64"
        self.assertEqual(parse_ping(out, 2), (2, 3.0))

    def test_linux_ignores_duplicates_and_summary(self):
        out = ("64 bytes from 10.0.0.1: icmp_seq=1 ttl=64 time=1.0 ms\n"
               "64 bytes from 10.0.0.1: icmp_seq=1 ttl=64 time=9.0 ms (DUP!)\n"
               "rtt min/avg/max/mdev = 1.0/1.0/1.0/0.0 ms")
        self.assertEqual(parse_ping(out, 3), (1, 1.0))

    def test_comma_decimal(self):
        self.assertEqual(parse_ping("64 bytes: ttl=64 time=0,5 ms", 1), (1, 0.5))

    def test_no_replies(self):
        self.assertEqual(parse_ping("Request timed out.\nRequest timed out.", 2), (0, None))


class TestSnmpEncoding(unittest.TestCase):
    def test_oid_encoding(self):
        self.assertEqual(_ber_oid("1.3.6.1.2.1.1.3.0").hex(), "06082b06010201010300")
        self.assertEqual(_ber_oid("1.3.6.1.4.1.311").hex(), "06072b060104018237")


class TestConfig(unittest.TestCase):
    def test_parents_first_order(self):
        _, devs = parse_config({"devices": [
            {"name": "c", "ip": "3", "parent": "b"}, {"name": "b", "ip": "2", "parent": "a"},
            {"name": "a", "ip": "1"}]})
        self.assertEqual([d.name for d in devs], ["a", "b", "c"])

    def test_errors(self):
        bad = [
            {"devices": []},
            {"devices": [{"name": "a"}]},
            {"devices": [{"name": "a", "ip": "1"}, {"name": "a", "ip": "2"}]},
            {"devices": [{"name": "a", "ip": "1", "parent": "zz"}]},
            {"devices": [{"name": "a", "ip": "1", "parent": "b"}, {"name": "b", "ip": "2", "parent": "a"}]},
            {"devices": [{"name": "a", "ip": "1", "colour": "red"}]},
            {"settings": {"poll_intervl_s": 5}, "devices": [{"name": "a", "ip": "1"}]},
        ]
        for raw in bad:
            with self.assertRaises(ConfigError, msg=str(raw)):
                parse_config(raw)

    def test_load_config_accepts_byte_order_mark(self):
        import json
        from netmon.config import load_config
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bom.json")
            with open(path, "w", encoding="utf-8-sig") as f:      # writes a BOM, like Notepad
                json.dump({"devices": [{"name": "a", "ip": "1"}]}, f)
            _, devs = load_config(path)
            self.assertEqual(devs[0].name, "a")

    def test_noise_reduction_off(self):
        s, _ = parse_config({"settings": {"noise_reduction": False}, "devices": [{"name": "a", "ip": "1"}]})
        e = s.effective()
        self.assertEqual((e.confirm_polls, e.band_hysteresis, e.flap_detection, e.dependency_suppression),
                         (1, False, False, True))

    def test_partial_threshold_override_keeps_defaults(self):
        s, _ = parse_config({"settings": {"thresholds": {"latency_warn_ms": 150}},
                             "devices": [{"name": "a", "ip": "1"}]})
        self.assertEqual((s.th["latency_warn_ms"], s.th["latency_crit_ms"]), (150, 300))


class TestMonitorAndDatabase(unittest.TestCase):
    """Runs the real Monitor (threads, SQLite) with a fake prober."""

    def test_incidents_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings, devices = parse_config({
                "settings": {"db_path": os.path.join(tmp, "t.db")},
                "devices": [{"name": "R1", "ip": "1"}, {"name": "pc", "ip": "2", "parent": "R1"}]})
            state = {"down": False}

            def prober(d, s):
                if state["down"]:
                    return PollResult(d.name, ping_sent=10, ping_received=0)
                return PollResult(d.name, ping_sent=10, ping_received=10, rtt_ms=3.0)

            m = Monitor(settings, devices, prober=prober, alert_channels=[])
            t = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
            for i in range(12):
                state["down"] = 2 <= i < 7
                m.run_cycle(t.replace(second=0, minute=i))

            inc = [dict(r) for r in m.db.conn.execute("SELECT * FROM incidents ORDER BY id")]
            kinds = [(r["device"], r["kind"], r["root_device"], r["end_ts"] is not None) for r in inc]
            self.assertEqual(kinds, [("R1", "FAULT", None, True), ("pc", "UNREACHABLE", "R1", True)])
            self.assertEqual(len(m.db.latest_status()), 2)

            out = os.path.join(tmp, "alerts.csv")
            self.assertEqual(m.db.export_alerts_csv(out), 2)
            with open(out) as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([(r["device"], r["event"]) for r in rows], [("R1", "CRITICAL"), ("R1", "RECOVERED")])
            self.assertEqual(list(rows[0])[:3], ["timestamp_utc", "device", "event"])
            m.db.close()


if __name__ == "__main__":
    unittest.main()
