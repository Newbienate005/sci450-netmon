"""
Application layer (Figure 1): the web dashboard.

Runs as a separate process from the monitor and only READS the database, so
the dashboard can be restarted without interrupting monitoring.

    python -m netmon web --config config.json [--host 127.0.0.1] [--port 8080]
"""
import csv
import io
import secrets
import time
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import (Flask, Response, abort, g, jsonify, redirect, render_template, request,
                   session, url_for)
from werkzeug.security import check_password_hash

from .db import Database

RANGES = {  # name -> (period, graph bucket in seconds)
    "1h": (timedelta(hours=1), 10),
    "6h": (timedelta(hours=6), 60),
    "24h": (timedelta(hours=24), 300),
    "7d": (timedelta(days=7), 1800),
    "30d": (timedelta(days=30), 7200),
}
STATUS_ORDER = ["CRITICAL", "FLAPPING", "WARNING", "UNREACHABLE", "OK"]


def utcnow():
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.isoformat(timespec="seconds")


def create_app(settings, devices):
    app = Flask(__name__)
    db_path = settings.db_path
    users_path = settings.users_db_path
    setup_db = Database(users_path)
    app.secret_key = setup_db.secret_key()
    setup_db.close()
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=12))
    # Tree order for display: each device directly followed by the devices behind it.
    children_of = {}
    for d in devices:
        children_of.setdefault(d.parent, []).append(d.name)
    order, depth = [], {}

    def walk(parent, level):
        for name in children_of.get(parent, []):
            order.append(name)
            depth[name] = level
            walk(name, level + 1)
    walk(None, 0)

    # ------------------------------------------------------------------ plumbing
    def db():
        if "db" not in g:
            g.db = Database(db_path)
        return g.db

    def users_db():
        if "users_db" not in g:
            g.users_db = Database(users_path)
        return g.users_db

    @app.teardown_appcontext
    def close_db(_exc):
        for key in ("db", "users_db"):
            conn = g.pop(key, None)
            if conn:
                conn.close()

    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        return session["csrf"]

    def check_csrf():
        if request.form.get("csrf") != session.get("csrf"):
            abort(400, "Your session expired. Reload the page and try again.")

    @app.context_processor
    def inject():
        return {"csrf_token": csrf_token, "user": session.get("user"),
                "poll_interval": settings.poll_interval_s, "config_th": settings.th}

    def login_required(view):
        @wraps(view)
        def wrapped(*a, **kw):
            if not session.get("user"):
                if request.path.startswith("/api/"):
                    return jsonify(error="login required"), 401
                return redirect(url_for("login", next=request.path))
            return view(*a, **kw)
        return wrapped

    def pick_range(default="24h"):
        name = request.args.get("range", default)
        if name not in RANGES:
            name = default
        return name, RANGES[name]

    # ------------------------------------------------------------------- login
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if users_db().user_count() == 0:
            return render_template("setup.html"), 503
        error = None
        if request.method == "POST":
            check_csrf()
            user = users_db().get_user(request.form.get("username", "").strip())
            if user and check_password_hash(user["password_hash"], request.form.get("password", "")):
                session.clear()
                session["user"] = user["username"]
                session.permanent = True
                nxt = request.args.get("next", "")
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("overview"))
            time.sleep(1)                       # slow down password guessing
            error = "That username and password don't match. Check them and try again."
        return render_template("login.html", error=error)

    @app.route("/logout", methods=["POST"])
    def logout():
        check_csrf()
        session.clear()
        return redirect(url_for("login"))

    # ---------------------------------------------------------------- overview
    def status_payload():
        latest = {r["device"]: r for r in db().latest_status()}
        rows, counts = [], {s: 0 for s in STATUS_ORDER}
        newest = None
        for name in order:
            r = latest.get(name)
            status = r["status"] if r else "NO DATA"
            if status in counts:
                counts[status] += 1
            if r and (newest is None or r["ts"] > newest):
                newest = r["ts"]
            dev = next(d for d in devices if d.name == name)
            rows.append({
                "name": name, "ip": dev.ip, "type": dev.type, "parent": dev.parent,
                "depth": depth[name], "status": status,
                "details": r["details"] if r else "",
                "rtt_ms": r["rtt_ms"] if r else None,
                "loss_pct": r["window_loss_pct"] if r else None,
                "ts": r["ts"] if r else None,
            })
        stale = True
        if newest:
            age = (utcnow() - datetime.fromisoformat(newest)).total_seconds()
            stale = age > 3 * settings.poll_interval_s + 15
        return {"generated": iso(utcnow()), "last_poll": newest, "monitor_running": not stale,
                "counts": counts, "devices": rows,
                "open_incidents": len(db().incidents(open_only=True))}

    @app.route("/")
    @login_required
    def overview():
        return render_template("overview.html", data=status_payload(),
                               incidents=db().incidents(open_only=True, limit=20),
                               alerts=db().alerts(limit=10))

    @app.route("/api/status")
    @login_required
    def api_status():
        return jsonify(status_payload())

    # ------------------------------------------------------------------ device
    @app.route("/device/<name>")
    @login_required
    def device(name):
        dev = next((d for d in devices if d.name == name), None)
        if dev is None:
            abort(404)
        range_name, (period, _) = pick_range("6h")
        since = iso(utcnow() - period)
        rep = next(r for r in db().report(since, iso(utcnow())) if r["device"] == name) \
            if name in {d["name"] for d in db().devices()} else None
        children = [d.name for d in devices if d.parent == name]
        tab = request.args.get("tab", "graphs")
        if tab not in ("graphs", "incidents", "alerts", "checks"):
            tab = "graphs"
        latest = next((r for r in db().latest_status() if r["device"] == name), None)
        return render_template("device.html", dev=dev, range_name=range_name, ranges=RANGES,
                               report=rep, children=children, tab=tab, latest=latest,
                               incidents=db().incidents(device=name, limit=100) if tab == "incidents" else [],
                               alerts=db().alerts(device=name, limit=100) if tab == "alerts" else [])

    @app.route("/api/device/<name>/series")
    @login_required
    def api_series(name):
        if name not in order:
            abort(404)
        _, (period, bucket) = pick_range("6h")
        rows = db().series(name, iso(utcnow() - period), bucket)
        return jsonify(bucket_s=bucket, points=[{
            "t": r["t"], "rtt_ms": r["rtt_ms"], "loss_pct": r["loss_pct"],
            "down_pct": 100.0 * r["down"] / r["polls"] if r["polls"] else None,
        } for r in rows])

    # ------------------------------------------------------- incidents, alerts
    PAGE_SIZE = 50
    EVENTS = ["CRITICAL", "WARNING", "RECOVERED", "FLAP_START", "FLAP_STOP", "REBOOT"]
    KINDS = ["FAULT", "FLAPPING", "UNREACHABLE"]

    def list_params(filter_names):
        q = request.args.get("q", "").strip() or None
        filters = {k: request.args.get(k) or None for k in filter_names}
        try:
            page = max(1, int(request.args.get("page", 1)))
        except ValueError:
            page = 1
        return q, filters, page

    def page_info(total, page):
        pages = max(1, -(-total // PAGE_SIZE))
        page = min(page, pages)
        return {"page": page, "pages": pages, "total": total,
                "first": (page - 1) * PAGE_SIZE + 1 if total else 0,
                "last": min(page * PAGE_SIZE, total)}

    @app.template_global()
    def url_with(**changes):
        """Current URL with some query parameters changed (None removes one)."""
        args = request.args.to_dict()
        for k, v in changes.items():
            if v is None:
                args.pop(k, None)
            else:
                args[k] = v
        if "page" not in changes:
            args.pop("page", None)
        return url_for(request.endpoint, **request.view_args, **args)

    @app.route("/incidents")
    @login_required
    def incidents():
        q, f, page = list_params(["state", "device", "kind"])
        kw = dict(device=f["device"], open_only=f["state"] == "open", kind=f["kind"], q=q)
        info = page_info(db().incidents(count=True, **kw), page)
        rows = db().incidents(limit=PAGE_SIZE, offset=(info["page"] - 1) * PAGE_SIZE, **kw)
        return render_template("incidents.html", rows=rows, q=q, filters=f, info=info,
                               device_names=order, kinds=KINDS, now=iso(utcnow()))

    def alert_query():
        q, f, page = list_params(["device", "event"])
        return q, f, page, dict(device=f["device"], event=f["event"], q=q)

    @app.route("/alerts")
    @login_required
    def alerts():
        q, f, page, kw = alert_query()
        info = page_info(db().alerts(count=True, **kw), page)
        rows = db().alerts(limit=PAGE_SIZE, offset=(info["page"] - 1) * PAGE_SIZE, **kw)
        return render_template("alerts.html", rows=rows, q=q, filters=f, info=info,
                               device_names=order, events=EVENTS)

    @app.route("/alerts.csv")
    @login_required
    def alerts_csv():
        _, _, _, kw = alert_query()
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["timestamp_utc", "device", "event", "details"])
        for r in db().alerts(limit=1_000_000, **kw):
            w.writerow([r["ts"], r["device"], r["event"], r["details"]])
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=netmon-alerts.csv"})

    # ----------------------------------------------------------------- reports
    def report_rows(range_name):
        period = RANGES[range_name][0]
        now = utcnow()
        rows = db().report(iso(now - period), iso(now))
        rows.sort(key=lambda r: order.index(r["device"]) if r["device"] in order else 999)
        return rows, iso(now - period), iso(now)

    @app.route("/reports")
    @login_required
    def reports():
        range_name, _ = pick_range("24h")
        rows, start, end = report_rows(range_name)
        return render_template("reports.html", rows=rows, range_name=range_name,
                               ranges=[r for r in RANGES if r != "1h"], start=start, end=end)

    @app.route("/reports.csv")
    @login_required
    def reports_csv():
        range_name, _ = pick_range("24h")
        rows, start, end = report_rows(range_name)
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["period_start_utc", "period_end_utc", "device", "ip", "type", "parent", "polls",
                    "availability_pct", "avg_rtt_ms", "max_rtt_ms", "avg_loss_pct", "incidents",
                    "downtime_s"])
        fmt = lambda v: "" if v is None else (f"{v:.2f}" if isinstance(v, float) else v)
        for r in rows:
            w.writerow([start, end, r["device"], r["ip"], r["type"], r["parent"] or "", r["polls"],
                        fmt(r["availability_pct"]), fmt(r["avg_rtt_ms"]), fmt(r["max_rtt_ms"]),
                        fmt(r["avg_loss_pct"]), r["incidents"], f"{r['downtime_s']:.0f}"])
        return Response(buf.getvalue(), mimetype="text/csv", headers={
            "Content-Disposition": f"attachment; filename=netmon-report-{range_name}.csv"})

    @app.template_filter("duration")
    def duration(seconds):
        seconds = int(seconds or 0)
        if seconds < 60:
            return f"{seconds}s"
        m, s = divmod(seconds, 60)
        if m < 60:
            return f"{m}m {s:02d}s"
        h, m = divmod(m, 60)
        if h < 48:
            return f"{h}h {m:02d}m"
        return f"{h // 24}d {h % 24}h"

    @app.template_filter("span")
    def span(start, end=None):
        b = datetime.fromisoformat(end) if end else utcnow()
        return duration((b - datetime.fromisoformat(start)).total_seconds())

    return app
