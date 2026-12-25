""".github/ubuntu-mirror.sh puts its mirror first only when the mirror serves
a package index at a usable speed.  On 2026-11-13 a download from
mirrors.edge.kernel.org hung for 39 min until CI cancelled the job (run
43366304478); a mirror like that now leaves the runner's list unchanged.

On 2026-11-14 the same download hung for 49 min after a probe that passed
(run 43640908879).  apt's own timeout counts only silence, and a server
that sends a byte every few seconds holds apt-get for as long as it likes
(the trickling-mirror test below).  So the script bounds each
apt-get with a shim, which takes the mirror out and runs apt-get again,
and writes an apt.conf drop-in so a silent mirror costs seconds.

It also takes packages.microsoft.com, which the runner's image lists, out of
apt's sources: when that host answers 403, `apt-get update` fails and the
job with it (#825)."""

import hashlib
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / ".github" / "ubuntu-mirror.sh"
INDEX = "/dists/noble-updates/main/binary-amd64/Packages.gz"
RUNNER = (
    "http://azure.archive.ubuntu.com/ubuntu/\tpriority:1\n"
    "https://archive.ubuntu.com/ubuntu/\tpriority:2\n"
    "https://security.ubuntu.com/ubuntu/\tpriority:3\n"
)


class Mirror(BaseHTTPRequestHandler):
    """/repo serves a one-suite apt repository, and /drip and /silent hold
    every download from it (a byte every half second, or nothing after the
    first 100),
    /fast serves the index at once, /stall sends its headers and a few
    bytes and then nothing, /trickle sends 200 kB/s, above the probe's
    50 kB/s floor, for 50 s, /moved redirects, /empty answers 200 with no
    body, /missing has no index, /forbidden answers 403."""

    requested: list[str] = []

    def do_GET(self):
        Mirror.requested.append(self.path)
        if self.path.startswith("/repo/ubuntu/dists/"):
            body = REPO.get(self.path.removeprefix("/repo/ubuntu"))
            if body is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/drip/ubuntu/dists/"):
            # A byte every half second: never silent for apt's timeout.
            self.send_response(200)
            self.send_header("Content-Length", "1000000")
            self.end_headers()
            for _ in range(120):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.5)
        elif self.path.startswith("/silent/ubuntu/dists/"):
            self.send_response(200)
            self.send_header("Content-Length", "1000000")
            self.end_headers()
            self.wfile.write(b"x" * 100)
            self.wfile.flush()
            time.sleep(60)
        elif self.path == "/fast/ubuntu" + INDEX:
            body = b"x" * 1_000_000
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/stall/ubuntu" + INDEX:
            self.send_response(200)
            self.send_header("Content-Length", "1000000")
            self.end_headers()
            self.wfile.write(b"x" * 100)
            self.wfile.flush()
            time.sleep(8)
        elif self.path == "/trickle/ubuntu" + INDEX:
            self.send_response(200)
            self.send_header("Content-Length", "10000000")
            self.end_headers()
            for _ in range(500):
                self.wfile.write(b"x" * 20_000)
                self.wfile.flush()
                time.sleep(0.1)
        elif self.path == "/moved/ubuntu" + INDEX:
            self.send_response(302)
            self.send_header("Location", "/fast/ubuntu" + INDEX)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/empty/ubuntu" + INDEX:
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_error({"forbidden": 403}.get(self.path.split("/")[1], 404))

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Mirror)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


# A one-package index, and a Release file that lists it: enough for
# `apt-get update` from a `[trusted=yes]` source.
PACKAGES = b"Package: derbynet-probe\nVersion: 1\nArchitecture: all\n\n"
PACKAGES_PATH = "/dists/noble/main/binary-amd64/Packages"
REPO = {PACKAGES_PATH: PACKAGES}
REPO["/dists/noble/Release"] = (
    "Suite: noble\nCodename: noble\nDate: Thu, 01 Jan 2026 00:00:00 UTC\n"
    "Components: main\nArchitectures: amd64\n"
    "SHA256:\n"
    f" {hashlib.sha256(PACKAGES).hexdigest()} {len(PACKAGES)}"
    " main/binary-amd64/Packages\n"
).encode()


def script(tmp_path, mirror, **env):
    return subprocess.run(
        ["sh", str(SCRIPT)],
        env={
            "PATH": "/usr/bin:/bin",
            "APT_MIRRORS_LIST": str(tmp_path / "apt-mirrors.txt"),
            "APT_FOLDER": str(tmp_path / "etc"),
            "UBUNTU_MIRROR": mirror,
            "UBUNTU_CODENAME": "noble",
            "MIRROR_STALL_SECONDS": "1",
            "MIRROR_PROBE_SECONDS": "5",
            "APT_CONF": str(tmp_path / "80derbynet-timeouts"),
            "APT_GET_SHIM": str(tmp_path / "apt-get"),
            "APT_GET": str(tmp_path / "real-apt-get"),
            **env,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


def run(tmp_path, mirror, listed=RUNNER, **env):
    mirrors = tmp_path / "apt-mirrors.txt"
    if listed is not None:
        mirrors.write_text(listed)
    Mirror.requested.clear()
    started = time.monotonic()
    done = script(tmp_path, mirror, **env)
    assert done.returncode == 0, done.stderr
    listed = mirrors.read_text() if mirrors.exists() else None
    return listed, done.stdout, time.monotonic() - started


def test_a_mirror_that_serves_the_index_goes_first(tmp_path, server):
    mirror = f"{server}/fast/ubuntu/"

    listed, printed, _ = run(tmp_path, mirror)

    assert listed == (
        f"{mirror}\tpriority:1\n"
        "http://azure.archive.ubuntu.com/ubuntu/\tpriority:2\n"
        "https://archive.ubuntu.com/ubuntu/\tpriority:3\n"
        "https://security.ubuntu.com/ubuntu/\tpriority:4\n"
    )
    assert printed == listed
    assert Mirror.requested == ["/fast/ubuntu" + INDEX]


def test_a_mirror_that_stalls_leaves_the_list_and_ends_within_its_bound(
    tmp_path, server
):
    """The stall bound is 1 s, and the handler holds its connection 8 s."""
    listed, printed, took = run(tmp_path, f"{server}/stall/ubuntu/")

    assert listed == RUNNER
    assert "failed the probe" in printed
    assert took < 5


def test_a_mirror_slower_than_its_whole_bound_leaves_the_list(tmp_path, server):
    """The whole bound is 5 s, and the handler sends for 50 s at a speed
    the stall bound passes."""
    listed, printed, took = run(tmp_path, f"{server}/trickle/ubuntu/")

    assert listed == RUNNER
    assert "failed the probe" in printed
    assert took < 8


@pytest.mark.parametrize("answer", ["missing", "moved", "empty"])
def test_a_mirror_with_no_index_leaves_the_list_and_prints_it(tmp_path, server, answer):
    listed, printed, _ = run(tmp_path, f"{server}/{answer}/ubuntu/")

    assert listed == RUNNER
    assert printed.startswith(f"ubuntu-mirror.sh: {server}/{answer}/ubuntu/")
    assert "failed the probe" in printed
    assert printed.endswith(RUNNER)


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_a_list_that_has_the_mirror_is_left_unprobed(tmp_path, server, scheme):
    """By its host, whatever the scheme or path the list gives it."""
    mirror = f"{server}/fast/ubuntu/"
    host = server.split("://")[1]
    already = f"{scheme}://{host}/ubuntu\tpriority:1\n" + RUNNER

    listed, _, _ = run(tmp_path, mirror, already)

    assert listed == already
    assert Mirror.requested == []


def test_the_script_writes_apt_timeouts_whether_or_not_the_mirror_goes_first(
    tmp_path, server
):
    for answer in ("fast", "missing"):
        run(tmp_path, f"{server}/{answer}/ubuntu/", APT_TIMEOUT_SECONDS="7")

        assert (tmp_path / "80derbynet-timeouts").read_text().splitlines()[1:] == [
            'Acquire::http::Timeout "7";',
            'Acquire::https::Timeout "7";',
            'Acquire::Retries "1";',
        ]


def stand_in(tmp_path, program, text):
    """A PATH on which `program` is a shell script of `text`."""
    folder = tmp_path / "bin"
    folder.mkdir()
    (folder / program).write_text(f"#!/bin/sh\n{text}\n")
    (folder / program).chmod(0o755)
    return f"{folder}:/usr/bin:/bin"


def fake_apt_get(tmp_path, script):
    """The shim's real apt-get: it notes its arguments in `calls`, then runs
    `script`."""
    fake = tmp_path / "real-apt-get"
    fake.write_text(f'#!/bin/sh\necho "$*" >> {tmp_path}/calls\n{script}\n')
    fake.chmod(0o755)
    return tmp_path / "calls"


def shim(tmp_path, *args, **env):
    from tools.kill_guard import MARK

    # tools/mutate.py's runs refuse a signal to a process that no parent
    # chain leads back to them unless it carries the run's token, and
    # `setsid` parts the dpkg-lock test's holder from its parents (#448).
    started = time.monotonic()
    done = subprocess.run(
        [str(tmp_path / "apt-get"), *args],
        env={"PATH": "/usr/bin:/bin", MARK: os.environ.get(MARK, ""), **env},
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done, time.monotonic() - started


def test_the_shim_runs_apt_get_once_with_its_arguments(tmp_path, server):
    mirror = f"{server}/fast/ubuntu/"
    listed, _, _ = run(tmp_path, mirror)
    calls = fake_apt_get(tmp_path, "exit 0")

    done, _ = shim(tmp_path, "install", "-y", "imagemagick")

    assert done.returncode == 0
    assert calls.read_text() == "install -y imagemagick\n"
    assert (tmp_path / "apt-mirrors.txt").read_text() == listed
    assert "at most 300 s" in done.stderr


def test_an_apt_get_out_of_time_loses_the_mirror_and_runs_again(tmp_path, server):
    """The first run hangs while the mirror is listed, past the shim's 2 s;
    the second, without it, passes.  A second run of the script in the same
    job leaves the mirror out."""
    mirror = f"{server}/fast/ubuntu/"
    run(tmp_path, mirror, APT_GET_SECONDS="2")
    calls = fake_apt_get(
        tmp_path, f"grep -q /fast/ {tmp_path}/apt-mirrors.txt && sleep 30\nexit 0"
    )

    done, took = shim(tmp_path, "update")

    assert done.returncode == 0, done.stderr
    assert took < 10
    assert calls.read_text() == "update\nupdate\n"
    assert f"failed (exit 124, 124 is out of time); {mirror} leaves" in done.stderr
    without = (
        "http://azure.archive.ubuntu.com/ubuntu/\tpriority:2\n"
        "https://archive.ubuntu.com/ubuntu/\tpriority:3\n"
        "https://security.ubuntu.com/ubuntu/\tpriority:4\n"
    )
    assert (tmp_path / "apt-mirrors.txt").read_text() == without

    listed, printed, _ = run(tmp_path, mirror, listed=None)

    assert listed == without
    assert Mirror.requested == []
    assert "failed earlier in this job" in printed


def test_a_failing_apt_get_with_no_mirror_listed_keeps_its_status(tmp_path, server):
    run(tmp_path, f"{server}/missing/ubuntu/")
    calls = fake_apt_get(tmp_path, "exit 100")

    done, _ = shim(tmp_path, "install", "-y", "nothing")

    assert done.returncode == 100
    assert calls.read_text() == "install -y nothing\n"
    assert (tmp_path / "apt-mirrors.txt").read_text() == RUNNER


HOLD_LOCK = """
import fcntl, os, sys, time
lock = open(sys.argv[1], "w")
fcntl.lockf(lock, fcntl.LOCK_EX)
open(sys.argv[2], "w").write(str(os.getpid()))
time.sleep(30)
"""


def test_no_second_apt_get_runs_while_the_dpkg_lock_is_held(tmp_path, server):
    """#318's review: apt-get ran out of time while dpkg configured a package.
    dpkg runs in a session of its own, so the kill leaves it holding its lock,
    and a second apt-get fails on that lock.  Here the real
    apt-get starts a holder of a POSIX lock in a new session, as apt starts
    dpkg, then hangs past the shim's 2 s.  The holder's output goes to
    /dev/null, or the test would wait on its pipes."""
    mirror = f"{server}/fast/ubuntu/"
    lock = tmp_path / "lock"
    lock.touch()
    held = tmp_path / "holder"
    listed, _, _ = run(tmp_path, mirror, APT_GET_SECONDS="2", DPKG_LOCK=str(lock))
    calls = fake_apt_get(
        tmp_path,
        f"setsid {sys.executable} -c '{HOLD_LOCK}' {lock} {held}"
        " </dev/null >/dev/null 2>&1 &\n"
        # dash, /bin/sh here, has no $SECONDS; 300 steps of 0.1 s bound the wait.
        f'i=0; until [ -s {held} ] || [ "$i" -ge 300 ]; do\n'
        "i=$((i + 1)); sleep 0.1; done\n"
        "sleep 30",
    )
    try:
        done, took = shim(tmp_path, "install", "-y", "slowpkg")
        pid = held.read_text()
        name = Path(f"/proc/{pid}/comm").read_text().strip()
    finally:
        os.kill(int(held.read_text()), signal.SIGKILL)

    assert done.returncode == 124
    assert took < 10
    assert calls.read_text() == "install -y slowpkg\n"
    assert (
        f"and process {pid} ({name}) still holds {lock}; a second apt-get would"
        " fail on that lock, so none runs"
    ) in done.stderr
    assert (tmp_path / "apt-mirrors.txt").read_text() == listed


def test_a_lock_nobody_holds_lets_apt_get_run_again(tmp_path, server):
    """The same hang with the lock file there and free: the mirror leaves
    and apt-get runs a second time."""
    mirror = f"{server}/fast/ubuntu/"
    lock = tmp_path / "lock"
    lock.touch()
    run(tmp_path, mirror, APT_GET_SECONDS="2", DPKG_LOCK=str(lock))
    calls = fake_apt_get(
        tmp_path, f"grep -q /fast/ {tmp_path}/apt-mirrors.txt && sleep 30\nexit 0"
    )

    done, _ = shim(tmp_path, "update")

    assert done.returncode == 0, done.stderr
    assert calls.read_text() == "update\nupdate\n"
    assert "still holds" not in done.stderr


def test_a_runner_with_no_mirror_list_still_gets_the_bounds(tmp_path, server):
    listed, printed, _ = run(tmp_path, f"{server}/fast/ubuntu/", listed=None)
    calls = fake_apt_get(tmp_path, "exit 100")

    done, _ = shim(tmp_path, "update")

    assert listed is None
    assert printed == ""
    assert Mirror.requested == []
    assert (tmp_path / "80derbynet-timeouts").exists()
    assert done.returncode == 100
    assert calls.read_text() == "update\n"


APT_GET = shutil.which("apt-get", path="/usr/bin:/bin")


def apt_folder(tmp_path, sources):
    """An /etc/apt in tmp_path with each file `sources` names, and an
    apt.conf that has the real apt-get, as this user, keep to tmp_path."""
    etc = tmp_path / "etc"
    for folder in ("etc/apt.conf.d", "etc/sources.list.d"):
        (tmp_path / folder).mkdir(parents=True)
    for folder in ("lists/partial", "cache/archives/partial"):
        (tmp_path / folder).mkdir(parents=True)
    for name, text in sources.items():
        (etc / name).write_bytes(text.encode())
    (etc / "apt.conf").write_text(
        f'Dir::Etc "{etc}/";\n'
        f'Dir::State::Lists "{tmp_path}/lists/";\n'
        f'Dir::Cache "{tmp_path}/cache/";\n'
        'Debug::NoLocking "true";\n'
        f'APT::Sandbox::User "{pwd.getpwuid(os.getuid()).pw_name}";\n'
        'Acquire::Languages "none";\n'
    )
    return etc


def real_update(tmp_path, server, held, sources=(), **env):
    """`apt-get update`, through the shim, from a mirror list with `held`
    first and /repo second, and from the files of `sources`: the real
    apt-get, with every directory in tmp_path.  APT_CONFIG is read before
    apt.conf.d, so the script's drop-in there is the one apt reads.  /repo
    has no Release.gpg, and apt may keep no index for that, so a test reads
    what apt asked the two mirrors for."""
    held = f"{server}/{held}/ubuntu/"
    mirrors = tmp_path / "apt-mirrors.txt"
    etc = apt_folder(
        tmp_path,
        {
            "sources.list": f"deb [trusted=yes] mirror+file:{mirrors} noble main\n",
            **dict(sources),
        },
    )
    # Listed already, as when the probe passed and the stall came later.
    run(
        tmp_path,
        held,
        listed=f"{held}\tpriority:1\n{server}/repo/ubuntu/\tpriority:2\n",
        APT_CONF=str(etc / "apt.conf.d" / "80derbynet-timeouts"),
        APT_GET=APT_GET,
        APT_TIMEOUT_SECONDS="1",
        APT_RETRIES="0",
        **env,
    )
    done, took = shim(tmp_path, "update", APT_CONFIG=str(etc / "apt.conf"))
    return done, took, mirrors.read_text()


needs_apt = pytest.mark.skipif(APT_GET is None, reason="no apt-get on this host")


@needs_apt
def test_apt_falls_back_from_a_silent_mirror_within_the_drop_in_timeout(
    tmp_path, server
):
    """apt gives the silent mirror up after the drop-in's 1 s, file by file,
    and the update ends well inside the shim's bound."""
    done, took, listed = real_update(tmp_path, server, "silent", APT_GET_SECONDS="60")

    assert done.returncode == 0, done.stderr
    assert took < 20
    assert f"{server}/silent/ubuntu/\tpriority:1\n" in listed
    assert Mirror.requested[0] == "/silent/ubuntu/dists/noble/InRelease"
    assert Mirror.requested[-1] == "/repo/ubuntu" + PACKAGES_PATH


@needs_apt
def test_apt_held_by_a_trickling_mirror_is_ended_and_runs_without_it(tmp_path, server):
    """A byte every half second never trips apt's 1 s timeout; the shim's
    4 s bound ends it, and apt-get runs again from /repo."""
    done, took, listed = real_update(tmp_path, server, "drip", APT_GET_SECONDS="4")

    assert done.returncode == 0, done.stderr
    assert re.search(r"failed \(exit 124, .*/drip/ubuntu/ leaves", done.stderr)
    assert took < 20
    assert listed == f"{server}/repo/ubuntu/\tpriority:2\n"
    assert Mirror.requested[0] == "/drip/ubuntu/dists/noble/InRelease"
    assert Mirror.requested[-1] == "/repo/ubuntu" + PACKAGES_PATH


@needs_apt
@pytest.mark.parametrize("kind", ["list", "sources"])
@pytest.mark.parametrize(
    ("drop_host", "status", "runs"),
    [("127.0.0.1", 0, 0), ("packages.microsoft.com", 100, 2)],
    ids=["taken out", "left in"],
)
def test_an_apt_update_beside_a_source_that_answers_403(
    tmp_path, server, kind, drop_host, status, runs
):
    """The runner's Microsoft source, with this server for its host.  Left
    in, it fails the update with the mirror listed and again without it, for
    all that the local repository answers; taken out, apt never asks for
    it."""
    url = f"{server}/forbidden/ubuntu/26.04/prod"
    text = {
        "list": f"deb [arch=amd64 signed-by=/k/microsoft.gpg] {url} resolute main\n",
        "sources": f"Types: deb\nURIs: {url}\nSuites: resolute\n"
        "Components: main\nSigned-By: /k/microsoft.gpg\n",
    }[kind]

    done, _, _ = real_update(
        tmp_path,
        server,
        "missing",
        sources={f"sources.list.d/microsoft-prod.{kind}": text},
        APT_DROP_HOST=drop_host,
    )

    print(f"apt-get update: exit {done.returncode}\n{done.stdout}{done.stderr}")
    refused = "/forbidden/ubuntu/26.04/prod/dists/resolute/InRelease"
    print(f"requests for {refused}: {Mirror.requested.count(refused)}")
    assert done.returncode == status
    asked = [path for path in Mirror.requested if "forbidden" in path]
    assert asked == [refused] * runs
    assert "/repo/ubuntu" + PACKAGES_PATH in Mirror.requested


@pytest.mark.parametrize(
    ("answer", "lists", "says"),
    [
        ("fast", {}, ""),
        ("fast", {"apt-mirrors.txt": "MIRROR\tpriority:1\n"}, ""),
        ("fast", {"apt-mirrors.txt": "", "apt-mirrors.txt.dropped": ""}, "earlier in"),
        ("missing", {"apt-mirrors.txt": ""}, "failed the probe"),
        ("fast", {"apt-mirrors.txt": ""}, "/fast/ubuntu/\tpriority:1"),
    ],
    ids=["no list", "listed already", "dropped earlier", "probe fails", "goes first"],
)
def test_a_microsoft_source_leaves_every_file_whichever_way_the_script_ends(
    tmp_path, server, answer, lists, says
):
    """The host is the script's own default.  A second run in the same job
    finds nothing left to take out."""
    mirror = f"{server}/{answer}/ubuntu/"
    for name, text in lists.items():
        (tmp_path / name).write_text(text.replace("MIRROR", mirror))
    line = "deb https://packages.microsoft.com/ubuntu/26.04/prod resolute main\n"
    stanza = (
        "Types: deb\nURIs: https://packages.microsoft.com/repos/azure-cli/\n"
        "Suites: resolute\nComponents: main\n"
    )
    files = {
        "sources.list": line,
        "sources.list.d/microsoft-prod.list": line,
        "sources.list.d/azure-cli.sources": stanza,
    }
    etc = apt_folder(tmp_path, files)

    _, printed, _ = run(tmp_path, mirror, None)
    _, again, _ = run(tmp_path, mirror, None)

    assert {(etc / name).read_text() for name in files} == {""}
    taken_out = "".join(
        f"ubuntu-mirror.sh: {etc}/{name} loses its source on packages.microsoft.com:\n"
        + text
        for name, text in files.items()
    )
    # The glob puts the .list files first.
    assert printed.startswith(taken_out)
    assert says in printed.removeprefix(taken_out)
    assert "loses its source" not in again


def test_a_file_loses_its_microsoft_sources_and_keeps_the_rest(tmp_path, server):
    """A stanza goes whole when any of its URLs is on the host."""
    other = "deb-src [arch=amd64] https://cli.github.com/packages stable main # gh"
    lines = (
        "# Tools\n"
        "deb [ arch=amd64 signed-by=/k ] https://packages.microsoft.com/a b c\n"
        "\n"
        f"{other}\n"
        "deb https://packages.microsoft.com/repos/code stable main # [1] says"
    )
    stanza = (
        "# Ubuntu\nTypes: deb\nURIs: http://archive.ubuntu.com/ubuntu/\n"
        "Suites: resolute\nComponents: main\n"
    )
    microsoft = (
        "# Microsoft\nTypes: deb\nURIs: https://mirror.example/a\n"
        "# and\n"
        " https://mirror.example/b https://packages.microsoft.com/c\n"
        "Suites: resolute\nComponents: main\n"
    )
    etc = apt_folder(
        tmp_path,
        {
            "sources.list.d/mixed.list": lines,
            "sources.list.d/mixed.sources": f"{stanza}\n{microsoft}\n\n{stanza}",
        },
    )

    run(tmp_path, f"{server}/fast/ubuntu/", None)

    parts = etc / "sources.list.d"
    assert (parts / "mixed.list").read_text() == f"# Tools\n\n{other}\n"
    assert (parts / "mixed.sources").read_text() == f"{stanza}\n\n{stanza}"


def test_a_file_that_only_mentions_the_host_is_left_as_it_is(tmp_path, server):
    """In a comment, a key's path, another host's name or a URL's path; a
    rewritten file would be a new one, and gain a last newline."""
    files = {
        "sources.list": "#deb https://packages.microsoft.com/a b c\n"
        " #deb https://packages.microsoft.com/a b c\n"
        "deb [signed-by=/k/packages.microsoft.com.gpg] https://cli.github.com/a b c\n"
        "deb https://packages.microsoft.com.example/a b c\n"
        "deb https://eu.packages.microsoft.com/a b c\n"
        "deb https://mirror.example/packages.microsoft.com/a b c\n"
        "deb file:/srv/packages.microsoft.com b c",
        "sources.list.d/other.sources": "Types: deb\n"
        "# URIs: https://packages.microsoft.com/a\n"
        "URIs: https://cli.github.com/a\n"
        "#  https://packages.microsoft.com/a\n"
        "Suites: b\nComponents: c\n"
        "Signed-By: /k/packages.microsoft.com.gpg\n"
        "X-Home: https://packages.microsoft.com/a",
        "sources.list.d/microsoft-prod.list.save": "deb https://packages.microsoft.com/a",
    }
    etc = apt_folder(tmp_path, files)
    before = {name: (etc / name).stat().st_ino for name in files}

    _, printed, _ = run(tmp_path, f"{server}/fast/ubuntu/", None)

    assert printed == ""
    assert {name: (etc / name).read_text() for name in files} == files
    assert {name: (etc / name).stat().st_ino for name in files} == before


@needs_apt
def test_the_script_looks_in_the_machines_apt_folder_by_default(tmp_path, server):
    """A stand-in for awk notes the file it is given and opens none, so the
    machine's own sources are neither read nor changed."""
    given = tmp_path / "given"
    given.touch()
    path = stand_in(tmp_path, "awk", f'for last; do :; done; echo "$last" >> {given}')

    done = script(tmp_path, f"{server}/fast/ubuntu/", PATH=path, APT_FOLDER="")

    assert done.returncode == 0, done.stderr
    assert {name[:9] for name in given.read_text().splitlines()} == {"/etc/apt/"}


def test_a_changed_file_keeps_its_mode_and_the_link_to_it(tmp_path, server):
    other = "deb https://cli.github.com/packages stable main\n"
    shared = tmp_path / "shared.list"
    shared.write_text(f"deb https://packages.microsoft.com/a b c\n{other}")
    shared.chmod(0o666)
    link = apt_folder(tmp_path, {}) / "sources.list.d" / "microsoft-prod.list"
    link.symlink_to(shared)

    run(tmp_path, f"{server}/fast/ubuntu/", None)

    assert link.is_symlink()
    assert shared.read_text() == other
    assert shared.stat().st_mode & 0o777 == 0o666


@pytest.mark.parametrize(
    ("program", "fails", "status"),
    [
        ("cp", "exit 1", 1),
        ("mv", 'case $2 in *.list) kill -KILL "$PPID"; exit 1 ;; esac', -9),
        ("mv", "case $2 in *.list) exit 1 ;; esac", 1),
        ("awk", "case $* in *want=drop*) exit 2 ;; esac", 2),
        ("awk", 'case $* in *want=keep*) printf "half a l"; exit 2 ;; esac', 2),
    ],
    ids=[
        "no copy",
        "killed at the rename",
        "no rename",
        "no reading it",
        "no writing it",
    ],
)
def test_a_run_that_stops_short_leaves_the_file_whole_for_the_next(
    tmp_path, server, program, fails, status
):
    line = "deb https://packages.microsoft.com/a b c\n"
    other = "deb https://cli.github.com/packages stable main\n"
    etc = apt_folder(tmp_path, {"sources.list.d/microsoft-prod.list": line + other})
    source = etc / "sources.list.d" / "microsoft-prod.list"
    path = stand_in(tmp_path, program, f'{fails}\nexec /usr/bin/{program} "$@"')
    mirror = f"{server}/fast/ubuntu/"

    done = script(tmp_path, mirror, PATH=path)

    assert done.returncode == status
    assert source.read_text() == line + other

    run(tmp_path, mirror, None)

    assert source.read_text() == other
    assert os.listdir(source.parent) == [source.name]


@needs_apt
@pytest.mark.parametrize("kind", ["list", "sources"])
def test_the_script_takes_out_the_sources_apt_would_fetch_from_the_host(
    tmp_path, server, kind
):
    """Each form is a source with one character dropped, one printable
    character put in at a `^`, or its URL written another way.  `apt-get
    update --print-uris` names what apt would fetch for it and for a source
    on another host after it.  apt refuses some forms whole, and those are
    left out here."""
    from concurrent.futures import ThreadPoolExecutor

    sources, other = {
        "list": (
            [
                "^deb ^[^arch=amd64^ ^trusted=yes^]^ "
                "^https^:^//^pack^ages.microsoft.com^/a^ ^noble^ main\n",
                "deb [ trusted=yes ] https://packages.microsoft.com/a noble main\n",
                "deb [ trusted=yes ] https://third.example/a noble main"
                " # [x] https://packages.microsoft.com/a\n",
                "deb [ ]https://third.example/a noble main"
                " # [x] https://packages.microsoft.com/a\n",
            ],
            "deb [trusted=yes] https://other.example/ noble main\n",
        ),
        "sources": (
            [
                "^Types: deb\n^URI^s^:^ ^https^:^//^pack^ages.microsoft.com^/a^\n"
                "^Suites: noble\nComponents: main\nTrusted: yes^\n^\n",
                "Types: deb\nURIs:\n https://third.example/a\n"
                "# https://packages.microsoft.com/a\n"
                " https://packages.microsoft.com/b\n"
                "Suites: noble\nComponents: main\nTrusted: yes\n\n",
                "Types: deb\nURIs: https://third.example/a\n"
                "# https://packages.microsoft.com/a\n"
                "X-Home: https://packages.microsoft.com/b\n"
                "Suites: noble\nComponents: main\nTrusted: yes\n\n",
            ],
            "Types: deb\nURIs: https://other.example/\nSuites: noble\n"
            "Components: main\nTrusted: yes\n\n",
        ),
    }[kind]
    plain = [source.replace("^", "") for source in sources]
    spelled = [
        plain[0].replace("https://packages.microsoft.com", url)
        for url in (
            "https://packages.microsoft.com:8090",
            "https://me@packages.microsoft.com",
            "https://me:pw@packages.microsoft.com:443",
            "https://Packages.Microsoft.COM",
            "https:packages.microsoft.com",
            "mirror+https://packages.microsoft.com",
        )
    ]
    # A stanza's last colon stays: without it apt runs the stanza on into the
    # next, and reads that one's URIs alone, with this stanza there or gone.
    # So does the last newline, or the source after it would join its line.
    dropped = [
        source[:at] + source[at + 1 :]
        for source in plain
        for at in range(len(source) - 1)
        if source[at:] != ": yes\n\n"
    ]
    pieces = sources[0].split("^")
    put_in = [
        "".join([*pieces[:at], new, *pieces[at:]])
        for at in range(1, len(pieces))
        for new in [*map(chr, range(ord(" "), ord("~") + 1)), *"\t\r\v\f"]
    ]
    forms = plain + spelled + dropped + put_in
    etc = apt_folder(tmp_path, {})

    def hosts(number):
        """The hosts apt would ask, or none when it refuses the file, whose
        other source it may still name."""
        one = tmp_path / f"{number}.{kind}"
        one.write_bytes(f"{forms[number]}{other}".encode())
        done = subprocess.run(
            [
                *(APT_GET, "update", "--print-uris"),
                *("-o", f"Dir::Etc::sourcelist={one}"),
            ],
            env={"PATH": "/usr/bin:/bin", "APT_CONFIG": str(etc / "apt.conf")},
            capture_output=True,
            timeout=30,
        )
        printed = "" if done.returncode else done.stdout.decode(errors="replace")
        uri = r"(?m)^'\S+?://(?:[^/]*@)?([^/]*?)(?::\d*)?/"
        return set(re.findall(uri, printed.lower()))

    with ThreadPoolExecutor() as pool:
        asked = list(pool.map(hosts, range(len(forms))))
    read = [(form, found) for form, found in zip(forms, asked, strict=True) if found]
    assert {"other.example" in found for _, found in read} == {True}
    on_host = {form for form, found in read if "packages.microsoft.com" in found}
    assert set(spelled) <= on_host
    assert on_host < {form for form, _ in read}
    every = etc / "sources.list.d" / f"every-form.{kind}"
    every.write_bytes("".join(f"{form}{other}" for form, _ in read).encode())

    run(tmp_path, f"{server}/fast/ubuntu/", None)

    kept = ["" if form in on_host else form for form, _ in read]
    kept.append("")
    assert every.read_bytes().decode().split(other) == kept


WORKFLOWS = SCRIPT.parent / "workflows"
# A line that starts a step, whichever key the step lists first.
STEP = re.compile(r"^\s*- (?:name|uses|run|id|if|env|with|shell|working-directory):")
RUNS_APT = re.compile(r"\bapt-get\b|\bapt install\b|--with-deps\b")


def apt_without_the_script(text: str) -> tuple[int, list[int]]:
    """The number of steps that run apt, and the line number of each apt line
    with no `ubuntu-mirror.sh` above it in its step.  Comment lines are
    skipped."""
    steps, bare = 0, []
    mirrored = counted = False
    for number, line in enumerate(text.splitlines(), 1):
        if STEP.match(line):
            mirrored = counted = False
        if line.lstrip().startswith("#"):
            continue
        if "ubuntu-mirror.sh" in line:
            mirrored = True
        elif RUNS_APT.search(line):
            steps += not counted
            counted = True
            if not mirrored:
                bare.append(number)
    return steps, bare


def test_every_workflow_step_runs_the_script_before_apt():
    """The shim it writes bounds each apt-get, playwright's --with-deps
    included; a step that runs apt before it waits as long as apt likes.
    .github/browser-deps.sh, which server.yml's and ci-load.yml's steps run,
    is read as a step of its own (#750 retro)."""
    read = [*sorted(WORKFLOWS.glob("*.y*ml")), SCRIPT.with_name("browser-deps.sh")]
    found = {path.name: apt_without_the_script(path.read_text()) for path in read}
    assert {name: bare for name, (_, bare) in found.items() if bare} == {}
    assert found["browser-deps.sh"][0] == 1
    assert sum(steps for steps, _ in found.values()) >= 9


def test_the_step_scan_finds_apt_before_the_script():
    steps = """\
      - name: Install
        run: |
          sudo apt-get update
          sudo sh .github/ubuntu-mirror.sh
      - name: Chromium
        run: |
          # apt-get runs inside playwright
          sudo sh "$GITHUB_WORKSPACE/.github/ubuntu-mirror.sh"
          uv run playwright install --with-deps chromium
      - run: uv run playwright install --with-deps chromium
"""
    assert apt_without_the_script(steps) == (3, [3, 10])


@pytest.mark.parametrize("first", [True, False], ids=["shim first", "shim missed"])
def test_the_script_warns_when_the_path_misses_the_shim(tmp_path, server, first):
    """sudo's secure_path and the runner's PATH put /usr/local/sbin ahead of
    /usr/bin; the warning says so in the job's log if one does not."""
    (tmp_path / "apt-mirrors.txt").write_text(RUNNER)
    done = subprocess.run(
        ["sh", str(SCRIPT)],
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin" if first else "/usr/bin:/bin",
            "APT_MIRRORS_LIST": str(tmp_path / "apt-mirrors.txt"),
            "APT_FOLDER": str(tmp_path / "etc"),
            "UBUNTU_MIRROR": f"{server}/missing/ubuntu/",
            "UBUNTU_CODENAME": "noble",
            "APT_CONF": str(tmp_path / "80derbynet-timeouts"),
            "APT_GET_SHIM": str(tmp_path / "apt-get"),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert done.returncode == 0
    warned = f"not {tmp_path}/apt-get; apt-get runs unbounded" in done.stderr
    assert warned is not first
