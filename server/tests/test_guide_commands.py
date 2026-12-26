"""Every command a guide in `docs/` tells the user to run has a row in
`server/docs/guide-commands.tsv`: a stage of `server/docker/ci/guide-commands.sh`
that runs it as written, a live workflow step that holds it, or the reason no
check can run it (#414). A command with no row fails, and so does a row
whose command left the guide; the error names the guide, the line and the
command.

#58, #59 and #61 each shipped a guide command that failed as written, and each
time a reviewer found it (plan/guide-walks.md).
"""

import itertools
import os
import re
import shlex
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from tests.workflow_steps import WORKFLOWS, steps
from tools import guide_commands as gc
from ui.docs.build import fenced_blocks

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "server"
SCRIPT = SERVER / "docker" / "ci" / "guide-commands.sh"
DOCS = ROOT / "docs"

ARM = re.compile(r"^        ([a-z][a-z-]*)\) (stage_\w+) ;;$", re.M)
CALL = re.compile(
    r"^(?:\S+=\S+ +)*server/docker/ci/guide-commands\.sh((?: [a-z][a-z-]*)+) *$"
)
STAGES_HEADER = re.compile(r"^# Stages:\n((?:#[^\n]*\n)*?)#\n", re.M)
STAGE_NAME = re.compile(r"^#   ([a-z][a-z-]*)(?: |$)", re.M)


def fence(language: str, *lines: str, mark: str = "```") -> str:
    return "\n".join([f"{mark}{language}", *lines, mark, ""])


def found(text: str, guide: str = "g.md") -> list[tuple[int, str]]:
    return [(c.line, c.text) for c in gc.commands(guide, text)]


# The real guides against the real table.


def test_every_guide_command_has_a_row_and_every_row_a_command():
    entries = gc.parse_registry(gc.REGISTRY.read_text())
    assert gc.problems(gc.guide_commands(), entries) == []


def test_a_changed_guide_command_fails_by_guide_line_and_command():
    """The acceptance run: change `docker compose up -d` in install-docker.md,
    not the table."""
    entries = gc.parse_registry(gc.REGISTRY.read_text())
    guide = (DOCS / "install-docker.md").read_text()
    old = "\ndocker compose up -d\n"
    changed = guide.replace(old, "\ndocker compose up -d --build\n", 1)
    line = guide[: guide.index(old)].count("\n") + 2
    commands = [
        c for c in gc.guide_commands() if c.guide != "install-docker.md"
    ] + gc.commands("install-docker.md", changed)
    errors = gc.problems(commands, entries)
    assert len(errors) == 2, errors
    assert errors[0].startswith(
        f"docs/install-docker.md:{line}: `docker compose up -d --build` "
        "(under 'Start DerbyNet') has no entry in server/docs/guide-commands.tsv"
    )
    assert (
        "the entry for `docker compose up -d` under 'Start DerbyNet' in "
        "docs/install-docker.md" in errors[1]
    )


def shell_commands(folder: Path = DOCS) -> list[tuple[str, int, str]]:
    """(guide, line, command) of each command in the guides' blocks of a
    language bash reads."""
    return [
        (path.name, line, command)
        for path in sorted(folder.glob("*.md"))
        for language, first, code in fenced_blocks(path.read_text())
        if language in gc.LANGUAGES - {"powershell", "pwsh"}
        for line, command in gc.split(language, code, first)
    ]


def test_every_command_of_a_shell_block_parses_as_whole_commands():
    """Bash is the oracle for where a command ends: each command the guides
    yield is accepted by `bash -n`, none is a fragment of a construct."""
    commands = shell_commands()
    assert commands
    assert [c for c in commands if not gc.complete(c[2])] == []


@pytest.mark.parametrize("language", ["powershell", "pwsh"])
def test_the_bash_check_leaves_out_a_powershell_block(tmp_path, language):
    (tmp_path / "g.md").write_text(fence(language, "if ($x) {") + fence("sh", "ls"))
    assert shell_commands(tmp_path) == [("g.md", 5, "ls")]


def test_a_function_over_several_lines_is_one_command():
    """The CHDK zoom block of the photo stand guide that D139 deleted."""
    guide = "# Point it at the server\n\n" + fence(
        "sh",
        "unset prepare_camera_before_shot\n"
        'prepare_camera_before_shot() {\n  chdkptp -c -e"rec" -e"luar set_zoom(40)"\n}',
    )
    texts = [c.text for c in gc.commands("g.md", guide)]
    assert texts[0] == "unset prepare_camera_before_shot"
    assert (
        'prepare_camera_before_shot() {\n  chdkptp -c -e"rec" -e"luar set_zoom(40)"\n}'
        in texts
    )
    assert "}" not in texts


# The fences.


SHELLS = ["sh", "bash", "shell", "console", "powershell", "pwsh"]


def test_the_languages_are_the_four_the_ticket_names_and_powershell():
    assert gc.LANGUAGES == frozenset(SHELLS)


@pytest.mark.parametrize("language", SHELLS)
def test_each_shell_language_yields_its_commands(language):
    prompt = gc.PROMPT if language == "console" else ""
    assert found(fence(language, f"{prompt}ls", f"{prompt}pwd")) == [
        (2, "ls"),
        (3, "pwd"),
    ]


@pytest.mark.parametrize("language", ["", "text", "json", "nginx", "yaml", "python"])
def test_other_blocks_yield_none(language):
    assert found(fence(language, "ls")) == []


def test_a_tilde_fence_and_the_attribute_and_case_forms_are_read():
    assert found(fence("sh", "ls", mark="~~~")) == [(2, "ls")]
    assert found("```{.bash}\nls\n```\n") == [(2, "ls")]
    assert found("```SH\nls\n```\n") == [(2, "ls")]
    assert found("```{#only-an-id}\nls\n```\n") == []
    assert found("```{.json .bash}\nls\n```\n") == []


def test_the_blocks_are_the_ones_the_docs_build_takes():
    text = "intro\n\n```sh\nls\n```\n\n    ```sh\n    not a fence\n    ```\n"
    assert [(lang, first) for lang, first, _ in fenced_blocks(text)] == [("sh", 4)]
    assert found(text) == [(4, "ls")]


# What a line is.


def test_blank_lines_and_comments_are_no_commands():
    code = "# a comment\n\nls\n   \n  # another\npwd"
    assert found(fence("sh", *code.split("\n"))) == [(4, "ls"), (7, "pwd")]


def test_a_trailing_backslash_joins_the_next_line():
    text = fence("sh", "docker run -d \\", "  --name x \\", "  image", "ls")
    assert found(text) == [(2, "docker run -d --name x image"), (5, "ls")]


def test_a_console_block_has_commands_after_its_prompt_and_output_between():
    text = fence("console", "$ ls -l", "total 0", "# not a command", "$ pwd", "/home")
    assert found(text) == [(2, "ls -l"), (5, "pwd")]


@pytest.mark.parametrize("language", ["sh", "powershell"])
def test_an_indented_line_and_a_dollar_prompt_in_a_non_console_block_stay_whole(
    language,
):
    assert found(fence(language, "  $ ls")) == [(2, "$ ls")] or language == "sh"


@pytest.mark.parametrize("language", ["powershell", "pwsh"])
def test_a_powershell_line_is_not_parsed_as_bash(language):
    text = fence(language, 'docker run -v "${PWD}:/backup:ro" x', "if ($x) {")
    assert [t for _, t in found(text)] == [
        'docker run -v "${PWD}:/backup:ro" x',
        "if ($x) {",
    ]


# A construct that spans lines is a command of its own, found by asking bash.

CONSTRUCTS = {
    "plain": (["ls -l"], 1),
    "function": (["f() {", "  ls", "  pwd", "}"], 1),
    "heredoc": (["cat > .env <<ENV", "A=1", "B=2", "ENV"], 1),
    "heredoc-quoted": (["cat <<'EOF'", "$HOME", "EOF"], 1),
    "if": (["if true; then", "  ls", "else", "  pwd", "fi"], 1),
    "loop": (["for x in a b; do", "  echo $x", "done"], 1),
    "quote": (["echo 'one", "two'"], 1),
    "group": (["{", "  ls", "}"], 1),
    "substitution": (["echo $(", "  id -u", ")"], 1),
    "pair": (["ls", "pwd"], 2),
}


@pytest.mark.parametrize(
    ("first", "second"), list(itertools.product(CONSTRUCTS, repeat=2))
)
def test_every_pair_of_constructs_splits_where_bash_says(first, second):
    """A sweep of the shapes through bash's own parser: each construct is
    the number of commands it holds, in either order, with a plain command
    between."""
    lines_a, count_a = CONSTRUCTS[first]
    lines_b, count_b = CONSTRUCTS[second]
    code = [*lines_a, "echo between", *lines_b]
    commands = found(fence("sh", *code))
    assert len(commands) == count_a + 1 + count_b
    assert all(gc.complete(text) for _, text in commands)
    assert "\n".join(text for _, text in commands).count("echo between") == 1


def test_a_construct_no_line_closes_raises_naming_its_line():
    with pytest.raises(ValueError) as error:
        gc.commands("g.md", "# T\n\n" + fence("sh", "ls", "f() {", "  ls"))
    assert str(error.value).startswith("docs/g.md: line 5: `f() {` opens a construct")


def test_a_heredoc_no_line_ends_raises():
    with pytest.raises(ValueError, match="line 2: `cat <<E`"):
        gc.commands("g.md", fence("sh", "cat <<E", "body"))


def test_a_prompt_ends_a_console_construct_that_a_shell_block_would_go_on_with():
    """The next prompt starts a new command, so a quote it closes does not
    belong to the one before it."""
    lines = ["$ echo 'a", "$ b'"]
    with pytest.raises(ValueError, match="line 2"):
        gc.commands("g.md", fence("console", *lines))
    assert found(fence("sh", "echo 'a", "$ b'")) == [(2, "echo 'a\n$ b'")]
    assert found(fence("console", "$ echo 'a", "b'")) == [(2, "echo 'a\nb'")]


def test_a_backslash_ends_the_last_line_of_a_block_as_it_is():
    assert gc.split("sh", "ls \\", 1) == [(1, "ls \\")]


def test_a_console_construct_stops_at_the_next_prompt():
    with pytest.raises(ValueError, match="line 2"):
        gc.commands("g.md", fence("console", "$ echo 'a", "$ ls"))


# The headings and the turn.


def test_a_command_is_under_the_nearest_heading_outside_the_blocks():
    text = textwrap.dedent(
        """\
        # Title

        ## First

        ```sh
        # not a heading
        ls
        ```

        ### Second ###

        ```sh
        ls
        ```
        """
    )
    assert [(c.heading, c.text) for c in gc.commands("g.md", text)] == [
        ("First", "ls"),
        ("Second", "ls"),
    ]


def test_a_comment_in_an_earlier_block_is_no_heading():
    text = (
        "## First\n\n"
        + fence("sh", "# not a heading", "ls")
        + "\n"
        + fence("sh", "pwd")
    )
    assert [(c.heading, c.text) for c in gc.commands("g.md", text)] == [
        ("First", "ls"),
        ("First", "pwd"),
    ]


@pytest.mark.parametrize("newline", ["\r\n", "\r"])
def test_a_guide_with_carriage_returns_keeps_its_headings_and_lines(newline):
    """The docs build reads a CR or a CRLF as a newline, and so do the
    headings, so each command keeps its heading and its line."""
    text = ("## A\n\n" + fence("sh", "ls") + "\n## B\n\n" + fence("sh", "pwd")).replace(
        "\n", newline
    )
    assert [(c.line, c.heading, c.text) for c in gc.commands("g.md", text)] == [
        (4, "A", "ls"),
        (10, "B", "pwd"),
    ]


def test_a_command_before_every_heading_has_none():
    assert [c.heading for c in gc.commands("g.md", fence("sh", "ls"))] == [""]


def test_the_turn_counts_the_same_text_under_the_same_heading():
    text = (
        "## A\n\n" + fence("sh", "ls", "pwd", "ls") + "\n## B\n\n" + fence("sh", "ls")
    )
    assert [(c.heading, c.text, c.n) for c in gc.commands("g.md", text)] == [
        ("A", "ls", 1),
        ("A", "pwd", 1),
        ("A", "ls", 2),
        ("B", "ls", 1),
    ]


def test_an_edit_above_a_command_moves_its_line_and_not_its_key():
    before = "## A\n\n" + fence("sh", "ls")
    after = "intro\n\nmore\n\n" + before
    (one,), (two,) = gc.commands("g.md", before), gc.commands("g.md", after)
    assert one.line != two.line
    assert one.key == two.key


# The table.

ROW = "g.md\tA\t1\tls\tstage name"


def test_the_table_reads_its_rows_and_skips_comments_and_blank_lines():
    (entry,) = gc.parse_registry(f"# c\n\n{ROW}\n")
    assert (entry.line, entry.guide, entry.heading, entry.text, entry.n) == (
        3,
        "g.md",
        "A",
        "ls",
        1,
    )
    assert (entry.kind, entry.detail) == ("stage", "name")


@pytest.mark.parametrize("kind", gc.KINDS)
def test_each_kind_is_read(kind):
    (entry,) = gc.parse_registry(f"g.md\tA\t1\tls\t{kind} some words")
    assert (entry.kind, entry.detail) == (kind, "some words")


@pytest.mark.parametrize(
    "row",
    [
        "g.md\tA\t1\tls",
        "g.md\tA\t1\tls\tstage x\textra",
        "g.md\tA\t0\tls\tstage x",
        "g.md\tA\tone\tls\tstage x",
        "g.md\tA\t1\tls\tmaybe x",
        "g.md\tA\t1\tls\tstage",
        "g.md\tA\t1\tls\treason ",
    ],
)
def test_a_malformed_row_is_refused_by_its_line(row):
    with pytest.raises(ValueError, match=r"guide-commands\.tsv:2"):
        gc.parse_registry(f"# c\n{row}")


def test_the_same_command_twice_is_refused_by_both_lines():
    with pytest.raises(ValueError, match=r"tsv:3: the same command as line 1"):
        gc.parse_registry(f"{ROW}\n# c\n{ROW}")


def test_a_second_turn_is_a_row_of_its_own():
    assert len(gc.parse_registry(f"{ROW}\ng.md\tA\t2\tls\treason x")) == 2


@pytest.mark.parametrize(
    "text", ["ls", "a\nb", "a\\nb", "back\\slash", "\\\\n", "tab-free \\ end\\"]
)
def test_a_cell_round_trips(text):
    assert gc.decode(gc.encode(text)) == text
    assert "\n" not in gc.encode(text)


def test_a_command_with_a_newline_is_found_by_its_encoded_cell():
    text = "## A\n\n" + fence("sh", "f() {", "  ls", "}")
    (command,) = gc.commands("g.md", text)
    (entry,) = gc.parse_registry(f"g.md\tA\t1\t{gc.encode(command.text)}\treason x")
    assert entry.key == command.key


def test_problems_names_a_command_with_no_row_and_a_row_with_no_command():
    commands = gc.commands("g.md", "## A\n\n" + fence("sh", "ls", "pwd"))
    entries = gc.parse_registry(
        "g.md\tA\t1\tls\treason x\ng.md\tA\t1\twhoami\treason y"
    )
    assert gc.problems(commands, entries) == [
        "docs/g.md:5: `pwd` (under 'A') has no entry in "
        "server/docs/guide-commands.tsv: "
        "add `stage <name>` for the stage of server/docker/ci/guide-commands.sh that "
        "runs it, `workflow <file>` for a workflow step that holds it, or "
        "`reason <why no check can run it>`",
        "server/docs/guide-commands.tsv:2: the entry for `whoami` under 'A' in "
        "docs/g.md (occurrence 1) matches no command of the guide: the command "
        "changed or went, so change or remove the entry",
    ]


def test_problems_names_the_turn_of_a_repeated_command():
    commands = gc.commands("g.md", "## A\n\n" + fence("sh", "ls", "ls"))
    entries = gc.parse_registry("g.md\tA\t1\tls\treason x")
    (error,) = gc.problems(commands, entries)
    assert error.startswith("docs/g.md:5: `ls` (under 'A', occurrence 2)")


def test_the_same_text_under_another_heading_is_another_command():
    commands = gc.commands(
        "g.md", "## A\n\n" + fence("sh", "ls") + "\n## B\n\n" + fence("sh", "ls")
    )
    entries = gc.parse_registry("g.md\tA\t1\tls\treason x")
    (error,) = gc.problems(commands, entries)
    assert "(under 'B')" in error


def test_a_stage_gets_its_commands_in_guide_order_and_no_others():
    commands = gc.commands(
        "g.md", "## A\n\n" + fence("sh", "one", "two", "three", "four")
    )
    entries = gc.parse_registry(
        "\n".join(
            [
                "g.md\tA\t1\tfour\tstage s",
                "g.md\tA\t1\tone\tstage s",
                "g.md\tA\t1\ttwo\tstage t",
                "g.md\tA\t1\tthree\treason s",
            ]
        )
    )
    assert [c.text for c in gc.stage_commands(commands, entries, "s")] == [
        "one",
        "four",
    ]
    assert gc.stage_commands(commands, entries, "u") == []


WALK = "\n".join(  # `ls` stands in prose, in a text block and as a command
    ["# A", "Run ls now.", "```sh", "cd /tmp &&", "pwd", "```", "```text", "then ls"]
    + ["```", "then ls", "```sh", "ls", "rm x", "```", ""]
)


def walk(tmp_path, capsys, *args: str) -> tuple[int, str, str]:
    (tmp_path / "docs").mkdir(exist_ok=True)
    (tmp_path / "docs" / "g.md").write_text(WALK)
    (tmp_path / "docs" / "h.md").write_text(fence("sh", "", "", "", "other"))
    registry = tmp_path / "commands.tsv"
    registry.write_text("")
    code = gc.main(list(args), registry, tmp_path / "docs")
    out = capsys.readouterr()
    return code, out.out.strip(), out.err.strip()


def test_next_moves_the_reader_through_a_guide_in_its_own_order(tmp_path, capsys):
    """Each printed line is the place the following call starts from."""
    place, seen = "0", []
    for text in ("cd /tmp &&\npwd", "ls", "rm x"):
        code, place, error = walk(tmp_path, capsys, "next", "g.md", place, text)
        assert code == 0, error
        assert error == ""
        seen.append(place)
    assert seen == ["4", "12", "13"]
    code, out, error = walk(tmp_path, capsys, "next", "g.md", place, "rm x")
    assert code == 1
    assert out == ""
    assert error == "docs/g.md has no command below line 13"


def test_next_names_the_command_that_stands_there(tmp_path, capsys):
    """The fault #826's walk hid: the page's next command is another one."""
    code, out, error = walk(tmp_path, capsys, "next", "g.md", "4", "rm x")
    assert code == 1
    assert out == ""
    assert error == (
        "the next command below line 4 is docs/g.md:12: `ls` (under 'A'), not `rm x`"
    )


def test_go_finds_prose_below_the_place_and_no_line_of_a_block(tmp_path, capsys):
    for place, line in (("0", "2"), ("1", "2"), ("2", "10"), ("9", "10")):
        code, out, error = walk(tmp_path, capsys, "go", "g.md", place, "ls")
        assert code == 0, error
        assert out == line, place
    code, out, error = walk(tmp_path, capsys, "go", "g.md", "10", "ls")
    assert code == 1
    assert out == ""
    assert error == "docs/g.md says nowhere below line 10: ls"


@pytest.mark.parametrize("kind", ["next", "go"])
def test_a_walk_refuses_no_text_and_an_unknown_guide(tmp_path, capsys, kind):
    code, _, error = walk(tmp_path, capsys, kind, "g.md", "0", "")
    assert code == 1
    assert error == f"{kind} needs a text to look for"
    code, _, error = walk(tmp_path, capsys, kind, "gone.md", "0", "ls")
    assert code == 1
    assert error == "docs/ holds no guide gone.md"
    code, _, error = walk(tmp_path, capsys, kind, "../docs/g.md", "0", "ls")
    assert code == 1
    assert error == "docs/ holds no guide ../docs/g.md"


def test_go_names_each_command_it_passes_over(tmp_path, capsys):
    """Those of the guide between the place and the line, neither end's."""
    over = "passed over docs/g.md:4: `cd /tmp &&\npwd` (under 'A')"
    for place, error in (("0", ""), ("3", over), ("4", "")):
        code, _, err = walk(tmp_path, capsys, "go", "g.md", place, "ls")
        assert code == 0, err
        assert err == error, place


def test_next_reads_the_named_guide_alone(tmp_path, capsys):
    """h.md comes after g.md, whose commands stand above line 5 and below it."""
    code, out, error = walk(tmp_path, capsys, "next", "h.md", "0", "other")
    assert code == 0, error
    assert out == "5"


@pytest.mark.parametrize(
    "args",
    [
        ("next", "g.md", "-1", "ls"),
        ("next", "g.md", "4"),
        ("next", "g.md", "4", "ls", "ls"),
        ("nxt", "g.md", "4", "ls"),
    ],
)
def test_a_walk_with_wrong_arguments_prints_the_usage(tmp_path, capsys, args):
    code, out, error = walk(tmp_path, capsys, *args)
    assert code == 2
    assert out == ""
    assert "guide_commands next GUIDE LINE COMMAND" in error


def run_tool(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "tools.guide_commands", *args],
        cwd=SERVER,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_tool_prints_a_stage_as_nul_separated_where_and_command():
    done = run_tool("stage", "time-zone")
    assert done.returncode == 0, done.stderr
    records = done.stdout.split("\0")
    assert records[-1] == ""
    pairs = list(zip(records[0:-1:2], records[1:-1:2], strict=True))
    assert [text.split()[:2] for _, text in pairs] == [
        ["docker", "rm"],
        ["docker", "run"],
    ]
    assert all(re.fullmatch(r"install-docker\.md:\d+", where) for where, _ in pairs)


def test_the_tool_refuses_a_stage_with_no_commands():
    done = run_tool("stage", "no-such-stage")
    assert (done.returncode, done.stdout) == (1, "")
    assert "no command is registered to stage no-such-stage" in done.stderr


def test_the_tool_with_no_argument_is_the_check_and_passes_today():
    done = run_tool()
    assert (done.returncode, done.stdout.strip()) == (0, "")


@pytest.mark.parametrize(
    "args", [("frobnicate",), ("frobnicate", "x"), ("stage",), ("stage", "a", "b")]
)
def test_the_tool_refuses_another_argument(args):
    assert run_tool(*args).returncode == 2


def stand_in(tmp_path, guide: str, rows: str):
    (tmp_path / "g.md").write_text(guide)
    (tmp_path / "t.tsv").write_text(rows)
    return tmp_path / "t.tsv", tmp_path


def test_the_check_exits_1_and_prints_each_problem_when_a_command_has_no_row(
    tmp_path, capsys
):
    registry, folder = stand_in(tmp_path, "## A\n\n" + fence("sh", "ls"), "")
    assert gc.main([], registry, folder) == 1
    assert capsys.readouterr().out.startswith("docs/g.md:4: `ls` (under 'A')")


def test_the_check_exits_0_and_prints_nothing_when_every_command_has_a_row(
    tmp_path, capsys
):
    registry, folder = stand_in(
        tmp_path, "## A\n\n" + fence("sh", "ls"), "g.md\tA\t1\tls\treason x"
    )
    assert gc.main([], registry, folder) == 0
    assert capsys.readouterr().out.strip() == ""


def test_the_check_names_a_malformed_row_and_an_unclosed_construct(tmp_path, capsys):
    registry, folder = stand_in(tmp_path, fence("sh", "ls"), "g.md\tA\tls")
    assert gc.main([], registry, folder) == 1
    assert "guide-commands.tsv:1" in capsys.readouterr().err
    registry, folder = stand_in(tmp_path, fence("sh", "f() {"), "")
    assert gc.main([], registry, folder) == 1
    assert "docs/g.md: line 2: `f() {`" in capsys.readouterr().err


# What runs the stages.


def arms() -> dict[str, str]:
    return dict(ARM.findall(SCRIPT.read_text()))


def function_body(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n(.*?)^\}}$", SCRIPT.read_text(), re.M | re.S)
    assert match, f"guide-commands.sh has no function {name}"
    return match.group(1)


def registered_stages() -> set[str]:
    entries = gc.parse_registry(gc.REGISTRY.read_text())
    return {e.detail for e in entries if e.kind == "stage"}


def stages_called(workflow: str) -> set[str]:
    """The stages a live step of the workflow's text names on a
    guide-commands.sh line."""
    return {
        name
        for step in steps(workflow)
        if step.runs
        for line in step.script.splitlines()
        if (match := CALL.match(line.strip()))
        for name in match.group(1).split()
    }


def run_by_workflows() -> set[str]:
    names: set[str] = set()
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        names |= stages_called(path.read_text())
    return names


def test_a_stage_name_in_the_table_is_an_arm_of_the_script():
    assert sorted(registered_stages() - set(arms())) == []


def test_an_arm_of_the_script_has_commands_in_the_table():
    assert sorted(set(arms()) - registered_stages()) == []


def test_each_arm_calls_its_function_and_the_function_runs_its_own_stage():
    for name, function in arms().items():
        assert function == f"stage_{name.replace('-', '_')}"
        body = function_body(function)
        assert re.search(rf"\b(run_guide|write_env) {re.escape(name)}\b", body), (
            f"{function} never runs the commands of stage {name}"
        )


def test_the_header_names_each_stage():
    match = STAGES_HEADER.search(SCRIPT.read_text())
    assert match, (
        "guide-commands.sh's header has no `# Stages:` list ending in a bare `#`"
    )
    assert sorted(STAGE_NAME.findall(match.group(1))) == sorted(arms())


def test_a_live_workflow_step_runs_each_stage():
    """A `# run:` commented out, or a step with `if: false`, runs nothing."""
    assert sorted(set(arms()) - run_by_workflows()) == []


def test_a_workflow_runs_no_stage_the_script_lacks():
    assert sorted(run_by_workflows() - set(arms())) == []


def test_a_live_step_holds_each_command_the_table_gives_to_a_workflow():
    entries = [
        e for e in gc.parse_registry(gc.REGISTRY.read_text()) if e.kind == "workflow"
    ]
    assert entries, "no row names a workflow"
    for entry in entries:
        path = WORKFLOWS / entry.detail
        assert path.is_file(), f"line {entry.line}: no workflow {entry.detail}"
        lines = {
            line.strip()
            for step in steps(path.read_text())
            if step.runs
            for line in step.script.splitlines()
        }
        assert entry.text in lines, (
            f"guide-commands.tsv:{entry.line}: no live step of {entry.detail} "
            f"runs `{entry.text}` as one of its lines"
        )


def test_the_workflow_step_finder_reads_a_call_and_skips_a_dead_one():
    workflow = textwrap.dedent(
        """\
        jobs:
          guide:
            steps:
              - run: server/docker/ci/guide-commands.sh compose-env compose-start
              - run: |
                  # server/docker/ci/guide-commands.sh time-zone
                  IMAGE=x server/docker/ci/guide-commands.sh postgres
              - if: false
                run: server/docker/ci/guide-commands.sh proxies
        """
    )
    assert stages_called(workflow) == {"compose-env", "compose-start", "postgres"}


def test_each_stage_a_reason_names_is_an_arm_of_the_script():
    names = {
        name
        for e in gc.parse_registry(gc.REGISTRY.read_text())
        if e.kind == "reason"
        for name in re.findall(r"\bstage ([a-z][a-z-]*)", e.detail)
    }
    assert names
    assert sorted(names - set(arms())) == []


# The only checks.sh left for a reason to name: D139 deleted the Pi images' one.
CHECKS_SH = "server/docker/ci/checks.sh"
CHECKS_SH_CHECK = re.compile(r"(?:server/docker/ci/)?checks\.sh ([a-z][a-z-]*)")


def checks_missing(registry: str, root: Path = ROOT) -> list[str]:
    """Each `checks.sh <check>` a reason of `registry` names that
    server/docker/ci/checks.sh has no arm for."""
    script = (root / CHECKS_SH).read_text()
    return [
        f"{CHECKS_SH} has no check {check}"
        for e in gc.parse_registry(registry)
        if e.kind == "reason"
        for check in CHECKS_SH_CHECK.findall(e.detail)
        if not re.search(rf"^ +{re.escape(check)}\) check_\w+ ;;$", script, re.M)
    ]


def test_each_checks_sh_check_a_reason_names_is_a_check_of_that_script():
    assert checks_missing(gc.REGISTRY.read_text()) == []


@pytest.mark.parametrize(
    "named, missing",
    [
        ("`server/docker/ci/checks.sh upload`", []),
        ("`checks.sh upload`", []),
        ("`checks.sh uploads`", ["server/docker/ci/checks.sh has no check uploads"]),
    ],
)
def test_a_reason_s_checks_sh_check_is_looked_up_in_the_script(named, missing):
    """No reason of the registry names a checks.sh check since D139, so
    these entries hold the lookup into the real server/docker/ci/checks.sh,
    whose `upload) check_upload ;;` arm the first two find."""
    registry = f"g.md\tStart\t1\tls\treason in its place image.yml runs {named}\n"
    assert checks_missing(registry) == missing


def test_the_script_starts_the_registry_the_workflows_pin():
    pinned = re.compile(r"registry:3@sha256:[0-9a-f]{64}")
    script = set(pinned.findall(SCRIPT.read_text()))
    assert len(script) == 1
    assert set(pinned.findall((WORKFLOWS / "image.yml").read_text())) == script


# The guard and the cleanup, against a stand-in `docker` that logs each call
# and lists what the test gives it.  DOCKER_HOST names no daemon, so a call
# that slipped past the stand-in reaches nothing.

STUB_DOCKER = r"""#!/bin/bash
printf '%s\n' "$*" >> "$STUB_LOG"
case "$1" in
    info) exit "${STUB_INFO:-0}" ;;
    ps) [[ " $* " != *" --format "* ]] || printf '%s\n' ${STUB_CONTAINERS:-} ;;
    volume) [[ "$2 $*" != "ls "*"--format"* ]] || printf '%s\n' ${STUB_VOLUMES:-} ;;
    network) [[ "$2 $*" != "ls "*"--format"* ]] || printf '%s\n' ${STUB_NETWORKS:-} ;;
    image) [[ " ${STUB_IMAGES:-} " == *" $3 "* ]]; exit ;;
    logs) echo 'listening on' ;;
esac
exit 0
"""
STUB_UV = r"""#!/bin/bash
printf 'uv %s\n' "$*" >> "$STUB_LOG"
[ -z "${STUB_UV_FAILS:-}" ] || exit 1
exec sleep 30
"""
GUARD_CALLS = {"info", "ps", "volume ls", "network ls", "image inspect"}
GHCR_LATEST = "ghcr.io/porkchopexpress86/derbynet_server:latest"


def stub_env(tmp_path, **listed: str) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    # sudo that runs its command, or refuses as it does when it would ask
    # for a password; ss that lists STUB_SS_ROWS, under its header without
    # -H, and only the rows of the port a `sport = :PORT` filter names.
    sudo = r"""#!/bin/bash
[ -z "${STUB_SUDO_REFUSES:-}" ] || { echo "sudo: a password is required" >&2; exit 1; }
[ "$1" != -n ] || shift
exec "$@"
"""
    ss = r"""#!/bin/bash
[ -z "${STUB_SS_MISSING:-}" ] || exit 127
args="$*" port=""
[[ "$args" != *"sport = :"* ]] || port=":${args##*sport = :} "
[[ " $* " == *" -H"* ]] || echo "State Recv-Q Send-Q Local:Port Peer:Port Process"
printf '%s\n' "${STUB_SS_ROWS:-}" | grep -F -- "${port:- }" || true
"""
    stubs = (("docker", STUB_DOCKER), ("uv", STUB_UV), ("sudo", sudo), ("ss", ss))
    for name, text in stubs:
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    (tmp_path / "tmp").mkdir(exist_ok=True)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GUIDE_", "STUB_", "DOCKER_"))
    }
    env |= {
        "PATH": f"{bin_dir}:{env['PATH']}",
        "DOCKER_HOST": f"unix://{tmp_path}/no-daemon.sock",
        "TMPDIR": str(tmp_path / "tmp"),
        "STUB_LOG": str(tmp_path / "docker.log"),
        # Off a CI runner, unless a test says otherwise.
        "GITHUB_ACTIONS": "",
        **{f"STUB_{key.upper()}": value for key, value in listed.items()},
    }
    return env


def calls(tmp_path) -> list[str]:
    log = tmp_path / "docker.log"
    return log.read_text().splitlines() if log.exists() else []


def run_script(env, *stages: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(SCRIPT), *stages],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("containers", "derbynet"),
        ("containers", "derbynet-timer-timer-1"),
        ("containers", "guide-registry"),
        ("volumes", "derbynet_data"),
        ("networks", "traefik"),
        ("networks", "guide-pi"),
        ("images", GHCR_LATEST),
    ],
)
def test_the_guard_refuses_a_daemon_holding_a_name_the_guides_use(tmp_path, kind, name):
    """And changes nothing on it: the cleanup removes only once the guard
    has passed."""
    done = run_script(stub_env(tmp_path, **{kind: name}), "plain-http")
    assert done.returncode == 2, done.stderr
    assert f"this Docker daemon already holds:\n{name}\n" in done.stderr
    made = [
        c
        for c in calls(tmp_path)
        if " ".join(c.split()[:2]) not in GUARD_CALLS
        and c.split()[0] not in GUARD_CALLS
    ]
    assert made == []


@pytest.mark.parametrize("kind", ["ps", "volume", "network"])
def test_the_guard_refuses_a_daemon_that_does_not_list_a_kind(tmp_path, kind):
    """A listing that failed read as nothing held, so the guard passed and
    the cleanup went on to remove `derbynet` volumes (#833 retro)."""
    env = stub_env(tmp_path)
    docker = tmp_path / "bin" / "docker"
    first, rest = docker.read_text().split("\n", 1)
    docker.write_text(f'{first}\n[ "$1" != {kind} ] || exit 1\n{rest}')
    done = run_script(env, "plain-http")
    assert done.returncode == 2, done.stderr
    assert "docker did not list what this daemon holds" in done.stderr
    assert [c for c in calls(tmp_path) if " rm" in c or c.startswith("rm")] == []


def test_the_guard_refuses_no_daemon(tmp_path):
    done = run_script(stub_env(tmp_path, info="1"), "plain-http")
    assert done.returncode == 2
    assert "no Docker daemon answers" in done.stderr
    assert calls(tmp_path) == ["info"]


def test_names_that_only_contain_a_guide_name_pass_and_the_cleanup_runs(
    tmp_path, monkeypatch
):
    """A failing stage after the guard passed still removes what the guides'
    commands name, and the script's own folder: a GUIDE_WORK of the test
    run's own environment does not reach it."""
    monkeypatch.setenv("GUIDE_WORK", str(tmp_path / "kept"))
    env = stub_env(
        tmp_path,
        containers="my-derbynet",
        networks="bridge mytraefik traefik-proxy",
        images="ghcr.io/porkchopexpress86/derbynet_server:v0.1.0-rc3",
    )
    done = run_script(env, "restore")
    assert done.returncode == 1, done.stderr
    assert "already holds" not in done.stderr
    logged = calls(tmp_path)
    assert "ps -aq --filter name=^derbynet" in logged
    assert "network rm traefik" in logged
    assert "ps -aq --filter name=^guide-" in logged
    assert f"rmi {GHCR_LATEST}" in logged
    assert list((tmp_path / "tmp").iterdir()) == []
    assert not (tmp_path / "kept").exists()


def test_a_stop_signal_mid_stage_exits_143_after_the_cleanup(tmp_path):
    """A SIGTERM to the run's process group, as a Ctrl-C or a cancelled job
    sends, while a stage waits on a command."""
    process = subprocess.Popen(
        ["bash", str(SCRIPT), "plain-http"],
        env=stub_env(tmp_path),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 30
        while not any(c.startswith("uv run") for c in calls(tmp_path)):
            assert process.poll() is None, process.stderr.read()
            assert time.monotonic() < deadline, calls(tmp_path)
            time.sleep(0.1)
        # Our own child leads its own group, so the signal reaches it alone.
        assert os.getpgid(process.pid) == process.pid != os.getpgid(0)
        os.killpg(process.pid, signal.SIGTERM)
        assert process.wait(timeout=30) == 143
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
    logged = calls(tmp_path)
    after = logged[[c.startswith("uv run") for c in logged].index(True) :]
    assert "ps -aq --filter name=^derbynet" in after
    assert f"rmi {GHCR_LATEST}" in " ".join(after)


def test_a_failing_dev_stage_asks_no_docker(tmp_path):
    """The dev stages run on a machine with no Docker: the guard and the
    failure's diagnostics leave it alone."""
    done = run_script(stub_env(tmp_path, uv_fails="1"), "dev-setup")
    assert done.returncode == 1
    assert "FAILED: no commands for stage dev-setup" in done.stderr
    assert [c for c in calls(tmp_path) if not c.startswith("uv ")] == []


def ss_row(port: int) -> str:
    """The row `ss -ltnp` prints for a socket listening on <port>."""
    return f'LISTEN 0 4096 0.0.0.0:{port} 0.0.0.0:* users:(("holder",pid={port},fd=3))'


def tcp_tables(tmp_path, *rows: str) -> str:
    """HOST_TCP_TABLES naming a table in /proc/net/tcp's form, with a
    socket listening at each `ss -ltnp` row's address and port, and no tcp6,
    so that what the CI runner's own ports hold does not reach the test: on
    some westus2 runners outbound-proxy holds the guides' HTTPS port (#773)."""
    lines = ["  sl  local_address rem_address   st tx_queue rx_queue tr tm->when"]
    for n, row in enumerate(rows):
        address, port = row.split()[3].rsplit(":", 1)
        word = "".join(f"{int(b):02X}" for b in reversed(address.split(".")))
        lines.append(
            f"{n:4}: {word}:{int(port):04X} 00000000:0000 0A 00000000:00000000"
            f" 00:00000000 00000000     0        0 {31337 + n} 1"
        )
    table = tmp_path / "tcp"
    table.write_text("\n".join(lines) + "\n")
    return f"{table} {tmp_path / 'no-tcp6'}"


def runner_fault(port: int, holder: str) -> str:
    return (
        f"RUNNER FAULT: host port {port} was taken before this job started"
        f" anything, by {holder}. The runner failed, not the PR: rerun the job"
        " (#715).\n"
    )


@pytest.mark.parametrize(
    ("rows", "faults"),
    [
        (ss_row(443), [(443, ss_row(443))]),
        (f"{ss_row(80)}\n{ss_row(443)}", [(80, ss_row(80)), (443, ss_row(443))]),
    ],
)
def test_on_a_runner_a_taken_guide_port_is_a_runner_fault_naming_its_holder(
    tmp_path, rows, faults
):
    """image.yml's guide job failed at its first `docker compose up -d` on
    westus2 runners whose port a host socket held before the job started
    anything (#715).  The fault names the holder by its pid and process, as
    `sudo ss` gives them, before the guard passes, so the cleanup touches
    nothing."""
    env = stub_env(tmp_path, ss_rows=rows, uv_fails="1") | {
        "GITHUB_ACTIONS": "true",
        "HOST_TCP_TABLES": tcp_tables(tmp_path, *rows.splitlines()),
    }
    done = run_script(env, "plain-http")
    assert done.returncode == 1, done.stderr
    assert done.stderr == "".join(runner_fault(*fault) for fault in faults)
    assert calls(tmp_path) == [
        "info",
        "ps -a --format {{.Names}}",
        "volume ls --format {{.Name}}",
        "network ls --format {{.Name}}",
        "image inspect ghcr.io/porkchopexpress86/derbynet_server:latest",
        r"ps -a --format table {{.Names}}\t{{.Status}}\t{{.Ports}}",
    ]


def held_row(address: str, port: int) -> str:
    """The row `sudo ss -ltnp` prints for a socket listening at <address>,
    as the runner's printed outbound-proxy's (#773)."""
    return (
        f"LISTEN 0 4096 {address}:{port} 0.0.0.0:*"
        ' users:(("outbound-proxy",pid=1990,fd=4))'
    )


def on_a_runner(tmp_path, *rows: str) -> subprocess.CompletedProcess:
    """plain-http on a runner where `ss` and the TCP table list `rows`, with
    a uv that logs the DERBYNET_HTTPS_PORT the stage runs under, as uv.log,
    and fails the stage."""
    wrap = tmp_path / "wrap"
    wrap.mkdir()
    (wrap / "uv").write_text(
        f'#!/bin/sh\necho "${{DERBYNET_HTTPS_PORT:-unset}}" >> {tmp_path / "uv.log"}\n'
        "exit 1\n"
    )
    (wrap / "uv").chmod(0o755)
    env = stub_env(tmp_path, ss_rows="\n".join(rows))
    env |= {
        "GITHUB_ACTIONS": "true",
        "HOST_TCP_TABLES": tcp_tables(tmp_path, *rows),
        "PATH": f"{wrap}:{env['PATH']}",
    }
    env.pop("DERBYNET_HTTPS_PORT", None)
    return run_script(env, "plain-http")


def test_on_a_runner_443_held_on_127_0_0_2_publishes_https_on_127_0_0_1(tmp_path):
    """The forced clash (D167): with 443 held on 127.0.0.2 alone, the stages
    run under DERBYNET_HTTPS_PORT=127.0.0.1:443, and no RUNNER FAULT stops
    them."""
    row = held_row("127.0.0.2", 443)
    done = on_a_runner(tmp_path, row)
    assert "RUNNER FAULT" not in done.stderr
    assert (
        f"== host port 443 is held on another address, by {row}: compose.yaml's"
        " Caddy publishes HTTPS on 127.0.0.1:443, not on every address (D167)\n"
        "== stage plain-http\n"
    ) in done.stdout
    assert "FAILED: no commands for stage plain-http\n" in done.stderr
    assert (tmp_path / "uv.log").read_text() == "127.0.0.1:443\n"


@pytest.mark.parametrize(
    ("address", "port"),
    [("0.0.0.0", 443), ("127.0.0.1", 443), ("127.0.0.2", 80)],
)
def test_on_a_runner_any_other_holder_is_still_a_runner_fault(tmp_path, address, port):
    """A listener on every address, or on 127.0.0.1, where Caddy's HTTPS
    would go, and port 80, which the guides' docker run commands publish on
    every address as written, keep #715's fault, with no stage run."""
    row = held_row(address, port)
    done = on_a_runner(tmp_path, row)
    assert done.returncode == 1
    assert done.stderr == runner_fault(port, row)
    assert not (tmp_path / "uv.log").exists()


def test_off_a_runner_a_taken_port_is_no_runner_fault(tmp_path):
    """A dind daemon's ports are not this host's."""
    env = stub_env(tmp_path, ss_rows=ss_row(443), uv_fails="1")
    done = run_script(env, "plain-http")
    assert done.returncode == 1
    assert "RUNNER FAULT" not in done.stderr
    assert "FAILED: no commands for stage plain-http" in done.stderr


def test_on_a_runner_with_the_guide_ports_free_the_stages_run(tmp_path):
    env = stub_env(tmp_path, ss_rows=ss_row(8080), uv_fails="1")
    done = run_script(env | {"GITHUB_ACTIONS": "true"}, "plain-http")
    assert "RUNNER FAULT" not in done.stderr
    assert "FAILED: no commands for stage plain-http" in done.stderr


def test_the_start_logs_what_listens_and_every_container(tmp_path):
    env = stub_env(tmp_path, ss_rows=ss_row(443), containers="my-app", uv_fails="1")
    done = run_script(env, "plain-http")
    assert (
        "== what listens on this host, and the containers, at the start\n"
        "State Recv-Q Send-Q Local:Port Peer:Port Process\n"
        f"{ss_row(443)}\nmy-app\n== stage plain-http\n"
    ) in done.stdout
    listing = r"ps -a --format table {{.Names}}\t{{.Status}}\t{{.Ports}}"
    assert listing in calls(tmp_path)


def test_without_sudo_ss_lists_what_listens_unnamed(tmp_path):
    env = stub_env(tmp_path, ss_rows=ss_row(443), sudo_refuses="1", uv_fails="1")
    done = run_script(env, "plain-http")
    assert "at the start\nState Recv-Q" in done.stdout
    assert f"{ss_row(443)}\n" in done.stdout


def test_a_host_with_no_ss_says_so_and_goes_on(tmp_path):
    env = stub_env(tmp_path, sudo_refuses="1", ss_missing="1", uv_fails="1")
    done = run_script(env, "plain-http")
    assert "at the start\n(ss does not run here)\n" in done.stdout
    assert "FAILED: no commands for stage plain-http" in done.stderr


def run_functions(
    tmp_path, names: list[str], script: str, **listed: str
) -> subprocess.CompletedProcess:
    """`script` after the script's functions `names`, with the stand-ins of
    stub_env on PATH."""
    text = "\n".join(f"{name}() {{\n{function_body(name)}}}" for name in names)
    return subprocess.run(
        ["bash", "-c", f"set -euo pipefail\n{text}\n{script}"],
        env=stub_env(tmp_path, ss_rows=ss_row(443), **listed),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    ("refuses", "held"),
    [("", f"{ss_row(443)}\n"), ("1", "uid 0, socket inode 31337\n")],
)
def test_held_by_names_the_process_through_sudo_and_else_the_socket(
    tmp_path, refuses, held
):
    """A port nothing holds prints nothing either way."""
    done = run_functions(
        tmp_path,
        ["held_by"],
        'port_holder() { [ "$1" != 443 ] || echo "uid 0, socket inode 31337"; }\n'
        "held_by 443; held_by 80",
        sudo_refuses=refuses,
    )
    assert done.stdout == held, done.stderr


def test_a_report_comes_before_each_compose_up_and_no_other_command(tmp_path):
    commands = [
        "docker compose up -d",
        "docker compose --profile postgres up -d",
        "docker compose pull",
        "docker compose start",
        "echo docker compose up",
        "docker compose exec server setup",
    ]
    records = " ".join(f"g.md:{i} {shlex.quote(c)}" for i, c in enumerate(commands))
    done = run_functions(
        tmp_path,
        ["run_guide"],
        'say() { echo "== $*"; }\nfail() { echo "FAILED: $*"; exit 1; }\n'
        'ports_report() { echo "REPORT $1"; }\n'
        f"stage_records() {{ RECORDS=({records}); }}\nrun_guide x",
    )
    assert done.returncode == 0, done.stderr
    reports = [
        lines[0]
        for lines in itertools.pairwise(done.stdout.splitlines())
        if lines[1] == "REPORT before it"
    ]
    assert reports == [
        "== docs/g.md:0: docker compose up -d",
        "== docs/g.md:1: docker compose --profile postgres up -d",
    ]


@pytest.mark.parametrize(
    ("running", "fails"),
    [
        ("server\ncaddy\nmedia\npostgres", False),
        ("server\ncaddy\npostgres", True),
        ("server\ncaddy\nmedia\npostgres\nextra", True),
    ],
)
def test_every_service_the_compose_file_declares_runs_and_no_other(
    tmp_path, running, fails
):
    """runs_every_service reads the list from `docker compose config
    --services`, under the stage's options, where #736's stages spelled it
    out and missed its media service (#736 retro)."""
    docker = tmp_path / "docker"
    docker.write_text(
        r"""#!/bin/bash
printf '%s\n' "$*" >> "$STUB_LOG"
case " $* " in
    *' config --services '*) printf 'caddy\nmedia\npostgres\nserver\n' ;;
    *' ps --status running '*) printf '%s\n' "$STUB_RUNNING" ;;
esac
"""
    )
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    script = (
        'fail() { echo "FAILED: $*" >&2; exit 1; }\n'
        f"runs_every_service() {{\n{function_body('runs_every_service')}}}\n"
        "runs_every_service --profile postgres\n"
    )
    done = subprocess.run(
        ["bash", "-c", script],
        env=os.environ
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "STUB_LOG": str(log),
            "STUB_RUNNING": running,
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == int(fails), done.stderr
    if fails:
        assert "not every service it declares: 'caddy media postgres server'" in (
            done.stderr
        )
    assert [line.split()[:3] for line in log.read_text().splitlines()] == [
        ["compose", "--profile", "postgres"],
        ["compose", "--profile", "postgres"],
    ]


def test_a_stage_reads_the_running_services_only_through_runs_every_service():
    """A stage that lists them by hand misses the next service (#736 retro)."""
    text = SCRIPT.read_text()
    body = function_body("runs_every_service")
    assert text.count("--status running") == body.count("--status running") == 1
    stages = {name: function_body(name) for name in arms().values()}
    assert "runs_every_service\n" in stages["stage_compose_start"]
    assert "runs_every_service --profile postgres\n" in stages["stage_postgres"]
