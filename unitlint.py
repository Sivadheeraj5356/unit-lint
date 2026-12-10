"""unit-lint - a small linter for systemd unit files.

Reads .service, .socket and .timer units, reports the problems that most often
break a unit at start-up or leave it running with the wrong privileges, and can
emit JSON for CI use. Pure standard library: it never talks to systemd, needs no
root and changes nothing on disk.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

SEVERITIES = ("error", "warning", "info")
_RANK = {name: index for index, name in enumerate(SEVERITIES)}

BOOL_KEYS = {"RemainAfterExit", "RefuseManualStart", "RefuseManualStop"}
BOOL_VALUES = {"yes", "no", "true", "false", "1", "0", "on", "off"}

KNOWN_KEYS = {
    "Unit": {
        "Description", "Documentation", "Requires", "Wants", "BindsTo", "PartOf",
        "After", "Before", "Conflicts", "OnFailure", "ConditionPathExists",
        "ConditionFileNotEmpty", "AssertPathExists", "StartLimitIntervalSec",
        "StartLimitBurst", "RequiresMountsFor", "DefaultDependencies",
    },
    "Service": {
        "Type", "ExecStart", "ExecStartPre", "ExecStartPost", "ExecStop",
        "ExecReload", "Restart", "RestartSec", "User", "Group",
        "WorkingDirectory", "Environment", "EnvironmentFile", "StandardOutput",
        "StandardError", "RemainAfterExit", "TimeoutStartSec", "TimeoutStopSec",
        "KillSignal", "KillMode", "PrivateTmp", "ProtectSystem", "ProtectHome",
        "NoNewPrivileges", "ReadWritePaths", "LimitNOFILE", "RuntimeDirectory",
        "StateDirectory", "RefuseManualStart", "RefuseManualStop",
    },
    "Socket": {
        "ListenStream", "ListenDatagram", "Accept", "SocketMode",
        "Service", "SocketUser", "SocketGroup",
    },
    "Timer": {"OnCalendar", "OnBootSec", "OnUnitActiveSec", "Persistent", "Unit"},
    "Install": {"WantedBy", "RequiredBy", "Alias", "Also"},
}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    check: str
    severity: str
    message: str

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "line": self.line,
            "check": self.check,
            "severity": self.severity,
            "message": self.message,
        }


@dataclass
class Unit:
    path: str
    sections: dict = field(default_factory=dict)
    parse_errors: list = field(default_factory=list)

    def get(self, section: str, key: str):
        value = None
        for name, text, _line in self.sections.get(section, []):
            if name == key:
                value = text
        return value

    def entries(self, section: str):
        return list(self.sections.get(section, []))

    def has_section(self, section: str) -> bool:
        return bool(self.sections.get(section))


def parse(path: str, text: str) -> Unit:
    """Parse unit-file text into a Unit, keeping line numbers for every directive."""
    unit = Unit(path=path)
    section = None
    key = None
    start = 0
    buffer = ""

    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip()

        if key is not None:
            piece = line.strip()
            if piece.endswith("\\"):
                buffer += piece[:-1].rstrip() + " "
                continue
            unit.sections[section].append((key, (buffer + piece).strip(), start))
            key, buffer = None, ""
            continue

        stripped = line.strip()
        if not stripped or stripped[0] in "#;":
            continue

        if stripped.startswith("[") and stripped.endswith("]"):
            name = stripped[1:-1].strip()
            if not name:
                unit.parse_errors.append((lineno, "empty section name"))
                section = None
            else:
                section = name
                unit.sections.setdefault(section, [])
            continue

        if section is None:
            unit.parse_errors.append((lineno, "directive outside any section"))
            continue

        if "=" not in stripped:
            unit.parse_errors.append(
                (lineno, "line is neither a section header nor a Key=Value directive")
            )
            continue

        name, _, value = stripped.partition("=")
        name, value = name.strip(), value.strip()
        if not name:
            unit.parse_errors.append((lineno, "directive has no key"))
            continue
        if value.endswith("\\"):
            key, start, buffer = name, lineno, value[:-1].rstrip() + " "
            continue
        unit.sections[section].append((name, value, lineno))

    if key is not None:
        unit.sections[section].append((key, buffer.strip(), start))
    return unit


def _kind(path: str) -> str:
    name = Path(path).name
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[1]


def _exec_path_ok(value: str) -> bool:
    text = value.strip()
    while text and text[0] in "-@+!:":
        text = text[1:]
    return bool(text) and text.startswith("/")


def _check_service(unit: Unit) -> list:
    out = []
    stype = (unit.get("Service", "Type") or "simple").strip()
    exec_start = unit.get("Service", "ExecStart")

    if not exec_start:
        out.append(Finding(unit.path, 1, "missing_execstart", "error",
                           "[Service] has no ExecStart="))
    else:
        for name, value, line in unit.entries("Service"):
            if name == "ExecStart" and not _exec_path_ok(value):
                out.append(Finding(unit.path, line, "exec_not_absolute", "error",
                                   "ExecStart must be an absolute path: %r" % value))

    if not (unit.get("Service", "User") or "").strip():
        out.append(Finding(unit.path, 1, "runs_as_root", "warning",
                           "[Service] sets no User=, so the unit runs as root"))

    restart = (unit.get("Service", "Restart") or "").strip()
    if restart in {"always", "on-failure", "on-abnormal", "on-abort"} \
            and not unit.get("Service", "RestartSec"):
        out.append(Finding(unit.path, 1, "restart_without_delay", "warning",
                           "Restart=%s with no RestartSec=, so a crashing unit can "
                           "restart in a tight loop" % restart))

    if stype == "oneshot" and restart in {"always", "on-success"}:
        out.append(Finding(unit.path, 1, "oneshot_restart_conflict", "error",
                           "Type=oneshot with Restart=%s is rejected by systemd" % restart))

    for name, value, line in unit.entries("Service"):
        if name in BOOL_KEYS and value.strip().lower() not in BOOL_VALUES:
            out.append(Finding(unit.path, line, "bad_boolean", "error",
                               "%s=%s is not a boolean; use yes or no" % (name, value)))
    return out


def check_unit(unit: Unit) -> list:
    out = []
    for line, message in unit.parse_errors:
        out.append(Finding(unit.path, line, "parse_error", "error", message))

    for section, entries in unit.sections.items():
        if section not in KNOWN_KEYS:
            line = entries[0][2] if entries else 1
            out.append(Finding(unit.path, line, "unknown_section", "warning",
                               "unknown section [%s]" % section))
            continue
        for name, _value, line in entries:
            if name not in KNOWN_KEYS[section]:
                out.append(Finding(unit.path, line, "unknown_key", "warning",
                                   "%s is not a recognised [%s] directive" % (name, section)))

    for section, entries in unit.sections.items():
        seen = {}
        for name, _value, line in entries:
            if name in seen:
                out.append(Finding(unit.path, line, "duplicate_key", "warning",
                                   "%s is set twice in [%s]; the last value wins "
                                   "(first set on line %d)" % (name, section, seen[name])))
            else:
                seen[name] = line

    if not (unit.get("Unit", "Description") or "").strip():
        out.append(Finding(unit.path, 1, "missing_description", "warning",
                           "[Unit] has no Description=, which is what systemctl and "
                           "journalctl show in status output"))

    kind = _kind(unit.path)
    if kind == "service":
        out.extend(_check_service(unit))
    if kind in {"service", "socket", "timer"}:
        if not (unit.get("Install", "WantedBy") or unit.get("Install", "RequiredBy")):
            out.append(Finding(unit.path, 1, "no_install_target", "warning",
                               "no [Install] WantedBy= or RequiredBy=, so "
                               "'systemctl enable' has nothing to link"))
    return out


def lint(paths: Iterable) -> list:
    findings = []
    for path in paths:
        text = Path(path).read_text(encoding="utf-8")
        findings.extend(check_unit(parse(str(path), text)))
    findings.sort(key=lambda f: (f.path, f.line, _RANK[f.severity], f.check))
    return findings


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="unit-lint", description="Lint systemd unit files.")
    parser.add_argument("paths", nargs="+", help="unit files to lint")
    parser.add_argument("--json", action="store_true", help="emit findings as JSON")
    parser.add_argument("--min-severity", choices=SEVERITIES, default="info",
                        help="only print findings at this severity or worse")
    args = parser.parse_args(argv)

    findings = lint(args.paths)
    shown = [f for f in findings if _RANK[f.severity] <= _RANK[args.min_severity]]

    if args.json:
        print(json.dumps([f.as_dict() for f in shown], indent=2))
    else:
        for f in shown:
            print("%s:%d: %s: %s: %s" % (f.path, f.line, f.severity, f.check, f.message))
        errors = sum(1 for f in findings if f.severity == "error")
        warnings = sum(1 for f in findings if f.severity == "warning")
        print("%d finding(s): %d error, %d warning" % (len(shown), errors, warnings))

    return 1 if any(f.severity == "error" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
