"""E-mail alert tests against a small fake SMTP server (no real mail is sent)."""
import email
import os
import socketserver
import threading
import unittest

from netmon.alerts import EmailChannel, compose, send_test_email
from netmon.analysis import Event
from netmon.config import ConfigError, parse_config


class FakeSMTP(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), SMTPHandler)
        self.messages, self.logins = [], []
        self.fail = False


class SMTPHandler(socketserver.StreamRequestHandler):
    """Just enough SMTP for smtplib: EHLO, AUTH PLAIN, MAIL, RCPT, DATA, QUIT."""

    def reply(self, line):
        self.wfile.write((line + "\r\n").encode())

    def handle(self):
        srv = self.server
        if srv.fail:
            self.reply("421 service not available")
            return
        self.reply("220 fake ESMTP")
        rcpts, mail_from = [], None
        while True:
            line = self.rfile.readline().decode().rstrip("\r\n")
            cmd = line.upper()
            if not line:
                return
            if cmd.startswith("EHLO"):
                self.wfile.write(b"250-fake\r\n250 AUTH PLAIN\r\n")
            elif cmd.startswith("AUTH PLAIN"):
                srv.logins.append(line.split(" ", 2)[2])
                self.reply("235 ok")
            elif cmd.startswith("MAIL FROM"):
                mail_from = line
                self.reply("250 ok")
            elif cmd.startswith("RCPT TO"):
                rcpts.append(line)
                self.reply("250 ok")
            elif cmd == "DATA":
                self.reply("354 go ahead")
                data = []
                while True:
                    l = self.rfile.readline().decode()
                    if l in (".\r\n", ".\n"):
                        break
                    data.append(l[1:] if l.startswith("..") else l)
                srv.messages.append({"from": mail_from, "rcpts": rcpts,
                                     "msg": email.message_from_string("".join(data))})
                self.reply("250 queued")
            elif cmd == "QUIT":
                self.reply("221 bye")
                return
            else:
                self.reply("250 ok")


def ev(device, event, details=""):
    return Event("2026-11-30T10:00:00+00:00", device, event, details)


class TestEmail(unittest.TestCase):
    def setUp(self):
        self.server = FakeSMTP()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.cfg = {"enabled": True, "smtp_host": "127.0.0.1", "smtp_port": self.server.server_address[1],
                    "security": "none", "username": "", "password_env": "NETMON_TEST_PW",
                    "from": "netmon@lab.local", "to": ["admin@lab.local", "tech@lab.local"],
                    "events": ["CRITICAL", "RECOVERED", "FLAP_START"], "dashboard_url": "http://dash:8080/"}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_one_email_per_cycle_with_worst_event_in_subject(self):
        ch = EmailChannel(self.cfg)
        ch([ev("pc1", "RECOVERED"), ev("R2", "CRITICAL", "no ping reply; unreachable behind it: srv-web")])
        ch.flush()
        self.assertEqual(len(self.server.messages), 1)
        m = self.server.messages[0]["msg"]
        self.assertEqual(m["Subject"], "[netmon] CRITICAL R2 (+1 more)")
        body = m.get_payload(decode=True).decode()
        self.assertIn("unreachable behind it: srv-web", body)
        self.assertIn("http://dash:8080/", body)
        self.assertEqual(len(self.server.messages[0]["rcpts"]), 2)

    def test_only_configured_events_are_emailed(self):
        ch = EmailChannel(self.cfg)
        ch([ev("srv-web", "WARNING"), ev("R1", "REBOOT")])
        ch.flush()
        self.assertEqual(self.server.messages, [])

    def test_login_uses_password_from_environment(self):
        os.environ["NETMON_TEST_PW"] = "s3cret-pass"
        self.addCleanup(os.environ.pop, "NETMON_TEST_PW")
        ch = EmailChannel(dict(self.cfg, username="netmon"))
        ch([ev("R2", "CRITICAL")])
        ch.flush()
        import base64
        self.assertEqual(base64.b64decode(self.server.logins[0]), b"\0netmon\0s3cret-pass")

    def test_server_failure_is_logged_not_raised(self):
        self.server.fail = True
        logs = []
        ch = EmailChannel(self.cfg, log=logs.append, retry_delay_s=0)
        ch([ev("R2", "CRITICAL")])
        ch.flush()
        self.assertEqual(ch.failed, 1)
        self.assertTrue(any("e-mail alert failed" in l for l in logs))

    def test_test_email(self):
        send_test_email(self.cfg)
        self.assertIn("TEST", self.server.messages[0]["msg"]["Subject"])

    def test_compose_single(self):
        m = compose([ev("R3", "FLAP_START", "changed in 25%")], "a@b", ["c@d"])
        self.assertEqual(m["Subject"], "[netmon] FLAP_START R3")


class TestEmailConfig(unittest.TestCase):
    def test_enabled_needs_host_from_to(self):
        with self.assertRaises(ConfigError):
            parse_config({"settings": {"email": {"enabled": True}}, "devices": [{"name": "a", "ip": "1"}]})

    def test_single_recipient_string_accepted(self):
        s, _ = parse_config({"settings": {"email": {"enabled": True, "smtp_host": "h", "from": "f@x",
                                                    "to": "admin@x"}},
                             "devices": [{"name": "a", "ip": "1"}]})
        self.assertEqual(s.email["to"], ["admin@x"])
        self.assertEqual(s.email["smtp_port"], 587)    # defaults kept


if __name__ == "__main__":
    unittest.main()
