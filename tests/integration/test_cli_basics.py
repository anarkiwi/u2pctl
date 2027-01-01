"""The real ``u2pctl`` command as a subprocess: help, saved devices, identity and exit codes."""

from __future__ import annotations

import tomllib

import pytest

from u2pctl import __version__
from u2pctl.exceptions import ExitCode

GROUPS = ["devices", "config", "files", "drives", "machine", "firmware", "simctl"]
PASSWORD = "s3cret-Pa55"


@pytest.fixture
def fleet(make_sim, fleet_config):
    sims = {
        "alpha": make_sim(name="alpha", firmware="3.16", unique_id="AAAAAA"),
        "bravo": make_sim(name="bravo", firmware="3.14d", unique_id="BBBBBB"),
        "charlie": make_sim(name="charlie", model="u64e", firmware="3.15", unique_id="CCCCCC"),
    }
    fleet_config(*sims.values())
    return sims


@pytest.mark.parametrize("words", [[], *([group] for group in GROUPS), ["simulate"], ["info"]])
def test_help_exits_zero(run_cli, words):
    result = run_cli(*words, "--help", check=0)
    assert f"Usage: u2pctl {' '.join(words)}".rstrip() in result.stdout
    assert result.stderr == ""


def test_top_level_help_lists_every_group_and_global_option(run_cli):
    result = run_cli("--help", check=0)
    for word in (*GROUPS, "discover", "backup", "restore", "--json", "--all", "--dry-run", "--yes"):
        assert word in result.stdout


def test_version(run_cli):
    result = run_cli("--version", check=0)
    assert result.stdout.strip() == f"u2pctl {__version__}"
    assert result.stderr == ""


@pytest.mark.parametrize(
    "words",
    [["frobnicate"], ["info", "--no-such-option"], ["config", "set", "only-one-argument"]],
)
def test_usage_errors_exit_two_with_nothing_on_stdout(run_cli, words):
    result = run_cli(*words, check=ExitCode.USAGE)
    assert result.stdout == ""
    assert result.stderr.strip() != ""


def test_saved_devices_round_trip(run_cli, tmp_path, make_sim):
    sim = make_sim(password=PASSWORD)
    ports = sim.ports
    config = tmp_path / "u2pctl.toml"
    assert run_cli("devices", "list", "--json", check=0).json() == []
    assert not config.exists()

    added = run_cli(
        *("devices", "add", "den", sim.host, "--password-env", "DEN_PASSWORD"),
        *("--unique-id", "A1B2C3", "--http-port", str(ports["http_port"])),
        *("--ftp-port", str(ports["ftp_port"]), "--tcp-port", str(ports["tcp_port"])),
        *("--discovery-port", str(ports["discovery_port"]), "--json"),
        check=0,
    ).json()
    assert (added["saved"], added["config"], added["dry_run"]) == ("den", str(config), False)
    run_cli("devices", "add", "attic", "192.0.2.7", "--dry-run", check=0)
    run_cli("devices", "add", "cellar", "192.0.2.8", check=0)
    assert sorted(tomllib.loads(config.read_text())["devices"]) == ["cellar", "den"]

    cellar, den = run_cli("--json", "devices", "list", check=0).json()
    assert (cellar["name"], cellar["host"], cellar["password"]) == ("cellar", "192.0.2.8", "")
    assert (den["password"], den["unique_id"]) == ("env:DEN_PASSWORD", "A1B2C3")
    assert den["http_port"] == ports["http_port"]
    table = run_cli("devices", "list", check=0)
    assert "den" in table.stdout and "cellar" in table.stdout

    env = {"DEN_PASSWORD": PASSWORD}
    info = run_cli("--device", "den", "info", "--json", env=env, check=0)
    assert info.json()["firmware_version"] == "3.14d"
    assert run_cli("--device", "a1b2c3", "info", "--json", env=env, check=0).json() == info.json()
    unset = run_cli("--device", "den", "info", check=ExitCode.USAGE)
    assert "DEN_PASSWORD is not set" in unset.stderr
    wrong = run_cli("--device", "den", "info", "--json", env={"DEN_PASSWORD": "guess"})
    assert wrong.returncode == ExitCode.AUTH
    assert wrong.json()["error"]["type"] == "AuthenticationError"
    for result in (added, table, info, unset, wrong):
        assert PASSWORD not in str(result) and "guess" not in str(result)

    assert run_cli("devices", "remove", "cellar", "--json", check=0).json()["removed"] == "cellar"
    missing = run_cli("devices", "remove", "cellar", check=ExitCode.USAGE)
    assert "no saved device 'cellar'" in missing.stderr
    assert [d["name"] for d in run_cli("devices", "list", "--json", check=0).json()] == ["den"]
    assert PASSWORD not in config.read_text()


def test_discover_uses_the_saved_discovery_ports(run_cli, fleet):
    fleet["bravo"].control.fault("udp_truncated")
    result = run_cli("discover", "--json", "--timeout", "0.5", check=0)
    found = result.json()
    assert [(d["saved_as"], d["model"], d["firmware_version"]) for d in found] == [
        ("charlie", "u64e", "3.15"),
        ("alpha", "u2p", "3.16"),
    ]
    assert f"warning: 127.0.0.1:{fleet['bravo'].ports['discovery_port']}" in result.stderr

    port = fleet["bravo"].ports["discovery_port"]
    fleet["bravo"].control.clear_faults()
    direct = run_cli("discover", "--target", f"127.0.0.1:{port}", "--timeout", "0.5", check=0)
    assert "Ultimate-IIp-BBBBBB" in direct.stdout and "bravo" in direct.stdout
    assert "AAAAAA" not in direct.stdout

    fleet["bravo"].control.power("off")
    nobody = run_cli(
        "discover", "--target", f"127.0.0.1:{port}", "--timeout", "0.2", "--json", check=0
    )
    assert nobody.json() == []
    assert "No device answered" in nobody.stderr
    quiet = run_cli(
        "discover", "--target", f"127.0.0.1:{port}", "--timeout", "0.2", "--json", "--quiet"
    )
    assert (quiet.returncode, quiet.json(), quiet.stderr) == (0, [], "")


def test_info_inventory_and_doctor(run_cli, make_sim, fleet_config):
    sim = make_sim(name="solo", password=PASSWORD, unique_id="50105A")
    fleet_config(sim, password_env={"solo": "SOLO_PASSWORD"})
    env = {"SOLO_PASSWORD": PASSWORD}

    info = run_cli("info", "--json", env=env, check=0)
    assert info.stderr == ""
    assert info.json() == {
        "product": "Ultimate II+",
        "firmware_version": "3.14d",
        "fpga_version": "11F",
        "core_version": "",
        "hostname": "Ultimate-IIp-50105A",
        "unique_id": "50105A",
        "git_commit_hash": "",
        "ethernet_mac": "",
        "wifi_mac": "",
        "model": "u2p",
    }
    assert run_cli("--host", sim.host, "info", "--json", env=env, check=0).json() == info.json()
    text = run_cli("--no-color", "info", env=env, check=0)
    assert "Ultimate-IIp-50105A" in text.stdout and "\x1b[" not in text.stdout

    inventory = run_cli("inventory", "--json", env=env, check=0).json()
    assert inventory["capabilities"]["poweroff"] is False
    assert [d["name"] for d in inventory["drives"]] == ["a", "b", "softiec"]
    assert "Ultimate II+" in run_cli("inventory", env=env, check=0).stdout

    doctor = run_cli("doctor", "--json", "--timeout", "0.5", env=env, check=0).json()
    assert doctor["services"] == {
        "http": "open",
        "ftp": "open",
        "command_socket": "open",
        "ident": "answers",
    }
    assert doctor["rest"] == "ok: Ultimate II+ 3.14d"
    assert doctor["advice"] == []

    sim.control.fault("udp_silent")
    sick = run_cli("doctor", "--json", "--timeout", "0.5", env={"SOLO_PASSWORD": "guess"}, check=0)
    report = sick.json()
    assert report["services"]["ident"] == "no answer"
    assert report["rest"].startswith("AuthenticationError")
    assert any("no ident reply" in line for line in report["advice"])
    for result in (info, text, sick):
        assert PASSWORD not in str(result)
    assert PASSWORD not in str(inventory) + str(doctor)


def test_global_options_work_before_and_after_the_subcommand(run_cli, fleet):
    before = run_cli("--json", "--device", "bravo", "--timeout", "3", "info", check=0).json()
    after = run_cli("info", "--device", "bravo", "--timeout=3", "--json", check=0).json()
    short = run_cli("info", "-j", "--device=bravo", check=0).json()
    assert before == after == short
    assert before["unique_id"] == "BBBBBB"


def test_fleet_results_and_exit_codes(run_cli, fleet):
    everyone = run_cli("--all", "info", "--json", check=0)
    document = everyone.json()
    assert document["summary"] == {"ok": 3, "failed": 0, "skipped": 0, "total": 3}
    assert [
        (r["device"], r["status"], r["data"]["firmware_version"]) for r in document["results"]
    ] == [
        ("alpha", "ok", "3.16"),
        ("bravo", "ok", "3.14d"),
        ("charlie", "ok", "3.15"),
    ]
    assert "3 ok, 0 failed" in everyone.stderr

    inventory = run_cli("--all", "inventory", "--json", check=0).json()
    assert [r["data"]["model"] for r in inventory["results"]] == ["u2p", "u2p", "u64e"]
    assert [r["data"]["capabilities"]["poweroff"] for r in inventory["results"]] == [
        False,
        False,
        True,
    ]

    ambiguous = run_cli("info", check=ExitCode.USAGE)
    assert "no target" in ambiguous.stderr and ambiguous.stdout == ""
    unknown = run_cli("--device", "zulu", "info", "--json", check=ExitCode.USAGE)
    assert unknown.json()["error"]["exit_code"] == ExitCode.USAGE
    assert "no saved device 'zulu'" in unknown.stderr

    fleet["bravo"].control.power("off")
    partial = run_cli("--all", "info", "--json", check=ExitCode.PARTIAL_FAILURE)
    document = partial.json()
    assert document["summary"] == {"ok": 2, "failed": 1, "skipped": 0, "total": 3}
    assert [r["status"] for r in document["results"]] == ["ok", "failed", "ok"]
    down = document["results"][1]
    assert (down["device"], down["error_type"], down["exit_code"], down["data"]) == (
        "bravo",
        "DeviceUnreachableError",
        ExitCode.UNREACHABLE,
        None,
    )
    assert "2 ok, 1 failed" in partial.stderr
    text = run_cli("--all", "info", check=ExitCode.PARTIAL_FAILURE)
    assert "== bravo (127.0.0.1): failed" in text.stdout
    two = run_cli("--device", "alpha", "--device", "charlie", "info", "--json", check=0).json()
    assert [r["device"] for r in two["results"]] == ["alpha", "charlie"]
    single = run_cli("--device", "bravo", "info", "--json", check=ExitCode.UNREACHABLE)
    assert single.json()["error"]["type"] == "DeviceUnreachableError"
    assert single.stderr.startswith("error: ")

    for sim in fleet.values():
        sim.control.power("off")
    nobody = run_cli("--all", "info", "--json", check=ExitCode.UNREACHABLE)
    assert nobody.json()["summary"] == {"ok": 0, "failed": 3, "skipped": 0, "total": 3}


def test_wrong_password_on_every_device_exits_with_the_auth_code(run_cli, make_sim, fleet_config):
    sims = [make_sim(name=name, password=PASSWORD, unique_id=name * 3) for name in ("aa", "bb")]
    fleet_config(*sims, password_env={"aa": "FLEET_PASSWORD", "bb": "FLEET_PASSWORD"})
    denied = run_cli("--all", "info", "--json", env={"FLEET_PASSWORD": "guess"})
    assert denied.returncode == ExitCode.AUTH
    assert {r["error_type"] for r in denied.json()["results"]} == {"AuthenticationError"}
    assert PASSWORD not in str(denied)
    allowed = run_cli("--all", "info", "--json", env={"FLEET_PASSWORD": PASSWORD}, check=0)
    assert allowed.json()["summary"]["ok"] == 2


def test_broken_configuration_file_is_a_usage_error(run_cli, tmp_path):
    (tmp_path / "u2pctl.toml").write_text("[devices.x]\nport = 80\n")
    result = run_cli("devices", "list", check=ExitCode.USAGE)
    assert "device x" in result.stderr
    other = tmp_path / "other.toml"
    other.write_text('[devices.y]\nhost = "192.0.2.9"\n')
    listed = run_cli("--config", other, "devices", "list", "--json", check=0).json()
    assert [d["name"] for d in listed] == ["y"]
