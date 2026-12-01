"""
Health analysis layer (Figure 1): turns raw poll results into device states
and decides which alerts to send.

Pipeline for each device, every polling cycle (parents are always evaluated
before their children):

  1. Indicator levels   each indicator (availability, latency, loss, ports,
                        HTTP, SNMP) is classified OK / WARNING / CRITICAL.
                        Latency and loss use separate enter and clear
                        thresholds (band hysteresis, Table 3).
  2. Candidate level    the worst indicator level: the "raw" verdict for this poll.
  3. Flap detection     looks at the last 21 candidate levels, BEFORE
                        confirmation, and measures how often they change
                        (Section 8.2).
  4. Confirmation       the confirmed level only moves when the last N
                        candidates (default 3) all agree it should.
  5. Dependency check   if a parent is down or flapping, the device is marked
                        Unreachable and its alerts are held back (Section 8.3).
  6. Alert decision     compares what the administrator was last told with the
                        device's current state and sends at most one alert.
"""
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone

OK, WARNING, CRITICAL = 0, 1, 2
LEVEL_NAMES = {OK: "OK", WARNING: "WARNING", CRITICAL: "CRITICAL"}


@dataclass
class Event:
    """Something that happened to a device. Only events with notify=True are
    sent to the administrator; the others are recorded for the incident log."""
    ts: str
    device: str
    event: str          # WARNING, CRITICAL, RECOVERED, FLAP_START, FLAP_STOP, REBOOT,
                        # UNREACHABLE, REACHABLE
    details: str = ""
    notify: bool = True
    root: str = None    # for UNREACHABLE: the failed upstream device


def banded_level(value, previous, warn, warn_clear, crit, crit_clear, use_bands):
    """Classify a numeric value with optional separate clear thresholds.

    A level is entered when the value goes ABOVE its threshold, and (with
    bands) only left when the value drops BELOW the lower clear threshold.
    """
    if not use_bands:
        previous = OK
    if value > crit or (previous == CRITICAL and value >= crit_clear):
        return CRITICAL
    if value > warn or (previous >= WARNING and value >= warn_clear):
        return WARNING
    return OK


class DeviceState:
    """Everything the analysis remembers about one device."""

    def __init__(self, device, settings):
        s = settings
        self.device = device
        self.loss_samples = deque(maxlen=s.loss_window_polls)   # (sent, lost), reachable polls
        self.indicator = {}                                      # name -> last level (for bands)
        self.candidates = deque(maxlen=s.confirm_polls)
        self.flap_history = deque(maxlen=s.flap_window)
        self.confirmed = OK
        self.flapping = False
        self.flap_pct = 0.0
        self.unreachable = False
        self.last_problem_cycle = None    # last cycle this device was CRITICAL or flapping
        self.alerted_level = OK           # what the administrator was last told
        self.alerted_flap = False
        self.last_uptime = None
        self.details = ""                 # human-readable summary of the last poll
        self.window_loss_pct = None

    @property
    def has_problem(self):
        return self.confirmed == CRITICAL or self.flapping

    @property
    def status(self):
        if self.unreachable:
            return "UNREACHABLE"
        if self.flapping:
            return "FLAPPING"
        return LEVEL_NAMES[self.confirmed]


class Analyzer:
    def __init__(self, devices, settings):
        self.settings = settings.effective()
        self.devices = devices                       # already ordered parents-first
        self.by_name = {d.name: d for d in devices}
        self.state = {d.name: DeviceState(d, self.settings) for d in devices}
        self.cycle_no = 0

    # ----------------------------------------------------------- step 1: indicators
    def _indicator_levels(self, st, r):
        s, th = self.settings, self.settings.th
        levels, notes = {}, []

        def band(name, value, warn, warn_clear, crit, crit_clear):
            lvl = banded_level(value, st.indicator.get(name, OK), warn, warn_clear,
                               crit, crit_clear, s.band_hysteresis)
            st.indicator[name] = lvl
            return lvl

        if r.ping_sent:
            if r.ping_received == 0:
                levels["availability"] = CRITICAL
                notes.append("no ping reply")
            else:
                levels["availability"] = OK
                # Packet loss: only polls where the device answered count, so a
                # complete outage is judged by availability, not by loss.
                lost = r.ping_sent - r.ping_received
                st.loss_samples.append((r.ping_sent, lost))
                sent = sum(n for n, _ in st.loss_samples)
                loss = 100.0 * sum(l for _, l in st.loss_samples) / sent
                st.window_loss_pct = loss
                polls_with_loss = sum(1 for _, l in st.loss_samples if l)
                if polls_with_loss < s.loss_sustain_polls:
                    # Isolated burst: not sustained loss (an outage edge or a blip).
                    st.indicator["loss"] = OK
                    levels["loss"] = OK
                else:
                    levels["loss"] = band("loss", loss, th["loss_warn_pct"], th["loss_warn_clear_pct"],
                                          th["loss_crit_pct"], th["loss_crit_clear_pct"])
                notes.append(f"loss {loss:.1f}%")
                if r.rtt_ms is not None:
                    levels["latency"] = band("latency", r.rtt_ms,
                                             th["latency_warn_ms"], th["latency_warn_clear_ms"],
                                             th["latency_crit_ms"], th["latency_crit_clear_ms"])
                    notes.append(f"rtt {r.rtt_ms:.1f}ms")

        for port, ms in r.tcp.items():
            if ms is None:
                levels[f"tcp/{port}"] = CRITICAL
                notes.append(f"tcp/{port} closed")
            elif ms > th["tcp_slow_ms"]:
                levels[f"tcp/{port}"] = WARNING
                notes.append(f"tcp/{port} slow {ms:.0f}ms")
            else:
                levels[f"tcp/{port}"] = OK
                notes.append(f"tcp/{port} open")

        for url, (code, ms) in r.http.items():
            if code is None:
                levels[url] = CRITICAL
                notes.append("http timeout")
            elif code >= 400:
                levels[url] = CRITICAL
                notes.append(f"http {code}")
            elif ms > th["http_slow_ms"]:
                levels[url] = WARNING
                notes.append(f"http {code} slow {ms:.0f}ms")
            else:
                levels[url] = OK
                notes.append(f"http {code} {ms:.0f}ms")

        if r.snmp_checked:
            if r.snmp_uptime is not None:
                notes.append(f"up {r.snmp_uptime // 8640000}d {r.snmp_uptime // 360000 % 24}h")
            elif r.ping_received or not r.ping_sent:
                levels["snmp"] = WARNING      # reachable (or not pinged) but SNMP not answering
                notes.append("snmp no answer")

        st.details = ", ".join(notes)
        return levels

    # -------------------------------------------------------- step 3: flap detection
    def _update_flapping(self, st, candidate):
        """Percentage of changes between consecutive raw candidate levels over
        the last flap_window polls. Returns 'start', 'stop' or None."""
        s = self.settings
        st.flap_history.append(candidate)
        h = list(st.flap_history)
        changes = sum(1 for a, b in zip(h, h[1:]) if a != b)
        st.flap_pct = 100.0 * changes / (s.flap_window - 1)   # fixed denominator: conservative early on
        if not s.flap_detection:
            st.flapping = False
            return None
        if not st.flapping and st.flap_pct >= s.flap_start_pct:
            st.flapping = True
            return "start"
        if st.flapping and st.flap_pct < s.flap_stop_pct:
            st.flapping = False
            return "stop"
        return None

    # ---------------------------------------------------------- step 4: confirmation
    def _confirm(self, st, candidate):
        st.candidates.append(candidate)
        c = list(st.candidates)
        if len(c) < self.settings.confirm_polls:
            return
        if all(x > st.confirmed for x in c):
            st.confirmed = min(c)        # worsen only as far as every recent poll agrees
        elif all(x < st.confirmed for x in c):
            st.confirmed = max(c)        # improve only as far as every recent poll agrees

    # ------------------------------------------------------------ step 5: dependency
    def _failed_ancestor(self, device):
        """The highest ancestor that is down or flapping now, or was within the
        recovery grace period (so children re-confirm before alerting)."""
        if not self.settings.dependency_suppression:
            return None
        grace = self.settings.confirm_polls + 1
        root, parent = None, device.parent
        while parent:
            pst = self.state[parent]
            recent = (pst.last_problem_cycle is not None
                      and self.cycle_no - pst.last_problem_cycle <= grace)
            if pst.has_problem or recent:
                root = parent
            parent = self.by_name[parent].parent
        return root

    # ---------------------------------------------------------- step 6: alert choice
    def _decide_alert(self, st, ts, suppressed):
        name = st.device.name
        if suppressed:
            return None
        if st.flapping and not st.alerted_flap:
            st.alerted_flap = True
            return Event(ts, name, "FLAP_START",
                         f"state changed in {st.flap_pct:.0f}% of the last "
                         f"{self.settings.flap_window} polls")
        if st.flapping:
            return None                       # no up/down alerts while flapping
        if st.alerted_flap:                   # flapping has stopped
            st.alerted_flap = False
            st.alerted_level = st.confirmed
            return Event(ts, name, "FLAP_STOP", f"stable again, now {LEVEL_NAMES[st.confirmed]}: {st.details}")
        if st.confirmed > st.alerted_level:
            st.alerted_level = st.confirmed
            return Event(ts, name, LEVEL_NAMES[st.confirmed], st.details)
        if st.confirmed == OK and st.alerted_level > OK:
            st.alerted_level = OK
            return Event(ts, name, "RECOVERED", st.details)
        if st.confirmed < st.alerted_level:   # e.g. CRITICAL -> WARNING: record silently
            st.alerted_level = st.confirmed
        return None

    # -------------------------------------------------------------------- one cycle
    def process_cycle(self, results, now=None):
        """Analyse one polling cycle.

        results: dict device name -> PollResult (devices missing from it are skipped)
        Returns the list of Events produced, in parents-first order."""
        self.cycle_no += 1
        ts = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
        events = []
        for device in self.devices:
            r = results.get(device.name)
            if r is None:
                continue
            st = self.state[device.name]

            levels = self._indicator_levels(st, r)
            candidate = max(levels.values(), default=OK)
            self._update_flapping(st, candidate)
            self._confirm(st, candidate)
            if st.has_problem:
                st.last_problem_cycle = self.cycle_no

            # SNMP reboot detection: uptime went backwards.
            if r.snmp_uptime is not None:
                if st.last_uptime is not None and r.snmp_uptime < st.last_uptime:
                    events.append(Event(ts, device.name, "REBOOT",
                                        f"sysUpTime reset ({st.last_uptime} -> {r.snmp_uptime} ticks)"))
                st.last_uptime = r.snmp_uptime

            root = self._failed_ancestor(device)
            is_failing = st.confirmed > OK or st.flapping or candidate == CRITICAL
            now_unreachable = root is not None and is_failing
            if now_unreachable != st.unreachable:
                st.unreachable = now_unreachable
                events.append(Event(ts, device.name, "UNREACHABLE" if now_unreachable else "REACHABLE",
                                    f"behind failed device {root}" if root else "", notify=False, root=root))

            ev = self._decide_alert(st, ts, suppressed=root is not None)
            if ev:
                events.append(ev)

        # Root-cause alerts list the devices made unreachable by the failure.
        for ev in events:
            if ev.notify and ev.event in ("CRITICAL", "FLAP_START"):
                behind = [e.device for e in events if e.event == "UNREACHABLE" and e.root == ev.device]
                behind += [n for n, s in self.state.items()
                           if s.unreachable and self._failed_ancestor(self.by_name[n]) == ev.device
                           and n not in behind]
                if behind:
                    ev.details += f"; unreachable behind it: {', '.join(behind)}"
        return events
