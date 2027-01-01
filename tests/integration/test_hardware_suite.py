"""The opt-in hardware suite: skipped by default, and sound when aimed at a simulator."""

from __future__ import annotations

import copy
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).parents[2]
PLUGINS = ("-p", "no:cacheprovider", "-p", "no:xdist", "-p", "no:cov")


def counts(summary: str) -> dict[str, int]:
    return {kind: int(number) for number, kind in re.findall(r"(\d+) (\w+)", summary)}


@pytest.fixture
def run_suite():
    def run(*arguments: str, **variables: str) -> dict[str, int]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("U2PCTL_HW_")}
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/hardware", "-q", *PLUGINS, *arguments],
            env={**env, **variables},
            cwd=REPOSITORY,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        assert done.returncode in (0, 5), done.stdout + done.stderr
        return counts(done.stdout.strip().splitlines()[-1])

    return run


def target(sim) -> dict[str, str]:
    ports = sim.ports
    return {
        "U2PCTL_HW_HOST": sim.host,
        "U2PCTL_HW_TIMEOUT": "5",
        **{
            f"U2PCTL_HW_{name.upper()}": str(ports[name.lower()])
            for name in ("HTTP_PORT", "FTP_PORT", "TCP_PORT", "DISCOVERY_PORT")
        },
    }


def test_nothing_runs_without_opting_in(run_suite):
    default = run_suite()
    assert default["deselected"] >= 15 and set(default) == {"deselected"}
    no_host = run_suite("-m", "hardware")
    assert no_host["skipped"] == default["deselected"] and "passed" not in no_host


def test_read_only_run_changes_nothing(run_suite, make_sim):
    sim = make_sim(password="s3cret", firmware="3.16")
    before = copy.deepcopy(sim.control.state())
    result = run_suite("-m", "hardware", U2PCTL_HW_PASSWORD="s3cret", **target(sim))
    assert result["passed"] >= 10 and result["skipped"] == 5 and "failed" not in result
    assert sim.control.state() == before
    assert [p for p in sim.state.root.rglob("*") if p.is_file()] == []


def test_mutating_and_disruptive_run_restores_the_device(run_suite, make_sim):
    sim = make_sim()
    before = copy.deepcopy(sim.control.state())
    result = run_suite(
        *("-m", "hardware"),
        U2PCTL_HW_ALLOW_MUTATING="1",
        U2PCTL_HW_ALLOW_DISRUPTIVE="1",
        **target(sim),
    )
    assert result["passed"] >= 15 and set(result) == {"passed"}
    after = sim.control.state()
    assert [e["event"] for e in after["events"]] == [
        "machine_pause",
        "machine_resume",
        "machine_reset",
    ]
    assert {**after, "events": []} == before
    assert [p for p in sim.state.root.rglob("*") if p.is_file()] == []
