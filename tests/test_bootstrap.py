"""Exercise the real bootstrap checksum pipeline with release-format fixtures."""

import hashlib
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = ROOT / "labs/common/collector/bootstrap.sh"


@pytest.mark.parametrize("marker", [" ", "*"])
@pytest.mark.parametrize("valid", [True, False])
def test_compose_release_checksum(tmp_path, marker, valid):
    binary = b"fixture compose binary"
    (tmp_path / "docker-compose-linux-x86_64").write_bytes(binary)
    digest = hashlib.sha256(binary if valid else b"different content").hexdigest()
    (tmp_path / "range-compose-checksums").write_text(
        f"{'0' * 64} *docker-compose-darwin-x86_64\n"
        f"{digest} {marker}docker-compose-linux-x86_64\n"
        f"{'0' * 64} *docker-compose-linux-x86_64.provenance.json\n"
    )
    line = next(line for line in BOOTSTRAP.read_text().splitlines() if "sha256sum -c -" in line)
    command = line.removeprefix("(cd /tmp && ").removesuffix(")")
    result = subprocess.run(["bash", "-o", "pipefail", "-c", command], cwd=tmp_path, capture_output=True)
    assert (result.returncode == 0) is valid


def test_compose_checksum_missing_target_fails(tmp_path):
    (tmp_path / "range-compose-checksums").write_text(f"{'0' * 64} *docker-compose-darwin-x86_64\n")
    line = next(line for line in BOOTSTRAP.read_text().splitlines() if "sha256sum -c -" in line)
    command = line.removeprefix("(cd /tmp && ").removesuffix(")")
    assert (
        subprocess.run(
            ["bash", "-o", "pipefail", "-c", command], cwd=tmp_path, capture_output=True
        ).returncode
        != 0
    )
