# unit-lint

A small linter for systemd unit files. It reads `.service`, `.socket` and `.timer`
units, reports the problems that most often break a unit at start-up or leave it
running with more privilege than it needs, and exits non-zero when it finds an
error, so it drops into CI or a pre-commit hook unchanged.

Plain Python, standard library only. It never talks to systemd, needs no root and
writes nothing.

## Why

Most unit-file mistakes are quiet. A missing `ExecStart` fails at start, a relative
path fails in a different way depending on the working directory, `Restart=always`
without `RestartSec` turns a crash into a restart storm, and a service with no
`User=` runs as root. None of these need a daemon or a container to catch: they are
all visible in the text of the unit, so a linter is enough.

`systemd-analyze verify` is the authority on unit validity. This tool covers a
smaller, deliberately opinionated set of checks and explains each one.

## What it checks

| Check | Severity | What it catches |
| --- | --- | --- |
| `parse_error` | error | A directive outside any section, an empty section name, a line that is neither a section header nor `Key=Value` |
| `missing_execstart` | error | A service with no `ExecStart=` |
| `exec_not_absolute` | error | `ExecStart=` that does not start with `/` after any `-`, `@`, `+`, `!` or `:` prefix |
| `oneshot_restart_conflict` | error | `Type=oneshot` with `Restart=always` or `on-success`, which systemd rejects |
| `bad_boolean` | error | A boolean directive set to something that is not yes/no/true/false/1/0/on/off |
| `missing_description` | warning | No `[Unit] Description=`, which is what `systemctl status` shows |
| `runs_as_root` | warning | No `[Service] User=`, so the unit runs as root |
| `restart_without_delay` | warning | `Restart=` set with no `RestartSec=`, so a crash loops |
| `duplicate_key` | warning | The same directive twice in one section, where the last value silently wins |
| `unknown_key` | warning | A directive that is not in the section's whitelist, usually a typo (`ExecStrat`) |
| `unknown_section` | warning | A section name that systemd does not know |
| `no_install_target` | warning | No `[Install] WantedBy=` or `RequiredBy=`, so `systemctl enable` has nothing to link |

## Usage

```console
$ python3 unitlint.py fixtures/clean.service
0 finding(s): 0 error, 0 warning

$ python3 unitlint.py fixtures/risky.service
fixtures/risky.service:1: warning: missing_description: ...
fixtures/risky.service:6: error: exec_not_absolute: ExecStart must be an absolute path: 'python3 worker.py'
fixtures/risky.service:8: error: bad_boolean: RemainAfterExit=sometimes is not a boolean; use yes or no
...
$ echo $?
1
```

JSON for CI:

```console
$ python3 unitlint.py /etc/systemd/system/*.service --json --min-severity error
```

Every finding carries `path`, `line`, `check`, `severity` and `message`. The exit
code is 1 when any finding is an error, whatever `--min-severity` hides from the
output.

## Tests

```console
$ python3 -m unittest -v test_unitlint.py
Ran 23 tests ... OK
```

The suite covers the parser (sections, comments, line continuations, line numbers,
orphan directives), each check's positive and negative case, and the CLI contract
(JSON shape, filtering, exit codes).

## Limits, stated plainly

- The directive whitelists cover the keys I have actually seen in service, socket,
  timer and install sections. A real directive outside them is reported as
  `unknown_key`, so treat that check as a prompt to look, not a verdict.
- No check needs or reads the running system, so nothing here says whether a unit
  will start on your machine. `systemd-analyze verify` does that.
- `After=network.target` versus `network-online.target` is a real ordering bug in
  many units, and it is not checked here, because deciding which one a service
  needs is a judgement about the program.

This is a small, self-contained sample written to be read in one sitting, not a
production tool.
