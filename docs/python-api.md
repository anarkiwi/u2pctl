# Python API

The library has no dependency on the command line. Everything below is importable from
`u2pctl` or the named module. All errors derive from `u2pctl.UltimateError`; see
`u2pctl.exceptions`.

## One device

```python
from u2pctl import UltimateClient

with UltimateClient("192.168.1.64", password=None, timeout=5.0) as ultimate:
    info = ultimate.info()
    print(info.product, info.firmware_version, info.model)

    ultimate.config_category("Drive A Settings")  # {"Drive": "Enabled", ...}
    ultimate.config_set("Drive A Settings", "Drive Bus ID", 9)
    ultimate.config_save_to_flash()

    for drive in ultimate.drives():
        print(drive.name, drive.enabled, drive.image_file)
    ultimate.drive_mount("a", "/Usb0/games/disk1.d64", mode="readonly")

    ultimate.machine("reset")
    ultimate.run("/Usb0/demo.prg")

    with ultimate.ftp() as ftp:
        ftp.upload("local.d64", "/Usb0/disks/local.d64", verify=True)
        for entry in ftp.listdir("/Usb0/disks"):
            print(entry.name, entry.size)
```

`UltimateClient` methods map one to one onto device operations:

| Area | Methods |
| --- | --- |
| Identity | `api_version`, `info` |
| Configuration | `config_categories`, `config_category`, `config_details`, `config_all`, `config_set`, `config_apply`, `config_save_to_flash`, `config_load_from_flash`, `config_reset_to_default` |
| Drives | `drives`, `drive_mount`, `drive_mount_upload`, `drive_command`, `drive_set_mode`, `drive_load_rom` |
| Machine | `machine`, `read_memory`, `write_memory` |
| Running files | `run`, `run_upload` |
| Storage | `file_info`, `create_disk_image`, `ftp()` |
| Command socket | `legacy()` |

## Discovery

```python
from u2pctl import discover
from u2pctl.discovery import Target

found = discover(timeout=2.0)  # broadcast on every interface
found = discover([Target("192.168.1.64")])  # ask one address
for device in found.devices:
    print(device.address, device.hostname, device.firmware_version)
```

## Configuration plans and backups

```python
from pathlib import Path
from u2pctl.backup import atomic_write, create_backup, load_backup
from u2pctl.settings import apply_plan, make_plan

atomic_write(Path("workshop.json"), create_backup(ultimate).dumps())

backup = load_backup(Path("workshop.json"))
plan = make_plan(backup.config, ultimate.config_all())  # skips device-specific settings
report = apply_plan(ultimate, plan, save=True)  # reads every change back
print(report.applied, report.failed, report.saved_to_flash)
```

## Several devices

```python
from u2pctl.fleet import FleetConfig, run_fleet

fleet = FleetConfig.load()
results = run_fleet(
    fleet.select(all_devices=True),
    lambda entry: entry.client(fleet.timeout).info().firmware_version,
    concurrency=fleet.concurrency,
)
for result in results:
    print(result.device, result.status, result.data or result.error)
```

## Synchronising a directory

```python
from pathlib import Path
from u2pctl.sync import apply_plan, load_manifest, make_plan, manifest_path, scan_local, scan_remote

local, remote = Path("stick"), "/Usb0/"
record = manifest_path("workshop", local, remote)
with ultimate.ftp() as ftp:
    there = scan_remote(ftp, remote)
    plan = make_plan(scan_local(local), there, load_manifest(record), push=True)
    report = apply_plan(ftp, plan, local, remote, record, remote=there)
```

Passing the scan to `apply_plan` avoids a second one. `scan_remote` takes a `listed` callback
per directory, `apply_plan` a `progress` callback per block of bytes and a `file_done`
callback per file.

## Firmware

```python
from u2pctl.firmware import FirmwareStore, check_compatibility, inspect_image, stage_image

store = FirmwareStore()
release = store.find("3.16")
image = store.extract_image(store.download(release), ultimate.info().model)
check_compatibility(inspect_image(image), ultimate.info().model)
remote_path, sha256 = stage_image(ultimate, image, stage_dir="/Usb0/firmware")
```

## Simulator

```python
from u2pctl.simulator import DeviceSpec, SimulatedDevice

with SimulatedDevice(DeviceSpec(firmware="3.14d")) as device:
    ports = device.ports
    client = UltimateClient("127.0.0.1", http_port=ports["http_port"], ftp_port=ports["ftp_port"])
    device.control.fault("http_timeout", match="GET info", count=1)
```

## Stability

The package is in alpha. Names listed on this page are the intended public interface;
modules under `u2pctl.cli` and names starting with an underscore are not.
