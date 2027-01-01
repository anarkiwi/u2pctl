# Security

## Reporting

Report vulnerabilities through GitHub's private vulnerability reporting on this repository
("Security" tab, "Report a vulnerability"). Please do not open a public issue.

## What to know before use

- **The device protocols are not encrypted.** REST, FTP, Telnet and the command socket send
  everything, including the network password, in clear text. Use u2pctl only on a network
  you trust. Do not expose an Ultimate to the internet.
- **The network password protects little.** Anyone who can observe the network can read it.
- **Firmware cannot be authenticated.** Upstream publishes no signatures or checksums.
  u2pctl checks downloads for transfer damage only and says so; see
  [docs/firmware.md](docs/firmware.md).

## What u2pctl does

- Passwords come from environment variables and are kept out of logs, error messages,
  `repr()` output, JSON output, inventory and, by default, configuration exports and
  backups.
- Files are written atomically and existing files are not overwritten without `--force`.
- Names received from a device are validated before they are used as local paths; release
  archives are checked for path traversal and implausible sizes, and only the selected
  file is extracted.
- Only read requests are retried.
- Destructive and multi-device changes require confirmation or `--yes`.
- No telemetry. The only connection outside your network is the release listing and
  download from GitHub for `firmware releases`, `check`, `download` and `upgrade`, unless
  `--offline` is given.
- The simulator listens on loopback unless told otherwise and has no authentication on its
  control port; do not bind it to a public interface.
