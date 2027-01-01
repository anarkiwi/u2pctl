# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions
follow [PEP 440](https://peps.python.org/pep-0440/).

## Unreleased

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
