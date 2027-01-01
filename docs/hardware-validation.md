# Hardware validation

Status: **read-only operations, in-memory setting changes, FTP transfers, directory
synchronisation, C64 reset, pause and resume, and a guided firmware update from 3.15a to
3.16 are validated on one Ultimate II+.** The device stopped answering once during these
tests and the cause was not found (see below). Flash saves, drive mounts and running files
have not been tried on hardware, nor has any other model. Everything else is derived from the firmware
source ([protocol-research.md](protocol-research.md)) and exercised against the simulator.

## Results so far

Ultimate II+, firmware 3.15a, FPGA 125, no network password, 2027-01-01, u2pctl 0.1.0a1
and later development versions.

| Area | Observed |
| --- | --- |
| Discovery | answers a direct request and a broadcast; `product` carries name, version and FPGA |
| `info` | API version `0.1`; `product` is the bare name; commit hash and Ethernet MAC present, no `wifi_mac` |
| Configuration | 12 categories read; item details and wildcard patterns as described; an unmatched category answers 404 with an error text; the network password is an ordinary item |
| Unknown route or command | bare 404 without a body |
| Drives | `a`, `b`, and two more entries named `IEC Drive` and `Printer Emulation` with their own fields |
| FTP | `FEAT` lists `MLST` and `MLSD`; `LIST` shows `Mon DD  YYYY` for old files; the root lists `Flash`, `Temp` and the USB stick as `USB1` |
| File information | works with the path as one encoded element; with several elements the reported path loses its leading slash |
| Command socket | `identify` returns the menu header |
| Memory read | works |
| Backup, diff, restore `--dry-run` | backup has 12 categories without the password; diff against itself is empty |
| Update files | the `.u2p`, `.u64` and `.cfw` files of release 3.15a found on the stick parse as described; the `.u64` and the `.cfw` (family `U64MK2`) are refused for this device |
| Read-only hardware tests | 9 of 10 passed; the failure was the test's assumption that every drive has a bus id of 8 or more, since corrected |

### Changing operations

All of these pass, in two complete runs of the hardware suite and in separate step-by-step
runs:

| Test | Result |
| --- | --- |
| `machine pause`, then `resume` | passed; `info` unchanged and FTP usable while paused |
| `machine reset` | passed; the device stayed on the network with its settings |
| Change one setting in memory and restore it | passed |
| Invalid setting value | refused, nothing changed |
| FTP upload of a 4 KiB file to `/Temp`, read back, delete | passed |

### One unexplained hang

During the first run of the changing tests the device stopped answering ARP and every
service until it was power-cycled. Only the end of that run's output was kept; the counts
suggest it happened in the FTP upload test, after pause, resume, reset and the setting
tests had passed. It could not be reproduced afterwards:

- the same FTP command sequence one command at a time, with a health check after each
- the upload test on its own, and the whole suite in the original order
- pause, resume and reset, each followed by an FTP round trip and 12 to 20 s of monitoring
- a soak of 820 REST requests, 80 FTP sessions each with a listing, upload and delete, and
  three 8.7 MB downloads (about 450 KiB/s)

Firmware 3.16 contains several fixes for a device that stops answering, among them one
for a REST reset arriving while the menu opens (upstream pull request 1137) and one for
connection starvation (1140). Whether either is what happened here is not known.

### Firmware update from 3.15a to 3.16

| Step | Observed |
| --- | --- |
| `firmware check` | `UPDATE_AVAILABLE`, then `UP_TO_DATE` after the update |
| `firmware upgrade --version 3.16` | image downloaded and verified against the release tree, settings backed up, file staged in `/USB1/firmware/` and its read-back matched; status `AWAITING_MANUAL_UPDATE`; the device kept running 3.15a |
| Update run by hand from the menu, then power cycle | device reports `3.16`, FPGA 126 |
| `firmware verify --version 3.16` | `VERIFIED`; against the backup one value differs (`IEC Drive`: `Disabled` became `UCI Only`), three settings are new, none are gone |
| Read-only hardware tests on 3.16 | 10 of 10 passed |

The update file is named after a build (`update_v3.16-6-g…`); the device reports plain
`3.16`.

### Directory synchronisation

`files sync --pull` of a USB stick with 9 files (33.5 MB) transferred everything, and a
repeat transferred nothing. A push of two files into a new directory under `/Temp`,
one with a space in its name, was followed by a repeat that transferred nothing. Trees
with many files or directories have not been tried.

Differences from what the source suggested, now handled:

- Storage names vary (`USB1` here, `Usb0` in the firmware's own default paths), so the
  staging directory is detected instead of assumed.
- The software IEC drive and the printer appear in the drive list under display names.
  Whether `softiec` is accepted as a drive name in commands on this firmware is untested.

A sanitized capture of these responses is in
`tests/fixtures/contract/hardware_u2p_3.15a.json` and is used by the contract tests.

## Running the hardware tests

The tests in `tests/hardware` are excluded by default and never touch firmware or flash.

```console
export U2PCTL_HW_HOST=192.168.1.64
export U2PCTL_HW_PASSWORD=...              # only if the device has a network password
uv run pytest -m hardware tests/hardware                       # read-only
U2PCTL_HW_ALLOW_MUTATING=1 uv run pytest -m hardware tests/hardware
U2PCTL_HW_ALLOW_MUTATING=1 U2PCTL_HW_ALLOW_DISRUPTIVE=1 uv run pytest -m hardware tests/hardware
```

| Level | Enabled by | What it does |
| --- | --- | --- |
| read-only | `U2PCTL_HW_HOST` | version, info, configuration reads, drive list, discovery, FTP listing, command socket identify |
| mutating | `U2PCTL_HW_ALLOW_MUTATING=1` | changes one setting in memory and restores it; uploads and deletes a small file under `U2PCTL_HW_SCRATCH_DIR` (default `/Temp`) |
| disruptive | `U2PCTL_HW_ALLOW_DISRUPTIVE=1` | resets, pauses and resumes the C64 |

No test saves to flash, stages an update or power-cycles anything.

Non-standard ports and a longer timeout can be set with `U2PCTL_HW_HTTP_PORT`,
`U2PCTL_HW_FTP_PORT`, `U2PCTL_HW_TCP_PORT`, `U2PCTL_HW_DISCOVERY_PORT` and
`U2PCTL_HW_TIMEOUT`.

## Collecting real responses

`tests/hardware/capture.py` records read-only responses with MAC addresses, unique ids,
host names, addresses and secrets replaced by placeholders:

```console
uv run python tests/hardware/capture.py --host 192.168.1.64 --output capture-u2p-3.16.json
```

Check the file by eye before sharing it. Captures added under `tests/fixtures/contract`
must say in their `provenance` that they come from hardware, with model and firmware
version. All other fixtures are marked synthetic.

## Checklist

Each item is an open question from the protocol research, or a behaviour only the simulator
has confirmed. Record model, firmware version and date with each result.

| # | Check | How |
| --- | --- | --- |
| 1 | API version string per firmware version | `u2pctl info --json` |
| 2 | Form of `product` in `/v1/info` | same |
| 3 | `files` REST path accepted as one encoded element, also in sub-directories | `UltimateClient.file_info("/Usb0/dir/file.d64")` |
| 4 | Names with spaces, `+`, `&`, `%` and non-ASCII characters round-trip over REST and FTP | `files put`, `files ls`, `drives mount` |
| 5 | `machine reboot` keeps the network up | `machine reboot` then `info` |
| 6 | Network password visible in configuration reads | `config get "Network Settings" --show-secrets` |
| 7 | Wrong password: 403 on REST, 530 on FTP, closed command socket | `doctor` with a wrong password |
| 8 | `POST /v1/configs` applies valid items and reports invalid ones | `config import` with one bad value |
| 9 | Settings are lost at power-off unless saved | `config set`, power-cycle, `config get` |
| 10 | Discovery by broadcast and by address; behaviour with the ident service disabled | `discover`, `discover --target` |
| 11 | FTP: `MLSD` present, `LIST` date format, behaviour when storage is full | `files ls`, `files put` |
| 12 | Read-back of a staged update file matches (done on an Ultimate II+) | `firmware stage` |
| 13 | Manual update from a staged file, then `firmware verify` (done on an Ultimate II+, 3.15a to 3.16) | follow [firmware.md](firmware.md) |
| 14 | Command socket identify and authenticate on old firmware | `machine reset --legacy` |
| 15 | Ultimate 64, II+L and II: everything above that applies | |

Items 12 and 13 are the only ones involving a firmware file; item 13 is done by hand.
