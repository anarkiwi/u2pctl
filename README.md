# u2pctl

Command line tool and Python library for managing Gideon's 1541 Ultimate-II+ cartridges
over Ethernet: discovery, inventory, configuration backup and deployment, file transfer,
drive and machine control, and firmware update preparation, for one device or many.
It includes a simulator, so everything can be tried without hardware.

**Status: beta.** Validated on one Ultimate II+ (firmware 3.15a and 3.16), including a
guided firmware update; flash saves, drive mounts, running files and every other model
are derived from the firmware source and tested against the simulator only. See
[docs/hardware-validation.md](docs/hardware-validation.md).

## Supported hardware

The target is the Ultimate II+ with firmware 3.11 or later. The Ultimate II+L, Ultimate II
and Ultimate 64 family speak the same protocols and are handled where their capabilities
are known. Details: [docs/compatibility.md](docs/compatibility.md).

## Safety

- The Ultimate's protocols are unencrypted and its password travels in clear text. Use
  u2pctl on a trusted network only. See [SECURITY.md](SECURITY.md).
- u2pctl does not flash firmware. It stages the update file; a person starts and confirms
  the update at the machine.
- Configuration changes are not transactional. u2pctl reads every change back and reports
  exactly what was applied.
- Changes to several devices need explicit targets and `--yes`; `--dry-run` previews them.

## Installation

```console
pipx install u2pctl        # or: uv tool install u2pctl, pip install u2pctl
u2pctl --help
python -m u2pctl --help
```

Python 3.11 or later. No root, no daemon, no Docker.

## Quick start

```console
u2pctl discover
u2pctl devices add workshop 192.168.1.64
u2pctl --device workshop info
u2pctl --device workshop config get "Drive A Settings"
u2pctl --device workshop backup
u2pctl --host 192.168.1.64 drives mount a /Usb0/games/disk1.d64
```

A network password is taken from the environment: `U2PCTL_PASSWORD`, or per device the
variable named by `password_env` in the configuration file.

## Commands

Global options may be placed anywhere: `--host`, `--device`, `--all`, `--config`,
`--timeout`, `--json`, `--quiet`, `--verbose`, `--no-color`, `--dry-run`, `--yes`.

| Command | Purpose |
| --- | --- |
| `discover` | find devices by UDP broadcast, or ask given addresses |
| `devices list\|add\|remove` | saved devices |
| `info`, `inventory`, `doctor` | identity, capabilities and drives, connectivity diagnosis |
| `config list\|get\|set\|save\|reload\|reset` | settings in memory and in flash |
| `config export\|import\|apply\|diff` | settings as files: export, deploy, compare |
| `backup`, `restore` | versioned configuration backups |
| `files ls\|get\|put\|download\|upload\|sync\|mkdir\|rm\|mv` | storage, over FTP |
| `drives list\|mount\|eject\|unlink\|reset\|on\|off\|mode` | emulated drives |
| `machine reset\|reboot\|pause\|resume\|poweroff\|menu` | the connected C64 |
| `run FILE` | run a PRG, CRT, SID or MOD, local or on the device |
| `firmware current\|releases\|check\|download\|inspect\|stage\|upgrade\|verify\|status` | see [docs/firmware.md](docs/firmware.md) |
| `simulate`, `simctl` | the simulator and its controls |

`machine reset` and `machine reboot` act on the C64. Neither restarts the Ultimate itself;
only a power cycle does.

## Several devices

```toml
# u2pctl devices list --json shows where this file lives; see examples/fleet.toml
[defaults]
timeout = 5
concurrency = 3

[devices.workshop]
host = "192.168.1.64"

[devices.c64c]
host = "192.168.1.65"
password_env = "U2P_C64C_PASSWORD"
```

```console
u2pctl --all inventory
u2pctl --device workshop --device c64c firmware current
u2pctl --all config diff standard.json
u2pctl --all config apply standard.json --dry-run
```

A device that does not answer fails on its own; the others continue. The exit code tells
full success, partial failure and total failure apart.

## Backup and restore

```console
u2pctl --all backup --output-dir backups
u2pctl --device workshop restore backups/workshop/backup.json --dry-run
u2pctl --device workshop restore backups/workshop/backup.json --save --yes
```

Backups are JSON with a schema version, timestamp, model, identity and firmware version.
They contain settings only, not files or firmware. Passwords are left out by default.
`config apply` skips host names, unique ids and network addresses so that one file can be
deployed to every cartridge; `restore` includes them only on the device the backup came from.

## Synchronising storage

```console
u2pctl --device workshop files sync ./stick /Usb0/ --dry-run
u2pctl --device workshop files sync ./stick /Usb0/
u2pctl --device workshop files sync ./stick-backup /Usb0/ --pull
```

`files sync` mirrors a directory to the device, or back with `--pull`, and transfers only
files that changed. The device cannot compute checksums and its clock is unreliable, so a
manifest on the local side records each transferred file's SHA-256 with the size and time
both sides then report; a file is skipped while both still match. Files missing on the
source side are reported, and removed only with `--delete`. After filling a stick on a
computer, `--trust-size` records files of equal size as identical without reading them
back. Empty directories are not
mirrored. A change on the device that keeps a file's size and time goes unnoticed.
Directory listings are slow on the device, so a push lists each directory once, and again
only if it wrote into it. Finished files are recorded as the run goes, so an interrupted
sync resumes.

## Firmware

```console
u2pctl --all firmware check
u2pctl --device breadbin firmware upgrade --version 3.16
# at the machine: run the staged file from the Ultimate menu, confirm, power-cycle
u2pctl --device breadbin firmware verify --version 3.16
```

Upstream publishes no checksums or signatures, so downloads are checked for transfer damage
only. Full description: [docs/firmware.md](docs/firmware.md).

## Demo without hardware

```console
u2pctl simulate --fleet demo --write-config demo.toml &
export U2PCTL_CONFIG=demo.toml
export U2PCTL_RELEASES_URL=...          # "releases_url" from the line simulate printed
u2pctl discover
u2pctl --all inventory
u2pctl --device workshop config export standard.json
u2pctl --all config diff standard.json
u2pctl --all firmware check
```

This starts three simulated cartridges on loopback ports: two on firmware 3.16, one on
3.14d, two of them with drifted drive settings, plus a synthetic release list in which 3.16
is the newest version. [examples/demo.sh](examples/demo.sh) runs the whole tour, including
a simulated manual update. Simulator only: `u2pctl simctl fault`, `power`,
`complete-update`; `u2pctl simctl faults` lists the failures that can be injected.

The simulator approximates the firmware: it implements the protocols as read from the
source, keeps storage in a temporary directory, and does not emulate a C64, drive
mechanics, Telnet, or firmware code. Its update images are synthetic markers.

## JSON and exit codes

`--json` prints one JSON document on stdout; diagnostics go to stderr. Exit codes are
stable: 0 success, 3 partial fleet failure, 4 unreachable, 5 authentication, and more.
Full list and the JSON shapes: [docs/automation.md](docs/automation.md).

## Python API

```python
from u2pctl import UltimateClient, discover

for device in discover().devices:
    with UltimateClient(device.address) as ultimate:
        print(ultimate.info().firmware_version, [d.image_file for d in ultimate.drives()])
```

Reference: [docs/python-api.md](docs/python-api.md).

## Development

```console
uv sync
uv run pytest -n auto --dist=worksteal
uv run ruff check . && uv run ruff format --check .
uv run mypy src
uv build
```

See [CONTRIBUTING.md](CONTRIBUTING.md). Protocol sources and open questions:
[docs/protocol-research.md](docs/protocol-research.md).

## Troubleshooting

- `u2pctl --host ADDRESS doctor` probes every service and says what is wrong.
- Nothing found by `discover`: broadcasts do not cross routers; try
  `discover --target ADDRESS`. The ident service exists from firmware 3.11 and can be
  switched off in the Ultimate's network settings.
- Exit code 5: set the network password through the environment.
- Exit code 6: the device's model or firmware does not offer the operation.
- `--verbose` prints protocol diagnostics on stderr, without passwords.

## Known limitations

- Hardware validation covers one Ultimate II+ only. The device stopped responding once
  during testing, for a reason that was not found. See
  [docs/hardware-validation.md](docs/hardware-validation.md).
- No unattended firmware installation, and no remote restart of the Ultimate itself.
- No Telnet client: the remote menu is interactive; use `telnet ADDRESS`.
- Ultimate 64 data streams and debug register are not wrapped.
- Ultimate 64 core-versioned release archives are not listed.
- IPv4 only, as the firmware.
- Continuous integration runs on Linux only.

## Licence

Apache-2.0, see [LICENSE](LICENSE). Not affiliated with Gideon's Logic.
