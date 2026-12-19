"""Modes for the tests of a file or folder this server's user cannot read or
write (#796, #799)."""

import contextlib
import os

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
