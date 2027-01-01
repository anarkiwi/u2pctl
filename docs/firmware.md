# Firmware

u2pctl finds, checks, downloads, inspects and stages firmware updates, and verifies the
result afterwards. It does not install them. The update is started and confirmed by a
person at the machine, because the firmware offers no network interface for it
(see [protocol-research.md](protocol-research.md#firmware-updates)).

A staged file is not an installed update. u2pctl reports `STAGED` or
`AWAITING_MANUAL_UPDATE` until the device itself reports the new version.

## Where releases come from

Official releases are zip archives in the upstream
[ultimate_releases](https://github.com/GideonZ/ultimate_releases) repository. u2pctl lists
that repository through the GitHub contents API and recognises these names:

| Archive | Contents |
| --- | --- |
| `ultimate_<version>.zip` | every product (3.10 and later) |
| `u2plus_<version>.zip` | Ultimate II+ |
| `u2pl_<version>.zip` | Ultimate II+L |
| `1541u2_<version>.zip` | Ultimate II |

Ignored on purpose: `latest_unofficial_*`, the core-versioned `u64_<core>.zip` archives and
everything else. Versions compare as upstream numbers them: `3.14d` is newer than `3.14`,
`3.10j` is older than `3.11`, and a `beta` is older than its release.

## Integrity: what is and is not checked

Upstream publishes neither checksums nor signatures, so **u2pctl cannot authenticate
firmware**. It does the following instead, and says so in its output:

- A download must match the size and git object id in the repository listing. This catches
  a damaged or truncated transfer. It comes from the same server as the file and proves
  nothing about authenticity.
- The SHA-256 of every archive is computed locally and stored in the cache manifest.
  A cached archive that no longer matches is refused.
- After staging, the file is read back from the device and compared by SHA-256.

## Choosing an image

An image is used only when all of these hold; otherwise the command fails with exit code 9:

1. The device reports a known model.
2. The archive contains exactly one file with that model's extension
   (`.u2p`, `.u2l`, `.u64`, `.ue2`).
3. The file has a well-formed container; for the multi-target container (`.cfw`) the
   product family in its header is the model's.

The Ultimate II is always refused: its two processor variants take different files and
look identical over the network. Archive entries with absolute paths, `..`, or an
implausible compression ratio are rejected, and only the chosen file is extracted.

## Commands

```console
u2pctl firmware current                      # installed version
u2pctl firmware releases                     # official releases
u2pctl --all firmware check                  # UP_TO_DATE / UPDATE_AVAILABLE per device
u2pctl firmware download 3.16                # into the cache, with SHA-256
u2pctl firmware inspect update.u2p --model u2p
u2pctl --device workshop firmware stage update.u2p
u2pctl --device workshop firmware upgrade --version 3.16
u2pctl --device workshop firmware verify --version 3.16
u2pctl --all firmware status
```

`--offline` on `releases`, `check`, `download` and `upgrade` uses only the cache.
`--stage-dir`, or `stage_dir` in the configuration file, selects the directory on the
device. Without it u2pctl uses `firmware/` on the device's only USB or SD storage and
refuses to guess when there are several or none.

## Guided upgrade

`firmware upgrade --version V` does, per device:

1. reads the installed version and model; skips a device that already runs `V`
2. finds release `V` and downloads the archive, or takes it from the cache
3. checks the download against the listing and records its SHA-256
4. selects and inspects the image for the model
5. saves a configuration backup under `--backup-dir`
6. uploads the image to the stage directory
7. reads it back and compares
8. records the state as `AWAITING_MANUAL_UPDATE` and prints what to do at the machine
9. with `--wait SECONDS`, polls until the device reports `V` or the time is up

Then a person runs the update from the Ultimate menu, confirms it, and power-cycles the
machine when the updater asks. u2pctl never power-cycles anything.

10. `firmware verify --version V` confirms the reported version and lists settings that
    differ from the backup, or that disappeared or appeared
11. `firmware status` shows where every device stands

The state is kept per device in the user state directory (`U2PCTL_STATE_DIR` overrides it),
so the steps can be run on different days and `upgrade` can be repeated safely.

| Status | Meaning |
| --- | --- |
| `UP_TO_DATE`, `UPDATE_AVAILABLE` | result of `check` |
| `DOWNLOADED` | archive is in the cache |
| `STAGED` | image is on the device and read back correctly |
| `AWAITING_MANUAL_UPDATE` | staged by `upgrade`; waiting for the person |
| `VERIFIED` | the device reports the target version |
| `FAILED` | `verify` found another version |
| `INCOMPATIBLE` | the image is not for this device; nothing was uploaded |
| `UNKNOWN` | nothing recorded, or the version could not be compared |

## Trying it without hardware

The simulator serves a synthetic release list and accepts synthetic images; see the demo in
the [README](../README.md#demo-without-hardware). `u2pctl simctl complete-update` plays the
person at the machine. Synthetic images contain a marker text and no code.
