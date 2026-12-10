import json
import os
import subprocess
import sys
import tempfile
import unittest

import unitlint

GOOD = """[Unit]
Description=Example web service
After=network-online.target

[Service]
Type=simple
User=www-data
ExecStart=/usr/bin/env python3 /srv/app/main.py
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
"""


class ParseTests(unittest.TestCase):
    def test_sections_and_values(self):
        unit = unitlint.parse("a.service", GOOD)
        self.assertEqual(unit.get("Unit", "Description"), "Example web service")
        self.assertEqual(unit.get("Service", "RestartSec"), "2")
        self.assertTrue(unit.has_section("Install"))

    def test_comments_are_skipped(self):
        unit = unitlint.parse("a.service", "# top\n;also a comment\n[Unit]\nDescription=x\n")
        self.assertEqual(unit.get("Unit", "Description"), "x")
        self.assertEqual(unit.parse_errors, [])

    def test_continuation_lines_join(self):
        text = "[Service]\nExecStart=/usr/bin/env \\\n    python3 -V\n"
        unit = unitlint.parse("a.service", text)
        self.assertEqual(unit.get("Service", "ExecStart"), "/usr/bin/env python3 -V")

    def test_line_numbers_are_kept(self):
        unit = unitlint.parse("a.service", "[Unit]\nDescription=x\n\n[Service]\nUser=nobody\n")
        self.assertEqual(unit.entries("Service")[0][2], 5)

    def test_directive_before_section_is_a_parse_error(self):
        unit = unitlint.parse("a.service", "Description=orphan\n")
        self.assertEqual(unit.parse_errors[0][0], 1)
        self.assertIn("outside any section", unit.parse_errors[0][1])


class CheckTests(unittest.TestCase):
    def checks(self, text, path="a.service"):
        return {f.check for f in unitlint.check_unit(unitlint.parse(path, text))}

    def test_clean_unit_has_no_findings(self):
        self.assertEqual(self.checks(GOOD), set())

    def test_missing_execstart_is_an_error(self):
        found = unitlint.check_unit(unitlint.parse("a.service", "[Service]\nUser=app\n"))
        errors = [f for f in found if f.check == "missing_execstart"]
        self.assertEqual(errors[0].severity, "error")

    def test_relative_execstart_is_an_error(self):
        found = self.checks("[Service]\nExecStart=python3 app.py\nUser=app\n")
        self.assertIn("exec_not_absolute", found)

    def test_dash_prefixed_absolute_execstart_is_fine(self):
        found = self.checks("[Service]\nExecStart=-/usr/bin/false\nUser=app\n")
        self.assertNotIn("exec_not_absolute", found)

    def test_missing_user_warns_about_root(self):
        found = unitlint.check_unit(unitlint.parse("a.service", "[Service]\nExecStart=/bin/true\n"))
        self.assertIn("runs_as_root", {f.check for f in found})

    def test_restart_without_restartsec(self):
        found = self.checks("[Service]\nExecStart=/bin/true\nUser=app\nRestart=always\n")
        self.assertIn("restart_without_delay", found)

    def test_restart_with_restartsec_is_quiet(self):
        found = self.checks("[Service]\nExecStart=/bin/true\nUser=app\nRestart=always\nRestartSec=5\n")
        self.assertNotIn("restart_without_delay", found)

    def test_oneshot_with_restart_always_is_an_error(self):
        text = "[Service]\nType=oneshot\nExecStart=/bin/true\nUser=app\nRestart=always\nRestartSec=5\n"
        found = [f for f in unitlint.check_unit(unitlint.parse("a.service", text))
                 if f.check == "oneshot_restart_conflict"]
        self.assertEqual(found[0].severity, "error")

    def test_bad_boolean_is_an_error(self):
        found = self.checks("[Service]\nExecStart=/bin/true\nUser=app\nRemainAfterExit=maybe\n")
        self.assertIn("bad_boolean", found)

    def test_duplicate_key_warns(self):
        found = self.checks("[Service]\nExecStart=/bin/true\nUser=app\nUser=other\n")
        self.assertIn("duplicate_key", found)

    def test_unknown_key_warns(self):
        found = self.checks("[Service]\nExecStart=/bin/true\nUser=app\nExecStrat=/bin/true\n")
        self.assertIn("unknown_key", found)

    def test_missing_description_warns(self):
        found = self.checks("[Service]\nExecStart=/bin/true\nUser=app\n")
        self.assertIn("missing_description", found)

    def test_missing_install_target_warns(self):
        found = self.checks("[Unit]\nDescription=x\n[Service]\nExecStart=/bin/true\nUser=app\n")
        self.assertIn("no_install_target", found)

    def test_socket_unit_skips_service_checks(self):
        found = self.checks("[Unit]\nDescription=x\n[Socket]\nListenStream=8080\n[Install]\nWantedBy=sockets.target\n", "a.socket")
        self.assertEqual(found, set())


class CliTests(unittest.TestCase):
    def run_cli(self, text, *args, name="a.service"):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, name)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            return subprocess.run([sys.executable, "unitlint.py", path] + list(args),
                                  capture_output=True, text=True)

    def test_json_output_shape(self):
        result = self.run_cli("[Service]\nExecStart=/bin/true\n", "--json")
        payload = json.loads(result.stdout)
        self.assertTrue(payload)
        self.assertEqual(set(payload[0]), {"path", "line", "check", "severity", "message"})

    def test_exit_code_is_one_on_error(self):
        self.assertEqual(self.run_cli("[Service]\nExecStart=/bin/true\nUser=app\n").returncode, 0)
        self.assertEqual(self.run_cli("[Service]\nExecStart=relative/path\nUser=app\n").returncode, 1)

    def test_exit_code_is_zero_on_clean_unit(self):
        self.assertEqual(self.run_cli(GOOD).returncode, 0)

    def test_min_severity_filters_output(self):
        result = self.run_cli("[Service]\nExecStart=/bin/true\n", "--min-severity", "error", "--json")
        self.assertEqual(json.loads(result.stdout), [])


if __name__ == "__main__":
    unittest.main()
