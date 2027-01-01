# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions
follow [PEP 440](https://peps.python.org/pep-0440/).

## 0.1.0

Validated on one Ultimate II+ with firmware 3.15a and 3.16, including a guided update
between them. See [docs/hardware-validation.md](docs/hardware-validation.md).

### Changed

- The firmware staging directory is detected from the device's storage listing instead of
  assuming `/Usb0/firmware`; `--stage-dir` and `stage_dir` still override it.

### Fixed

- The simulator no longer reports the Ultimate 64's "Interface Type" setting on cartridges.

### Added

- `files sync`: mirror a directory to or from the device, transferring only changes;
  `--trust-size` seeds its record for a stick filled on a computer.
- Contract tests against a sanitized capture from an Ultimate II+ with firmware 3.15a.

## 0.1.0a1

First alpha. Not validated on physical hardware.

### Added

- `UltimateClient` for the REST API, FTP transport, UDP discovery and command socket client.
- Command line: discovery, saved devices, info, inventory, doctor, configuration
  (get, set, export, import, apply, diff, save, reload, reset), backup and restore, files,
  drives, machine control, running files, firmware (current, releases, check, download,
  inspect, stage, upgrade, verify, status).
- Fleet operation with bounded concurrency, per-device results, dry run and stable exit
  codes.
- Device simulator (`u2pctl simulate`, `u2pctl simctl`) with fault injection.
