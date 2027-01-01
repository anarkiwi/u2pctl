# Hardware validation

Status: **nothing in u2pctl has been validated on physical hardware.** Behaviour is derived
from the firmware source ([protocol-research.md](protocol-research.md)) and exercised
against the simulator, which is built from the same reading of the source.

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
version; all current fixtures are marked synthetic.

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
| 12 | Read-back of a staged update file matches | `firmware stage` |
| 13 | Manual update from a staged file, then `firmware verify` | follow [firmware.md](firmware.md) |
| 14 | Command socket identify and authenticate on old firmware | `machine reset --legacy` |
| 15 | Ultimate 64, II+L and II: everything above that applies | |

Items 12 and 13 are the only ones involving a firmware file; item 13 is done by hand.
