# Automation

## Output

- `--json` prints exactly one JSON document on stdout. Progress, warnings and errors go to
  stderr. `--quiet` silences informational messages.
- With one target the document is the command's result. With `--all`, or several `--device`
  or `--host` options, it is

  ```json
  {
    "results": [
      {"device": "breadbin", "host": "192.168.1.66", "status": "ok", "data": {}},
      {"device": "c64c", "host": "192.168.1.65", "status": "failed",
       "error": "...", "error_type": "DeviceUnreachableError", "exit_code": 4}
    ],
    "summary": {"ok": 1, "failed": 1, "skipped": 0, "total": 2}
  }
  ```

  Results are sorted by device name.
- A failure of the whole command in JSON mode prints
  `{"error": {"type": "...", "message": "...", "exit_code": N}}` on stdout as well as the
  message on stderr.
- Passwords are never printed. Configuration exports leave them out unless
  `--include-secrets` is given.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | success |
| 1 | other error |
| 2 | usage or configuration error (unknown device, bad option, refused confirmation) |
| 3 | some devices succeeded and some failed |
| 4 | device unreachable or timed out; also: every device failed, for different reasons |
| 5 | wrong or missing network password |
| 6 | not supported by this model or firmware |
| 7 | the device answered with an error |
| 8 | verification failed (read-back, checksum, version) |
| 9 | firmware image not compatible |
| 10 | differences found (`config diff --exit-code`, `firmware check --exit-code`) |

When every device fails in the same way the exit code is that failure's code.

## Non-interactive use

- Commands never prompt when stdin is not a terminal. A command that needs confirmation
  fails with exit code 2 unless `--yes` is given.
- Confirmation is needed for destructive single-device commands (`files rm`, `restore`,
  `config reload`, `config reset`) and for every changing command that targets more than
  one device.
- `--dry-run` shows what a changing command would do and changes nothing.
- A changing command never runs against devices that were merely discovered. Targets come
  from `--host`, `--device`, `--all` (every saved device) or the configured default.

## Configuration and environment

| Variable | Purpose |
| --- | --- |
| `U2PCTL_CONFIG` | configuration file (default: platform configuration directory, `u2pctl/config.toml`) |
| `U2PCTL_PASSWORD` | network password for devices without `password_env` |
| `U2PCTL_CACHE_DIR` | firmware cache |
| `U2PCTL_STATE_DIR` | upgrade state |
| `U2PCTL_RELEASES_URL` | release listing to use instead of the upstream repository |
| `NO_COLOR` | same as `--no-color` |

See [examples/fleet.toml](../examples/fleet.toml) for the file format. Prefer
`password_env` (the name of a variable) over `password` in the file.

## Fleet behaviour

- At most `concurrency` devices are handled at once (default 3); operations on one device
  never overlap.
- An unreachable device fails on its own after `--timeout` seconds and does not hold up the
  others.
- Only `GET` requests are retried. A request that changes something is sent once.

## Examples

```console
# Inventory as JSON, one line per device
u2pctl --all inventory --json | jq -c '.results[] | {device, fw: .data.firmware_version}'

# Fail a CI job when a cartridge drifts from the standard
u2pctl --all config diff standard.json --exit-code

# Nightly backups
u2pctl --all backup --output-dir "backups/$(date -u +%F)" --quiet

# Roll out a setting everywhere, keep it across power cycles
u2pctl --all config apply standard.json --save --yes
```
