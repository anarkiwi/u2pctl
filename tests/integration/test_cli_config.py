"""``u2pctl config``, ``backup`` and ``restore`` as subprocesses against simulators."""

from __future__ import annotations

import json

import pytest

from u2pctl.exceptions import ExitCode

DRIVE_A = "Drive A Settings"
NETWORK = "Network Settings"
PASSWORD = "s3cret-Pa55"


@pytest.fixture
def solo(make_sim, fleet_config):
    sim = make_sim(name="solo", unique_id="50105A")
    fleet_config(sim)
    return sim


@pytest.fixture
def fleet(make_sim, fleet_config):
    sims = {
        "alpha": make_sim(name="alpha", firmware="3.16", unique_id="AAAAAA"),
        "bravo": make_sim(name="bravo", firmware="3.14d", unique_id="BBBBBB"),
        "charlie": make_sim(name="charlie", model="u64e", firmware="3.16", unique_id="CCCCCC"),
    }
    fleet_config(*sims.values())
    return sims


def bus_id(sim) -> int:
    return sim.state.current[DRIVE_A]["Drive Bus ID"]


def test_list_get_and_set(run_cli, solo):
    assert run_cli("config", "list", "--json", check=0).json() == list(solo.state.catalogue)
    assert DRIVE_A in run_cli("config", "list", check=0).stdout.splitlines()

    category = run_cli("config", "get", DRIVE_A, "--json", check=0).json()
    assert category == {DRIVE_A: solo.state.current[DRIVE_A]}
    item = run_cli("config", "get", "drive a settings", "drive bus id", "--json", check=0).json()
    assert item["drive a settings"]["Drive Bus ID"] == {
        "current": 8,
        "min": 8,
        "max": 11,
        "format": "%d",
        "default": 8,
    }
    everything = run_cli("config", "get", "--json", check=0).json()
    assert list(everything) == list(solo.state.catalogue)
    assert "Network Password" not in everything[NETWORK]
    assert "Drive Bus ID" in run_cli("config", "get", DRIVE_A, check=0).stdout

    planned = run_cli(
        "config", "set", DRIVE_A, "Drive Bus ID", "10", "--dry-run", "--json", check=0
    )
    assert planned.json()["dry_run"] is True
    assert bus_id(solo) == 8
    done = run_cli("config", "set", DRIVE_A, "Drive Bus ID", "10", "--json", check=0).json()
    assert done == {"set": f"{DRIVE_A}/Drive Bus ID", "value": 10, "persisted": False}
    assert bus_id(solo) == 10
    assert solo.state.flash[DRIVE_A]["Drive Bus ID"] == 8

    for arguments, message in (
        ((DRIVE_A, "Drive Bus ID", "99"), "allowable range"),
        ((DRIVE_A, "No Such Item", "1"), "not a valid item name"),
    ):
        refused = run_cli("config", "set", *arguments, "--json", check=ExitCode.DEVICE_ERROR)
        assert refused.json()["error"]["type"] == "ApiError"
        assert message in refused.stderr
    assert bus_id(solo) == 10
    for arguments in ((DRIVE_A, "No Such Item"), ("No Such Settings",)):
        run_cli("config", "get", *arguments, check=ExitCode.DEVICE_ERROR)


def test_save_reload_and_reset(run_cli, solo):
    run_cli("config", "set", DRIVE_A, "Drive Bus ID", "10", check=0)
    assert run_cli("config", "save", "--dry-run", "--json", check=0).json()["dry_run"] is True
    assert solo.state.flash[DRIVE_A]["Drive Bus ID"] == 8
    assert run_cli("config", "save", "--json", check=0).json() == {"written": [DRIVE_A]}
    assert solo.state.flash[DRIVE_A]["Drive Bus ID"] == 10

    run_cli("config", "set", DRIVE_A, "Drive Bus ID", "11", check=0)
    refused = run_cli("config", "reload", check=ExitCode.USAGE)
    assert "--yes" in refused.stderr and refused.stdout == ""
    assert bus_id(solo) == 11
    run_cli("config", "reload", "--yes", check=0)
    assert bus_id(solo) == 10

    run_cli("config", "reset", check=ExitCode.USAGE)
    assert run_cli("config", "reset", "-y", "--json", check=0).json() == {
        "done": "reset_to_default"
    }
    assert bus_id(solo) == 8
    assert solo.state.flash[DRIVE_A]["Drive Bus ID"] == 10


def test_export_diff_and_import(run_cli, solo, tmp_path):
    exported = tmp_path / "exports" / "solo.json"
    result = run_cli("config", "export", exported, "--json", check=0).json()
    assert result == {
        "exported": str(exported),
        "redacted": [f"{NETWORK}/Network Password"],
        "dry_run": False,
    }
    document = json.loads(exported.read_text())
    assert (document["format"], document["schema_version"]) == ("u2pctl-config-backup", 1)
    assert document["device"]["unique_id"] == "50105A"
    assert run_cli("config", "export", "--json", check=0).json()["config"] == document["config"]
    clash = run_cli("config", "export", exported, check=ExitCode.USAGE)
    assert "--force" in clash.stderr

    same = run_cli("config", "diff", exported, "--exit-code", "--json", check=0).json()
    assert same["changes"] == []
    assert same["unchanged"] + len(same["excluded"]) == sum(map(len, document["config"].values()))

    run_cli("config", "set", DRIVE_A, "Drive Bus ID", "10", check=0)
    run_cli("config", "set", DRIVE_A, "Drive Type", "1571", check=0)
    run_cli("config", "set", NETWORK, "Host Name", "renamed", check=0)
    diff = run_cli("config", "diff", exported, "--json", check=0).json()
    assert diff["changes"] == [
        {"setting": f"{DRIVE_A}/Drive Type", "current": "1571", "desired": "1541"},
        {"setting": f"{DRIVE_A}/Drive Bus ID", "current": 10, "desired": 8},
    ]
    assert f"{NETWORK}/Host Name" in diff["excluded"]
    differs = run_cli("config", "diff", exported, "--exit-code", check=ExitCode.DIFFERENCES)
    assert f"{DRIVE_A}/Drive Type" in differs.stdout
    wider = run_cli("config", "diff", exported, "--include-device-specific", "--json", check=0)
    assert f"{NETWORK}/Host Name" in [c["setting"] for c in wider.json()["changes"]]

    plan = run_cli("config", "import", exported, "--dry-run", "--json", check=0).json()
    assert plan["dry_run"] is True and plan["changes"] == diff["changes"]
    assert "applied" not in plan
    assert bus_id(solo) == 10

    applied = run_cli("config", "import", exported, "--save", "--json", check=0).json()
    assert sorted(applied["applied"]) == [f"{DRIVE_A}/Drive Bus ID", f"{DRIVE_A}/Drive Type"]
    assert (applied["failed"], applied["device_errors"]) == ({}, [])
    assert applied["saved_to_flash"] == [NETWORK]
    assert bus_id(solo) == 8
    assert solo.state.current[NETWORK]["Host Name"] == "renamed"
    run_cli("config", "diff", exported, "--exit-code", check=0)

    only = run_cli(
        "config", "import", exported, "--category", NETWORK, "--include-device-specific", "--json"
    )
    assert only.json()["applied"] == [f"{NETWORK}/Host Name"]
    assert solo.state.current[NETWORK]["Host Name"] == "Ultimate-IIp-50105A"


def test_import_refusals(run_cli, solo, tmp_path):
    invalid = tmp_path / "invalid.json"
    invalid.write_text(json.dumps({DRIVE_A: {"Drive Type": "1571", "Drive Bus ID": 99}}))
    refused = run_cli("config", "import", invalid, "--json", check=ExitCode.VERIFY_FAILED)
    assert refused.json()["error"]["type"] == "ApplyFailed"
    assert "nothing applied" in refused.stderr
    assert solo.state.current[DRIVE_A]["Drive Type"] == "1541"

    valid = tmp_path / "valid.json"
    valid.write_text(json.dumps({DRIVE_A: {"Drive Type": "1571", "Drive Bus ID": 9}}))
    solo.control.fault("config_reject", match=f"{DRIVE_A}/Drive Bus ID")
    partial = run_cli("config", "import", valid, "--save", "--json", check=ExitCode.VERIFY_FAILED)
    assert "1 of 2 settings were applied and stay applied" in partial.stderr
    assert solo.state.current[DRIVE_A]["Drive Type"] == "1571"
    assert solo.state.flash[DRIVE_A]["Drive Type"] == "1541"

    for name, content in (
        ("broken.json", "{not json"),
        ("list.json", "[1, 2]"),
        ("schema.json", json.dumps({"format": "u2pctl-config-backup", "schema_version": 99})),
        ("nested.json", json.dumps({DRIVE_A: {"Drive Type": ["1571"]}})),
    ):
        (tmp_path / name).write_text(content)
        bad = run_cli("config", "import", tmp_path / name, check=ExitCode.USAGE)
        assert name in bad.stderr and bad.stdout == ""
    run_cli("config", "import", tmp_path / "absent.json", check=ExitCode.USAGE)


def test_fleet_export_and_apply_standard(run_cli, fleet, tmp_path):
    out = tmp_path / "exports"
    exported = run_cli("--all", "config", "export", "--output-dir", out, "--json", check=0).json()
    assert [r["data"]["exported"] for r in exported["results"]] == [
        str(out / f"{name}.json") for name in fleet
    ]
    models = {
        name: json.loads((out / f"{name}.json").read_text())["device"]["model"] for name in fleet
    }
    assert models == {"alpha": "u2p", "bravo": "u2p", "charlie": "u64e"}
    single = run_cli("--all", "config", "export", out / "one.json", check=ExitCode.USAGE)
    assert "--output-dir" in single.stderr

    standard = tmp_path / "standard.json"
    standard.write_text(
        json.dumps(
            {
                DRIVE_A: {"Drive Bus ID": 10, "Drive Type": "1541"},
                NETWORK: {"Host Name": "everyone", "Time Server 1": "time.example.org"},
                "U64 Specific Settings": {"System Mode": "NTSC"},
            }
        )
    )
    fleet["bravo"].state.current[DRIVE_A]["Drive Bus ID"] = 10
    plan = run_cli("--all", "config", "apply", standard, "--dry-run", "--json", check=0).json()
    changes = {r["device"]: [c["setting"] for c in r["data"]["changes"]] for r in plan["results"]}
    assert changes == {
        "alpha": [f"{DRIVE_A}/Drive Bus ID", f"{NETWORK}/Time Server 1"],
        "bravo": [f"{NETWORK}/Time Server 1"],
        "charlie": [
            f"{DRIVE_A}/Drive Bus ID",
            f"{NETWORK}/Time Server 1",
            "U64 Specific Settings/System Mode",
        ],
    }
    assert plan["results"][0]["data"]["missing_on_device"] == ["U64 Specific Settings"]
    assert all(r["data"]["excluded"] == [f"{NETWORK}/Host Name"] for r in plan["results"])
    assert bus_id(fleet["alpha"]) == 8

    unconfirmed = run_cli("--all", "config", "apply", standard, "--json", check=ExitCode.USAGE)
    assert "--yes" in unconfirmed.stderr
    assert bus_id(fleet["alpha"]) == 8

    fleet["charlie"].control.fault("config_reject", match="U64 Specific Settings/System Mode")
    applied = run_cli("--all", "config", "apply", standard, "--yes", "--json")
    assert applied.returncode == ExitCode.PARTIAL_FAILURE
    document = applied.json()
    assert document["summary"] == {"ok": 2, "failed": 1, "skipped": 0, "total": 3}
    assert document["results"][2]["error_type"] == "ApplyFailed"
    assert "2 of 3 settings were applied" in document["results"][2]["error"]
    for sim in fleet.values():
        assert bus_id(sim) == 10
        assert sim.state.current[NETWORK]["Time Server 1"] == "time.example.org"
        assert sim.state.current[NETWORK]["Host Name"] != "everyone"
        assert sim.state.flash[NETWORK]["Time Server 1"] == "pool.ntp.org"
    assert fleet["charlie"].state.current["U64 Specific Settings"]["System Mode"] == "PAL"

    drift = run_cli("--all", "config", "diff", standard, "--exit-code", "--json")
    assert drift.returncode == ExitCode.DIFFERENCES
    assert [len(r["data"]["changes"]) for r in drift.json()["results"]] == [0, 0, 1]


def test_backup_and_restore(run_cli, make_sim, fleet_config, tmp_path):
    sim = make_sim(name="vault", password=PASSWORD, unique_id="5EC2E7")
    other = make_sim(name="spare", unique_id="0DD0DD", firmware="3.16")
    fleet_config(sim, other, password_env={"vault": "VAULT_PASSWORD"})
    env = {"VAULT_PASSWORD": PASSWORD}
    vault = ("--device", "vault")

    made = run_cli(*vault, "backup", "--json", env=env, check=0)
    backup = tmp_path / "backups" / "vault" / "backup.json"
    assert made.json() == {
        "backup": "backups/vault/backup.json",
        "categories": 6,
        "redacted": [f"{NETWORK}/Network Password"],
        "dry_run": False,
    }
    document = json.loads(backup.read_text())
    assert document["includes_secrets"] is False
    assert "Network Password" not in document["config"][NETWORK]
    assert PASSWORD not in backup.read_text() + str(made)
    exists = run_cli(*vault, "backup", env=env, check=ExitCode.USAGE)
    assert "--force" in exists.stderr
    run_cli(*vault, "backup", "--force", env=env, check=0)

    secret = tmp_path / "with-secrets"
    run_cli(*vault, "backup", "--output-dir", secret, "--include-secrets", env=env, check=0)
    kept = json.loads((secret / "vault" / "backup.json").read_text())
    assert kept["config"][NETWORK]["Network Password"] == PASSWORD
    assert kept["includes_secrets"] is True

    everyone = run_cli("--all", "backup", "--output-dir", "all", "--json", env=env, check=0).json()
    assert [r["data"]["backup"] for r in everyone["results"]] == [
        "all/spare/backup.json",
        "all/vault/backup.json",
    ]
    assert PASSWORD not in (tmp_path / "all" / "vault" / "backup.json").read_text()
    planned = run_cli(*vault, "backup", "--output-dir", "dry", "--dry-run", env=env, check=0)
    assert "would write" in planned.stdout and not (tmp_path / "dry").exists()

    for arguments in ((DRIVE_A, "Drive Bus ID", "10"), (NETWORK, "Host Name", "renamed")):
        run_cli(*vault, "config", "set", *arguments, env=env, check=0)
    preview = run_cli(*vault, "restore", backup, "--dry-run", "--json", env=env, check=0).json()
    assert [c["setting"] for c in preview["changes"]] == [
        f"{NETWORK}/Host Name",
        f"{DRIVE_A}/Drive Bus ID",
    ]
    assert preview["warnings"] == [] and preview["dry_run"] is True
    assert bus_id(sim) == 10

    unconfirmed = run_cli(*vault, "restore", backup, env=env, check=ExitCode.USAGE)
    assert "Refusing without --yes" in unconfirmed.stderr
    assert bus_id(sim) == 10
    restored = run_cli(*vault, "restore", backup, "--yes", "--json", env=env, check=0).json()
    assert sorted(restored["applied"]) == [f"{DRIVE_A}/Drive Bus ID", f"{NETWORK}/Host Name"]
    assert restored["saved_to_flash"] is None
    assert bus_id(sim) == 8
    assert sim.state.current[NETWORK]["Host Name"] == "Ultimate-IIp-5EC2E7"
    assert sim.state.password == PASSWORD

    foreign = run_cli(
        "--device", "spare", "restore", backup, "--dry-run", "--json", env=env, check=0
    ).json()
    assert f"{NETWORK}/Host Name" in foreign["excluded"]
    assert len(foreign["warnings"]) == 2
    assert any("5EC2E7" in warning for warning in foreign["warnings"])
    assert PASSWORD not in str(foreign) + str(restored) + str(preview)
