"""``u2pctl simulate`` as a long-running process driven through the CLI."""

from __future__ import annotations

import json
import queue
import signal
import subprocess
import sys
import threading
import tomllib

import pytest

GUARD_SECONDS = 60


class Simulation:
    """A ``u2pctl simulate`` process; ``ready`` is the JSON line it prints once listening."""

    def __init__(self, cwd, env: dict[str, str], arguments: tuple[str, ...]) -> None:
        self.process = subprocess.Popen(  # pylint: disable=consider-using-with
            [sys.executable, "-m", "u2pctl", "simulate", *arguments],
            env=env,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        lines: queue.Queue[str] = queue.Queue()
        threading.Thread(
            target=lambda: lines.put(self.process.stdout.readline()), daemon=True
        ).start()
        try:
            self.ready = json.loads(lines.get(timeout=GUARD_SECONDS))
        except (queue.Empty, ValueError) as exc:
            self.process.kill()
            raise AssertionError(f"not ready: {self.process.communicate()[1]}") from exc

    def terminate(self) -> tuple[int, str]:
        self.process.send_signal(signal.SIGTERM)
        try:
            _, errors = self.process.communicate(timeout=GUARD_SECONDS)
        except subprocess.TimeoutExpired as exc:
            self.process.kill()
            raise AssertionError("simulate did not stop on SIGTERM") from exc
        return self.process.returncode, errors


@pytest.fixture
def simulate(tmp_path, cli_env):
    started: list[Simulation] = []

    def start(*arguments: str) -> Simulation:
        started.append(Simulation(tmp_path, cli_env(), arguments))
        return started[-1]

    yield start
    for simulation in started:
        if simulation.process.poll() is None:
            simulation.process.kill()
            simulation.process.communicate()


def test_demo_fleet_serves_the_cli_until_terminated(run_cli, simulate, tmp_path):
    config = tmp_path / "demo.toml"
    simulation = simulate("--fleet", "demo", "--write-config", str(config))
    ready = simulation.ready
    assert ready["ready"] is True
    assert sorted(ready["devices"]) == ["breadbin", "c64c", "workshop"]
    assert tomllib.loads(config.read_text())["devices"] == ready["devices"]

    info = run_cli("--config", config, "--all", "info", "--json", check=0).json()
    assert [(r["device"], r["data"]["firmware_version"]) for r in info["results"]] == [
        ("breadbin", "3.14d"),
        ("c64c", "3.16"),
        ("workshop", "3.16"),
    ]
    ids = run_cli(
        "--config", config, "--all", "config", "get", "Drive A Settings", "--json", check=0
    ).json()
    assert [r["data"]["Drive A Settings"]["Drive Bus ID"] for r in ids["results"]] == [8, 10, 8]
    found = run_cli("--config", config, "discover", "--json", "--timeout", "0.5", check=0).json()
    assert sorted(d["saved_as"] for d in found) == ["breadbin", "c64c", "workshop"]

    workshop = ("--config", str(config), "--device", "workshop")
    run_cli(*workshop, "simctl", "power", "off", check=0)
    run_cli(*workshop, "info", check=4)
    port = str(ready["devices"]["workshop"]["control_port"])
    state = run_cli("simctl", "state", "--control-port", port, "--json", check=0).json()
    assert (state["powered"], state["unique_id"]) == (False, "C0FFEE")
    assert simulation.process.poll() is None

    assert simulation.terminate() == (0, "")
    run_cli("--config", config, "--device", "c64c", "info", check=4)


def test_single_simulated_device_with_options(run_cli, simulate, tmp_path):
    root = tmp_path / "storage"
    simulation = simulate(
        *("--model", "u64e", "--firmware", "3.16", "--name", "elite", "--unique-id", "E117E0"),
        *("--password", "hunter2", "--root", str(root), "--write-config", "u2pctl.toml"),
    )
    assert list(simulation.ready["devices"]) == ["elite"]
    assert (root / "elite" / "Usb0").is_dir()
    info = run_cli("info", "--json", check=0).json()
    assert (info["model"], info["unique_id"]) == ("u64e", "E117E0")
    run_cli("files", "mkdir", "/Usb0/made by cli", check=0)
    assert (root / "elite" / "Usb0" / "made by cli").is_dir()
    listed = run_cli("devices", "list", "--json", check=0)
    assert listed.json()[0]["password"] == "set" and "hunter2" not in str(listed)
    assert simulation.terminate()[0] == 0


def test_unknown_fleet_is_refused(run_cli):
    result = run_cli("simulate", "--fleet", "armada", check=2)
    assert "demo" in result.stderr
