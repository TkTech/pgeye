from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ENTRYPOINT = Path(__file__).resolve().parents[1] / "docker" / "entrypoint.sh"


@pytest.mark.parametrize(("ready_after", "polls", "starts"), [(2, 3, True), (60, 60, False)])
def test_worker_waits_for_migration_check(
    tmp_path: Path, ready_after: int, polls: int, starts: bool
) -> None:
    """Vary when the migration check succeeds and observe whether the worker starts."""
    python = tmp_path / "python"
    python.write_text(
        """#!/bin/sh
case "$*" in
  -) exit 0 ;;
  "manage.py migrate --check")
    count=$(cat polls)
    count=$((count + 1))
    echo "$count" > polls
    if [ "$count" -gt "$READY_AFTER" ]; then exit 0; fi
    echo "migration check diagnostic $count" >&2
    exit 1 ;;
  *) exit 2 ;;
esac
"""
    )
    sleep = tmp_path / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n")
    for executable in (python, sleep):
        executable.chmod(0o755)
    (tmp_path / "polls").write_text("0")
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "READY_AFTER": str(ready_after),
    }
    result = subprocess.run(
        ["sh", ENTRYPOINT, "sh", "-c", "echo worker-started", "config.worker"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert int((tmp_path / "polls").read_text()) == polls
    assert (result.returncode == 0) == starts
    assert ("worker-started" in result.stdout) == starts
    if not starts:
        assert f"migration check diagnostic {polls}" in result.stderr
