"""Helpers for the tests of a file or folder this server's user cannot read
or write (#796, #799): its mode, and `manage.py` run on it."""

import contextlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

not_as_root = pytest.mark.skipif(
    os.geteuid() == 0, reason="root reads and writes a folder whatever its mode"
)


@contextlib.contextmanager
def locked(path, mode=0):
    """`path` at `mode`, every mode bit off by default, its own mode given
    back after so that `tmp_path` can be removed."""
    own = path.stat().st_mode & 0o7777
    path.chmod(mode)
    try:
        yield
    finally:
        path.chmod(own)


def manage_py(data_dir, config_dir, *args, secret_key=True, cwd=None):
    """`manage.py` in a subprocess, as a user runs it, on a SQLite server
    whose folders are `data_dir` and `config_dir`, from `cwd`, by default
    the folder that holds `manage.py`. Without `secret_key`,
    `DJANGO_SECRET_KEY` is unset, so that settings.py reads its key from
    `config_dir`, or writes its key there."""
    server = Path(__file__).resolve().parents[1]
    env = {"DERBYNET_DATA_DIR": str(data_dir), "DERBYNET_CONFIG_DIR": str(config_dir)}
    if secret_key:
        env["DJANGO_SECRET_KEY"] = "test"
    return subprocess.run(
        [sys.executable, str(server / "manage.py"), *args],
        cwd=cwd or server,
        # Only these, so that a Postgres run's DATABASE_URL stays out.
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
