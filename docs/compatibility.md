# Compatibility

Status words: **simulated** means exercised by the test suite against the simulator and
derived from the firmware source; **expected** means the same code path should work
according to the source but has no model-specific test; **no** means the device does not
offer it. On hardware, only part of this has been validated, on one Ultimate II+ with
firmware 3.15a and 3.16: see [hardware-validation.md](hardware-validation.md).

## Models

| Feature | Ultimate II+ | Ultimate II+L | Ultimate II | Ultimate 64 / Elite / Elite II |
| --- | --- | --- | --- | --- |
| Discovery, info, inventory | simulated | expected | expected | simulated |
| Configuration read, write, backup, restore | simulated | expected | expected | expected |
| Files over FTP | simulated | expected | expected | expected |
| Drives: mount, eject, reset, on, off | simulated | expected | expected | expected |
| Drive mode 1571 / 1581 | simulated | expected | no | expected |
| Machine reset, reboot, pause, resume, menu | simulated | expected | expected | expected |
| Machine power off | no | no | no | simulated |
| Run PRG, CRT, SID, MOD | simulated | expected | expected | expected |
| Firmware check, download, inspect | simulated | expected | check and inspect only | expected |
| Firmware staging | simulated | expected | refused | expected |
| Data streams, debug register | no | no | no | not wrapped |

The Ultimate II has two processor variants that take different update files and cannot be
told apart over the network, so u2pctl refuses to choose an image for it.
Ultimate 64 release archives are versioned by FPGA core and are not listed by
`firmware releases`; a downloaded image can still be inspected and staged with `--file`.

## Firmware versions

| Firmware | REST, discovery | Network password | Notes |
| --- | --- | --- | --- |
| before 3.11 | no | no | only FTP, Telnet and the command socket exist; u2pctl `files` works, the rest reports the device as unreachable over REST |
| 3.11 | yes | no | |
| 3.12 – 3.14 | yes | yes | services can be switched off individually |
| 3.15 and later | yes | yes | `info` also reports commit hash and MAC addresses |

u2pctl reads the version from the device and refuses operations a version cannot perform
(`exit 6`) instead of sending them. A capability is reported as unknown, and attempted,
when the version string cannot be parsed.

## Host platforms

The code uses only portable Python and is intended for Linux, macOS and Windows. Continuous
integration runs on Linux with Python 3.11 to 3.14; macOS and Windows are not tested.
