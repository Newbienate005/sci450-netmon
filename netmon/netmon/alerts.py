"""
Alert channels (proposal Section 7.1, Outputs). Each channel receives the
list of notifications produced in one polling cycle.

  console_channel  prints each alert
  EmailChannel     sends ONE e-mail per cycle over SMTP, in a background thread,
                   so a slow or unreachable mail server never delays polling
"""
import os
import queue
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

SEVERITY_ORDER = ["CRITICAL", "FLAP_START", "WARNING", "REBOOT", "FLAP_STOP", "RECOVERED"]


def console_channel(events):
    for e in events:
        print(f"ALERT {e.ts}  {e.device:<10} {e.event:<10} {e.details}", flush=True)


def compose(events, sender, recipients, dashboard_url=""):
    """Build one e-mail summarising a cycle's alerts."""
    ordered = sorted(events, key=lambda e: SEVERITY_ORDER.index(e.event)
                     if e.event in SEVERITY_ORDER else len(SEVERITY_ORDER))
    top = ordered[0]
    subject = f"[netmon] {top.event} {top.device}"
    if len(events) > 1:
        subject += f" (+{len(events) - 1} more)"
    lines = [f"{e.ts}  {e.device:<12} {e.event:<11} {e.details}" for e in ordered]
    body = "Network health alert\n\n" + "\n".join(lines) + "\n"
    if dashboard_url:
        body += f"\nDashboard: {dashboard_url}\n"
    body += "\nSent by netmon. Times are UTC.\n"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="netmon.local")
    msg.set_content(body)
    return msg


class EmailChannel:
    def __init__(self, cfg, log=print, retry_delay_s=10):
        self.cfg = cfg
        self.log = log
        self.retry_delay_s = retry_delay_s
        self.password = os.environ.get(cfg["password_env"], "") if cfg["password_env"] else ""
        if cfg["username"] and not self.password:
            log(f"warning: e-mail username is set but environment variable "
                f"{cfg['password_env']} is empty; login will fail")
        self.events = set(cfg["events"])
        self.queue = queue.Queue()
        self.sent = 0
        self.failed = 0
        self._worker = threading.Thread(target=self._run, name="email-alerts", daemon=True)
        self._worker.start()

    def __call__(self, events):
        wanted = [e for e in events if e.event in self.events]
        if wanted:
            self.queue.put(wanted)

    def _send(self, msg):
        c = self.cfg
        context = ssl.create_default_context()
        if c["security"] == "ssl":
            server = smtplib.SMTP_SSL(c["smtp_host"], c["smtp_port"], timeout=20, context=context)
        else:
            server = smtplib.SMTP(c["smtp_host"], c["smtp_port"], timeout=20)
        with server:
            if c["security"] == "starttls":
                server.starttls(context=context)
            if c["username"]:
                server.login(c["username"], self.password)
            server.send_message(msg)

    def _run(self):
        while True:
            events = self.queue.get()
            msg = compose(events, self.cfg["from"], self.cfg["to"], self.cfg["dashboard_url"])
            for attempt in (1, 2):
                try:
                    self._send(msg)
                    self.sent += 1
                    break
                except (OSError, smtplib.SMTPException) as exc:
                    if attempt == 2:
                        self.failed += 1
                        self.log(f"e-mail alert failed ({msg['Subject']}): {exc}")
                    else:
                        time.sleep(self.retry_delay_s)
            self.queue.task_done()

    def flush(self, timeout=30):
        """Wait until queued e-mails are sent (used by tests and on shutdown)."""
        end = time.monotonic() + timeout
        while self.queue.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.05)


def send_test_email(cfg):
    """Send one test message synchronously; raises on failure."""
    from .analysis import Event
    from datetime import datetime, timezone
    ch = EmailChannel.__new__(EmailChannel)
    ch.cfg = cfg
    ch.password = os.environ.get(cfg["password_env"], "") if cfg["password_env"] else ""
    ev = Event(datetime.now(timezone.utc).isoformat(timespec="seconds"), "netmon", "TEST",
               "This is a test message: e-mail alerts are working.")
    ch._send(compose([ev], cfg["from"], cfg["to"], cfg["dashboard_url"]))
