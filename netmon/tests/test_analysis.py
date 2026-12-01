"""
Scenario tests for the health analysis engine.

Each test feeds the analyzer a sequence of simulated polls for the GNS3 lab
topology and checks which alerts it sends, with noise reduction ON and OFF.
The scenarios mirror fault_driver.py in the testbed kit.

Run with:  python -m unittest discover -s tests -v
"""
import unittest
from datetime import datetime, timedelta, timezone

from netmon.analysis import CRITICAL, OK, WARNING, Analyzer
from netmon.config import parse_config
from netmon.probes import PollResult

LAB = {
    "devices": [
        {"name": "R1", "ip": "10.10.99.2", "snmp": True},
        {"name": "R2", "ip": "10.10.12.2", "parent": "R1"},
        {"name": "R3", "ip": "10.10.13.2", "parent": "R1"},
        {"name": "srv-web", "ip": "10.10.20.10", "parent": "R2", "tcp": [80]},
        {"name": "srv-db", "ip": "10.10.20.11", "parent": "R2", "tcp": [5432]},
        {"name": "srv-app", "ip": "10.10.20.12", "parent": "R2", "http": ["http://app/"]},
        {"name": "pc1", "ip": "10.10.30.20", "parent": "R3"},
    ]
}
BEHIND = {"R2": ["R2", "srv-web", "srv-db", "srv-app"], "R3": ["R3", "pc1"]}


def healthy(device, rtt=5.0):
    r = PollResult(device=device.name, ping_sent=10, ping_received=10, rtt_ms=rtt)
    for p in device.tcp:
        r.tcp[p] = 2.0
    for u in device.http:
        r.http[u] = (200, 20.0)
    if device.snmp:
        r.snmp_checked, r.snmp_uptime = True, 100000
    return r


def down(device):
    r = PollResult(device=device.name, ping_sent=10, ping_received=0)
    for p in device.tcp:
        r.tcp[p] = None
    for u in device.http:
        r.http[u] = (None, 2000.0)
    return r


class Sim:
    """Drives an Analyzer through simulated 10-second polling cycles."""

    def __init__(self, noise_reduction=True, **settings):
        raw = {"settings": {"noise_reduction": noise_reduction, **settings}, **LAB}
        self.settings, self.devices = parse_config(raw)
        self.an = Analyzer(self.devices, self.settings)
        self.t = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
        self.alerts = []

    def poll(self, n=1, change=None):
        """Run n cycles. change(device, healthy_result) may return a modified result."""
        for _ in range(n):
            results = {}
            for d in self.devices:
                r = healthy(d)
                if change:
                    r = change(d, r) or r
                results[d.name] = r
            for e in self.an.process_cycle(results, self.t):
                if e.notify:
                    self.alerts.append(e)
            self.t += timedelta(seconds=10)

    def link_down(self, side, n=1):
        self.poll(n, lambda d, r: down(d) if d.name in BEHIND[side] else None)

    def names(self):
        return [(a.device, a.event) for a in self.alerts]


# ------------------------------------------------------------------ the four scenarios
class TestComparisonScenarios(unittest.TestCase):
    """The scenarios of the ON/OFF comparison test (README section 9)."""

    def blip(self, nr):
        s = Sim(nr)
        s.poll(5)
        for n in (1, 2, 1):         # 3 isolated 12 s outages (1 or 2 failed polls), 220 s apart
            s.link_down("R3", n)
            s.poll(22)
        return s

    def test_blip_on_sends_nothing(self):
        self.assertEqual(self.blip(True).names(), [])

    def test_blip_off_alerts_every_blip_but_only_for_root(self):
        names = self.blip(False).names()
        self.assertEqual(names, [("R3", "CRITICAL"), ("R3", "RECOVERED")] * 3)

    def test_blips_close_together_count_as_flapping(self):
        # Two outages within the 21-poll flap window = 4 state changes = 20%: flapping.
        # This is intended, and is why the blip scenario spaces blips 220 s apart.
        s = Sim(True)
        s.poll(5)
        for _ in range(2):
            s.link_down("R3", 1)
            s.poll(12)
        self.assertEqual(s.names()[0], ("R3", "FLAP_START"))

    def outage(self, nr):
        s = Sim(nr)
        s.poll(5)
        s.link_down("R2", 6)        # 60 s outage
        s.poll(10)
        return s

    def test_outage_on_one_root_cause_alert(self):
        s = self.outage(True)
        self.assertEqual(s.names(), [("R2", "CRITICAL"), ("R2", "RECOVERED")])
        self.assertIn("unreachable behind it: srv-web, srv-db, srv-app", s.alerts[0].details)

    def test_outage_off_also_suppresses_children(self):
        self.assertEqual(self.outage(False).names(), [("R2", "CRITICAL"), ("R2", "RECOVERED")])

    def test_outage_on_is_detected_later_than_off(self):
        on, off = self.outage(True), self.outage(False)
        start = datetime(2026, 11, 30, 10, 0, 50, tzinfo=timezone.utc)
        delay = lambda s: (datetime.fromisoformat(s.alerts[0].ts) - start).total_seconds()
        self.assertEqual(delay(off), 0)       # first failed poll
        self.assertEqual(delay(on), 20)       # third consecutive failed poll

    def flap(self, nr):
        s = Sim(nr)
        s.poll(5)
        pattern = "DDUDUU" * 3        # 15 s down / 15 s up with 10 s polls, 6 cycles
        for c in pattern:
            if c == "D":
                s.link_down("R3", 1)
            else:
                s.poll(1)
        s.poll(30)                    # long enough for flapping to end
        return s

    def test_flap_on_start_and_stop_for_root_only(self):
        self.assertEqual(self.flap(True).names(), [("R3", "FLAP_START"), ("R3", "FLAP_STOP")])

    def test_flap_off_floods(self):
        names = self.flap(False).names()
        self.assertGreaterEqual(len(names), 12)
        self.assertTrue(all(dev == "R3" for dev, _ in names))   # pc1 still suppressed

    def boundary(self, nr):
        s = Sim(nr)
        s.poll(5)
        wobble = [95, 104, 98, 107, 101, 96, 103, 99, 108, 102] * 3   # RTT hovering around 100 ms
        for rtt in wobble:
            s.poll(1, lambda d, r, rtt=rtt: (setattr(r, "rtt_ms", rtt) if d.name in BEHIND["R2"] else None))
        s.poll(5)
        return s

    def test_boundary_on_at_most_one_warning_and_recovery_per_device(self):
        names = self.boundary(True).names()
        for dev in BEHIND["R2"]:
            self.assertEqual([e for d, e in names if d == dev], ["WARNING", "RECOVERED"])

    def test_boundary_off_repeats(self):
        names = self.boundary(False).names()
        self.assertGreater(len([1 for d, _ in names if d == "R2"]), 6)


# ------------------------------------------------------------------ other behaviour
class TestOtherBehaviour(unittest.TestCase):
    def test_service_down_host_up(self):
        s = Sim()
        s.poll(3)
        s.poll(4, lambda d, r: r.tcp.update({5432: None}) if d.name == "srv-db" else None)
        s.poll(4)
        self.assertEqual(s.names(), [("srv-db", "CRITICAL"), ("srv-db", "RECOVERED")])
        self.assertIn("tcp/5432 closed", s.alerts[0].details)

    def test_child_still_down_after_parent_recovers_is_reported(self):
        s = Sim()
        s.poll(3)
        s.link_down("R2", 5)
        # R2 back, but srv-web stays down
        s.poll(10, lambda d, r: down(d) if d.name == "srv-web" else None)
        self.assertEqual(s.names(), [("R2", "CRITICAL"), ("R2", "RECOVERED"), ("srv-web", "CRITICAL")])

    def test_sustained_packet_loss_warning(self):
        s = Sim()
        s.poll(3)
        # 1 of 10 pings lost in every other poll => about 5% loss, spread over many polls
        for i in range(16):
            s.poll(1, lambda d, r, i=i: setattr(r, "ping_received", 9)
                   if d.name == "pc1" and i % 2 == 0 else None)
        self.assertIn(("pc1", "WARNING"), s.names())
        self.assertIn("loss", s.alerts[0].details)

    def test_isolated_loss_burst_ignored_when_noise_reduction_on(self):
        s = Sim()
        s.poll(3)
        s.poll(1, lambda d, r: setattr(r, "ping_received", 5) if d.name == "pc1" else None)  # 50% once
        s.poll(12)
        self.assertEqual(s.names(), [])

    def test_latency_critical(self):
        s = Sim()
        s.poll(2)
        s.poll(4, lambda d, r: setattr(r, "rtt_ms", 450) if d.name == "R3" else None)
        self.assertEqual(s.names(), [("R3", "CRITICAL")])

    def test_http_error_and_slow(self):
        s = Sim()
        s.poll(2)
        s.poll(3, lambda d, r: r.http.update({"http://app/": (500, 10.0)}) if d.name == "srv-app" else None)
        s.poll(3, lambda d, r: r.http.update({"http://app/": (200, 2500.0)}) if d.name == "srv-app" else None)
        s.poll(4)
        self.assertEqual([e for _, e in s.names()], ["CRITICAL", "RECOVERED"])
        # CRITICAL -> WARNING (slow) is recorded silently, then full recovery is announced.
        self.assertEqual(s.an.state["srv-app"].confirmed, OK)

    def test_reboot_detected_from_snmp_uptime(self):
        s = Sim()
        s.poll(2)
        s.poll(1, lambda d, r: setattr(r, "snmp_uptime", 300) if d.name == "R1" else None)
        self.assertEqual(s.names(), [("R1", "REBOOT")])

    def test_dependency_suppression_can_be_disabled(self):
        s = Sim(dependency_suppression=False)
        s.poll(3)
        s.link_down("R3", 4)
        self.assertEqual(sorted(s.names()), [("R3", "CRITICAL"), ("pc1", "CRITICAL")])

    def test_status_labels(self):
        s = Sim()
        s.poll(2)
        s.link_down("R2", 3)
        self.assertEqual(s.an.state["R2"].status, "CRITICAL")
        self.assertEqual(s.an.state["srv-db"].status, "UNREACHABLE")
        self.assertEqual(s.an.state["R1"].status, "OK")


class TestBandedLevel(unittest.TestCase):
    def test_bands(self):
        from netmon.analysis import banded_level as b
        args = (100, 80, 300, 250, True)
        self.assertEqual(b(101, OK, *args), WARNING)
        self.assertEqual(b(90, WARNING, *args), WARNING)     # stays until below 80
        self.assertEqual(b(79, WARNING, *args), OK)
        self.assertEqual(b(260, CRITICAL, *args), CRITICAL)  # stays until below 250
        self.assertEqual(b(240, CRITICAL, *args), WARNING)
        self.assertEqual(b(90, WARNING, 100, 80, 300, 250, False), OK)   # no bands


if __name__ == "__main__":
    unittest.main()
