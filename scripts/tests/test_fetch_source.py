# SPDX-License-Identifier: MIT
"""scripts/fetch-source.sh with a fake curl that serves local files."""

import hashlib
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "fetch-source.sh"
CURL = """#!/bin/bash
while [ $# -gt 1 ]; do
    [ "$1" = -o ] && out="$2"
    shift
done
echo "$1" >> "$SERVED/requests"
cp "$SERVED/$(cut -d/ -f3 <<<"$1")" "$out" 2>/dev/null || exit 22
"""


@pytest.fixture
def fetch(tmp_path):
    served, work, bin_dir = (tmp_path / name for name in ("served", "work", "bin"))
    for directory in (served, work, bin_dir):
        directory.mkdir()
    (bin_dir / "curl").write_text(CURL)
    (bin_dir / "curl").chmod(0o755)
    source = tmp_path / "lib-1.0"
    source.mkdir()
    (source / "README").write_text("good\n")
    with tarfile.open(served / "good.test", "w:gz") as tar:
        tar.add(source, "lib-1.0")
    (served / "bad.test").write_text("<html>try again later</html>\n")
    sha256 = hashlib.sha256((served / "good.test").read_bytes()).hexdigest()

    def run(*hosts):
        first, *mirrors = (f"https://{host}/lib-1.0.tar.gz" for host in hosts)
        env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "SERVED": str(served)}
        result = subprocess.run(["bash", SCRIPT, first, sha256, *mirrors], cwd=work, env=env,
                                capture_output=True, text=True, check=False)
        requests = (served / "requests").read_text().split()
        return result, (work / "lib-1.0/README").exists(), [url.split("/")[2] for url in requests]

    return run


def test_unpacks_a_matching_download(fetch):
    result, unpacked, requests = fetch("good.test", "bad.test")
    assert result.returncode == 0 and unpacked
    assert requests == ["good.test"]


@pytest.mark.parametrize("first", ["bad.test", "down.test"])
def test_falls_back_to_a_mirror(fetch, first):
    result, unpacked, requests = fetch(first, "good.test")
    assert result.returncode == 0 and unpacked, result.stderr
    assert requests == [first, "good.test"]


def test_never_unpacks_a_wrong_file(fetch):
    result, unpacked, _ = fetch("bad.test", "bad.test")
    assert result.returncode == 1 and not unpacked
    assert "checksum mismatch" in result.stderr
