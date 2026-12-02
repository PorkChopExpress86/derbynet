"""`manage.py build_css` with a stand-in Tailwind CLI (#40)."""

import hashlib
import io

import pytest
from django.core.management import CommandError, call_command

from ui import css_build

# A stand-in CLI: writes a fixed stylesheet to the path after --output.
FAKE_CLI = b"""#!/bin/sh
while [ $# -gt 0 ] && [ "$1" != "--output" ]; do shift; done
printf '.built{}' > "$2"
"""


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """The command reads the cache under a temporary home and the shipped
    folder under an empty one, so the dev image's own CLI stays out, and the
    release "download" is the stand-in, with its own checksum pinned."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(css_build, "SHIPPED", tmp_path / "shipped")
    monkeypatch.delenv("DERBYNET_TAILWIND", raising=False)
    platform = css_build._platform()
    monkeypatch.setitem(
        css_build.SHA256, platform, hashlib.sha256(FAKE_CLI).hexdigest()
    )
    downloads = []

    def urlopen(url, timeout):
        downloads.append(url)
        return io.BytesIO(FAKE_CLI)

    monkeypatch.setattr(css_build.urllib.request, "urlopen", urlopen)
    output = tmp_path / "app.css"
    monkeypatch.setattr(css_build, "OUTPUT", output)
    return downloads, output


def test_fetch_downloads_the_pinned_release_once(cli):
    downloads, output = cli

    call_command("build_css", "--fetch", stdout=io.StringIO())
    call_command("build_css", "--fetch", stdout=io.StringIO())

    assert downloads == [
        f"https://github.com/tailwindlabs/tailwindcss/releases/download"
        f"/v{css_build.TAILWIND_VERSION}/tailwindcss-{css_build._platform()}"
    ]
    assert output.read_text() == ".built{}"


def test_fetch_refuses_a_download_with_the_wrong_checksum(cli, monkeypatch):
    monkeypatch.setitem(css_build.SHA256, css_build._platform(), "0" * 64)

    with pytest.raises(CommandError, match="is not Tailwind CLI"):
        call_command("build_css", "--fetch", stdout=io.StringIO())
    assert not css_build.binary_path().exists()


def test_check_exits_1_on_stale_css(cli):
    downloads, output = cli
    call_command("build_css", "--fetch", stdout=io.StringIO())
    output.write_text(".stale{}")

    with pytest.raises(CommandError, match="is out of date"):
        call_command("build_css", "--check", stdout=io.StringIO())
    assert output.read_text() == ".stale{}"


def test_check_passes_on_fresh_css(cli):
    call_command("build_css", "--fetch", stdout=io.StringIO())
    out = io.StringIO()

    call_command("build_css", "--check", stdout=out)

    assert "is up to date" in out.getvalue()


def test_the_script_and_the_command_agree(cli, capsys):
    """CI runs the script, developers the command."""
    call_command("build_css", "--fetch", stdout=io.StringIO())
    cli[1].write_text(".stale{}")

    assert css_build.main(["check"]) == 1
    assert "is out of date" in capsys.readouterr().out


def ship(tmp_path, data=FAKE_CLI):
    """Puts `data` where the dev image ships the CLI (D149, #572)."""
    name = f"tailwindcss-{css_build.TAILWIND_VERSION}-{css_build._platform()}"
    path = tmp_path / "shipped" / name
    path.parent.mkdir()
    path.write_bytes(data)
    path.chmod(0o755)
    return path


def test_a_shipped_cli_checks_and_builds_with_no_fetch(cli, tmp_path):
    """#572: on a fresh cache, `check` and `build` need no fetch first."""
    downloads, output = cli
    shipped = ship(tmp_path)
    out = io.StringIO()

    call_command("build_css", stdout=io.StringIO())
    assert output.read_text() == ".built{}"
    call_command("build_css", "--check", stdout=out)

    assert "is up to date" in out.getvalue()
    assert downloads == []
    assert css_build.binary_path() == shipped
    assert not (tmp_path / "cache").exists()


def test_fetch_downloads_nothing_when_the_cli_is_shipped(cli, tmp_path):
    downloads, _ = cli
    shipped = ship(tmp_path)
    out = io.StringIO()

    call_command("build_css", "--fetch", stdout=out)

    assert downloads == []
    assert str(shipped) in out.getvalue()


def test_a_shipped_cli_with_the_wrong_checksum_is_refused(cli, tmp_path):
    ship(tmp_path, FAKE_CLI + b"# changed\n")

    with pytest.raises(CommandError, match="is not Tailwind CLI"):
        call_command("build_css", stdout=io.StringIO())


def test_derbynet_tailwind_wins_over_a_shipped_cli(cli, tmp_path, monkeypatch):
    ship(tmp_path)
    mine = tmp_path / "mine"
    monkeypatch.setenv("DERBYNET_TAILWIND", str(mine))

    assert css_build.binary_path() == mine


def test_with_nothing_shipped_the_cli_is_in_the_cache(cli, tmp_path, monkeypatch):
    """The fallback (#572): `XDG_CACHE_HOME`, else `~/.cache`."""
    name = f"tailwindcss-{css_build.TAILWIND_VERSION}-{css_build._platform()}"
    assert css_build.binary_path() == tmp_path / "cache" / "derbynet" / name

    monkeypatch.delenv("XDG_CACHE_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert css_build.binary_path() == tmp_path / "home" / ".cache" / "derbynet" / name
