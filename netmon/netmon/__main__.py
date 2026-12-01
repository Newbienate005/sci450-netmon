"""
Command-line interface.

    python -m netmon run           --config config.json [--noise-reduction on|off] [--cycles N]
    python -m netmon web           --config config.json [--host 127.0.0.1] [--port 8080]
    python -m netmon add-user      --config config.json USERNAME
    python -m netmon test-email    --config config.json
    python -m netmon status        --config config.json
    python -m netmon export-alerts --config config.json --out alerts.csv [--since ISO-TIME]
"""
import argparse
import getpass
import sys

from .config import ConfigError, load_config
from .db import Database


def main(argv=None):
    ap = argparse.ArgumentParser(prog="netmon", description="Network health monitoring and fault reporting")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def command(name, help_text):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--config", required=True)
        p.add_argument("--db", help="override the database path (e.g. one file per test run)")
        return p

    run = command("run", "start monitoring")
    run.add_argument("--noise-reduction", choices=["on", "off"],
                     help="override the config: off = no hysteresis or flap detection (comparison test)")
    run.add_argument("--cycles", type=int, help="stop after N polling cycles")
    run.add_argument("--quiet", action="store_true", help="print alerts only, no per-cycle status line")

    web = command("web", "start the web dashboard")
    web.add_argument("--host", default="127.0.0.1",
                     help="address to listen on (default 127.0.0.1 = this computer only; 0.0.0.0 = whole network)")
    web.add_argument("--port", type=int, default=8080)

    user = command("add-user", "create a dashboard user, or change a user's password")
    user.add_argument("username")

    command("test-email", "send a test e-mail using the configured SMTP settings")
    command("status", "show the latest state of every device and open incidents")

    exp = command("export-alerts", "export sent alerts as CSV (for compare_runs.py)")
    exp.add_argument("--out", required=True)
    exp.add_argument("--since", help="only alerts at or after this UTC time, e.g. 2026-11-30T10:00:00")

    a = ap.parse_args(argv)
    try:
        settings, devices = load_config(a.config)
    except (ConfigError, OSError, ValueError) as e:
        sys.exit(f"config error: {e}")
    if a.db:
        settings.values["db_path"] = a.db

    if a.cmd == "run":
        cmd_run(a, settings, devices)
    elif a.cmd == "web":
        cmd_web(a, settings, devices)
    elif a.cmd == "add-user":
        cmd_add_user(a, settings)
    elif a.cmd == "test-email":
        cmd_test_email(settings)
    elif a.cmd == "status":
        cmd_status(settings)
    elif a.cmd == "export-alerts":
        n = Database(settings.db_path).export_alerts_csv(a.out, a.since)
        print(f"wrote {n} alerts to {a.out}")


def cmd_run(a, settings, devices):
    from .alerts import EmailChannel, console_channel
    from .monitor import Monitor

    if a.noise_reduction:
        settings.values["noise_reduction"] = a.noise_reduction == "on"
    eff = settings.effective()
    channels = [console_channel]
    email = None
    if settings.email["enabled"]:
        email = EmailChannel(settings.email)
        channels.append(email)
    print(f"monitoring {len(devices)} devices every {settings.poll_interval_s}s | "
          f"noise reduction {'ON' if settings.noise_reduction else 'OFF'} "
          f"(confirm {eff.confirm_polls} polls, flap detection {'on' if eff.flap_detection else 'off'}) | "
          f"dependency suppression {'on' if eff.dependency_suppression else 'off'} | "
          f"e-mail alerts {'to ' + ', '.join(settings.email['to']) if email else 'off'} | "
          f"database {settings.db_path}")
    try:
        Monitor(settings, devices, alert_channels=channels).run_forever(cycles=a.cycles, status_line=not a.quiet)
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        if email:
            email.flush(timeout=20)


def cmd_web(a, settings, devices):
    try:
        from .web import create_app
    except ImportError:
        sys.exit("The dashboard needs Flask. Install it with:  pip install -r requirements.txt")
    db = Database(settings.users_db_path)
    if db.user_count() == 0:
        print("note: no dashboard users yet. Create one with:\n"
              f"  python -m netmon add-user --config {a.config} admin")
    db.close()
    if a.host not in ("127.0.0.1", "localhost"):
        print(f"warning: the dashboard is reachable from other computers on {a.host}. "
              "It uses plain HTTP, so only do this on a trusted network.")
    from werkzeug.serving import run_simple
    print(f"dashboard: http://{'localhost' if a.host in ('127.0.0.1', '0.0.0.0') else a.host}:{a.port}/")
    run_simple(a.host, a.port, create_app(settings, devices), threaded=True)


def cmd_add_user(a, settings):
    from werkzeug.security import generate_password_hash
    username = a.username.strip()
    if not username:
        sys.exit("username can't be empty")
    try:
        pw = getpass.getpass(f"password for {username}: ")
        if len(pw) < 8:
            sys.exit("use a password of at least 8 characters")
        if getpass.getpass("repeat password: ") != pw:
            sys.exit("the passwords don't match; nothing was changed")
    except (EOFError, KeyboardInterrupt):
        sys.exit("\ncancelled; nothing was changed")
    db = Database(settings.users_db_path)
    existed = db.get_user(username) is not None
    db.set_user(username, generate_password_hash(pw))
    print(f"{'updated password for' if existed else 'created'} user {username}")


def cmd_test_email(settings):
    from .alerts import send_test_email
    em = settings.email
    if not em["enabled"]:
        sys.exit('e-mail alerts are off: set "email": {"enabled": true, ...} in the config file')
    try:
        send_test_email(em)
    except Exception as exc:
        sys.exit(f"sending failed: {exc}\nCheck smtp_host, smtp_port, security, username "
                 f"and the {em['password_env']} environment variable.")
    print(f"test e-mail sent to {', '.join(em['to'])}")


def cmd_status(settings):
    db = Database(settings.db_path)
    rows = db.latest_status()
    if not rows:
        print("no measurements yet: start monitoring with 'python -m netmon run'")
    for r in rows:
        print(f"{r['ts']}  {r['device']:<10} {r['status']:<11} {r['details']}")
    incidents = db.incidents(open_only=True)
    print(f"\nopen incidents: {len(incidents)}")
    for i in incidents:
        root = f" (caused by {i['root_device']})" if i["root_device"] else ""
        print(f"  #{i['id']} {i['device']:<10} {i['kind']:<11} since {i['start_ts']}{root}")


if __name__ == "__main__":
    main()
