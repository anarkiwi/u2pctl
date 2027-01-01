"""The documented hardware-free tour and the simulator's synthetic release mirror."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from u2pctl.firmware import FirmwareStore, inspect_image
from u2pctl.models import Model
from u2pctl.simulator.releases import ReleaseServer

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(name="mirror")
def mirror_fixture():
    server = ReleaseServer(["3.14d", "3.16"])
    server.start()
    yield server
    server.stop()


def test_release_mirror_serves_what_the_store_accepts(mirror, tmp_path):
    store = FirmwareStore(tmp_path, url=mirror.url)
    assert [r.version for r in store.releases()] == ["3.14d", "3.16"]
    archive = store.download(store.find("3.16"))
    with zipfile.ZipFile(archive) as bundle:
        assert sorted(Path(n).suffix for n in bundle.namelist()) == [".u2l", ".u2p", ".u64", ".ue2"]
    image = inspect_image(store.extract_image(archive, Model.U2P))
    assert image.valid and image.extension == "u2p"


def test_release_mirror_has_nothing_else(mirror, tmp_path):
    store = FirmwareStore(tmp_path, url=mirror.url.replace("/releases", "/elsewhere"))
    with pytest.raises(Exception, match="cannot fetch the release list"):
        store.releases()


@pytest.mark.skipif(shutil.which("bash") is None, reason="the demo is a bash script")
def test_demo_script_runs_the_whole_tour():
    env = {**os.environ, "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"}
    env.update(NO_COLOR="1", COLUMNS="200")
    done = subprocess.run(
        ["bash", str(ROOT / "examples" / "demo.sh")],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    out = done.stdout
    assert "Drive A Settings/Drive Bus ID" in out and "Drive B Settings/Drive" in out
    assert "UPDATE_AVAILABLE: installed 3.14d, latest 3.16" in out
    assert out.count("UP_TO_DATE: installed 3.16, latest 3.16") == 2
    assert "status: AWAITING_MANUAL_UPDATE" in out
    assert "status: VERIFIED" in out
    assert "Traceback" not in done.stderr
