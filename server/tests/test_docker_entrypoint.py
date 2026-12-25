"""The Docker entrypoint's choice of derbynet's uid and gid, its takeover line
(D106, #350), and its wait for the gunicorns' sockets (#819).

`server/docker/entrypoint.sh` defines `derbynet_ids`, `takeover` and
`wait_for_sockets` as shell functions, so these tests run them in bash, under
the entrypoint's own shell options, with no Docker. checks.sh's bind-mount,
uid-env, uid-root, uid-takeover and events checks run the same rules in the
built image.
"""

import os
import re
import socket
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = ROOT / "server" / "docker" / "entrypoint.sh"
# The image's own ids in these tests, as /opt/derbynet/derbynet-ids holds
# them.
IMAGE_IDS = ("999", "998")


def shell_function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{.*?^\}}$", ENTRYPOINT.read_text(), re.M | re.S)
    assert match, f"entrypoint.sh defines no {name}()"
    return match.group()


def run(name: str, args: list[str], env: dict[str, str] | None = None):
    """`name args...` under the entrypoint's shell options, with its log(),
    die(), id_max and in_id_range(), and only the given DERBYNET_UID and
    DERBYNET_GID."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in ("DERBYNET_UID", "DERBYNET_GID")
    }
    environment.update(env or {})
    log_die = "\n".join(
        line
        for line in ENTRYPOINT.read_text().splitlines()
        if line.startswith(("log() ", "die() ", "id_max=", "in_id_range() "))
    )
    return subprocess.run(
        [
            "bash",
            "-c",
            f'set -euo pipefail\n{log_die}\n{shell_function(name)}\n{name} "$@"',
            "bash",
            *args,
        ],
        env=environment,
        capture_output=True,
        text=True,
    )


def ids(owner: tuple[str, str], env: dict[str, str] | None = None) -> str:
    done = run("derbynet_ids", [*owner, *IMAGE_IDS], env)
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
    return done.stdout.strip()


def refusal(env: dict[str, str]) -> str:
    done = run("derbynet_ids", ["4321", "4321", *IMAGE_IDS], env)
    assert done.returncode == 1
    assert done.stdout == ""
    return done.stderr


def test_the_variables_win_over_the_folder_owner():
    assert ids(("4321", "4322"), {"DERBYNET_UID": "2345", "DERBYNET_GID": "2346"}) == (
        "2345 2346"
    )


@pytest.mark.parametrize("unset", [{}, {"DERBYNET_UID": "", "DERBYNET_GID": ""}])
def test_with_both_unset_a_non_root_owner_is_taken(unset):
    """Empty counts as unset, as compose.yaml passes a line .env lacks."""
    assert ids(("4321", "4322"), unset) == "4321 4322"


def test_a_root_owned_folder_keeps_the_image_ids():
    assert ids(("0", "0")) == "999 998"
    assert ids(("0", "4322")) == "999 998"


def test_an_owner_in_roots_group_keeps_the_image_gid():
    """D109: a folder of uid 4321 in gid 0 takes
    the uid alone."""
    assert ids(("4321", "0")) == "4321 998"


@pytest.mark.parametrize(
    ("uid", "gid", "expected"),
    [
        ("1", "1", "1 1"),
        ("33", "100", "33 100"),
        ("2147483647", "2147483647", "2147483647 2147483647"),
        ("0100", "0033", "100 33"),
    ],
)
def test_ids_in_the_range_pass_as_numbers(uid, gid, expected):
    """The range's ends, and a leading zero, which usermod gets without."""
    assert ids(("0", "0"), {"DERBYNET_UID": uid, "DERBYNET_GID": gid}) == expected


@pytest.mark.parametrize(
    ("owner", "expected"),
    [
        (("2147483647", "4322"), "2147483647 4322"),
        (("4321", "2147483647"), "4321 2147483647"),
        # Root's folder keeps the image's ids, which `docker exec -u` takes,
        # whatever its gid.
        (("0", "2147483648"), "999 998"),
    ],
)
def test_with_both_unset_an_owner_at_the_range_end_is_taken(owner, expected):
    """D162: 2147483647 is the largest id an owner may have, as uid and as
    gid; one the image would not take does not count (D164)."""
    assert ids(owner) == expected


OWNER_LINE = (
    "derbynet: the data folder belongs to {}, past the 1 to 2147483647 range "
    "of ids 'docker exec -u' takes on Docker 29. Give it to a uid and gid in "
    "that range on the host ('sudo chown -R <uid>:<gid> <folder>'), or set "
    "DERBYNET_UID and DERBYNET_GID to such ids.\n"
)


@pytest.mark.parametrize(
    ("owner", "line"),
    [
        (("2147483648", "4322"), OWNER_LINE.format("uid 2147483648")),
        (("4321", "2147483648"), OWNER_LINE.format("gid 2147483648")),
        (("2147483648", "0"), OWNER_LINE.format("uid 2147483648")),
        (
            ("3000000000", "3000000000"),
            OWNER_LINE.format("uid 3000000000 and gid 3000000000"),
        ),
    ],
)
def test_with_both_unset_an_owner_past_the_range_stops_with_one_line(owner, line):
    """D162: an owner past 2147483647, as uid or as gid, stops the start
    rather than run as a user `docker exec -u` cannot reach (#600)."""
    done = run("derbynet_ids", [*owner, *IMAGE_IDS])
    assert done.returncode == 1
    assert done.stdout == ""
    assert done.stderr == line


ROOT_LINE = (
    "derbynet: {}={} is root's id, and the image refuses to run the server as "
    "root. Set it to your own user's, as 'id -u' and 'id -g' print them.\n"
)
RANGE_LINE = (
    "derbynet: {} must be a whole number from 1 to 2147483647, as 'id -u' and "
    "'id -g' print them, not '{}'\n"
)


@pytest.mark.parametrize(
    ("uid", "gid", "line"),
    [
        ("0", "1000", ROOT_LINE.format("DERBYNET_UID", "0")),
        ("1000", "0", ROOT_LINE.format("DERBYNET_GID", "0")),
        ("00", "1000", ROOT_LINE.format("DERBYNET_UID", "00")),
        ("0.5", "1000", RANGE_LINE.format("DERBYNET_UID", "0.5")),
        ("1.5", "1000", RANGE_LINE.format("DERBYNET_UID", "1.5")),
        ("-1", "1000", RANGE_LINE.format("DERBYNET_UID", "-1")),
        ("2147483648", "1000", RANGE_LINE.format("DERBYNET_UID", "2147483648")),
        ("1000", "2147483648", RANGE_LINE.format("DERBYNET_GID", "2147483648")),
        ("2147483647.5", "1", RANGE_LINE.format("DERBYNET_UID", "2147483647.5")),
        ("1000", "99999999999", RANGE_LINE.format("DERBYNET_GID", "99999999999")),
        ("abc", "1000", RANGE_LINE.format("DERBYNET_UID", "abc")),
        # Past bash's arithmetic, which would wrap it to a small id.
        (
            "18446744073709552616",
            "1000",
            RANGE_LINE.format("DERBYNET_UID", "18446744073709552616"),
        ),
    ],
)
def test_root_and_malformed_ids_stop_with_one_line(uid, gid, line):
    assert refusal({"DERBYNET_UID": uid, "DERBYNET_GID": gid}) == line


@pytest.mark.parametrize(
    ("env", "line"),
    [
        (
            {"DERBYNET_UID": "1000"},
            "derbynet: DERBYNET_GID is unset; set both DERBYNET_UID and "
            "DERBYNET_GID, or neither.\n",
        ),
        (
            {"DERBYNET_UID": "1000", "DERBYNET_GID": ""},
            "derbynet: DERBYNET_GID is unset; set both DERBYNET_UID and "
            "DERBYNET_GID, or neither.\n",
        ),
        (
            {"DERBYNET_GID": "1000"},
            "derbynet: DERBYNET_UID is unset; set both DERBYNET_UID and "
            "DERBYNET_GID, or neither.\n",
        ),
    ],
    ids=["uid-alone", "uid-and-empty-gid", "gid-alone"],
)
def test_one_without_the_other_stops_with_one_line(env, line):
    """D108: the line names the unset one."""
    assert refusal(env) == line


# ----- takeover ---------------------------------------------------------------

TAKEOVER = (
    "derbynet: the files under {} belong to uid {} (gid {}); giving them to "
    "uid {} (gid {}), once, which takes longer the more photos the folder "
    "holds\n"
)


def takeover(folder: Path, *ids: str) -> str:
    done = run("takeover", [*ids, str(folder)])
    assert done.returncode == 0, done.stderr
    assert done.stdout == ""
    return done.stderr


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "secret_key").write_text("x")
    return tmp_path


def test_a_new_uid_logs_one_line_naming_both(folder):
    assert takeover(folder, "999", "998", "2345", "2346") == TAKEOVER.format(
        folder, 999, 998, 2345, 2346
    )


def test_a_new_gid_alone_logs_the_line(folder):
    assert takeover(folder, "2345", "998", "2345", "2346") == TAKEOVER.format(
        folder, 2345, 998, 2345, 2346
    )


def test_a_folder_already_derbynets_logs_nothing(folder):
    assert takeover(folder, "2345", "2346", "2345", "2346") == ""


def test_an_empty_folder_logs_nothing(tmp_path):
    """A new volume, root's and empty, logs nothing; with a file it logs (D110)."""
    assert takeover(tmp_path, "0", "0", "2345", "2346") == ""
    (tmp_path / ".hidden").write_text("x")
    assert takeover(tmp_path, "0", "0", "2345", "2346") == TAKEOVER.format(
        tmp_path, 0, 0, 2345, 2346
    )


@pytest.fixture
def wait_for_sockets(tmp_path):
    """Starts `wait_for_sockets` on a folder with those sockets, beside a
    process for each gunicorn, the second ended first when `events_dies`. It
    prints each `sleep` the function takes, and takes none when `skips`."""
    started = []

    def start(*names, events_dies=False, skips=False) -> subprocess.Popen:
        for name in names:
            listen(tmp_path / name)
        lives = "true" if events_dies else "env sleep 60"
        script = f"""set -euo pipefail
            {shell_function("wait_for_sockets")}
            trap 'kill $(jobs -rp) 2>/dev/null || true' EXIT
            sleep() {{ echo "$1"; {"true" if skips else 'env sleep "$1"'}; }}
            env sleep 60 & gunicorn_pid=$!
            {lives} & events_pid=$!
            {"wait $events_pid" if events_dies else ""}
            wait_for_sockets "$1"
            echo ended"""
        process = subprocess.Popen(
            ["bash", "-c", script, "bash", str(tmp_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        started.append(process)
        return process

    yield start
    for process in started:
        process.terminate()
        process.communicate(timeout=30)


def listen(path: Path) -> None:
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))


def test_the_wait_ends_at_once_with_both_sockets_there(wait_for_sockets):
    waiting = wait_for_sockets("gunicorn.sock", "events.sock")

    assert waiting.communicate(timeout=30)[0] == "ended\n"
    assert waiting.returncode == 0


@pytest.mark.parametrize(
    ("first", "second"),
    [("gunicorn.sock", "events.sock"), ("events.sock", "gunicorn.sock")],
)
def test_the_wait_goes_on_until_the_second_socket(
    wait_for_sockets, tmp_path, first, second
):
    waiting = wait_for_sockets(first)
    with pytest.raises(subprocess.TimeoutExpired):
        waiting.wait(timeout=1)

    listen(tmp_path / second)

    assert waiting.communicate(timeout=30)[0].endswith("\nended\n")


def test_the_wait_gives_up_after_10_s(wait_for_sockets):
    waiting = wait_for_sockets("gunicorn.sock", skips=True)

    *sleeps, last = waiting.communicate(timeout=30)[0].splitlines()
    assert last == "ended"
    assert sum(map(float, sleeps)) == pytest.approx(10)


def test_the_wait_ends_at_once_when_a_gunicorn_has_exited(wait_for_sockets):
    waiting = wait_for_sockets("gunicorn.sock", events_dies=True)

    assert waiting.communicate(timeout=30)[0] == "ended\n"
    assert waiting.returncode == 0
