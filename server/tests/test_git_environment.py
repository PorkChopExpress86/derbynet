"""A shell script that makes a repository of its own drops git's variables first.

Git sets GIT_DIR for a hook, an alias, `rebase --exec` and `bisect run` in a
linked worktree, and a git command under it acts on that repository, whatever
its folder or `-C` names. #822's script cloned the tree, and its `git rm` and
`git commit` then deleted website/ and docs/ on the caller's branch, which
review found (the joint retro of #815 to #850). The script starts with

    unset $(git rev-parse --local-env-vars)

which .githooks/pre-push does too, at the top level: one in a subshell or a
function is indented or follows a bracket here, and counts for nothing. Not
seen: a git that a variable or a function of the script names, one inside a
string or behind another wrapper than `env` and `sudo`, and a script that
writes to a repository or a linked worktree it did not make by `clone` or
`init`. A line of a heredoc is read as one the script runs.
"""

import re

import pytest

from tests.file_kinds import ROOT, shell_files
from tests.test_pipefail_pipes import logical_lines

# `git clone` and `git init` where a command starts, behind `env`, `sudo` and
# assignments, with git's own options and the values those take.
WORD = r"""(?:"[^"]*"|'[^']*'|[^\s"';&|()])+"""
VALUED = "(?:-[cC]|--git-dir|--work-tree|--namespace)"
MAKES = re.compile(
    r"(?:^|[;&|({!]|\b(?:if|elif|while|until|then|do|else))\s*"
    rf"(?:(?:env|sudo(?:\s+-\w+)*|\w+={WORD})\s+)*"
    rf"git\s+(?:{VALUED}\s+{WORD}\s+|(?!{VALUED}\s)-{WORD}\s+)*"
    r"(?:clone|init)\b"
)
# A Raspberry Pi's installer, from upstream, which no hook runs.
EXEMPT = {"extras/RaspiWiFi/install.sh"}
DROPS = re.compile(r"^unset \$\(git rev-parse --local-env-vars\)")


def makes_under_the_callers_git(text: str) -> list[int]:
    """The line of each `git clone` or `git init` with no such unset above it."""
    found = []
    for n, line in logical_lines(text):
        if DROPS.search(line):
            return found
        if MAKES.search(line):
            found.append(n)
    return found


def test_each_script_that_makes_a_repository_drops_gits_variables():
    found = [
        f"{path.relative_to(ROOT)}:{n}"
        for path in shell_files()
        if str(path.relative_to(ROOT)) not in EXEMPT
        for n in makes_under_the_callers_git(path.read_text(errors="replace"))
    ]
    assert found == [], (
        "under a hook's GIT_DIR this script's git commands act on the caller's "
        "repository; above the line, add: unset $(git rev-parse --local-env-vars)"
    )


def test_the_scripts_it_holds_are_read():
    """The build script alone makes a repository today; without its unset it
    is found, so the check above reads it."""
    text = (ROOT / "testing/build-timer-without-website.sh").read_text()
    kept = [line for line in text.splitlines() if not DROPS.search(line)]
    assert len(makes_under_the_callers_git("\n".join(kept))) == 1


@pytest.mark.parametrize(
    "line",
    [
        "git clone -q a b",
        "  git init",
        "git -c user.name=t init -q",
        'git -C "$a folder" init',
        "git -C repo clone a",
        "git --git-dir x init",
        "git --git-dir=x init",
        "cd x && git init",
        "(git clone a)",
        "if true; then git clone a; fi",
        "if git clone a; then :; fi",
        "while ! git clone a; do :; done",
        "env git clone a",
        "sudo -A git clone a",
        "GIT_TRACE=1 A='b c' git clone a",
    ],
)
def test_each_form_is_found(line):
    assert makes_under_the_callers_git(f"set -e\n{line}\n") == [2]


@pytest.mark.parametrize("unset", ["  {}", "({})", "f() {{ {}; }}"])
def test_an_unset_below_the_top_level_clears_nothing(unset):
    unset = unset.format("unset $(git rev-parse --local-env-vars)")
    assert makes_under_the_callers_git(f"{unset}\ngit init\n") == [2]


def test_what_makes_no_repository_is_left():
    text = """# git clone here
git -C "$dir" log
echo "run git init"
git log --grep init
git -C clone status
git rev-parse --show-toplevel
unset $(git rev-parse --local-env-vars)
git init
"""
    assert makes_under_the_callers_git(text) == []
