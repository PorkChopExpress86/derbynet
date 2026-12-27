"""Every check `server/docker/ci/checks.sh` defines runs in
`.github/workflows/image.yml`, and its header names it.

#58's first review round added the checks stop, reload, forwarded-proto,
engine, postgres-password, bad-env, upgrade and backup. They ran only locally
until 7391a51a, since the workflow's checks job named each check by hand and
listed none of them (#58 retro).
The checks job runs `checks.sh` with no arguments, which runs its default
list, and each check left out of that list is named in a step of its own, in
that job or another. Only a step that runs counts: a `# run:` commented out,
or a step with `if: false`, gave 4 passed in #58's retro review
(tests/workflow_steps.py).
"""

import itertools
import os
import re
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path

import pytest

from tests.file_kinds import exec_files
from tests.workflow_steps import steps

ROOT = Path(__file__).resolve().parents[2]
CHECKS = ROOT / "server" / "docker" / "ci" / "checks.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "image.yml"

ARM = re.compile(r"^ +([a-z][a-z-]*)\) (check_\w+) ;;$", re.M)
FUNCTION = re.compile(r"^(check_\w+)\(\) \{", re.M)
DEFAULT = re.compile(r"^\[ \$# -gt 0 \] \|\| set -- ((?:[^\n]*\\\n)*[^\n]*)$", re.M)
# The header's list under `# Checks:`: a name, then what it checks, or the
# name alone on its line when it is too long for the column.
HEADER = re.compile(r"^# Checks:\n((?:#[^\n]*\n)*?)#\n", re.M)
HEADER_NAME = re.compile(r"^#   ([a-z][a-z-]*)(?: |$)", re.M)
# A script line that runs checks.sh, after any VAR=value; a `#` line is no call.
CALL = re.compile(r"^(?:\S+=\S+ +)*server/docker/ci/checks\.sh((?: [a-z][a-z-]*)*) *$")


def arms(text: str) -> dict[str, str]:
    return dict(ARM.findall(text))


def default_list(text: str) -> list[str]:
    match = DEFAULT.search(text)
    assert match, "checks.sh sets no default list with `[ $# -gt 0 ] || set -- ...`"
    return match.group(1).replace("\\\n", " ").split()


def header_names(text: str) -> list[str]:
    match = HEADER.search(text)
    assert match, "checks.sh's header has no `# Checks:` list ending in a bare `#`"
    return HEADER_NAME.findall(match.group(1))


def run_by(workflow: str, default: list[str]) -> set[str]:
    """The checks the workflow's live steps run: a bare `checks.sh` runs the
    default list."""
    calls = [
        match.group(1).split()
        for step in steps(workflow)
        if step.runs
        for line in step.script.splitlines()
        if (match := CALL.match(line.strip()))
    ]
    assert calls, "image.yml runs no server/docker/ci/checks.sh"
    return {name for call in calls for name in (call or default)}


def test_each_check_function_has_its_name():
    text = CHECKS.read_text()
    named = arms(text)
    assert sorted(named.values()) == sorted(FUNCTION.findall(text))
    assert {f"check_{n.replace('-', '_')}" for n in named} == set(named.values())


def test_the_header_names_each_check():
    text = CHECKS.read_text()
    assert sorted(header_names(text)) == sorted(arms(text))


def test_image_yml_runs_each_check():
    text = CHECKS.read_text()
    default = default_list(text)
    assert set(default) <= set(arms(text)), "the default list names no such check"
    ran = run_by(WORKFLOW.read_text(), default)
    unknown = ran - set(arms(text))
    assert not unknown, f"image.yml runs no such check: {unknown}"
    missing = sorted(set(arms(text)) - ran)
    assert missing == [], (
        f"image.yml never runs {missing}: add each to checks.sh's default list, "
        "or give it a step of its own in image.yml"
    )


def test_a_check_left_out_of_the_workflow_fails():
    """The guard against a workflow that drops a check: the stand-in names
    every check but backup."""
    text = CHECKS.read_text()
    default = default_list(text)
    stand_in = workflow(
        [
            f"server/docker/ci/checks.sh {name}"
            for name in arms(text)
            if name not in default
        ]
    )
    assert set(arms(text)) - run_by(stand_in, default) == set()
    stand_in = stand_in.replace("checks.sh backup", "checks.sh other")
    assert set(arms(text)) - run_by(stand_in, default) == {"backup"}


def workflow(calls: list[str], extra: str = "") -> str:
    """A stand-in checks job: a bare checks.sh, then a step per call."""
    out = "jobs:\n  checks:\n    steps:\n      - name: default\n"
    out += "        run: server/docker/ci/checks.sh\n"
    for n, call in enumerate(calls):
        out += f"      - name: step {n}\n{extra}        run: {call}\n"
    return out


def test_a_commented_out_step_runs_nothing():
    """#58's retro review commented out both backup steps as `# run:` and
    this file still passed."""
    text = CHECKS.read_text()
    default = default_list(text)
    stand_in = workflow(["server/docker/ci/checks.sh backup"])
    assert "backup" in run_by(stand_in, default)
    commented = stand_in.replace(
        "        run: server/docker/ci/checks.sh backup",
        "        # run: server/docker/ci/checks.sh backup",
    )
    assert "backup" not in run_by(commented, default)
    in_a_block = stand_in.replace(
        "        run: server/docker/ci/checks.sh backup",
        "        run: |\n          # server/docker/ci/checks.sh backup\n          true",
    )
    assert "backup" not in run_by(in_a_block, default)


def test_a_step_that_never_runs_runs_nothing():
    text = CHECKS.read_text()
    default = default_list(text)
    for never in ("false", "${{ false }}", "'${{ false }}'"):
        stand_in = workflow(
            ["server/docker/ci/checks.sh backup"], f"        if: {never}\n"
        )
        assert "backup" not in run_by(stand_in, default), never
    live = workflow(["server/docker/ci/checks.sh backup"], "        if: always()\n")
    assert "backup" in run_by(live, default)
    with_env = workflow(
        ["server/docker/ci/checks.sh backup"],
        "        env:\n          PROFILE: postgres\n",
    )
    assert "backup" in run_by(with_env, default)


# ----- checks.sh timer's file lists (#312) -----------------------------------


def shell_function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{.*?^\}}$", CHECKS.read_text(), re.M | re.S)
    assert match, f"checks.sh defines no {name}()"
    return match.group()


def run_function(name: str, tmp_path: Path, text: str) -> list[str]:
    """`name <file>` under checks.sh's own shell options, on a file holding
    `text`."""
    path = tmp_path / "input"
    path.write_text(text)
    done = subprocess.run(
        [
            "bash",
            "-c",
            f'set -e -E -u -o pipefail\n{shell_function(name)}\n{name} "$1"',
            "bash",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.split()


def test_page_files_takes_any_attribute_order_and_quote_style(tmp_path):
    page = (
        "<link href='css/a.css' type=\"text/css\" rel='stylesheet'/>\n"
        '<link rel="icon" href="img/icon.png"/>\n'
        '<LINK rel=stylesheet href="css/b.css">\n'
        "<script src='js/one.js' type=\"text/javascript\"></script>\n"
        '<script type="text/javascript" src="js/two.js"></script>\n'
        '<img id="x"\n     src="img/three.png"\n     onclick="go()"/>\n'
    )
    assert sorted(run_function("page_files", tmp_path, page)) == [
        "css/a.css",
        "css/b.css",
        "img/three.png",
        "js/one.js",
        "js/two.js",
    ]


def test_page_files_reads_the_timer_page(tmp_path):
    """The committed template, where the gear icon's <img> spans lines."""
    from ui import timer_build

    found = run_function("page_files", tmp_path, timer_build.TEMPLATE.read_text())
    assert "img/gear_icon.png" in found
    assert {"js/timer/main.js", "js/timer/profiles.js", "css/timer.css"} <= set(found)


def test_script_files_takes_either_quote_escaped_or_not(tmp_path):
    script = (
        "g = new Worker('js/timer/w.js');\n"
        '$("<img src=\\"img/c.png\\"/>");\n'
        "$(\"<img src='img/d.png'/>\");\n"
        "x.prop('src', 'img/status/' + png + '.png');\n"
        "var y = 'css/not-loaded.css';\n"
    )
    assert run_function("script_files", tmp_path, script) == [
        "js/timer/w.js",
        "img/c.png",
        "img/d.png",
    ]


def test_script_files_with_no_match_prints_nothing(tmp_path):
    assert run_function("script_files", tmp_path, "var x = 1;\n") == []


# ----- an exec'd manage.py runs as derbynet (#308 retro) --------------------
#
# `docker exec` and `docker compose exec` skip the entrypoint, so they run as
# root unless told otherwise.  #308's first round wrote
# `docker compose exec server python manage.py ...` in install-docker.md and a
# compose.yaml comment.  Review found both: run that way, an import leaves the
# event's photo folder root's (#327's commit message).  Since D103 (#345)
# manage.py in the image refuses root instead, so such a command fails with a
# message; checks.sh's root check runs it on purpose, each line marked with
# ROOT_ON_PURPOSE.

# `docker exec`, `docker compose exec`, a `compose` shell function, or a
# compose command held in "$@" or "${compose[@]}", with any options before
# `exec` (`--profile postgres`, `-f FILE`), then manage.py later in the same
# command: before a pipe, an `&&`, a closing backtick or the end of the line,
# once backslash continuations are joined.
EXEC = re.compile(
    r"""(?:\bdocker|\bcompose|"\$@"|"\$\{\w+\[@\]\}")"""
    r"(?:[ \t]+(?:compose|-\S+(?:[ \t]+(?!exec\b|-)\S+)?))*"
    r"[ \t]+exec[ \t]+((?:(?!&&)[^|`\n])*?)\bmanage\.py\b"
)
# exec options that take a value, for docker exec and docker compose exec.
EXEC_VALUED = {
    "-e",
    "--env",
    "--env-file",
    "-w",
    "--workdir",
    "--index",
    "--detach-keys",
}


def exec_user(between: str) -> str | None:
    """The user the exec options before the container or service name give."""
    tokens = between.split()
    user = None
    i = 0
    while i < len(tokens) and tokens[i].startswith("-"):
        token = tokens[i]
        if token in ("-u", "--user"):
            user = tokens[i + 1] if i + 1 < len(tokens) else None
            i += 2
        elif token.startswith("--user="):
            user = token.removeprefix("--user=")
            i += 1
        elif token in EXEC_VALUED:
            i += 2
        else:
            i += 1
    return user


def exec_commands(text: str) -> list[tuple[int, str | None]]:
    """(line, user) for each exec'd manage.py in `text`."""
    joined = text.replace("\\\n", "  ")  # the same length, so offsets hold
    return [
        (text.count("\n", 0, match.start()) + 1, exec_user(match.group(1)))
        for match in EXEC.finditer(joined)
    ]


# The mark of an exec'd manage.py that runs as root on purpose, which only
# checks.sh's check_root may carry.
ROOT_ON_PURPOSE = "# root on purpose (D103)"
CHECKS_NAME = "server/docker/ci/checks.sh"


def root_execs(name: str, text: str) -> tuple[list[int], list[int]]:
    """The lines of `text`'s exec'd manage.py commands that run as another
    user than derbynet, and those of them marked ROOT_ON_PURPOSE inside
    checks.sh's check_root, which pass."""
    span = range(0)
    if name == CHECKS_NAME:
        match = re.search(r"^check_root\(\) \{.*?^\}$", text, re.M | re.S)
        if match:
            first = text.count("\n", 0, match.start()) + 1
            span = range(first, first + match.group().count("\n") + 1)
    lines = text.splitlines()
    root, on_purpose = [], []
    for line, user in exec_commands(text):
        if user == "derbynet":
            continue
        # The command's last physical line, which holds a trailing comment.
        end = line - 1
        while lines[end].endswith("\\"):
            end += 1
        if line in span and lines[end].endswith(ROOT_ON_PURPOSE):
            on_purpose.append(line)
        else:
            root.append(line)
    return root, on_purpose


def test_every_execd_manage_py_runs_as_derbynet():
    found: dict[str, int] = {}
    root = []
    on_purpose = []
    for name in exec_files():
        try:
            text = (ROOT / name).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        found[name] = len(exec_commands(text))
        flagged, marked = root_execs(name, text)
        root += [f"{name}:{line}" for line in flagged]
        on_purpose += [f"{name}:{line}" for line in marked]
    # The scan still reaches a guide and a script that hold such commands.
    for name in ("docs/database.md", CHECKS_NAME):
        assert found.get(name), f"no exec'd manage.py found in {name}"
    # check_root's refused check and shell, and the build's collectstatic.
    assert len(on_purpose) == 3, on_purpose
    assert root == [], (
        "pass `-u derbynet` before the container or service name: an exec runs "
        "as root, which manage.py in the image refuses (D103)\n" + "\n".join(root)
    )


def test_root_on_purpose_passes_only_in_check_root():
    """The mark passes a root exec inside check_root alone: the same line
    without it, or marked in another check or another file, still fails."""
    text = CHECKS.read_text()
    root, on_purpose = root_execs(CHECKS_NAME, text)
    assert root == [] and len(on_purpose) == 3
    marked = next(
        line
        for line in text.splitlines()
        if "exec -T server python manage.py check" in line
    )
    assert marked.endswith(ROOT_ON_PURPOSE)
    unmarked = text.replace(marked, marked.removesuffix(ROOT_ON_PURPOSE))
    assert len(root_execs(CHECKS_NAME, unmarked)[0]) == 1
    elsewhere = text.replace(
        "check_timeout() {\n", f"check_timeout() {{\n{marked}\n", 1
    )
    assert len(root_execs(CHECKS_NAME, elsewhere)[0]) == 1
    assert len(root_execs("docs/database.md", text)[0]) == 3
    # A command continued over lines carries the mark on its last line.
    continued = (
        '    out="$("${compose[@]}" exec -T server \\\n'
        '        python manage.py check 2>&1)" || status=$?  ' + ROOT_ON_PURPOSE
    )
    inside = text.replace(marked, continued)
    root, on_purpose = root_execs(CHECKS_NAME, inside)
    assert root == [] and len(on_purpose) == 3
    unmarked = text.replace(marked, continued.removesuffix(ROOT_ON_PURPOSE))
    assert len(root_execs(CHECKS_NAME, unmarked)[0]) == 1


def test_an_exec_without_derbynet_is_found():
    text = (
        "docker compose exec server python manage.py import_derbynet x\n"
        "docker exec -it derbynet python manage.py shell\n"
        "docker exec -u root derbynet python manage.py shell\n"
        "docker compose exec server -u derbynet python manage.py shell\n"
        '"${compose[@]}" exec -T -e A=b server \\\n'
        "    python manage.py migrate\n"
        "docker compose exec server sh -c 'cd /opt; python manage.py check'\n"
        "docker compose --profile postgres exec server python manage.py migrate\n"
        "docker compose -p x -f compose.yaml exec -T server python manage.py check\n"
        "compose exec -T server python manage.py check\n"
    )
    assert exec_commands(text) == [
        (1, None),
        (2, None),
        (3, "root"),
        (4, None),
        (5, None),
        (7, None),
        (8, None),
        (9, None),
        (10, None),
    ]


def test_an_exec_as_derbynet_and_prose_pass():
    text = (
        "docker compose exec -u derbynet server python manage.py import_derbynet x\n"
        "docker exec --user=derbynet derbynet python manage.py shell\n"
        '"$@" exec -T -u derbynet server python manage.py shell -c x\n'
        '"${compose[@]}" exec -T -u derbynet -e A=b server \\\n'
        "    python manage.py migrate\n"
        "A `docker compose exec`'d `manage.py` reaches the server's database.\n"
        "an exec'd manage.py's database: postgres\n"
        "docker compose exec server ls | grep manage.py\n"
        "docker compose exec server true && python manage.py check\n"
        "docker compose --profile postgres exec -u derbynet server python manage.py x\n"
        "docker exec --user derbynet derbynet python manage.py shell\n"
        "compose exec -T -u derbynet server python manage.py check\n"
    )
    assert exec_commands(text) == [
        (1, "derbynet"),
        (2, "derbynet"),
        (3, "derbynet"),
        (4, "derbynet"),
        (10, "derbynet"),
        (11, "derbynet"),
        (12, "derbynet"),
    ]


# ----- checks.sh uid-exec's .env lines from the guide (D106) ------------------


def guide_env_lines(tmp_path: Path, text: str) -> str:
    path = tmp_path / "guide.md"
    path.write_text(text)
    return subprocess.run(
        [
            "bash",
            "-c",
            f"set -e -E -u -o pipefail\n{shell_function('guide_env_lines')}\n"
            'guide_env_lines "$1"',
            "bash",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_guide_env_lines_run_write_the_host_users_ids(tmp_path):
    """The guide's Compose step, run as uid-exec runs it, writes the ids `id`
    prints into .env, the first address `hostname -I` prints (D116), and the
    time zone."""
    lines = guide_env_lines(tmp_path, (ROOT / "docs" / "install-docker.md").read_text())
    assert lines == (
        'echo "DERBYNET_UID=$(id -u)" >> .env\necho "DERBYNET_GID=$(id -g)" >> .env\n'
        "echo \"DERBYNET_ADDRESS=$(hostname -I | cut -d' ' -f1)\" >> .env\n"
        'echo "TZ=America/Chicago" >> .env\n'
    )
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["bash", "-euo", "pipefail", "-c", lines], cwd=work, check=True)
    address = subprocess.run(
        ["hostname", "-I"], capture_output=True, text=True, check=True
    ).stdout.split()
    # A host with no network address prints none, and cut gives an empty value.
    address = address[0] if address else ""
    assert (work / ".env").read_text() == (
        f"DERBYNET_UID={os.getuid()}\nDERBYNET_GID={os.getgid()}\n"
        f"DERBYNET_ADDRESS={address}\nTZ=America/Chicago\n"
    )


def test_guide_env_lines_skip_other_blocks(tmp_path):
    """A `docker run` naming DERBYNET_UID, another line into .env, and a
    PowerShell block are not the step."""
    text = (
        "# T\n\n```sh\ndocker run -e DERBYNET_UID=$(id -u) image\n```\n\n"
        "```sh\necho DERBYNET_IMAGE=x >> .env\n```\n\n"
        "```powershell\necho DERBYNET_UID=1 >> .env\n```\n"
    )
    assert guide_env_lines(tmp_path, text) == ""
    step = "```sh\necho DERBYNET_UID=1 >> .env\n```\n"
    assert guide_env_lines(tmp_path, text + step) == "echo DERBYNET_UID=1 >> .env\n"
    # A block in another language after the step closes no second copy.
    after = "\n```powershell\nx\n```\n"
    assert guide_env_lines(tmp_path, text + step + after) == (
        "echo DERBYNET_UID=1 >> .env\n"
    )


# A command in checks.sh that waits on a server or the network carries its
# own bound: curl its `-m`, and `openssl s_client`, a Compose `run` and a
# `docker run` of the image's own server a `timeout` before them.  #351's
# check that Caddy stops at a malformed DERBYNET_ADDRESS ran `compose run`
# unbounded; a mutant that left Caddy running held the check for about 5 h
# 45 min, until f01f8fb3 put `timeout 60` before it (#351 retro).
CURL = re.compile(r"(?<![\w/.-])curl\s")
CURL_BOUND = re.compile(r"\s(?:-m\s*\d|--max-time[=\s]\d)")
# Compose's run, through the `compose` array or `docker compose ...`; and a
# `docker run` that is neither detached nor given another entrypoint, which
# runs the image's server in the foreground.
COMPOSE_RUN = re.compile(r'(?:"\$\{compose\[@\]\}"|docker compose\b[^|;&]*?)\s+run\s')
DOCKER_RUN = re.compile(r"(?<![\w-])docker run\s")
TIMED = re.compile(r"\btimeout\s+\d+\s")


def logical_lines(text: str) -> list[tuple[int, str]]:
    """Each command line with its `\\` continuations joined, by its first
    line's number; comment lines are left out."""
    found: list[tuple[int, str]] = []
    joined, first = "", 0
    for number, line in enumerate(text.splitlines(), 1):
        if not joined:
            if line.lstrip().startswith("#"):
                continue
            first = number
        joined += line.removesuffix("\\") + " "
        if not line.endswith("\\"):
            found.append((first, joined))
            joined = ""
    return found


def unbounded(text: str) -> list[str]:
    """`line: what` for each command that waits with no bound of its own."""
    found = []
    for number, line in logical_lines(text):
        # A trailing comment is prose.
        line = re.sub(r"(?:^|\s)#\s.*$", "", line)
        for match in CURL.finditer(line):
            # An echo's words name curl; `$(curl ...)` inside it runs it.
            if re.search(r"\becho\b", line[: match.start()].rsplit("$(", 1)[-1]):
                continue
            # A pipe or `;` ends curl's own arguments.
            args = re.split(r"[|;)]", line[match.end() :], maxsplit=1)[0]
            if not CURL_BOUND.search(" " + args):
                found.append(f"{number}: curl with no -m")
        for match in re.finditer(r"\bs_client\b", line):
            if not TIMED.search(line[: match.start()]):
                found.append(f"{number}: openssl s_client with no timeout")
        for match in COMPOSE_RUN.finditer(line):
            if not TIMED.search(line[: match.start()]):
                found.append(f"{number}: compose run with no timeout")
        for match in DOCKER_RUN.finditer(line):
            args = line[match.end() :]
            if (
                re.match(r"(?:\S+\s+)*?(?:-d|--detach)\s", args)
                or "--entrypoint" in args
            ):
                continue
            if not TIMED.search(line[: match.start()]):
                found.append(f"{number}: docker run of the server with no timeout")
    return found


POLL_BOUND_MAX = 10
LOOP_OPEN = re.compile(r"\s*(?:for|while|until)\s")
LOOP_CLOSE = re.compile(r"\s*done\b")
SLEEP = re.compile(r"(?:^|[;&|(]|\bdo)\s*sleep\s")
CURL_SECONDS = re.compile(r"\s(?:-m\s*|--max-time[=\s])(\d+)")


def slow_polls(text: str) -> list[str]:
    """`line: what` for each curl in a polling loop (one with a `sleep`) that
    waits more than POLL_BOUND_MAX seconds a try.  A hanging curl per try made
    wait_ready's 120 tries of `-m 120` last up to 4 h (#396)."""
    lines = logical_lines(text)
    found = []
    open_at: list[int] = []
    for index, (_, line) in enumerate(lines):
        if LOOP_OPEN.match(line):
            open_at.append(index)
        elif LOOP_CLOSE.match(line) and open_at:
            start = open_at.pop()
            body = lines[start : index + 1]
            if not any(SLEEP.search(text) for _, text in body):
                continue
            for number, line in body:
                for match in CURL.finditer(line):
                    args = re.split(r"[|;)]", line[match.end() :], maxsplit=1)[0]
                    seconds = CURL_SECONDS.search(" " + args)
                    if seconds and int(seconds.group(1)) > POLL_BOUND_MAX:
                        found.append(
                            f"{number}: curl -m {seconds.group(1)} in a polling loop"
                        )
    return sorted(set(found), key=lambda row: int(row.split(":")[0]))


def test_a_curl_in_a_polling_loop_waits_ten_seconds_at_most_per_try():
    assert slow_polls(CHECKS.read_text()) == [], (
        f"give a curl in a loop that sleeps between tries `-m {POLL_BOUND_MAX}` "
        "or less, and keep `-m 120` for a transfer that runs once"
    )


def test_a_slow_curl_in_a_polling_loop_is_found():
    text = (
        "    for _ in $(seq 120); do\n"
        "        if docker exec x curl -m 120 -fsS http://127.0.0.1/; then\n"
        "            return 0\n"
        "        fi\n"
        "        sleep 1\n"
        "    done\n"
        "    for _ in $(seq 30); do\n"
        '        page="$(curl --max-time 11 -s "$url")"\n'
        '        [[ "$page" == *x* ]] && break; sleep 1\n'
        "    done\n"
    )
    assert slow_polls(text) == [
        "2: curl -m 120 in a polling loop",
        "8: curl -m 11 in a polling loop",
    ]


def test_a_short_curl_in_a_polling_loop_and_a_long_one_in_another_loop_pass():
    text = (
        "    done\n"
        "    for _ in $(seq 120); do\n"
        "        docker exec x curl -m 10 -fsS http://127.0.0.1/ && break\n"
        "        curl -s http://x/ || true\n"
        "        sleep 1\n"
        "    done\n"
        "    for page in a b; do\n"
        '        curl -m 120 -s -o /dev/null "$url/$page"\n'
        "        for _ in 1 2; do sleep 1; done\n"
        "    done\n"
        "    curl -m 120 -s http://x/\n"
        "    while read -r path; do\n"
        '        curl -m 120 -s "$url$path"\n'
        '    done <<<"$files"\n'
    )
    assert slow_polls(text) == []


def test_every_wait_in_checks_sh_is_bounded():
    assert unbounded(CHECKS.read_text()) == [], (
        "give curl `-m 120`, and `timeout 60` before openssl s_client, a Compose "
        "run or a foreground docker run of the image: an unbounded one held "
        "#351's caddy check for about 5 h 45 min"
    )


def test_an_unbounded_wait_is_found():
    """The caddy check's line before f01f8fb3, and the shapes beside it."""
    text = (
        '    out="$(DERBYNET_ADDRESS=\'192.168.1.20;x\' "${compose[@]}" run --rm '
        '--no-deps -T caddy 2>&1)" || status=$?\n'
        '    code="$(curl -s -o /dev/null -w \'%{http_code}\' "$url/")"\n'
        '    docker exec "$name" curl -fsS http://127.0.0.1/ | grep -q x\n'
        '    grep -q success <<<"$(curl -s -b "$jar" \\\n'
        '        -F action=photo.upload "$1/action.php")"\n'
        "    openssl s_client -connect 127.0.0.1:443 </dev/null | openssl x509\n"
        '    out="$(docker run --rm -e A=b "$IMAGE" 2>&1)"\n'
        "    docker compose -p x run --rm server true\n"
        "    curl -s url | timeout 5 cat -m 3\n"
        '    echo "racers $(curl -s "$1/action.php" | jq .)"\n'
        "    # A comment that ends in a backslash continues nothing: \\\n"
        "    curl -s url\n"
    )
    assert unbounded(text) == [
        "1: compose run with no timeout",
        "2: curl with no -m",
        "3: curl with no -m",
        "4: curl with no -m",
        "6: openssl s_client with no timeout",
        "7: docker run of the server with no timeout",
        "8: compose run with no timeout",
        "9: curl with no -m",
        "10: curl with no -m",
        "12: curl with no -m",
    ]


def test_a_bounded_wait_passes():
    text = (
        '    out="$(DERBYNET_ADDRESS=\'x\' timeout 60 "${compose[@]}" '
        'run --rm caddy)"\n'
        "    curl -fsSk -m 30 -o a https://x/ \\\n"
        "        || fail no\n"
        "    curl -s --max-time 30 url | jq .\n"
        "    timeout 30 openssl s_client -connect a:443 </dev/null\n"
        '    docker run -d --name "$name" "$IMAGE" >/dev/null\n'
        '    docker run --rm --entrypoint ls "$IMAGE" -A /\n'
        '    out="$(timeout 120 docker run --name x "$IMAGE" 2>&1)"\n'
        "    # curl -s http://x/ in a comment\n"
        '    "${compose[@]}" exec -T server curl -s -m 5 http://127.0.0.1/\n'
        '    echo "curl --cacert root.crt https://$https/: $code"\n'
        "    origin_post() { # origin_post <url> [curl options]: the code\n"
    )
    assert unbounded(text) == []


# The image tag in a guide's `DERBYNET_IMAGE=` example.
EXAMPLE_IMAGE = re.compile(r"DERBYNET_IMAGE=ghcr\.io/\S+?:(v[\w.-]+)")


def example_images() -> dict[str, list[str]]:
    guides = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
    return {
        str(guide.relative_to(ROOT)): EXAMPLE_IMAGE.findall(guide.read_text())
        for guide in guides
    }


def test_no_guide_example_names_the_image_from_before_caddy():
    """checks.sh holds v0.1.0-rc2 as the last image before D107, which
    serves HTTPS itself and does not fit compose.yaml's Caddy. README.md and
    docs/install-docker.md still named it as the image to put in `.env` when
    rc3 shipped for the owner's clean-machine test (#369 retro)."""
    old = re.search(
        r'^OLD_TLS_IMAGE="\$\{OLD_TLS_IMAGE:-\S+?:(v[\w.-]+)@', CHECKS.read_text(), re.M
    )
    assert old, "checks.sh names no OLD_TLS_IMAGE tag"
    found = example_images()
    assert found["README.md"] and found["docs/install-docker.md"], found
    stale = {guide: tags for guide, tags in found.items() if old.group(1) in tags}
    assert stale == {}, (
        f"name a test release newer than {old.group(1)}, which predates the "
        "Caddy compose.yaml (D107)"
    )


def run_checks(tmp_path: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
    """checks.sh with a docker that does nothing but log its arguments to
    docker.log, so its cleanup runs here (#530 retro)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    # `docker ps --format` lists DOCKER_PS_NAMES as the running containers,
    # each listing cleanup reads lists DOCKER_LEFT_NAMES, and dev.sh's
    # `docker run` exits DEV_RUN_STATUS.
    (bin_dir / "docker").write_text(
        f'#!/bin/sh\necho "$*" >> {tmp_path / "docker.log"}\n'
        'case "$*" in "ps --format "*) printf %s "${DOCKER_PS_NAMES:-}" ;;\n'
        '  "run --rm -i --init "*) exit "${DEV_RUN_STATUS:-0}" ;;\n'
        '  "ps -a "*|"volume ls "*|"network ls "*)\n'
        '    printf %s "${DOCKER_LEFT_NAMES:-}" ;;\n'
        "esac\nexit 0\n"
    )
    (bin_dir / "docker").chmod(0o755)
    env = {
        **os.environ,
        # Off a CI runner, unless a test says otherwise.
        "GITHUB_ACTIONS": "",
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        **env,
    }
    return subprocess.run(
        [str(CHECKS), *args], capture_output=True, text=True, env=env, timeout=60
    )


def test_an_option_names_the_source_checks(tmp_path):
    """#530's lead sent `checks.sh --quick` for the source checks' quick run."""
    done = run_checks(tmp_path, "--quick")
    assert done.returncode == 1
    assert "server/tools/source-checks.sh --quick" in done.stderr


def test_an_unknown_name_says_only_that(tmp_path):
    done = run_checks(tmp_path, "quick")
    assert done.returncode == 1
    assert done.stderr == "FAILED: no check named quick\n"


def test_a_container_running_under_the_prefix_is_refused_before_any_cleanup(tmp_path):
    """#561's checks.sh shared its pre-push hook's prefix, and its cleanup
    removed the hook's dev.sh container mid-run (#561 retro)."""
    done = run_checks(
        tmp_path,
        "tls",
        DERBYNET_TEST_PREFIX="t561a",
        DOCKER_PS_NAMES="t561a-dev-1234\nt561a-dev-pg-1234\n",
    )
    assert done.returncode == 1
    assert done.stderr.startswith(
        "FAILED: containers named t561a-* are running, and this run's cleanup"
        " would remove them: t561a-dev-1234 t561a-dev-pg-1234."
    ), done.stderr
    assert docker_calls(tmp_path) == ["ps --format {{.Names}} --filter name=^t561a-"]


def test_cleanup_spares_what_a_dev_sh_run_under_the_prefix_made(tmp_path):
    """A dev.sh run that starts after checks.sh, under its prefix, keeps its
    container, volumes and network through checks.sh's cleanup (#561 retro)."""
    done = run_checks(
        tmp_path,
        "nosuch",
        DERBYNET_TEST_PREFIX="t561a",
        DOCKER_LEFT_NAMES="t561a-dev-1234\nt561a-dev-cache\nt561a-tls1\n",
    )
    assert done.stderr == "FAILED: no check named nosuch\n"
    removals = [c for c in docker_calls(tmp_path) if c.split()[:2] != ["run", "--rm"]]
    removals = [c for c in removals if c.startswith(("rm ", "volume rm", "network rm"))]
    # dev_image's dev.sh removes the container it made itself, by its pid.
    removals = [c for c in removals if not re.match(r"rm -f -v t561a-dev-\d+ ", c)]
    assert removals == [
        "rm -f t561a-tls1",
        "volume rm t561a-tls1",
        "network rm t561a-tls1",
    ], docker_calls(tmp_path)


def test_nothing_running_under_the_prefix_goes_on_to_the_checks(tmp_path):
    done = run_checks(
        tmp_path, "nosuch", DERBYNET_TEST_PREFIX="t561a", DOCKER_PS_NAMES=""
    )
    assert done.stderr == "FAILED: no check named nosuch\n"


def docker_calls(tmp_path: Path) -> list[str]:
    """Each docker call's arguments; checks.sh's cleanup always makes one."""
    return (tmp_path / "docker.log").read_text().splitlines()


@pytest.fixture
def taken_port():
    """A port a socket of this test listens on."""
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen()
        yield held.getsockname()[1]


def test_a_taken_readme_port_is_refused_before_any_check(tmp_path, taken_port):
    """#537's and #549's full runs each stopped at readme-compose, about 25
    min in, on a host port 80 another server held (#549 retro)."""
    done = run_checks(
        tmp_path,
        "tls",
        "readme-compose",
        README_HTTP_PORT=f"127.0.0.1:{taken_port}",
        README_HTTPS_PORT="0",
    )
    assert done.returncode == 1
    assert f"FAILED: host port {taken_port} is taken" in done.stderr
    assert "README_HTTP_PORT=0 README_HTTPS_PORT=0" in done.stderr
    assert not [c for c in docker_calls(tmp_path) if c.startswith(("run", "compose"))]


def test_the_https_port_is_probed_too(tmp_path, taken_port):
    done = run_checks(
        tmp_path,
        "readme-compose",
        README_HTTP_PORT="0",
        README_HTTPS_PORT=str(taken_port),
    )
    assert done.returncode == 1
    assert f"FAILED: host port {taken_port} is taken" in done.stderr


def test_port_0_and_a_run_without_readme_compose_probe_nothing(tmp_path, taken_port):
    done = run_checks(tmp_path / "a", "nosuch", README_HTTP_PORT=str(taken_port))
    assert done.stderr == "FAILED: no check named nosuch\n"
    done = run_checks(
        tmp_path / "b", "readme-compose", README_HTTP_PORT="0", README_HTTPS_PORT="0"
    )
    assert "is taken" not in done.stderr
    assert any(c.startswith("compose") for c in docker_calls(tmp_path / "b"))


def test_a_port_held_by_no_listener_is_free(tmp_path, taken_port):
    """Only a socket listening on the port itself counts: a connection's
    own end on a port, and another port's listener, `taken_port`, are no
    reason."""
    with socket.create_connection(("127.0.0.1", taken_port)) as client:
        done = run_checks(
            tmp_path,
            "readme-compose",
            README_HTTP_PORT=str(client.getsockname()[1]),
            README_HTTPS_PORT="0",
        )
    assert "is taken" not in done.stderr


def listener(port: int = 0, address: str = "127.0.0.1") -> socket.socket:
    """A socket listening on <address>, the loopback address unless named,
    at <port>, which another such socket may share."""
    held = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET)
    held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    held.bind((address, port))
    held.listen()
    return held


def holder(held: socket.socket) -> str:
    return f"uid {os.getuid()}, socket inode {os.fstat(held.fileno()).st_ino}"


def test_on_a_runner_a_taken_readme_port_is_a_runner_fault(tmp_path):
    """On a CI runner, where the job has started nothing yet, the port is
    the runner's fault, named by each listening socket's owner and inode
    (#715): sockets that share the port here, on every address, where D167
    leaves the fault."""
    with (
        listener(address="0.0.0.0") as first,
        listener(first.getsockname()[1], "0.0.0.0") as second,
    ):
        port = first.getsockname()[1]
        done = run_checks(
            tmp_path,
            "readme-compose",
            README_HTTP_PORT="0",
            README_HTTPS_PORT=str(port),
            GITHUB_ACTIONS="true",
        )
        held = sorted([holder(first), holder(second)], key=lambda h: int(h.split()[-1]))
    assert done.returncode == 1
    found = re.fullmatch(
        rf"RUNNER FAULT: host port {port} was taken before this job started anything,"
        r" by (.*)\. The runner failed, not the PR: rerun the job \(#715\)\.\n",
        done.stderr,
    )
    assert found, done.stderr
    assert sorted(found[1].split("; "), key=lambda h: int(h.split()[-1])) == held


def test_on_a_runner_free_readme_ports_are_no_fault(tmp_path):
    done = run_checks(
        tmp_path,
        "readme-compose",
        README_HTTP_PORT="0",
        README_HTTPS_PORT="0",
        GITHUB_ACTIONS="true",
    )
    assert "RUNNER FAULT" not in done.stderr
    assert any(c.startswith("compose") for c in docker_calls(tmp_path))


def run_readme_compose(tmp_path: Path, **env: str) -> subprocess.CompletedProcess:
    """checks.sh readme-compose on a runner, through run_checks' docker
    behind one that logs each call's DERBYNET_HTTPS_PORT and arguments to
    https.log and gives a compose version the check takes."""
    wrap = tmp_path / "wrap"
    wrap.mkdir()
    (wrap / "docker").write_text(
        "#!/bin/sh\n"
        f'echo "${{DERBYNET_HTTPS_PORT:-unset}} $*" >> {tmp_path / "https.log"}\n'
        '[ "$*" != "compose version --short" ] || { echo 2.30.0; exit 0; }\n'
        f'exec {tmp_path / "bin" / "docker"} "$@"\n'
    )
    (wrap / "docker").chmod(0o755)
    return run_checks(
        tmp_path,
        "readme-compose",
        GITHUB_ACTIONS="true",
        PATH=f"{wrap}:{tmp_path / 'bin'}:{os.environ['PATH']}",
        **env,
    )


def https_ups(tmp_path: Path) -> list[str]:
    """The DERBYNET_HTTPS_PORT of each compose up the run made."""
    lines = (tmp_path / "https.log").read_text().splitlines()
    return [line.split()[0] for line in lines if " up -d" in line]


def test_on_a_runner_a_readme_https_port_held_on_127_0_0_2_moves_to_the_lan_address(
    tmp_path,
):
    """The forced clash (D167): a listener on 127.0.0.2 on the HTTPS port,
    as the runner's outbound-proxy holds its own.  The README's own `docker
    compose up -d` and the check's wait both run with DERBYNET_HTTPS_PORT
    on the LAN address, and no RUNNER FAULT stops the run."""
    lan = subprocess.run(
        ["hostname", "-I"], capture_output=True, text=True, check=True
    ).stdout.split()[0]
    with listener(address="127.0.0.2") as held:
        port = held.getsockname()[1]
        done = run_readme_compose(
            tmp_path, README_HTTP_PORT="0", README_HTTPS_PORT=str(port)
        )
        named = holder(held)
    assert "RUNNER FAULT" not in done.stderr
    assert (
        f"== host port {port} is held on another address, by {named}:"
        f" readme-compose publishes HTTPS on {lan}:{port}, where the README's"
        " compose.yaml publishes it on every address (D167)\n"
    ) in done.stdout
    ups = https_ups(tmp_path)
    assert len(ups) == 2, done.stderr
    assert set(ups) == {f"{lan}:{port}"}


@pytest.mark.parametrize(
    ("http", "https"), [("{port}", "0"), ("0", "127.0.0.1:{port}")]
)
def test_on_a_runner_127_0_0_2_moves_only_an_https_port_named_alone(
    tmp_path, http, https
):
    """The HTTP port, and an HTTPS port its caller gave an address, keep
    #715's fault for a listener on 127.0.0.2, and neither moves."""
    with listener(address="127.0.0.2") as held:
        port = held.getsockname()[1]
        done = run_readme_compose(
            tmp_path,
            README_HTTP_PORT=http.format(port=port),
            README_HTTPS_PORT=https.format(port=port),
        )
        named = holder(held)
    assert done.returncode == 1
    assert done.stderr.startswith(f"RUNNER FAULT: host port {port} was taken")
    assert f"by {named}." in done.stderr
    assert "(D167)" not in done.stdout
    assert https_ups(tmp_path) == []


def test_a_host_with_no_tcp6_table_still_names_the_holder(tmp_path):
    """A host booted with ipv6.disable=1 has no /proc/net/tcp6; both
    callers assign port_holder's output under set -e."""
    text = (CHECKS.parent / "host-ports.sh").read_text()
    assert "/proc/net/tcp6" in text
    copy = tmp_path / "host-ports.sh"
    copy.write_text(text.replace("/proc/net/tcp6", str(tmp_path / "no-tcp6")))
    with listener() as held:
        port = held.getsockname()[1]
        done = subprocess.run(
            [
                "bash",
                "-c",
                f'set -euo pipefail\n. "$1"\nh="$(port_holder {port})"\necho "$h"',
                "-",
                str(copy),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        assert done.stdout == f"{holder(held)}\n"


def named_https(port: int, address: str = "127.0.0.1", **env: str) -> str:
    """host-ports.sh's named_https <port> <address>: what it prints, and
    `failed` when it fails."""
    done = subprocess.run(
        [
            "bash",
            "-c",
            'set -euo pipefail\n. "$1"\nnamed_https "$2" "$3" || echo failed',
            "-",
            str(CHECKS.parent / "host-ports.sh"),
            str(port),
            address,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={**os.environ, **env},
    )
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
    return done.stdout


@pytest.mark.parametrize(
    ("held", "named"),
    [
        (["127.0.0.2"], True),
        (["127.0.0.2", "127.0.0.3"], True),
        (["0.0.0.0"], False),
        (["127.0.0.2", "0.0.0.0"], False),
        (["127.0.0.1"], False),
        (["127.0.0.2", "127.0.0.1"], False),
        (["127.0.0.2", "::1"], False),
        (["127.0.0.2", "::"], False),
    ],
)
def test_named_https_names_the_address_only_when_every_listener_is_elsewhere(
    held, named
):
    """The forced clash (D167): listeners on <port> only on IPv4 addresses
    other than 0.0.0.0 and the address asked for, as the runner's
    outbound-proxy on 127.0.0.2:443, give `<address>:<port>`; a listener on
    every address, on that address or on IPv6, beside them, gives none."""
    sockets = [listener(address=held[0])]
    try:
        port = sockets[0].getsockname()[1]
        sockets += [listener(port, address) for address in held[1:]]
        printed = named_https(port)
    finally:
        for each in sockets:
            each.close()
    assert printed == (f"127.0.0.1:{port}\n" if named else "failed\n")


def test_named_https_names_the_address_asked_for():
    with listener(address="127.0.0.2") as held:
        port = held.getsockname()[1]
        assert named_https(port, "127.0.0.3") == f"127.0.0.3:{port}\n"
        assert named_https(port, "127.0.0.2") == "failed\n"


@pytest.mark.parametrize("address", ["", "::1", "localhost", "127.0.0"])
def test_named_https_takes_only_an_ipv4_address(address):
    with listener(address="127.0.0.2") as held:
        assert named_https(held.getsockname()[1], address) == "failed\n"


def test_named_https_with_no_listener_on_the_port_names_none():
    """A connection's own end on 127.0.0.2 is no listener on its port, and
    the listener it reaches, on 127.0.0.2 too, is on another port."""
    with listener(address="127.0.0.2") as other, socket.socket() as client:
        client.bind(("127.0.0.2", 0))
        client.connect(other.getsockname())
        assert named_https(client.getsockname()[1]) == "failed\n"


@pytest.mark.parametrize(
    ("local", "port", "address", "printed"),
    [
        ("0200007F:0E01", 0x0E00, "127.0.0.1", "failed\n"),
        ("1E000000:01BB", 443, "1.0.0.0", "1.0.0.0:443\n"),
    ],
)
def test_named_https_reads_hex_as_text(tmp_path, local, port, address, printed):
    """Read as numbers, the hex port 0E00 equals a listener's 0E01, and a
    listener's hex address 1E000000 equals the word of 1.0.0.0 (#782
    review): the first named an address with nothing on the port, and the
    second refused an address that no listener holds."""
    table = tmp_path / "tcp"
    table.write_text(
        "  sl  local_address rem_address   st\n"
        f"   0: {local} 00000000:0000 0A 00000000:00000000 00:00000000"
        " 00000000     0        0 31337 1\n"
    )
    tables = f"{table} {tmp_path / 'no-tcp6'}"
    assert named_https(port, address, HOST_TCP_TABLES=tables) == printed


def test_the_tcp_tables_are_proc_s_unless_host_tcp_tables_names_others(tmp_path):
    """HOST_TCP_TABLES is for a test that the CI runner's own sockets must not
    reach; with it unset, port_holder and named_https read /proc/net/tcp and
    tcp6, as the IPv6 cases above show for tcp6."""
    script = f". {CHECKS.parent / 'host-ports.sh'}\ntcp_tables"
    env = {k: v for k, v in os.environ.items() if k != "HOST_TCP_TABLES"}
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, env=env, check=True
    )
    proc = [t for t in ("/proc/net/tcp", "/proc/net/tcp6") if Path(t).exists()]
    assert done.stdout.split() == proc
    table = tmp_path / "tcp"
    table.write_text(
        "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when"
        " retrnsmt   uid  timeout inode\n"
        "   0: 0200007F:01BB 00000000:0000 0A 00000000:00000000 00:00000000"
        " 00000000     0        0 31337 1 0000000000000000 100 0 0 10 0\n"
    )
    tables = f"{table} {tmp_path / 'no-tcp6'}"
    assert named_https(443, HOST_TCP_TABLES=tables) == "127.0.0.1:443\n"
    script = f". {CHECKS.parent / 'host-ports.sh'}\nport_holder 443"
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={**env, "HOST_TCP_TABLES": tables},
        check=True,
    )
    assert done.stdout == "uid 0, socket inode 31337\n"
    empty = tmp_path / "empty"
    empty.write_text(table.read_text().splitlines()[0] + "\n")
    with listener(address="127.0.0.2") as held:
        port = held.getsockname()[1]
        assert named_https(port, HOST_TCP_TABLES=str(empty)) == "failed\n"
        assert named_https(port) == f"127.0.0.1:{port}\n"


def one_line_functions() -> str:
    """checks.sh's fail and say, each defined on one line."""
    return "\n".join(re.findall(r"^(?:fail|say)\(\) \{.*\}$", CHECKS.read_text(), re.M))


def run_media(
    tmp_path: Path, script: str, functions: str = "", **env: str
) -> subprocess.CompletedProcess:
    """`script` after checks.sh's fail, say, free_udp_port, media_ports and
    compose_up (or `functions` in their place), under its shell options, with
    a docker that logs each call's media ports and arguments to docker.log.
    Its first FAIL_UPS `up` calls print UP_ERROR, PORT there replaced by the
    call's DERBYNET_WEBRTC_PORT, and fail; the others print a compose line
    on stderr, as compose does.  An exec of `printenv TZ` prints the README's
    zone."""
    functions = functions or "\n".join(
        [one_line_functions()]
        + [shell_function(n) for n in ("free_udp_port", "media_ports", "compose_up")]
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "docker").write_text(
        "#!/bin/sh\n"
        f"log={tmp_path / 'docker.log'}\n"
        'echo "$DERBYNET_RTMP_PORT $DERBYNET_WEBRTC_PORT $*" >> "$log"\n'
        'case "$*" in *" printenv TZ") echo America/Chicago ;;\n'
        '  *" up -d --wait")\n'
        '  [ "$(grep -c " up -d --wait$" "$log")" -gt "${FAIL_UPS:-0}" ] &&\n'
        '    { echo " Container t739-media-1 Started" >&2; exit 0; }\n'
        '  echo "$UP_ERROR" | sed "s/PORT/$DERBYNET_WEBRTC_PORT/g" >&2; exit 1 ;;\n'
        "esac\n"
    )
    (bin_dir / "docker").chmod(0o755)
    return subprocess.run(
        ["bash", "-c", f"set -e -E -u -o pipefail\n{functions}\n{script}"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "RUNNER_TEMP_DIR": str(tmp_path),
            **env,
        },
    )


def picked(tmp_path: Path) -> int:
    """free_udp_port's pick with bash's RANDOM seeded the same each time."""
    done = run_media(tmp_path, "RANDOM=739; free_udp_port")
    assert done.returncode == 0, done.stderr
    return int(done.stdout)


@pytest.mark.parametrize(
    ("family", "address"), [(socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")]
)
def test_free_udp_port_passes_over_a_port_a_udp_socket_is_bound_to(
    tmp_path, family, address
):
    """Both /proc/net/udp and udp6 count: an IPv6 socket shows in udp6 only."""
    first = picked(tmp_path / "a")
    assert first in range(61000, 65536)
    assert picked(tmp_path / "a2") == first, "the seed gives another pick"
    with socket.socket(family, socket.SOCK_DGRAM) as held:
        held.bind((address, first))
        second = picked(tmp_path / "b")
    assert second != first
    assert second in range(61000, 65536)


def on_a_udp_table(tmp_path: Path, free: int | None) -> subprocess.CompletedProcess:
    """free_udp_port, seeded as picked() seeds it, on a udp table holding
    every port from 61000 to 65535 but `free`, on a host with no udp6 table,
    as one booted with ipv6.disable=1."""
    table = tmp_path / "udp"
    table.write_text(
        "  sl  local_address rem_address   st\n"
        + "".join(
            f"{n:4}: 00000000:{port:04X} 00000000:0000 07\n"
            for n, port in enumerate(range(61000, 65536))
            if port != free
        )
    )
    text = shell_function("free_udp_port")
    assert "/proc/net/udp /proc/net/udp6" in text
    function = text.replace(
        "/proc/net/udp /proc/net/udp6", f"{table} {tmp_path / 'no-udp6'}"
    )
    return run_media(
        tmp_path,
        "RANDOM=739; free_udp_port",
        functions=f"{one_line_functions()}\n{function}",
    )


def test_free_udp_port_with_every_port_bound_fails_saying_so(tmp_path):
    done = on_a_udp_table(tmp_path, None)
    assert done.returncode == 1
    assert done.stdout == ""
    assert done.stderr == "FAILED: every UDP port from 61000 to 65535 is taken\n"


@pytest.mark.parametrize("where", ["lowest", "highest", "scanned last"])
def test_free_udp_port_finds_the_one_free_port_wherever_it_is(tmp_path, where):
    """The scan reaches both ends of the range, and the port just before
    its random start, which it comes to last."""
    seeded = subprocess.run(
        ["bash", "-c", "RANDOM=739; echo $RANDOM"],
        capture_output=True,
        text=True,
        check=True,
    )
    start = int(seeded.stdout)
    free = {
        "lowest": 61000,
        "highest": 65535,
        "scanned last": 61000 + (start - 1) % 4536,
    }[where]
    done = on_a_udp_table(tmp_path, free)
    assert done.returncode == 0, done.stderr
    assert done.stdout == f"{free}\n"


def up_calls(tmp_path: Path) -> list[list[str]]:
    """Each docker call's RTMP port, WebRTC port and arguments."""
    lines = (tmp_path / "docker.log").read_text().splitlines()
    return [line.split(" ", 2) for line in lines]


# Docker 29.10.2's two errors for a host port another socket holds, one
# outside Docker, then a container's, as the PR body's probe printed them.
BIND_ERRORS = [
    "Error response from daemon: failed to set up container networking: driver"
    " failed programming external connectivity on endpoint t739-m-1 (8d41):"
    " failed to bind host port 0.0.0.0:PORT/udp: address already in use",
    "Error response from daemon: failed to set up container networking: driver"
    " failed programming external connectivity on endpoint t739-m-1 (c295):"
    " Bind for 0.0.0.0:PORT failed: port is already allocated",
]


@pytest.mark.parametrize("error", BIND_ERRORS)
def test_compose_up_on_a_taken_webrtc_port_runs_once_more_on_another(tmp_path, error):
    done = run_media(
        tmp_path,
        "media_ports 192.0.2.7:0; compose_up docker compose -p t739",
        FAIL_UPS="1",
        UP_ERROR=error,
    )
    assert done.returncode == 0, done.stderr
    calls = up_calls(tmp_path)
    assert [call[0] for call in calls] == ["192.0.2.7:0", "192.0.2.7:0"]
    assert [call[2] for call in calls] == ["compose -p t739 up -d --wait"] * 2
    assert calls[0][1] != calls[1][1]
    assert error.replace("PORT", calls[0][1]) in done.stderr
    assert f"== host UDP port {calls[0][1]} was taken after media_ports picked it" in (
        done.stdout
    )


@pytest.mark.parametrize(
    "error",
    [
        # Another port: digits before or after the WebRTC port's.
        BIND_ERRORS[0].replace("PORT", "6PORT"),
        BIND_ERRORS[1].replace("PORT", "PORT0"),
        # The same number over TCP, as the RTMP or an HTTP port.
        BIND_ERRORS[0].replace("PORT/udp", "PORT/tcp"),
        "Error response from daemon: No such image: derbynet_server:dev",
    ],
)
def test_compose_up_on_any_other_error_fails_with_no_second_up(tmp_path, error):
    done = run_media(
        tmp_path,
        "media_ports; compose_up docker compose -p t739",
        FAIL_UPS="1",
        UP_ERROR=error,
    )
    assert done.returncode == 1
    assert len(up_calls(tmp_path)) == 1
    assert done.stderr.endswith(
        "FAILED: docker compose -p t739 up -d --wait failed\n"
    ), done.stderr


def test_compose_up_on_a_second_taken_port_stops_the_run(tmp_path):
    done = run_media(
        tmp_path,
        "media_ports; compose_up docker compose -p t739; echo went on",
        FAIL_UPS="2",
        UP_ERROR=BIND_ERRORS[1],
    )
    assert done.returncode == 1
    assert len(up_calls(tmp_path)) == 2
    assert "went on" not in done.stdout


def test_the_first_compose_up_picks_the_media_ports(tmp_path):
    done = run_media(tmp_path, "compose_up docker compose -p t739")
    assert done.returncode == 0, done.stderr
    [[rtmp, webrtc, _]] = up_calls(tmp_path)
    assert done.stderr == " Container t739-media-1 Started\n"
    assert rtmp == "127.0.0.1:0"
    assert int(webrtc) in range(61000, 65536)


def test_compose_up_keeps_the_media_ports_a_caller_exported(tmp_path):
    done = run_media(
        tmp_path,
        "compose_up docker compose -p t739",
        DERBYNET_RTMP_PORT="192.0.2.7:0",
        DERBYNET_WEBRTC_PORT="61739",
    )
    assert done.returncode == 0, done.stderr
    assert up_calls(tmp_path) == [
        ["192.0.2.7:0", "61739", "compose -p t739 up -d --wait"]
    ]


# Stand-ins for what check_readme_compose calls beyond the media ports: the
# README's commands write .env's address and the ports they start the
# stack on, and every request answers.
README_STUBS = """
ROOT=/nonexistent PREFIX=t739 IMAGE=derbynet_server:dev
compose_version_at_least() { :; }
lan_address() { echo 192.0.2.9; }
readme_block() {
    case "$1" in
        yaml) echo 'services: {}' ;;
        sh) echo 'echo DERBYNET_ADDRESS=192.0.2.9 >> .env'
            echo 'echo "$DERBYNET_RTMP_PORT $DERBYNET_WEBRTC_PORT" > readme-ports' ;;
    esac
}
caddy_port() { echo 127.0.0.1:1; }
in_dev() { echo 200; }
readme_media() { :; }
"""


def test_readme_compose_starts_its_stack_on_its_own_media_ports(tmp_path):
    """The README's commands and compose_up start the stack with RTMP on the
    LAN address, where readme_media publishes, and the check leaves the
    run's ports as they were for the checks after it."""
    functions = "\n".join(
        [
            one_line_functions(),
            *(
                shell_function(name)
                for name in (
                    "free_udp_port",
                    "media_ports",
                    "compose_up",
                    "check_readme_compose",
                )
            ),
            README_STUBS,
        ]
    )
    done = run_media(
        tmp_path,
        "media_ports; before=$DERBYNET_WEBRTC_PORT\n"
        "check_readme_compose\n"
        'echo "after $DERBYNET_RTMP_PORT $DERBYNET_WEBRTC_PORT $before"',
        functions=functions,
    )
    assert done.returncode == 0, done.stderr
    readme = (tmp_path / "readme" / "readme-ports").read_text().split()
    assert readme[0] == "192.0.2.9:0"
    [up] = [call for call in up_calls(tmp_path) if call[2].endswith(" up -d --wait")]
    assert up[:2] == readme
    [rtmp, webrtc, before] = done.stdout.splitlines()[-1].split()[1:]
    assert rtmp == "127.0.0.1:0"
    assert webrtc == before


def test_every_up_of_checks_sh_runs_through_compose_up():
    """So every stack gets compose_up's media ports (#739): a compose `up`
    outside compose_up, `"${compose[@]}" up`, is found."""
    text = CHECKS.read_text()
    body = re.search(r"^compose_up\(\) \{\n.*?^\}$", text, re.M | re.S)
    ups = list(re.finditer(r'^(?!\s*#).*"\s+up\b.*$', text, re.M))
    assert ups
    outside = [up.group() for up in ups if not body.start() < up.start() < body.end()]
    assert outside == []


# ----- checks.sh readme-develop (#833) ----------------------------------------


def develop_commands(tmp_path: Path, readme: str) -> subprocess.CompletedProcess:
    """checks.sh's develop_commands on a README holding `readme`."""
    path = tmp_path / "README.md"
    path.write_text(readme)
    names = ("readme_block", "readme_section", "inline_code", "develop_commands")
    functions = "\n".join([one_line_functions(), *map(shell_function, names)])
    return subprocess.run(
        [
            "bash",
            "-c",
            f'set -e -E -u -o pipefail\n{functions}\ndevelop_commands "$1"',
            "bash",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_develop_commands_takes_the_readmes_two_commands_and_address(tmp_path):
    """As the section writes them, the clean-up command wrapped over a line
    end there."""
    readme = (ROOT / "README.md").read_text()
    assert "--profile image\n   down -v`" in readme
    done = develop_commands(tmp_path, readme)
    assert done.stdout.splitlines() == [
        "docker compose -f server/compose.yaml --profile image up --build image",
        "docker compose -f server/compose.yaml --profile image down -v",
        "http://localhost:8081/",
    ], done.stderr


@pytest.mark.parametrize(
    ("old", "new", "lost"),
    [
        # Compose starts `image` whatever profile this names, since the
        # command names the service, so only the text shows the slip.
        ("--profile image up", "--profile dev up", "up"),
        ("server/compose.yaml --profile image up", "compose.yaml up", "up"),
        ("up --build image\n", "up --build image\n   docker ps\n", "up"),
        ("```sh\n   docker", "```sh\n   sudo docker", "up"),
        ("--profile image\n   down -v", "--profile dev\n   down -v", "down"),
        ("--profile image\n   down -v", "--profile image\n   stop", "down"),
        ("http://localhost:8081/", "http://localhost/", "address"),
        ("# Developing locally\n", "# Developing\n", "section"),
    ],
)
def test_develop_commands_names_the_readme_and_what_its_section_lost(
    tmp_path, old, new, lost
):
    readme = (ROOT / "README.md").read_text()
    before, heading, section = readme.partition("# Developing locally\n")
    assert (heading + section).count(old) == 1
    done = develop_commands(tmp_path, before + (heading + section).replace(old, new))
    compose = "docker compose -f server/compose.yaml --profile image"
    assert done.returncode == 1
    assert done.stdout == ""
    assert (
        done.stderr
        == {
            "up": 'FAILED: README.md\'s "Developing locally" no longer holds a'
            f" ```sh block of one line starting `{compose} up `\n",
            "down": 'FAILED: README.md\'s "Developing locally" no longer holds the'
            f" inline command `{compose} down ...`\n",
            "address": 'FAILED: README.md\'s "Developing locally" no longer holds the'
            " address `http://localhost:PORT/`\n",
            "section": 'FAILED: README.md has no section "Developing locally"\n',
        }[lost]
    )


def test_develop_commands_reads_its_own_section_alone(tmp_path):
    """The commands in a section before or after it do not count, a `# ` line
    in one of its code blocks ends nothing, and the first of each counts."""
    up = "docker compose -f server/compose.yaml --profile image up"
    down = "docker compose -f server/compose.yaml --profile image down"
    done = develop_commands(
        tmp_path,
        f"# Before\n\n   ```sh\n   {up} before\n   ```\n`{down} before`"
        " `http://localhost:1/`\n"
        "# Developing locally\n\n1. Do:\n\n```sh\n# a comment\n```\n\n"
        f"   ```sh\n   {up} here\n   ```\n   `{down}\n   here` `{down} later`"
        " `http://localhost:22/` `http://localhost:23/`\n"
        f"# After\n\n`{down} after` `http://localhost:3/`\n",
    )
    assert done.stdout == f"{up} here\n{down} here\nhttp://localhost:22/\n", done.stderr
    done = develop_commands(
        tmp_path,
        f"# Before\n`{down} x`\n# Developing locally\n   ```sh\n   {up} x\n   ```\n"
        f"# After\n`{down} x` `http://localhost:3/`\n",
    )
    assert done.returncode == 1
    assert "no longer holds the inline command" in done.stderr


def run_readme_develop(
    tmp_path: Path,
    *also: str,
    started: bool = False,
    script: Path = CHECKS,
    silence: float = 55,
    outer: float = 600,
    **env: str,
) -> subprocess.CompletedProcess | subprocess.Popen:
    """checks.sh readme-develop with a docker that keeps the README's
    container, volume and network as files in tmp_path/project.  Its `up` runs
    until a `down` or a signal, and logs a reload when the template changes.
    `docker run ... bash -c` runs the script here, with a curl that prints the
    headings the check edits, from the checkout `up` started in, as gunicorn's
    four workers serve them in turn.  Worker 3 is one that has only just loaded
    the files at each save, as part of the last load before it.  It never sees
    a save of the Python file that follows that load with no quiet time in
    between, since its reloader has not looked at the file yet (#859).  A
    `sleep` of the check's quiet time notes it and takes no time.
    NEVER names a file and "edited" or "back", a change that the workers in
    STALE, all four unless it is set, never show.  With ELSEWHERE the page
    also holds the headings from before each edit in another place.
    Each docker call's folder, project name, port and arguments go to
    docker.log.  With `started`, the run goes on in the background, in a
    process group of its own.  Otherwise it ends if no watched file grows for
    `silence` seconds or after `outer` seconds overall (#911)."""
    project, bin_dir = tmp_path / "project", tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    log = tmp_path / "docker.log"
    (bin_dir / "docker").write_text(
        f"""#!/bin/bash
P={project}
named="${{COMPOSE_PROJECT_NAME:-none}} ${{DERBYNET_IMAGE_HTTP_PORT:-none}}"
echo "$PWD $named $*" >> {log}
listed() {{ [ ! -e "$P/$1" ] || echo "$2"; }}
# Before the README's commands ran, or after them.
now=before; [ ! -e "$P" ] || now=after
row() {{
    [ "${{UNLISTED:-}}" != "$1 $now" ] || {{ echo "no $1 list" >&2; exit 1; }}
    listed "$1" "$1 $2"
}}
case "$*" in
  "compose version"*) echo "Docker Compose version v2.30.0" ;;
  "version "*) echo "Docker 29.0.0" ;;
  "compose "*" up "*)
    [ -z "${{UP_FAILS:-}}" ] || {{ echo "$UP_FAILS"; exit 17; }}
    mkdir -p "$P"; touch "$P/container" "$P/volume" "$P/network"
    echo "$PWD" > "$P/root"
    cp server/ui/setup/state.py server/ui/templates/ui/setup/page.html "$P"
    ended() {{ echo "$1" >> {tmp_path / "up.ended"}; }}
    trap 'ended "up got a signal"; sleep "${{UP_LINGERS:-0}}"; exit 130' TERM INT
    echo "$$" > {tmp_path / "up.pid"}
    echo "a build step"
    [ -z "${{REWORDED:-}}" ] ||
        sed -i s/Set-up.checks/Checks/ server/ui/templates/ui/setup/page.html
    page=server/ui/templates/ui/setup/page.html
    while [ -e "$P/container" ] && [ "$SECONDS" -lt {int(outer)} ]; do
        if [ ! -e "$P/reloaded" ] && ! cmp -s "$page" "$P/page.html"; then
            echo "reloading page.html"; echo '"GET / HTTP/1.1" 200'
            touch "$P/reloaded"
        fi
        sleep 0.05
    done
    ended "up ended itself" ;;
  "compose "*" down "*)
    rm "$P/container" "$P/network"; [ -n "${{KEEPS_VOLUME:-}}" ] || rm "$P/volume" ;;
  "ps -a "*"label=com.docker.compose.project="*"container "*)
    row container up-image-1 ;;
  "volume ls "*"label=com.docker.compose.project="*"volume "*)
    row volume up_image-data ;;
  "network ls "*"label=com.docker.compose.project="*"network "*)
    row network up_default ;;
  "ps -a "*"label=com.docker.compose.project="*) listed container up-image-1 ;;
  "volume ls "*"label=com.docker.compose.project="*) listed volume up_image-data ;;
  "network ls "*"label=com.docker.compose.project="*) listed network up_default ;;
  "ps -q "*) listed container 0123abc ;;
  "rm -f "*) rm -f "$P/container" ;;
  "volume rm "*) rm -f "$P/volume" ;;
  "network rm "*) rm -f "$P/network" ;;
  "port "*)
    [ -e "$P/container" ] || exit 1
    [ -z "${{PORT_FAILS:-}}" ] || [ -e {tmp_path / "asked"} ] ||
        {{ touch {tmp_path / "asked"}; exit 1; }}
    echo 127.0.0.1:4321; echo "[::1]:4321" ;;
  "inspect "*) echo "container ${{REPLACED:+$RANDOM$RANDOM}}" ;;
  "run --rm "*" --entrypoint bash "*)
    [ -e "$P/container" ] || exit 125
    while [ "$#" -gt 0 ] && [ "$1" != -c ]; do shift; done
    shift
    if [ "$#" -eq 7 ]; then
        # develop_loads passes: script, bash, url, loads ($4), holds ($5), lacks, secs
        stage=""
        case "$4:$5" in
            "40:Set-up checks, edited<") stage="page.html edited" ;;
            "40:Set-up checks<") stage="page.html back" ;;
            "40:Create or open an event, edited<") stage="state.py edited" ;;
            "40:Create or open an event<") stage="state.py back" ;;
        esac
        if [ "$4" = 1 ] && [ -n "${{NEVER:-}}${{ELSEWHERE:-}}" ]; then
            set -- "$1" "$2" "$3" "$4" "$5" "$6" {int(outer)}
        elif [ -n "$stage" ] && [ -n "${{NEVER:-}}" ] \
            && [ "$stage" != "$NEVER" ] && [ -z "${{ELSEWHERE:-}}" ]; then
            set -- "$1" "$2" "$3" "$4" "$5" "$6" {int(outer)}
        fi
    fi
    exec bash -c "$@" ;;
esac
"""
    )
    (bin_dir / "curl").write_text(
        f"""#!/bin/bash
P={project}
[ -e "$P/container" ] || exit 7
# Another program's page, on port 80.
[ "${{@: -1}}" != http://localhost:/ ] || exit 0
[ "${{@: -1}}" = "${{ADDRESS:-http://localhost:8081/}}" ] || exit 7
kind=read
[[ " $* " != *" -o /dev/null "* ]] || kind=unread
echo "$kind" >> {tmp_path / "loads"}
[ -z "${{LOADS_FAIL_AFTER:-}}" ] ||
    [ "$(wc -l < {tmp_path / "loads"})" -le "$LOADS_FAIL_AFTER" ] || exit 22
[ "$kind" = read ] || {{ [ ! -e "$P/quiet" ] || rm -f "$P/quiet"; exit 0; }}
root="$(<"$P/root")" shown='(Set-up checks|Create or open an event)[^"<]*'
worker=$(( $(wc -l < {tmp_path / "loads"}) % 4 ))
for file in server/ui/templates/ui/setup/page.html server/ui/setup/state.py; do
    name="${{file##*/}}" file="$root/$file" change=back
    ! grep -q ', edited' "$file" || change=edited
    before="$P/$name"
    [ "$change" = edited ] || before="$P/$name.edited"
    if [ "$change" = edited ] || [ -e "$before" ]; then
        if [ ! -e "$P/$name.$change" ]; then
            cp "$file" "$P/$name.$change"
            [[ "$name" = *.html || -e "$P/quiet" ]] || touch "$P/$name.missed.$change"
        fi
        [ "$worker" != 3 ] || [ ! -e "$P/$name.missed.$change" ] || file="$before"
        [ "${{NEVER:-}}" != "$name $change" ] ||
            [[ "${{STALE:-0 1 2 3}}" != *$worker* ]] || file="$before"
    fi
    text="$(<"$file")"
    [[ "$text" =~ $shown ]]
    printf '    <h2 class="text-lg">%s</h2>\\n' "${{BASH_REMATCH[0]}}"
    [ -z "${{ELSEWHERE:-}}" ] ||
        printf '    <p>%s</p>\\n' "${{BASH_REMATCH[0]%, edited}}"
done
rm -f "$P/quiet"
"""
    )
    (bin_dir / "sleep").write_text(
        f"""#!/bin/bash
[ "$1" = "${{DEVELOP_QUIET_SECONDS:-5}}" ] || exec /bin/sleep "$@"
echo "$1" >> {tmp_path / "quiet"}
touch {project}/quiet
"""
    )
    for name in ("docker", "curl", "sleep"):
        (bin_dir / name).chmod(0o755)
    env = {
        **os.environ,
        "GITHUB_ACTIONS": "true",
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "DERBYNET_TEST_PREFIX": "t833a",
        "DEVELOP_SECONDS": str(int(outer)),
        **env,
    }
    command = [str(script), "readme-develop", *also]
    if started:
        with (tmp_path / "run.log").open("w") as out:
            return subprocess.Popen(
                command, stdout=out, stderr=out, env=env, start_new_session=True
            )
    out_path = tmp_path / "stdout.log"
    err_path = tmp_path / "stderr.log"
    watched = (log, tmp_path / "loads", out_path, err_path)
    with out_path.open("w") as out_f, err_path.open("w") as err_f:
        proc = subprocess.Popen(
            command, stdout=out_f, stderr=err_f, env=env, start_new_session=True
        )
        start = last_progress = time.monotonic()
        last_sizes = tuple(f.stat().st_size if f.exists() else 0 for f in watched)
        while proc.poll() is None:
            now = time.monotonic()
            sizes = tuple(f.stat().st_size if f.exists() else 0 for f in watched)
            if sizes != last_sizes:
                last_sizes = sizes
                last_progress = now
            elif now - last_progress >= silence or now - start >= outer:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=5)
                limit_hit = silence if now - last_progress >= silence else outer
                raise subprocess.TimeoutExpired(
                    command,
                    limit_hit,
                    output=out_path.read_text(),
                    stderr=err_path.read_text(),
                )
            time.sleep(0.1)
    return subprocess.CompletedProcess(
        command, proc.returncode, out_path.read_text(), err_path.read_text()
    )


def readme_calls(tmp_path: Path) -> list[list[str]]:
    """The folder, project name, port and arguments of each docker call that
    is one of the section's commands."""
    calls = [line.split(" ", 3) for line in docker_calls(tmp_path)]
    return [call for call in calls if " --profile image " in call[3]]


def test_readme_develop_runs_the_section_as_written_on_a_runner(tmp_path):
    """From the root of a copy of the checkout, with no project name or port
    of its own, and its log holds what #833's first acceptance box asks for."""
    done = run_readme_develop(
        tmp_path, COMPOSE_PROJECT_NAME="mine", DERBYNET_IMAGE_HTTP_PORT="5"
    )
    assert done.returncode == 0, done.stderr
    up = "docker compose -f server/compose.yaml --profile image up --build image"
    down = "docker compose -f server/compose.yaml --profile image down -v"
    ran = readme_calls(tmp_path)
    first, last = ran
    assert f"docker {first[3]}" == up
    assert f"docker {last[3]}" == down
    assert {tuple(call[1:3]) for call in ran} == {("none", "none")}
    [root] = {call[0] for call in ran}
    assert root != str(ROOT) and root.startswith(str(tmp_path))
    # Nothing comes from a registry but what the README's command pulls.
    runs = [c for c in docker_calls(tmp_path) if " run --rm " in c]
    assert runs and all(" --pull never " in c for c in runs)
    # `up` prints the lines of each container that holds its project's label,
    # and the image the loads run in holds it.
    loads = [c for c in runs if " --entrypoint bash " in c]
    assert loads and all(" --label com.docker.compose.project= " in c for c in loads)
    os_name = re.search(r'PRETTY_NAME="(.*)"', Path("/etc/os-release").read_text())[1]
    at = [
        done.stdout.index(text)
        for text in (
            os_name,
            up,
            '<h2 class="text-lg">Set-up checks</h2>',
            '<h2 class="text-lg">Set-up checks, edited</h2>',
            '<h2 class="text-lg">Create or open an event</h2>',
            '<h2 class="text-lg">Create or open an event, edited</h2>',
            down,
            "ok: readme-develop",
        )
    ]
    assert at == sorted(at), done.stdout
    # Before each of the two edits, and before each file is put back.
    assert done.stdout.count("reached every worker; now none for 5 s\n") == 4
    assert (tmp_path / "quiet").read_text() == "5\n" * 4


def test_readme_develop_loads_the_page_as_often_as_the_ticket_says(tmp_path):
    """One load shows the page before an edit; 200 loads before each save
    reach every gunicorn worker, and an edit counts once 40 loads in a row
    show it, as the file put back does (#833, #859)."""
    done = run_readme_develop(tmp_path)
    assert done.returncode == 0, done.stderr
    loads = (tmp_path / "loads").read_text().split()
    runs = [(kind, len(list(group))) for kind, group in itertools.groupby(loads)]
    assert [kind for kind, _ in runs] == ["unread", "read"] * 5
    waited, *counts = [count for _, count in runs]
    assert counts == [1, 200, 40, 200, 41, 200, 40, 200, 40], "41 is 40 + 1"
    # The loads that waited for the first answer.
    assert 0 < waited < 20


def test_readme_develop_shows_the_servers_log_since_the_edit(tmp_path):
    """So the run's log shows that no build step came between the page before
    the edit and the page after it: the lines from before the edit and the
    requests stay out."""
    done = run_readme_develop(tmp_path)
    [_, since, *_] = done.stdout.split("== the server's log since the edit")
    assert since.splitlines()[1:2] == ["reloading page.html"]
    assert since.splitlines()[2].startswith("== 200 parallel loads reached ")


def test_readme_develop_off_a_runner_takes_its_own_project_and_a_free_port(tmp_path):
    """So it shares nothing with a server on that computer (D115): the page
    loads go to the port Docker gave, and a port the caller names is kept."""
    done = run_readme_develop(
        tmp_path / "a", GITHUB_ACTIONS="", ADDRESS="http://localhost:4321/"
    )
    assert done.returncode == 0, done.stderr
    ran = readme_calls(tmp_path / "a")
    assert [call[1:3] for call in ran] == [["t833a-develop", "127.0.0.1:0"]] * 2
    done = run_readme_develop(
        tmp_path / "b",
        GITHUB_ACTIONS="",
        ADDRESS="http://localhost:4321/",
        DERBYNET_IMAGE_HTTP_PORT="4321",
    )
    assert done.returncode == 0, done.stderr
    ran = readme_calls(tmp_path / "b")
    assert [call[1:3] for call in ran] == [["t833a-develop", "4321"]] * 2


def test_readme_develop_waits_until_docker_names_the_port(tmp_path):
    """Until then the address has no port, and whatever answers
    http://localhost:/ would pass for the image (#833's review)."""
    done = run_readme_develop(
        tmp_path,
        GITHUB_ACTIONS="",
        ADDRESS="http://localhost:4321/",
        PORT_FAILS="1",
    )
    assert (tmp_path / "asked").exists()
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(
    ("stale", "workers"), [("page.html", "0 1 2 3"), ("state.py", "2")]
)
def test_readme_develop_fails_when_an_edit_never_shows(tmp_path, stale, workers):
    """As with GUNICORN_RELOAD taken out of the image service: the workers go
    on serving the file as it was when each first read it.  One such worker
    among those that show the edit is enough."""
    done = run_readme_develop(
        tmp_path, NEVER=f"{stale} edited", STALE=workers, DEVELOP_SECONDS="10"
    )
    assert done.returncode == 1
    assert re.search(
        rf"^FAILED: README\.md's \"Developing locally\" says .*/{re.escape(stale)}'s"
        r" edit never showed in 40 loads in a row$",
        done.stderr,
        re.M,
    ), done.stderr
    assert re.search(r"^[0-3] of 40 loads in a row, after \d+ s$", done.stdout, re.M)
    assert done.stderr.startswith("a build step\nreloading page.html\nFAILED: ")


@pytest.mark.parametrize(
    ("stale", "workers"), [("page.html", "0 1 2 3"), ("state.py", "2")]
)
def test_readme_develop_fails_when_a_file_put_back_never_shows(
    tmp_path, stale, workers
):
    done = run_readme_develop(
        tmp_path, NEVER=f"{stale} back", STALE=workers, DEVELOP_SECONDS="10"
    )
    assert done.returncode == 1
    assert re.search(
        r"^FAILED: http://localhost:8081/ still shows the edit of"
        rf" .*/{re.escape(stale)}, which is put back$",
        done.stderr,
        re.M,
    ), done.stderr
    assert re.search(r"^[0-3] of 40 loads in a row, after \d+ s$", done.stdout, re.M)


def test_readme_develop_fails_on_a_page_that_shows_the_edit_and_the_old_text(tmp_path):
    done = run_readme_develop(tmp_path, ELSEWHERE="1", DEVELOP_SECONDS="2")
    assert done.returncode == 1
    assert "page.html's edit never showed in 40 loads in a row\n" in done.stderr


def test_readme_develop_fails_when_a_load_before_an_edit_fails(tmp_path):
    """Else a worker may not have the page yet, and would read the edit."""
    done = run_readme_develop(tmp_path, LOADS_FAIL_AFTER="100")
    assert done.returncode == 1
    assert done.stderr.endswith(
        "FAILED: one of 200 parallel loads of http://localhost:8081/ failed\n"
    ), done.stderr


def test_readme_develop_fails_when_the_clean_up_leaves_the_volume(tmp_path):
    done = run_readme_develop(tmp_path, KEEPS_VOLUME="1")
    assert done.returncode == 1
    assert done.stderr.endswith(
        "FAILED: README.md's clean-up command left something of the project server:\n"
        "volume up_image-data\n"
    ), done.stderr


@pytest.mark.parametrize(("when", "ran"), [("before", 0), ("after", 2)])
@pytest.mark.parametrize("kind", ["container", "volume", "network"])
def test_readme_develop_fails_when_docker_does_not_list_a_kind(
    tmp_path, kind, when, ran
):
    """Else a project nobody looked at reads as an empty one, before the
    README's commands, which delete what it holds, and after them (#833's
    review)."""
    done = run_readme_develop(tmp_path, UNLISTED=f"{kind} {when}")
    assert done.returncode == 1
    assert done.stderr.endswith(
        f"no {kind} list\nFAILED: docker did not list what the Compose project"
        " server holds\n"
    ), done.stderr
    assert "\nnone\n" not in done.stdout
    assert len(readme_calls(tmp_path)) == ran


def test_readme_develop_shows_the_log_of_a_first_command_that_ends(tmp_path):
    done = run_readme_develop(tmp_path, UP_FAILS="no space left on device")
    assert done.returncode == 1
    assert done.stderr.endswith(
        "no space left on device\nFAILED: README.md's first command ended before"
        " http://localhost:8081/ answered\n"
    ), done.stderr


@pytest.mark.parametrize(
    "name", ["DEVELOP_START_SECONDS", "DEVELOP_SECONDS", "DEVELOP_QUIET_SECONDS"]
)
@pytest.mark.parametrize("value", ["2m", "0"])
def test_readme_develop_takes_whole_seconds_alone(tmp_path, name, value):
    """Else bash drops the comparison, and the wait with it."""
    done = run_readme_develop(tmp_path, **{name: value})
    assert done.returncode == 1
    assert "DEVELOP_SECONDS and DEVELOP_QUIET_SECONDS take whole seconds" in done.stderr
    assert readme_calls(tmp_path) == []


def test_readme_develop_gives_up_on_a_page_that_never_answers(tmp_path):
    done = run_readme_develop(
        tmp_path, ADDRESS="http://localhost:9/", DEVELOP_START_SECONDS="3"
    )
    assert done.returncode == 1
    assert done.stderr.endswith(
        "a build step\nFAILED: http://localhost:8081/ did not answer within 3 s of"
        " README.md's first command\n"
    ), done.stderr


@pytest.mark.parametrize("held", ["container", "volume", "network"])
def test_readme_develop_refuses_a_project_that_holds_something(tmp_path, held):
    """The README's clean-up command would delete it: on a runner the project
    is `server`, as on the computer of a developer who follows the section."""
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / held).touch()
    done = run_readme_develop(tmp_path)
    assert done.returncode == 1
    assert "FAILED: the Compose project server already holds something, which" in (
        done.stderr
    )
    assert f"\n{held} up" in done.stderr
    assert readme_calls(tmp_path) == []
    assert (tmp_path / "project" / held).exists()


def test_readme_develop_fails_when_the_container_is_another_after_an_edit(tmp_path):
    """A rebuild makes a new container, so the edit did not show without one."""
    done = run_readme_develop(tmp_path, REPLACED="1")
    assert done.returncode == 1
    assert "FAILED: the image service's container is not the one that served" in (
        done.stderr
    )


def test_readme_develop_needs_no_dev_image(tmp_path):
    """The section says that Docker is all a developer needs, so the check
    alone builds no dev image; beside another check it is built."""

    def dev_image_runs(path: Path) -> list[str]:
        return [c for c in docker_calls(path) if "run --rm -i --init " in c]

    done = run_readme_develop(tmp_path / "a", UP_FAILS="x")
    assert "the dev image is ready" not in done.stdout
    assert dev_image_runs(tmp_path / "a") == []
    done = run_readme_develop(tmp_path / "b", "nosuch", UP_FAILS="x")
    assert "the dev image is ready" in done.stdout
    assert len(dev_image_runs(tmp_path / "b")) == 1


def left_by(tmp_path: Path) -> list[str]:
    """What the run left: files of the stand-in's project, and its up."""
    project = tmp_path / "project"
    left = [n for n in ("container", "volume", "network") if (project / n).exists()]
    pid = int((tmp_path / "up.pid").read_text())
    if Path(f"/proc/{pid}/cwd").exists():
        left.append("up")
    return left


def test_readme_develop_leaves_nothing_when_it_fails(tmp_path):
    """The project's objects carry no name with the run's prefix on a runner,
    its `up` would start its container after them, and its image goes too."""
    done = run_readme_develop(tmp_path, NEVER="page.html edited", DEVELOP_SECONDS="2")
    assert done.returncode == 1
    assert left_by(tmp_path) == []
    assert (tmp_path / "up.ended").read_text() == "up got a signal\n"
    calls = [line.split(" ", 3)[3] for line in docker_calls(tmp_path)]
    assert "image rm -f server-image" in calls
    assert not list(tmp_path.glob("t833a.*"))


def test_readme_develop_edits_no_file_of_the_checkout(tmp_path):
    files = [
        ROOT / "server/ui/templates/ui/setup/page.html",
        ROOT / "server/ui/setup/state.py",
    ]
    before = [(path.stat().st_ino, path.stat().st_mtime_ns) for path in files]
    done = run_readme_develop(tmp_path)
    assert done.returncode == 0, done.stderr
    assert [(p.stat().st_ino, p.stat().st_mtime_ns) for p in files] == before
    assert done.stdout.count(" is put back\n") == 2


def test_readme_develop_names_a_text_its_file_no_longer_holds(tmp_path):
    """So a page that is reworded fails on the edit, not on a stale load."""
    done = run_readme_develop(tmp_path, REWORDED="1")
    assert done.returncode == 1
    assert re.search(
        r"^FAILED: server/ui/templates/ui/setup/page\.html no longer holds"
        r' "Set-up checks", which this check edits$',
        done.stderr,
        re.M,
    ), done.stderr


def wait_until(check, what: str) -> None:
    for _ in range(600):
        if check():
            return
        time.sleep(0.05)
    raise AssertionError(f"no {what} within 30 s")


def test_a_second_signal_does_not_cut_readme_develops_cleanup_short(tmp_path):
    """The first ends `up`, which takes a while to stop its container; the
    second comes while the cleanup waits for it."""
    run = run_readme_develop(
        tmp_path, started=True, ADDRESS="http://localhost:9/", UP_LINGERS="2"
    )
    for name in ("up.pid", "up.ended"):
        wait_until((tmp_path / name).exists, name)
        assert left_by(tmp_path) == ["container", "volume", "network", "up"]
        run.terminate()
    assert run.wait(timeout=60) == 143
    assert left_by(tmp_path) == []
    assert not list(tmp_path.glob("t833a.*"))


def test_a_signal_right_after_the_first_command_starts_ends_it(tmp_path):
    """Before checks.sh runs its next line, which a copy of it holds (#833's
    review): `up` gets a signal, rather than go on until the cleanup has
    removed its container, which it could start after that."""
    text = CHECKS.read_text()
    root, starts = 'ROOT="$(cd ', '>"$log" 2>&1 &\n'
    assert text.count(f"\n{root}") == text.count(starts) == 1
    text = re.sub(rf"(?m)^{re.escape(root)}.*$", f'ROOT="{ROOT}"', text)
    held = "    for _ in $(seq 600); do sleep 0.05; done\n"
    copy = tmp_path / "checks.sh"
    copy.write_text(text.replace(starts, starts + held))
    copy.chmod(0o755)
    run = run_readme_develop(tmp_path, started=True, script=copy)
    wait_until((tmp_path / "up.pid").exists, "up.pid")
    run.terminate()
    assert run.wait(timeout=60) == 143
    assert left_by(tmp_path) == []
    assert (tmp_path / "up.ended").read_text() == "up got a signal\n"


def test_the_run_after_a_killed_readme_develop_refuses_what_it_left(tmp_path):
    """A SIGKILL to its process group runs no cleanup.  `up` ends with the
    group, so it starts nothing later, and the next run names what is left
    and deletes none of it."""
    run = run_readme_develop(tmp_path, started=True, ADDRESS="http://localhost:9/")
    wait_until((tmp_path / "up.pid").exists, "up.pid")
    os.killpg(run.pid, signal.SIGKILL)
    assert run.wait(timeout=60) == -signal.SIGKILL
    wait_until(lambda: "up" not in left_by(tmp_path), "end of up")
    calls = readme_calls(tmp_path)
    done = run_readme_develop(tmp_path)
    assert done.returncode == 1
    assert done.stderr.endswith(
        "which README.md's clean-up command would delete:\n"
        "container up-image-1\nvolume up_image-data\nnetwork up_default\n"
    ), done.stderr
    assert readme_calls(tmp_path) == calls
    assert left_by(tmp_path) == ["container", "volume", "network"]


@pytest.mark.parametrize(
    ("body", "limits"),
    [
        ("/bin/sleep 60", {"silence": 1, "outer": 10}),
        (
            "for _ in $(seq 100); do echo tick; /bin/sleep 0.1; done",
            {"silence": 5, "outer": 1},
        ),
    ],
    ids=["silent", "noisy"],
)
def test_run_readme_develop_ends_a_hung_check_and_leaves_no_process(
    tmp_path, body, limits
):
    """A check that falls silent or keeps printing past the outer limit is
    ended and leaves no child process behind (#911)."""
    script = tmp_path / "hang.sh"
    child_pid = tmp_path / "child.pid"
    script.write_text(f"#!/bin/bash\n/bin/sleep 60 &\necho $! > {child_pid}\n{body}\n")
    script.chmod(0o755)
    with pytest.raises(subprocess.TimeoutExpired):
        run_readme_develop(tmp_path, script=script, **limits)
    pid = int(child_pid.read_text())
    wait_until(lambda: not Path(f"/proc/{pid}").exists(), "child exit")


# The tools checks.sh may run on the host.  D146 names docker, bash, git
# and gh; then coreutils; and, beyond D146's list and pending the owner's
# confirmation (#579), the Debian-essential grep, sed, awk, find, xargs, tar
# and cmp, which most of checks.sh's assertions use and which would each
# cost a container start in the dev image, and hostname, which the README's
# own commands need on the user's host.  Every other tool runs in the dev
# image, through checks.sh's in_dev.
COREUTILS = set(
    "basename cat chmod chown cp cut date dd df dirname du echo env expr false"
    " head id install ln ls md5sum mkdir mktemp mv nice nproc od paste printf"
    " readlink realpath rm rmdir seq sha256sum sleep sort stat tail tee test"
    " timeout touch tr true uname uniq wc whoami yes".split()
)
HOST_BASELINE = (
    {"docker", "bash", "git", "gh"}
    | COREUTILS
    | {"grep", "sed", "awk", "find", "xargs", "tar", "cmp", "hostname"}
)
# bash's own builtins, mapfile among them (#782 retro), and `[[`.
BUILTINS = {"[["} | set(
    subprocess.run(
        ["bash", "-c", "compgen -b"], capture_output=True, text=True, check=True
    ).stdout.split()
)
# The words after these are a command, but after for and case.
KEYWORDS = set(
    "if then else elif fi do done while until case esac for ! { } time".split()
)
# Commands that run the next command word they are given as a program, so a
# function of checks.sh's there is a host tool of the same name.
RUNS_NEXT = {"timeout", "xargs", "env", "command", "exec", "nice"}
BARE = re.compile(r"[A-Za-z][\w.+-]*")
ASSIGN = re.compile(r"[A-Za-z_]\w*(?:\[[^]]*\])?\+?=")
# What code_only() puts in place of a quote, a comment's text and the like.
QUOTED = "\x01"
FUNCTION_DEF = re.compile(r"^\s*([A-Za-z_][\w-]*)\(\) \{", re.M)
TOKEN = re.compile(
    r"(?P<redir>\d*(?:<<<|<<-?|>>|>&|<&|&>|>\||<>|<|>)(?:\d+-?|-)?)"
    r"|(?P<op>\$\(|;;|&&|\|\||[|;&()\n])"
    r"|(?P<space>[ \t\v]+)"
    r"|(?P<word>[^\s|;&()<>]+)"
)


def code_only(text: str, strings: list[str]) -> str:
    """The script with its comments and quoted heredoc bodies gone, and each
    quoted text, `${...}` and arithmetic expansion, and `[[ ]]`'s own
    parentheses, `&&` and `||`, made QUOTED, keeping each `$(...)` inside a
    double quote or an unquoted heredoc.  A backquote is read as `$(` and
    `)`.  A quote starts with QUOTED, its index in `strings` and `\\x02`,
    and `strings` gets its text.  A line break inside any of these, or after
    a `\\`, is `\\v`, so lines keep their numbers."""
    out: list[str] = []
    stack = ["code"]
    depth = [0]
    quotes: list[tuple[int, int]] = []
    heredocs: list[tuple[str, bool]] = []
    i = 0

    def skip_to(end: int) -> None:
        nonlocal i
        out.append(QUOTED + "\v" * text.count("\n", i, end))
        i = end

    def quote(body: str) -> str:
        strings.append(body)
        return f"{QUOTED}{len(strings) - 1}\x02"

    def matching(start: int, open_: str, close: str) -> int:
        level, j = 0, start
        while True:
            if text[j] == open_:
                level += 1
            elif text[j] == close:
                level -= 1
                if level == 0:
                    return j + 1
            j += 1

    while i < len(text):
        c, state = text[i], stack[-1]
        if c == "`":
            if state == "bq":
                stack.pop()
                out.append(")")
            else:
                stack.append("bq")
                out.append("$(")
            i += 1
        elif state == "dq":
            if c == '"':
                stack.pop()
                index, start = quotes.pop()
                strings[index] = text[start + 1 : i]
                out.append(QUOTED)
                i += 1
            elif c == "\\":
                skip_to(i + 2)
            elif text.startswith("${", i):
                skip_to(matching(i + 1, "{", "}"))
            elif text.startswith("$(", i) and not text.startswith("$((", i):
                stack.append("subst")
                depth.append(0)
                out.append("$(")
                i += 2
            else:
                skip_to(i + 1)
        elif c == "\n":
            out.append(c)
            i += 1
            for delimiter, quoted in heredocs:
                last = re.compile(rf"^[ \t]*{delimiter}[ \t]*$\n?", re.M).search(
                    text, i
                )
                body, i = text[i : last.start()], last.end()
                if quoted:
                    out.append("\v" * body.count("\n"))
                else:
                    # The host expands its `$(...)`, as in a double quote.
                    inner = code_only('"' + body.replace('"', '\\"') + '"', strings)
                    out.append(": " + inner.replace("\n", "\v") + " ;")
                out.append("\v")
            heredocs.clear()
        elif c == "#" and (i == 0 or text[i - 1] in " \t\n;|&("):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
        elif c == "\\":
            # An escaped letter is that letter: `\\curl` runs curl.
            after = text[i + 1 : i + 2]
            out.append("\v" if after == "\n" else after if after.isalnum() else QUOTED)
            i += 2
        elif c == "'":
            end = text.index("'", i + 1)
            out.append(quote(text[i + 1 : end]))
            skip_to(end + 1)
        elif text.startswith("$'", i):
            j = i + 2
            while text[j] != "'":
                j += 2 if text[j] == "\\" else 1
            out.append(quote(text[i + 2 : j]))
            skip_to(j + 1)
        elif c == '"':
            stack.append("dq")
            out.append(quote(""))
            quotes.append((len(strings) - 1, i))
            i += 1
        elif text.startswith("$((", i) or text.startswith("((", i):
            skip_to(matching(i + (c == "$"), "(", ")"))
        elif text.startswith("${", i):
            skip_to(matching(i + 1, "{", "}"))
        elif text.startswith("$(", i):
            stack.append("subst")
            depth.append(0)
            out.append("$(")
            i += 2
        elif text.startswith("<<<", i):
            out.append("<<<")
            i += 3
        elif text.startswith("<<", i):
            heredoc = re.compile(r"<<-?\s*(['\"]?)(\w+)\1").match(text, i)
            heredocs.append((heredoc.group(2), bool(heredoc.group(1))))
            out.append("<<" + QUOTED)
            i = heredoc.end()
        elif text.startswith("[[", i):
            stack.append("dbracket")
            depth.append(0)
            out.append("[[")
            i += 2
        elif state == "dbracket" and text.startswith("]]", i):
            stack.pop()
            depth.pop()
            out.append("]]")
            i += 2
        elif state == "dbracket" and (c in "()" or text[i : i + 2] in ("&&", "||")):
            skip_to(i + (1 if c in "()" else 2))
        elif state == "subst" and c in "()":
            if c == "(":
                depth[-1] += 1
            elif depth[-1]:
                depth[-1] -= 1
            else:
                stack.pop()
                depth.pop()
            out.append(c)
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


MARK = re.compile(QUOTED + r"(\d+)\x02")
# find's actions that run the word after them as a program.
FIND_RUNS = {"-exec", "-execdir", "-ok", "-okdir"}


def host_tools(text: str, functions: frozenset[str] = frozenset()) -> list[str]:
    """`line: what` for each program the script runs on the host that
    HOST_BASELINE leaves out, its functions and the shell's own words aside:
    a command word, quoted or not; the program a RUNS_NEXT command or find's
    -exec runs; a path run as a command, but server/tools/dev.sh; the script
    `bash` or `sh` runs; and what the string of `bash -c`, `sh -c` or `eval`
    and an unquoted heredoc's `$(...)` run.  Backquotes count as `$(...)`."""
    functions = functions | set(FUNCTION_DEF.findall(text))
    strings: list[str] = []
    code = code_only(text, strings)
    tokens = [
        (m.lastgroup, m.group(), m.start())
        for m in TOKEN.finditer(code)
        if m.lastgroup != "space"
    ]

    def resolved(word: str) -> str:
        """The word with each quote's text in place of its mark."""
        return MARK.sub(lambda m: strings[int(m.group(1))], word).replace(QUOTED, "")

    def inner(word: str, line: int) -> list[str]:
        """What the word, run as a script, runs: rows by this file's lines."""
        return [
            f"{int(row.split(':')[0]) + line - 1}:{row.split(':', 1)[1]}"
            for row in host_tools(resolved(word), frozenset(functions))
        ]

    found = []
    # Per `$(` or `(`: whether a command word comes next, and how the words
    # up to the next separator are read.
    frames = [{"command": True, "mode": None}]
    target = False
    for index, (kind, value, start) in enumerate(tokens):
        frame = frames[-1]
        here = 1 + code.count("\n", 0, start) + code.count("\v", 0, start)
        if kind == "redir":
            target = not re.search(r"&[\d-]+$", value)
            continue
        if kind == "op":
            target = False
            if frame["mode"] == "pattern":
                if value == ")":
                    frame.update(mode=None, command=True)
                continue
            if value in ("$(", "("):
                array = value == "(" and frame["mode"] == "array"
                frames.append({"command": not array, "mode": None})
            elif value == ")":
                frames.pop()
                if frames[-1]["mode"] == "array":
                    frames[-1].update(mode=None)
            elif value == ";;":
                frame.update(mode="pattern", command=False)
            else:
                frame.update(command=True, mode=None)
            continue
        if target:
            target = False
            continue
        mode = frame["mode"]
        if mode == "pattern" and value == "esac":
            frame.update(mode=None, command=False)
            continue
        if mode == "case":
            # The word after `case`; its `in` and patterns follow.
            frame.update(mode="pattern")
            continue
        if mode == "shell":
            if frame.get("option"):
                frame.update(option=False)
            elif value.startswith("-"):
                frame.update(script="c" not in value, option="o" in value)
            elif frame.get("script", True):
                where = resolved(value)
                found.append(f"{here}: {frame['shell']} runs {where} on the host")
                frame.update(mode=None)
            else:
                found.extend(inner(value, here))
                frame.update(mode=None)
            continue
        if mode == "eval":
            found.extend(inner(value, here))
            frame.update(mode=None)
            continue
        if mode == "find":
            if value in FIND_RUNS:
                frame.update(mode="find-exec")
            continue
        if mode == "find-exec":
            frame.update(mode="find")
            if BARE.fullmatch(value) and value not in HOST_BASELINE:
                found.append(f"{here}: {value}, through find")
            continue
        if mode == "runs":
            if (
                value.startswith("-")
                or re.fullmatch(r"\d+[smhd]?", value)
                or ASSIGN.match(value)
            ):
                continue
            frame.update(mode=None)
            if BARE.fullmatch(value) and value not in HOST_BASELINE:
                found.append(f"{here}: {value}, through the command before it")
            continue
        nxt = tokens[index + 1][1] if index + 1 < len(tokens) else ""
        if ASSIGN.fullmatch(value):
            frame.update(mode="array")
            continue
        if not frame["command"]:
            continue
        if ASSIGN.match(value):
            continue
        # `name (` defines a function: its `{` is a command's place.
        if nxt == "(":
            continue
        if value in KEYWORDS:
            if value == "for":
                frame.update(command=False)
            elif value == "case":
                frame.update(mode="case", command=False)
            continue
        frame.update(command=False)
        word = resolved(value)
        if word in RUNS_NEXT:
            frame.update(mode="runs")
        elif word in ("bash", "sh"):
            frame.update(mode="shell", shell=word, script=True, option=False)
        elif word == "eval":
            frame.update(mode="eval")
        elif word == "find":
            frame.update(mode="find")
        if word in BUILTINS:
            continue
        if "/" in word and not word.endswith("server/tools/dev.sh"):
            found.append(f"{here}: runs {word} on the host")
        elif BARE.fullmatch(word) and word not in HOST_BASELINE | functions:
            found.append(f"{here}: {word}")
    return list(dict.fromkeys(found))


def sourced() -> frozenset[str]:
    """The functions of host-ports.sh, which checks.sh sources."""
    return frozenset(
        FUNCTION_DEF.findall((CHECKS.parent / "host-ports.sh").read_text())
    )


def test_checks_sh_runs_no_host_tool_beyond_the_baseline():
    """Nor does host-ports.sh, which it sources, whose functions it runs."""
    assert '. "$ROOT/server/docker/ci/host-ports.sh"' in CHECKS.read_text()
    sourced_file = (CHECKS.parent / "host-ports.sh").read_text()
    found = host_tools(CHECKS.read_text(), sourced()) + host_tools(sourced_file)
    assert found == [], (
        "run it in the dev image with in_dev (`in_dev curl ...`, `... | in_dev"
        " -i jq ...`); a tool that must stay on the host goes to the owner"
        " first, since HOST_BASELINE already reaches past D146's list"
    )


def test_a_bash_builtin_is_no_host_tool():
    assert host_tools("mapfile -t a <f\nreadarray -t b <f\nshopt -s nullglob\n") == []


DEV_SH = ROOT / "server" / "tools" / "dev.sh"
# dev.sh, which checks.sh runs on the host, walks its parents with ps for a
# `timeout` (D146 keeps dev.sh on the host).
DEV_SH_OWN = {"ps"}


def test_dev_sh_runs_no_host_tool_beyond_the_baseline_and_ps():
    found = host_tools(DEV_SH.read_text())
    assert [row for row in found if row.split(": ")[1] not in DEV_SH_OWN] == []


def test_a_host_curl_added_to_checks_sh_is_found():
    """The ticket's case: a curl on the host, beside the in_dev ones."""
    text = CHECKS.read_text()
    at = text.index("check_tls() {\n") + len("check_tls() {\n")
    added = text[:at] + '    curl -m 120 -sS "http://127.0.0.1/"\n' + text[at:]
    line = added[:at].count("\n") + 1
    assert host_tools(added, sourced()) == [f"{line}: curl"]


def test_each_way_of_running_a_tool_on_the_host_is_found():
    text = (
        'x="$(curl -m 1 -s "$url" | jq -r .a)"\n'
        "timeout 30 openssl s_client -connect a:443 </dev/null\n"
        "printf '%s\\n' a | xargs -r wget -q\n"
        '(cd "$work" && bash testing/reset-database.sh "$url")\n'
        "/usr/bin/curl -m 1 -s url\n"
        'case "$x" in a) ;; *) ;; esac\n'
        "python3 -I -c 'print(1)'\n"
        'local a=(one two) b="$(xmllint --format - <<<"$x")"\n'
        "f() {\n    perl -e 1\n}\n"
        "cat <<'EOF'\ncurl in a heredoc\nEOF\n"
        "for t in $(seq 3); do nc -z a $t; done\n"
        'echo "a $(md5 x)" \\\n'
        '    "b $(base64 y)"\n'
        'grep -q x <<<"$(dig a)" && openssl version\n'
    )
    assert host_tools(text) == [
        "1: curl",
        "1: jq",
        "2: openssl, through the command before it",
        "3: wget, through the command before it",
        "4: bash runs testing/reset-database.sh on the host",
        "5: runs /usr/bin/curl on the host",
        "7: python3",
        "8: xmllint",
        "10: perl",
        "15: nc",
        "16: md5",
        "17: base64",
        "18: dig",
        "18: openssl",
    ]


def test_a_tool_run_in_the_dev_image_or_a_container_and_prose_pass():
    text = (
        'x="$(in_dev curl -m 1 -s "$url" | in_dev -i jq -r .a)"\n'
        "in_dev timeout 30 openssl s_client -connect a:443 </dev/null\n"
        'docker exec "$name" curl -m 1 -s http://127.0.0.1/ | grep -q x\n'
        'docker run --rm --entrypoint sh "$IMAGE" -c "openssl version && jq ."\n'
        "# curl -s http://x/ in a comment\n"
        'echo "curl --cacert root.crt https://$https/: $code"\n'
        "awk '{print $1}' 'curl'\n"
        "while IFS='|' read -r a b; do\n    say \"$a\"\ndone <<'EOF'\ncurl|jq\nEOF\n"
        'case "$check" in\n    curl) check_curl ;;\n    *) fail "no $check" ;;\nesac\n'
        'for tool in curl jq; do echo "$tool"; done\n'
        "local compose=(docker compose -p x curl)\n"
        '[[ "$out" =~ ^(curl|jq)$ && -n "$out" ]] || fail x\n'
        "(( n > 2 )) && echo $(( n + 1 ))\n"
        "check_curl() { :; }\n"
        "in_dev() { :; }\nsay() { :; }\nfail() { :; }\nsuite() { :; }\n"
        'timeout 60 docker run --rm "$IMAGE" 2>&1\n'
        "printf '%s\\n' a | xargs -r docker rm -f >/dev/null\n"
        'suite "$2" "$1" reset-database.sh import-roster.sh >"$2/log" 2>&1\n'
        "echo $(true) curl\n"
        'timeout 60 "${compose[@]}" run --rm caddy\n'
        "say curl\n"
        "find . -exec grep -q x {} +\n"
        '"$ROOT"/server/tools/dev.sh --network host true\n'
    )
    assert host_tools(text) == []


# ----- in_dev and suite (#579) -----------------------------------------------


def run_in_dev(tmp_path: Path, script: str) -> tuple[subprocess.CompletedProcess, str]:
    """`script` after checks.sh's in_dev and suite, with ROOT a folder whose
    server/tools/dev.sh logs its arguments, folder, prefix and stdin to
    dev.log, then runs what follows its `--` on that stdin."""
    root = tmp_path / "root"
    (root / "server" / "tools").mkdir(parents=True)
    log = tmp_path / "dev.log"
    stub = root / "server" / "tools" / "dev.sh"
    stub.write_text(
        "#!/bin/bash\n"
        'input="$(cat)"\n'
        f'printf "args: %s\\ncwd: %s\\nprefix: %s\\nstdin: %s\\n" "$*" "$PWD" '
        f'"$DERBYNET_TEST_PREFIX" "$input" >> {log}\n'
        'while [ $# -gt 0 ] && [ "$1" != -- ]; do shift; done\nshift\n'
        'printf %s "$input" | "$@"\n'
    )
    stub.chmod(0o755)
    done = subprocess.run(
        [
            "bash",
            "-c",
            "set -e -E -u -o pipefail\n"
            f"ROOT={root} PREFIX=t579x RUNNER_TEMP_DIR={tmp_path}\n"
            f"{shell_function('in_dev')}\n{shell_function('suite')}\n{script}",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done, log.read_text()


def test_in_dev_runs_the_command_through_dev_sh_on_the_host_network(tmp_path):
    done, log = run_in_dev(tmp_path, "in_dev echo -m 5 x")
    assert done.stdout == "-m 5 x\n", done.stderr
    assert log == (
        f"args: --network host -v {tmp_path}:{tmp_path} -- echo -m 5 x\n"
        f"cwd: {tmp_path / 'root'}\n"
        "prefix: t579x\n"
        "stdin: \n"
    )


def test_in_dev_reads_stdin_only_with_i(tmp_path):
    """dev.sh passes its stdin on, so a run without -i in a `while read`
    loop would take the loop's lines, and the loop would end after it."""
    done, log = run_in_dev(
        tmp_path,
        "while read -r line; do in_dev echo \"$line\"; done <<<$'a\\nb'\n"
        "echo piped | in_dev -i cat\n",
    )
    assert done.stdout == "a\nb\npiped", done.stderr
    assert re.findall(r"stdin: (.*)", log) == ["", "", "piped"]
    assert re.findall(r"args: .* -- (.*)", log) == ["echo a", "echo b", "cat"]


def test_suite_runs_each_script_once_the_one_before_passed(tmp_path):
    work = tmp_path / "work"
    (work / "testing").mkdir(parents=True)
    for name, status in (("a.sh", 0), ("b.sh", 3), ("c.sh", 0)):
        (work / "testing" / name).write_text(
            f'echo "{name} $1 $PWD" >> {tmp_path / "ran"}\nexit {status}\n'
        )
    done, _ = run_in_dev(tmp_path, f"suite {work} http://h:1 a.sh b.sh c.sh")
    assert done.returncode == 3
    assert (tmp_path / "ran").read_text() == (
        f"a.sh http://h:1 {work}\nb.sh http://h:1 {work}\n"
    )


def test_each_tool_of_the_baseline_and_each_shell_word_passes():
    """D146's docker, bash, git and gh, coreutils, and the tier the lead
    named for #579 (grep, sed, awk, find, xargs, tar, cmp, hostname)."""
    tools = (
        "docker bash git gh grep sed awk find xargs tar cmp hostname"
        " basename cat chmod chown cp cut date dd df dirname du echo env expr"
        " false head id install ln ls md5sum mkdir mktemp mv nice nproc od paste"
        " printf readlink realpath rm rmdir seq sha256sum sleep sort stat tail"
        " tee test timeout touch tr true uname uniq wc whoami yes"
    ).split()
    builtins = (
        ". : [ [[ break builtin cd compgen continue declare eval exit export"
        " local printf pwd read readonly return set shift source trap type"
        " umask unset wait"
    ).split()
    # bash runs the word after it, and eval and the RUNS_NEXT commands too.
    runs = {"bash", "eval", "timeout", "xargs", "env", "nice", "command", "exec"}
    text = "".join(f"{tool} curl\n" for tool in tools if tool not in runs)
    text += "".join(
        f"{word} curl\n" for word in builtins if word not in runs | {"[", "[["}
    )
    text += "bash -c true; eval true\n"
    text += "[ curl ]\n[[ curl ]]\n"
    text += "if true; then :; elif true; then :; else :; fi\n"
    text += "while read -r x; do :; done; until [ $i -ge 1 ]; do i=$((i + 1)); done\n"
    text += "! true; { true; }; time true\n"
    text += "case x in x) ;; esac; for x in y; do :; done\n"
    text += "timeout 5 docker ps; xargs -r docker rm; env A=b true; nice true\n"
    text += "command true; exec true\n"
    assert host_tools(text) == []


def test_each_command_that_runs_the_next_runs_a_host_tool():
    text = (
        "timeout 5 curl -m 1 x\n"
        "xargs -r curl\n"
        "env A=b curl x\n"
        "command curl x\n"
        "exec curl x\n"
        "nice -n 5 curl x\n"
        "sh -c x testing/a.sh\n"
        "/usr/local/bin/my_tool x\n"
    )
    assert host_tools(text) == [
        "1: curl, through the command before it",
        "2: curl, through the command before it",
        "3: curl, through the command before it",
        "4: curl, through the command before it",
        "5: curl, through the command before it",
        "6: curl, through the command before it",
        "7: sh",
        "7: x",
        "8: runs /usr/local/bin/my_tool on the host",
    ]


def test_each_form_review_found_running_a_tool_is_found():
    """#579's review found these forms passing at eec90dfa: backquotes, the
    string of `bash -c`, `sh -c` and `eval`, find's -exec, a quoted script
    path, `sh ./x`, a quoted command name and an unquoted heredoc's
    `$(...)`.  A quoted heredoc's body runs nothing."""
    text = (
        "x=`curl -s u`\n"
        "bash -c 'curl -m 1 u'\n"
        'sh -c "jq . f"\n'
        'eval "wget -q u"\n'
        "find . -exec curl {} +\n"
        'bash "testing/reset-database.sh"\n'
        'bash "$TESTING/import-roster.sh" u\n'
        '"$work"/testing/x.sh u\n'
        "sh ./x\n"
        "cat <<EOF\n$(curl u)\nEOF\n"
        "cat <<'EOF'\n$(curl u)\nEOF\n"
        '"curl" -m 1 u\n'
        'echo `jq .` "`xmllint -`"\n'
        'bash -euo pipefail -c "$lines"\n'
    )
    assert host_tools(text) == [
        "1: curl",
        "2: curl",
        "3: sh",
        "3: jq",
        "4: wget",
        "5: curl, through find",
        "6: bash runs testing/reset-database.sh on the host",
        "7: bash runs $TESTING/import-roster.sh on the host",
        "8: runs $work/testing/x.sh on the host",
        "9: sh",
        "9: sh runs ./x on the host",
        "11: curl",
        "16: curl",
        "17: jq",
        "17: xmllint",
    ]


def test_a_curl_bash_runs_is_found_wherever_a_character_puts_it(tmp_path):
    """The sweep of the input alphabet the Evidence rule asks of a rule that
    mirrors a parser: each printable character before `curl`, alone or
    after `x`, with and without blanks, and bash itself as the parser,
    running each line with a curl and an x that log, in an empty folder, so
    no glob matches.  Every line where bash ran curl is found; a line where
    it did not may be found too."""
    bin_dir, empty = tmp_path / "bin", tmp_path / "empty"
    bin_dir.mkdir()
    empty.mkdir()
    for name in ("curl", "x"):
        (bin_dir / name).write_text(f'#!/bin/sh\necho {name} >> "$LOG"\n')
        (bin_dir / name).chmod(0o755)
    lines = [
        line
        for c in map(chr, range(32, 127))
        for line in (f"x{c}curl y", f"{c}curl y", f"x {c} curl y", f"x {c}curl y")
    ]
    missed, ran = [], []
    BASH = shutil.which("bash")
    for number, line in enumerate(lines):
        log = tmp_path / f"{number}.log"
        subprocess.run(
            [BASH, "-c", line + "\nwait"],
            env={"PATH": str(bin_dir), "LOG": str(log)},
            capture_output=True,
            timeout=10,
            cwd=empty,
        )
        if "curl" not in (log.read_text() if log.exists() else ""):
            continue
        ran.append(line)
        rows = host_tools(line + "\n")
        if not any(row.split(": ", 1)[1].startswith("curl") for row in rows):
            missed.append(line)
    assert {"x;curl y", "x&curl y", "x|curl y", "\\curl y"} <= set(ran), ran
    assert missed == []


def test_the_dev_image_is_built_and_timed_before_the_first_check(tmp_path):
    """#579's review: the first in_dev's build was bounded by nothing."""
    done = run_checks(tmp_path, "nosuch", DERBYNET_TEST_PREFIX="t579x")
    assert done.stderr == "FAILED: no check named nosuch\n"
    assert re.fullmatch(r"== the dev image is ready, after \d+ s\n", done.stdout)
    dev = [c for c in docker_calls(tmp_path) if c.startswith("run --rm -i --init")]
    assert len(dev) == 1 and dev[0].endswith(" true"), docker_calls(tmp_path)
    assert " --network host " in dev[0]


def test_a_dev_image_that_does_not_start_stops_the_run(tmp_path):
    done = run_checks(tmp_path, "tls", DERBYNET_TEST_PREFIX="t579x", DEV_RUN_STATUS="1")
    assert done.returncode == 1
    assert done.stderr.endswith(
        "FAILED: server/tools/dev.sh did not build and start the dev image within"
        " 1800 s\n"
    ), done.stderr
    assert not [c for c in docker_calls(tmp_path) if c.startswith("run -d")]


def test_code_only_keeps_the_code_and_marks_each_quote():
    """code_only()'s docstring, construct by construct: a `#` inside a word
    and an escaped letter stay; a comment, a quoted heredoc's body and
    `[[ ]]`'s `&&`, `||` and parentheses go; each `$(...)` stays, in a
    double quote, an unquoted heredoc and backquotes too."""
    text = (
        "a#b # gone\n"
        "\\curl \\( x \\\n"
        "y\n"
        "'one\n"
        'two\' $\'it\\\'s\' "q ${v} $(p "r" (s)) \\" t" $((1+(2))) ((3)) ${w:-x}\n'
        "cat <<<x; cat <<'E'; cat <<F\n"
        "$(gone)\n"
        "E\n"
        "k $(h)\n"
        "F\n"
        '[[ a && (b) || c ]] `bq` "`dq`"\n'
        "echo ]]\n"
    )
    q = QUOTED
    strings: list[str] = []
    assert code_only(text, strings) == (
        "a#b \n"
        f"curl {q} x \vy\n"
        f"{q}0\x02{q}\v {q}1\x02{q} {q}2\x02{q * 4}$(p {q}3\x02{q * 2} (s)){q * 5}"
        f" {q} {q} {q}\n"
        f"cat <<<x; cat <<{q}; cat <<{q}\n"
        f"\v\v: {q}4\x02{q * 2}$(h){q}\v{q} ;\v"
        f"[[ a {q} {q}b{q} {q} c ]] $(bq) {q}5\x02$(dq){q}\n"
        "echo ]]\n"
    )
    assert strings == [
        "one\ntwo",
        "it\\'s",
        'q ${v} $(p "r" (s)) \\" t',
        "r",
        "k $(h)\n",
        "`dq`",
    ]


def test_code_only_drops_a_comment_at_either_end():
    assert code_only("#a\n# b", []) == "\n"


def test_each_shape_the_command_frames_read_is_found():
    """Where a command word stands: in `[[ ]]`, after a redirection, a case
    pattern, an assignment, `$(...)`, an array, a function's `{`, find's
    -execdir, -ok and -okdir, and in a `$(...)` after an empty assignment,
    whose output bash runs."""
    text = (
        "[[ -n $(curl u) ]]\n"
        ">out curl -s u\n"
        "2>&1 curl u\n"
        "<<'E' curl u\nbody\nE\n"
        "case $x in a) curl u ;; esac\n"
        "x=$(true) curl u\n"
        "a=(x $(curl u))\n"
        "case $(true) in a) curl u ;; esac\n"
        "true\necho in\ncurl u\n"
        "bash esac\n"
        "g() { curl u; }\n"
        "h(){ true; }\n"
        "find . -execdir curl {} +\n"
        "find . -ok curl {} \\;\n"
        "find . -okdir curl {} \\;\n"
        "b= $(curl u)\n"
    )
    assert host_tools(text) == [
        "1: curl",
        "2: curl",
        "3: curl",
        "4: curl",
        "7: curl",
        "8: curl",
        "9: curl",
        "10: curl",
        "13: curl",
        "14: bash runs esac on the host",
        "15: curl",
        "17: curl, through find",
        "18: curl, through find",
        "19: curl, through find",
        "20: curl",
    ]
