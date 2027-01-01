"""Drives, machine control, runners, memory access and the legacy command socket."""

from __future__ import annotations

import pytest

from u2pctl.exceptions import (
    ApiError,
    ConfigurationError,
    DeviceUnreachableError,
    UnsupportedOperationError,
)

D64 = bytes(174848)


def events(sim, kind: str) -> list[dict]:
    return [e for e in sim.state.events if e["event"] == kind]


@pytest.fixture
def disk(sim, client, tmp_path):
    local = tmp_path / "test disk.d64"
    local.write_bytes(D64)
    with client.ftp() as ftp:
        ftp.mkdir("/Usb0/disks")
        ftp.upload(local, "/Usb0/disks/test disk.d64", verify=True)
    return local


def test_drive_listing(client):
    a, b, softiec = client.drives()
    assert (a.name, a.enabled, a.bus_id, a.type, a.rom) == ("a", True, 8, "1541", "1541.rom")
    assert (b.name, b.enabled, b.bus_id, b.image_file) == ("b", False, 9, "")
    assert (softiec.name, softiec.bus_id, softiec.partitions) == (
        "softiec",
        11,
        [{"id": 0, "path": "/Temp/"}],
    )
    assert softiec.last_error.startswith("73,")


def test_mount_eject_cycle(sim, client, disk):
    client.drive_mount("a", "/Usb0/disks/test disk.d64", mode="readonly")
    mounted = client.drives()[0]
    assert (mounted.image_file, mounted.image_path) == ("test disk.d64", "/Usb0/disks")
    assert events(sim, "mount") == [
        {
            "event": "mount",
            "drive": "a",
            "image": "/Usb0/disks/test disk.d64",
            "type": "d64",
            "mode": "readonly",
        }
    ]
    client.drive_command("A", "reset")
    assert client.drives()[0].image_file == "test disk.d64"
    client.drive_command("a", "remove")
    assert client.drives()[0].image_file == ""
    assert [e["event"] for e in sim.state.events][-2:] == ["drive_reset", "drive_remove"]


def test_mount_refusals(sim, client, disk):
    with pytest.raises(ApiError, match="Cannot open file") as missing:
        client.drive_mount("a", "/Usb0/disks/absent.d64")
    assert missing.value.status == 404
    (sim.state.root / "Usb0" / "notes.txt").write_bytes(b"not a disk")
    with pytest.raises(ApiError, match="Invalid Type") as bad_type:
        client.drive_mount("b", "/Usb0/notes.txt")
    assert bad_type.value.status == 400
    with pytest.raises(ApiError) as softiec:
        client.drive_mount("softiec", "/Usb0/disks/test disk.d64")
    assert softiec.value.status == 405
    assert all(d.image_file == "" for d in client.drives())
    client.drive_mount("b", "/Usb0/notes.txt", image_type="d64")
    assert client.drives()[1].image_file == "notes.txt"


@pytest.mark.parametrize(
    "call",
    [
        lambda c, d: c.drive_mount("z", "/Usb0/disks/test disk.d64"),
        lambda c, d: c.drive_mount("a", "/Usb0/disks/test disk.d64", image_type="iso"),
        lambda c, d: c.drive_mount("a", "/Usb0/disks/test disk.d64", mode="append"),
        lambda c, d: c.drive_mount_upload("drive8", d),
        lambda c, d: c.drive_command("c", "reset"),
        lambda c, d: c.drive_command("a", "explode"),
        lambda c, d: c.drive_set_mode("a", "1551"),
        lambda c, d: c.drive_set_mode("q", "1541"),
    ],
)
def test_invalid_drive_arguments_send_nothing(sim, client, disk, call):
    before = sim.state.request_count
    with pytest.raises(ConfigurationError):
        call(client, disk)
    assert sim.state.request_count == before


def test_mount_by_upload(sim, client, disk):
    client.drive_mount_upload("b", disk, mode="unlinked")
    b = client.drives()[1]
    assert (b.image_file, b.image_path) == ("test disk.d64", "/Temp")
    assert (sim.state.root / "Temp" / "test disk.d64").read_bytes() == D64
    assert events(sim, "mount")[-1]["mode"] == "unlinked"


def test_drive_power_and_mode(sim, client):
    client.drive_command("b", "on")
    client.drive_command("a", "off")
    assert [d.enabled for d in client.drives()[:2]] == [False, True]
    client.drive_set_mode("a", "1581")
    a = client.drives()[0]
    assert (a.type, a.rom) == ("1581", "1581.rom")
    sim.control.power("cycle")
    a, b, _ = client.drives()
    assert (a.enabled, a.type, b.enabled) == (True, "1541", False)


def test_drive_rom_loading(sim, client):
    (sim.state.root / "Usb0" / "jiffy.rom").write_bytes(bytes(16384))
    (sim.state.root / "Usb0" / "short.rom").write_bytes(bytes(100))
    client.drive_load_rom("a", "/Usb0/jiffy.rom")
    assert client.drives()[0].rom == "jiffy.rom"
    with pytest.raises(ApiError, match="Drive ROM is invalid"):
        client.drive_load_rom("a", "/Usb0/short.rom")
    with pytest.raises(ApiError, match="Cannot open file"):
        client.drive_load_rom("a", "/Usb0/absent.rom")


def test_original_ultimate_ii_only_emulates_the_1541(make_sim, client_for):
    sim = make_sim(model="u2")
    client = client_for(sim)
    with pytest.raises(UnsupportedOperationError):
        client.drive_set_mode("a", "1571")
    client.drive_set_mode("a", "1541")
    assert client.drives()[0].type == "1541"


def test_machine_commands_are_recorded(sim, client):
    client.machine("pause")
    assert sim.control.state()["machine_state"] == "paused"
    client.machine("resume")
    assert sim.state.machine_state == "running"
    client.machine("pause")
    client.machine("reset")
    assert sim.state.machine_state == "running"
    client.machine("reboot")
    client.machine("menu_button")
    assert [e["event"] for e in sim.state.events] == [
        "machine_pause",
        "machine_resume",
        "machine_pause",
        "machine_reset",
        "machine_reboot",
        "machine_menu_button",
    ]
    before = sim.state.request_count
    with pytest.raises(ConfigurationError):
        client.machine("self_destruct")
    assert sim.state.request_count == before


def test_poweroff_is_refused_for_a_cartridge(sim, client):
    with pytest.raises(UnsupportedOperationError, match="poweroff is not available"):
        client.machine("poweroff")
    assert sim.state.powered
    assert client.info().firmware_version == "3.14d"


def test_poweroff_switches_an_ultimate_64_off(make_sim, client_for):
    sim = make_sim(model="u64e", firmware="3.16")
    client = client_for(sim)
    client.machine("poweroff")
    assert sim.control.state()["powered"] is False
    with pytest.raises(DeviceUnreachableError):
        client.info()
    sim.control.power("on")
    assert client.info().product == "Ultimate 64 Elite"


def test_reboot_downtime(sim, client):
    sim.control.fault("reboot_downtime", seconds=3600, count=1)
    client.machine("reboot")
    with pytest.raises(DeviceUnreachableError):
        client.info()
    sim.control.power("on")
    assert client.info().firmware_version == "3.14d"


def test_legacy_socket_commands(sim, client):
    program = b"\x01\x08" + bytes(40)
    with client.legacy() as legacy:
        assert legacy.identify() == "*** Ultimate II+ 3.14d (11F) ***"
        legacy.reset()
        legacy.load_prg(program)
        legacy.load_prg(program, run=False)
        legacy.write_memory(0xD020, b"\x00\x01")
        legacy.type_keys(b"RUN\r")
        legacy.mount_image(D64)
        legacy.mount_image(D64, run=True)
        legacy.run_crt(bytes(70000))
        legacy.poweroff()
        assert legacy.identify() == sim.state.menu_header()
        with pytest.raises(ConfigurationError):
            legacy.type_keys(bytes(11))
        with pytest.raises(ConfigurationError):
            legacy.write_memory(0xFFFF, b"\x00\x01")
    assert [(e["event"], e["size"]) for e in sim.state.events] == [
        ("machine_reset", 0),
        ("dma_run", 42),
        ("dma_load", 42),
        ("dma_write", 4),
        ("keyboard", 4),
        ("mount_image", 174848),
        ("run_image", 174848),
        ("run_crt", 70000),
        ("poweroff", 0),
    ]
    assert all(e["via"] == "tcp" for e in sim.state.events)


def test_legacy_socket_unavailable(sim, client):
    sim.state.current["Network Settings"]["Ultimate DMA Service"] = "Disabled"
    with pytest.raises(DeviceUnreachableError), client.legacy() as legacy:
        legacy.identify()
    sim.state.current["Network Settings"]["Ultimate DMA Service"] = "Enabled"
    sim.control.power("off")
    with pytest.raises(DeviceUnreachableError), client.legacy() as legacy:
        legacy.identify()


def test_run_file_on_the_device(sim, client):
    (sim.state.root / "Usb0" / "game one.prg").write_bytes(b"\x01\x08" + bytes(10))
    (sim.state.root / "Usb0" / "tune.sid").write_bytes(bytes(200))
    assert client.run("/Usb0/game one.prg") == "run_prg"
    assert client.run("/Usb0/game one.prg", load_only=True) == "load_prg"
    assert client.run("/Usb0/tune.sid", song=3) == "sidplay"
    assert [(e["event"], e["file"], e["size"]) for e in sim.state.events] == [
        ("run_prg", "/Usb0/game one.prg", 12),
        ("load_prg", "/Usb0/game one.prg", 12),
        ("sidplay", "/Usb0/tune.sid", 200),
    ]
    with pytest.raises(ApiError, match="Cannot open file") as missing:
        client.run("/Usb0/absent.crt")
    assert missing.value.status == 404
    assert len(sim.state.events) == 3


@pytest.mark.parametrize(
    ("name", "size", "runner"),
    [
        ("local game.prg", 1234, "run_prg"),
        ("cart.crt", 65616, "run_crt"),
        ("song.MOD", 500, "modplay"),
    ],
)
def test_run_uploaded_file(sim, client, tmp_path, name, size, runner):
    local = tmp_path / name
    local.write_bytes(bytes(size))
    assert client.run_upload(local) == runner
    assert sim.state.events == [{"event": runner, "file": name, "size": size, "uploaded": True}]


def test_runner_argument_checks_send_nothing(sim, client, tmp_path):
    local = tmp_path / "notes.txt"
    local.write_bytes(b"text")
    cart = tmp_path / "cart.crt"
    cart.write_bytes(bytes(64))
    before = sim.state.request_count
    with pytest.raises(ConfigurationError, match="supported types"):
        client.run_upload(local)
    with pytest.raises(ConfigurationError, match="supported types"):
        client.run("/Usb0/notes.txt")
    with pytest.raises(ConfigurationError, match="load-only"):
        client.run_upload(cart, load_only=True)
    assert sim.state.request_count == before
    assert sim.state.events == []


@pytest.mark.parametrize("size", [1, 128, 129, 4096])
def test_memory_round_trip(sim, client, size):
    data = bytes((7 * i + size) % 256 for i in range(size))
    methods_before = sim.state.request_count
    client.write_memory(0xC000, data)
    assert sim.state.request_count == methods_before + 1
    assert client.read_memory(0xC000, size) == data
    assert bytes(sim.state.memory[0xC000 : 0xC000 + size]) == data
    assert client.read_memory(0xC000 + size, 4) == bytes(4)
    assert client.read_memory(0xBFFF, 1) == b"\x00"


def test_memory_edges(sim, client):
    client.write_memory(0xFFFE, b"\xaa\xbb")
    assert client.read_memory(0xFFFE, 2) == b"\xaa\xbb"
    assert len(client.read_memory(0x0400)) == 256
    before = sim.state.request_count
    for call in (
        lambda: client.write_memory(0xFFFF, b"\x00\x01"),
        lambda: client.write_memory(0x1000, b""),
        lambda: client.read_memory(0xFF01, 256),
        lambda: client.read_memory(-1, 1),
        lambda: client.read_memory(0x10000, 1),
    ):
        with pytest.raises(ConfigurationError):
            call()
    assert sim.state.request_count == before


def test_file_info_and_disk_image_creation(sim, client):
    client.create_disk_image("/Usb0/blank disk.d64", diskname="BLANK")
    client.create_disk_image("/Usb0/forty.d64", tracks=40)
    client.create_disk_image("/Usb0/big.d81")
    client.create_disk_image("/Usb0/part.dnp", tracks=2)
    sizes = {p.name: p.stat().st_size for p in (sim.state.root / "Usb0").iterdir()}
    assert sizes == {
        "blank disk.d64": 174848,
        "forty.d64": 196608,
        "big.d81": 819200,
        "part.dnp": 131072,
    }
    info = client.file_info("/Usb0/blank disk.d64")
    assert (info["filename"], info["size"], info["extension"]) == ("blank disk.d64", 174848, "D64")
    with pytest.raises(ApiError, match="DOESN'T EXIST"):
        client.file_info("/Usb0/absent.d64")
    with pytest.raises(ApiError, match="Track count"):
        client.create_disk_image("/Usb0/bad.d64", tracks=50)
    with pytest.raises(ApiError, match="PATH DOESN'T EXIST"):
        client.create_disk_image("/Usb0/no dir/x.d64")
    with pytest.raises(ConfigurationError):
        client.create_disk_image("/Usb0/x.iso")
    with pytest.raises(ConfigurationError, match="track count"):
        client.create_disk_image("/Usb0/x.dnp")
