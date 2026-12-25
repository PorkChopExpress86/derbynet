"""A shell script that makes a repository of its own drops git's variables first.

Git sets GIT_DIR for a hook, an alias, `rebase --exec` and `bisect run` in a
linked worktree, and a git command under it acts on that repository, whatever
its folder or `-C` names. #822's script cloned the tree, and its `git rm` and
`git commit` then deleted website/ and docs/ on the caller's branch, which
review found (the joint retro of #815 to #850). The script starts with

    unset $(git rev-parse --local-env-vars)

which .githooks/pre-push does too. A script whose `git clone` or `git init`
is in a heredoc or a string is read as one that runs it.
"""

import re

from tests.file_kinds import ROOT, shell_files
from tests.test_pipefail_pipes import logical_lines

# `git clone` and `git init` where a command starts, with git's own options.
MAKES = re.compile(
    r"(?:^|[;&|({!]|\bthen|\bdo|\belse)\s*git\s+(?:-\S+\s+(?:\S+=\S+\s+)?)*(?:clone|init)\b"
)
# A Raspberry Pi's installer, from upstream, which no hook runs.
EXEMPT = {"extras/RaspiWiFi/install.sh"}
DROPS = re.compile(r"^\s*unset \$\(git rev-parse --local-env-vars\)")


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


def test_each_form_is_found():
    text = """set -e
git clone -q a b
git -c user.name=t init -q
cd x && git init
if true; then git clone a; fi
(git clone a)
"""
    assert makes_under_the_callers_git(text) == [2, 3, 4, 5, 6]


def test_what_makes_no_repository_is_left():
    text = """# git clone here
git -C "$dir" log
echo "run git init"
git rev-parse --show-toplevel
unset $(git rev-parse --local-env-vars)
git init
"""
    assert makes_under_the_callers_git(text) == []
