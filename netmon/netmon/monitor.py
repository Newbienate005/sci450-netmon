"""
Scheduler and data-collection loop: polls every device each cycle (in
parallel), feeds the results to the analyzer, stores everything and passes
notifications to the alert channels.
"""
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from .analysis import Analyzer
from .db import Database
from .probes import poll_device


def console_alert(event):
    print(f"ALERT {event.ts}  {event.device:<10} {event.event:<10} {event.details}", flush=True)


class Monitor:
    def __init__(self, settings, devices, prober=poll_device, alert_channels=(console_alert,), db=None):
        self.settings = settings
        self.devices = devices
        self.prober = prober
        self.alert_channels = list(alert_channels)
        self.analyzer = Analyzer(devices, settings)
        self.db = db or Database(settings.db_path)
        self.db.sync_devices(devices)

    def run_cycle(self, now=None):
        now = now or datetime.now(timezone.utc)
        with ThreadPoolExecutor(max_workers=max(1, len(self.devices))) as pool:
            polled = pool.map(lambda d: self.prober(d, self.settings), self.devices)
            results = {r.device: r for r in polled}
        events = self.analyzer.process_cycle(results, now)
        ts = now.isoformat(timespec="seconds")
        self.db.save_measurements(ts, results, self.analyzer.state)
        self.db.record_events(events)
        for e in events:
            if e.notify:
                for channel in self.alert_channels:
                    try:
                        channel(e)
                    except Exception as exc:   # one failing channel must not stop monitoring
                        print(f"alert channel {getattr(channel, '__name__', channel)} failed: {exc}")
        return events

    def run_forever(self, cycles=None, status_line=True):
        interval = self.settings.poll_interval_s
        next_tick = time.monotonic()
        n = 0
        while cycles is None or n < cycles:
            self.run_cycle()
            n += 1
            if status_line:
                summary = "  ".join(f"{name}:{st.status}" for name, st in self.analyzer.state.items())
                print(f"{datetime.now().strftime('%H:%M:%S')}  {summary}", flush=True)
            next_tick += interval
            delay = next_tick - time.monotonic()
            if delay > 0 and (cycles is None or n < cycles):
                time.sleep(delay)
            elif delay <= 0:
                next_tick = time.monotonic()   # a cycle overran: don't try to catch up
