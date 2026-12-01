"""
Configuration loading and validation.

The configuration file (JSON) describes:
  - "settings": polling interval, thresholds and noise-reduction options
  - "devices":  the monitored devices, their checks and their upstream parent

Defaults follow the proposal: Table 2 (health thresholds), Table 3 (hysteresis
thresholds), Section 7.2 (packet-loss window), 8.2 (hysteresis, flap detection)
and 8.3 (dependency-aware suppression).
"""
import json
from dataclasses import dataclass, field

DEFAULT_SETTINGS = {
    "poll_interval_s": 10,
    "timeout_s": 2,
    "db_path": "netmon.db",
    # Dashboard logins live in their own file, so one account works for every
    # monitoring database (home test, lab, each comparison-test run).
    "users_db_path": "users.db",
    "snmp_community": "public",

    # Section 7.2: 10 echo requests per poll, loss judged over the last 10 polls.
    "pings_per_poll": 10,
    "loss_window_polls": 10,

    # Table 2 (enter) and Table 3 (clear) thresholds.
    "thresholds": {
        "latency_warn_ms": 100, "latency_warn_clear_ms": 80,
        "latency_crit_ms": 300, "latency_crit_clear_ms": 250,
        "loss_warn_pct": 2, "loss_warn_clear_pct": 1,
        "loss_crit_pct": 10, "loss_crit_clear_pct": 8,
        "tcp_slow_ms": 500,
        "http_slow_ms": 1000,
    },

    # Master switch for the ON/OFF comparison test. When false, every
    # noise-reduction option below is forced off (see Settings.effective()).
    "noise_reduction": True,
    "confirm_polls": 3,          # hysteresis: consecutive polls to confirm a change
    "band_hysteresis": True,     # hysteresis: separate clear thresholds (Table 3)
    "loss_sustain_polls": 3,     # loss must appear in >= N of the window's polls
    "flap_detection": True,
    "flap_window": 21,           # raw results kept for flap detection (as Nagios)
    "flap_start_pct": 20,
    "flap_stop_pct": 5,

    # Section 8.3. Kept ON in both runs of the comparison test.
    "dependency_suppression": True,

    # Measurements older than this are deleted (checked once an hour).
    "retention_days": 30,

    # E-mail alerts (SMTP). The password is NOT stored here: it is read from the
    # environment variable named in password_env when the monitor starts.
    "email": {
        "enabled": False,
        "smtp_host": "",
        "smtp_port": 587,
        "security": "starttls",          # "starttls", "ssl" or "none"
        "username": "",
        "password_env": "NETMON_SMTP_PASSWORD",
        "from": "",
        "to": [],
        "events": ["CRITICAL", "WARNING", "RECOVERED", "FLAP_START", "FLAP_STOP", "REBOOT"],
        "dashboard_url": "",             # optional link included in each e-mail
    },
}


class ConfigError(Exception):
    pass


@dataclass
class Device:
    name: str
    ip: str
    type: str = "host"
    parent: str = None
    ping: bool = True
    tcp: list = field(default_factory=list)      # ports
    http: list = field(default_factory=list)     # URLs
    snmp: bool = False


@dataclass
class Settings:
    values: dict

    def __getattr__(self, key):
        try:
            return self.values[key]
        except KeyError:
            raise AttributeError(key) from None

    @property
    def th(self):
        return self.values["thresholds"]

    def effective(self):
        """Return settings with noise reduction applied or stripped out.

        noise_reduction = false is the 'OFF' configuration of the comparison
        test: no confirmation, no clear bands, no loss sustain rule, no flap
        detection. Dependency suppression is deliberately left unchanged.
        """
        v = dict(self.values)
        if not v["noise_reduction"]:
            v.update(confirm_polls=1, band_hysteresis=False,
                     loss_sustain_polls=1, flap_detection=False)
        return Settings(v)


def _merge(defaults, overrides):
    out = dict(defaults)
    for k, v in (overrides or {}).items():
        if k not in defaults:
            raise ConfigError(f"unknown setting '{k}'")
        out[k] = _merge(defaults[k], v) if isinstance(defaults[k], dict) else v
    return out


def order_parents_first(devices):
    """Topological order: every parent comes before its children.

    Raises ConfigError on unknown parents or dependency loops."""
    by_name = {d.name: d for d in devices}
    for d in devices:
        if d.parent is not None and d.parent not in by_name:
            raise ConfigError(f"device '{d.name}' has unknown parent '{d.parent}'")
    ordered, done, visiting = [], set(), set()

    def visit(d):
        if d.name in done:
            return
        if d.name in visiting:
            raise ConfigError(f"dependency loop involving '{d.name}'")
        visiting.add(d.name)
        if d.parent:
            visit(by_name[d.parent])
        visiting.discard(d.name)
        done.add(d.name)
        ordered.append(d)

    for d in devices:
        visit(d)
    return ordered


def parse_config(raw):
    settings = Settings(_merge(DEFAULT_SETTINGS, raw.get("settings")))
    devices, seen = [], set()
    for i, d in enumerate(raw.get("devices", [])):
        if "name" not in d or "ip" not in d:
            raise ConfigError(f"device #{i + 1} needs 'name' and 'ip'")
        if d["name"] in seen:
            raise ConfigError(f"duplicate device name '{d['name']}'")
        seen.add(d["name"])
        unknown = set(d) - set(Device.__dataclass_fields__)
        if unknown:
            raise ConfigError(f"device '{d['name']}': unknown field(s) {sorted(unknown)}")
        devices.append(Device(**d))
    if not devices:
        raise ConfigError("no devices configured")
    if settings.confirm_polls < 1:
        raise ConfigError("confirm_polls must be at least 1")
    em = settings.email
    if em["enabled"]:
        missing = [k for k in ("smtp_host", "from") if not em[k]]
        if missing or not em["to"]:
            raise ConfigError("email is enabled but " + ", ".join(missing + ([] if em["to"] else ["to"]))
                              + " is not set")
        if em["security"] not in ("starttls", "ssl", "none"):
            raise ConfigError("email.security must be 'starttls', 'ssl' or 'none'")
        if isinstance(em["to"], str):
            em["to"] = [em["to"]]
    return settings, order_parents_first(devices)


def load_config(path):
    # utf-8-sig also accepts the byte-order mark that Notepad and PowerShell 5 add.
    with open(path, encoding="utf-8-sig") as f:
        return parse_config(json.load(f))
