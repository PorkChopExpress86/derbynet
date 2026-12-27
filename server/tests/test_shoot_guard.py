"""Tests for the duplicate-screenshot guard in ui/tests/browser/conftest.py (#888)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from ui.tests.browser import conftest as browser_conftest

SERVER_DIR = Path(__file__).resolve().parents[1]

PROBE_HEADER = """
from pathlib import Path
from types import SimpleNamespace
import pytest
from ui.tests.browser import conftest as bc

_shoot_owners = bc._shoot_owners

@pytest.fixture
def fake_page(monkeypatch, tmp_path):
    monkeypatch.setattr(bc, "SCREENSHOTS", tmp_path / "shots")
    return SimpleNamespace(
        size="phone",
        viewport_size={"width": 390, "height": 844},
        context=SimpleNamespace(
            browser=SimpleNamespace(browser_type=SimpleNamespace(name="chromium"))
        ),
        evaluate=lambda expr: 390,
        screenshot=lambda path, full_page=True: Path(path).write_bytes(b"png"),
    )
"""


def _run_probe(tmp_path: Path, name: str, body: str, *extra: str):
    probe = tmp_path / name
    probe.write_text(PROBE_HEADER + body)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            *extra,
            f"--basetemp={tmp_path / 'basetemp'}",
            str(probe),
        ],
        cwd=SERVER_DIR,
        capture_output=True,
        text=True,
        env={**os.environ, "DERBYNET_SCREENSHOT_DIR": str(tmp_path / "shots")},
        timeout=60,
    )


@pytest.mark.parametrize("workers", ["0", "2"], ids=["one-worker", "two-workers"])
def test_duplicate_screenshot_fails_naming_both_tests(tmp_path, workers):
    done = _run_probe(
        tmp_path,
        "test_dup_probe.py",
        """
def test_first(fake_page):
    bc.shoot(fake_page, "dup-name")

def test_second(fake_page):
    bc.shoot(fake_page, "dup-name")
""",
        f"-n={workers}",
    )
    assert done.returncode == 1
    assert "duplicate screenshot dup-name-phone.png (chromium):" in done.stdout
    assert "test_first" in done.stdout
    assert "test_second" in done.stdout


def test_repeated_test_may_overwrite_its_own_screenshot(tmp_path):
    done = _run_probe(
        tmp_path,
        "test_repeat_probe.py",
        """
def test_one(fake_page):
    bc.shoot(fake_page, "repeat-name")
""",
        "--count=2",
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_current_test_id_normalizes_repeat_suffixes(monkeypatch):
    monkeypatch.setenv(
        "PYTEST_CURRENT_TEST", "ui/tests/browser/test_a.py::test_x[phone-1-2] (call)"
    )
    assert (
        browser_conftest._current_test_id()
        == "ui/tests/browser/test_a.py::test_x[phone]"
    )
    monkeypatch.setenv(
        "PYTEST_CURRENT_TEST", "ui/tests/browser/test_a.py::test_x[1-2] (call)"
    )
    assert browser_conftest._current_test_id() == "ui/tests/browser/test_a.py::test_x"
