"""`testing/build-timer-without-website.sh` makes the tree it builds in
(#822). A copy of the script runs in a stand-in checkout, with an `ant` that
records the tree it is started in and then runs a command the test gives, and
a `jar` that unpacks the test's manifest."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2] / "testing" / "build-timer-without-website.sh"
)

ANT = """#! /bin/bash
{
  ls
  git rev-list --count HEAD
  git show --format= --name-only HEAD
  git status --short
} > "$ANT_LOG"
eval "$ANT_DOES"
"""

JAR = """#! /bin/bash
mkdir status META-INF
touch status/{ok,trouble,unknown,not_connected}.png
printf '%s\\r\\n' "$MANIFEST" > META-INF/MANIFEST.MF
"""

# The manifest lines of a clean commit's jar.
MANIFEST = "revision: 2\r\nseries: master"
BOTH = ("docs", "website")


def git(folder, *args):
    """Runs git in `folder`, with none of the caller's variables: a GIT_DIR
    there would name another repository. `git commit` would start maintenance,
    which works in the repository after the commit has returned (#864)."""
    subprocess.run(
        [
            "git",
            *("-c", "user.name=t"),
            *("-c", "user.email=t@example.invalid"),
            *("-c", "maintenance.auto=false"),
            *args,
        ],
        cwd=folder,
        env={"PATH": os.environ["PATH"], "HOME": str(folder)},
        check=True,
    )


def commit(folder, *folders):
    """Makes `folder` a repository, its files committed with a file in each of
    `folders`."""
    for name in folders:
        (folder / name).mkdir()
        (folder / name / "a.txt").touch()
    git(folder, "init", "-q")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "All")


def test_a_commit_starts_no_background_maintenance(tmp_path):
    folder, trace = tmp_path / "folder", tmp_path / "trace"
    folder.mkdir()
    # `git()` makes `folder` its HOME, so git reads this as the user's settings.
    (folder / ".gitconfig").write_text(f"[trace2]\n\tnormalTarget = {trace}\n")

    commit(folder)

    # Each git process traces its command's name, a child of the commit too.
    seen = re.findall(r"cmd_name (\S+)", trace.read_text())
    assert seen == ["init", "add", "commit"]


@pytest.fixture
def run(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, text in {"ant": ANT, "jar": JAR}.items():
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    checkout = tmp_path / "checkout"
    (checkout / "testing").mkdir(parents=True)
    shutil.copy(SCRIPT, checkout / "testing")
    (checkout / "build.xml").write_text("committed")
    log = tmp_path / "ant.log"
    log.touch()

    def go(tree, folders=BOTH, ant_does="exit 9", manifest=MANIFEST, **env):
        """Commits the checkout with a file in each of `folders`, edits
        build.xml, and builds in `tree` with `env` set: the result, and what
        `ant` saw."""
        commit(checkout, *folders)
        (checkout / "build.xml").write_text("edited")
        result = subprocess.run(
            ["bash", str(checkout / "testing" / SCRIPT.name), str(tree)],
            capture_output=True,
            text=True,
            cwd=tmp_path,
            env={
                "PATH": f"{bin_}:{os.environ['PATH']}",
                "HOME": str(tmp_path),
                "ANT_LOG": str(log),
                "ANT_DOES": ant_does,
                "MANIFEST": manifest,
                **env,
            },
            timeout=60,
        )
        return result, log.read_text().split()

    return go


def test_a_tree_with_files_in_it_is_refused_and_left_as_it_is(run, tmp_path):
    """The hardware checklist's second run built the first run's source, and
    a check read the first run's timer.html (#822 review)."""
    page = tmp_path / "tree" / "timer.html"
    page.parent.mkdir()
    page.write_text("an earlier build")

    result, seen = run(page.parent)

    assert seen == [], "ant ran"
    assert result.returncode == 128
    assert "already exists and is not an empty directory" in result.stderr
    assert os.listdir(page.parent) == ["timer.html"]
    assert page.read_text() == "an earlier build"


@pytest.mark.parametrize("tree", ["empty", "absent"])
@pytest.mark.parametrize(
    "folders", [BOTH, ("docs",), ()], ids=["both", "docs", "neither"]
)
def test_ant_starts_in_a_clean_commit_without_the_folders(run, tmp_path, tree, folders):
    """#62 deletes website/, and the script runs after it too. An edit not yet
    committed is not built."""
    (tmp_path / "empty").mkdir()

    result, seen = run(tmp_path / tree, folders)

    assert result.returncode == 9, result.stderr
    assert seen[:3] == ["build.xml", "testing", "2"]
    assert seen[3:] == [f"{folder}/a.txt" for folder in folders], "deleted, or dirty"
    assert (tmp_path / tree / "build.xml").read_text() == "committed"


@pytest.mark.parametrize(
    ("name", "path"), [("GIT_DIR", ".git"), ("GIT_INDEX_FILE", ".git/index")]
)
def test_a_repository_the_environment_names_is_left_as_it_is(
    run, tmp_path, monkeypatch, name, path
):
    """Git sets both for a hook in a linked worktree, and the deletion was
    committed on the caller's branch, or staged there (#822 review)."""
    other, before = tmp_path / "other", tmp_path / "before"
    other.mkdir()
    commit(other, *BOTH)
    shutil.copytree(other, before)
    monkeypatch.setenv(name, str(other / path))

    result, _ = run(tmp_path / "tree", **{name: str(other / path)})

    assert result.returncode == 9, result.stderr
    changed = subprocess.run(
        ["diff", "-r", before, other], capture_output=True, text=True, check=False
    )
    assert changed.stdout == ""
    assert changed.returncode == 0, changed.stderr


@pytest.mark.parametrize("target", ["timer-jar", "timer-electron"])
@pytest.mark.parametrize("folder", ["website", "docs"])
def test_a_folder_a_target_makes_stops_the_script(run, tmp_path, target, folder):
    makes = f'[ "${{!#}}" != {target} ] || mkdir {folder}'

    result, _ = run(tmp_path / "tree", ant_does=makes)

    assert result.returncode == 1
    assert f"has a {folder}/ folder" in result.stderr


@pytest.mark.parametrize(
    ("manifest", "code", "says"),
    [
        (MANIFEST, 9, ""),
        ("revision: 2-modified\r\nseries: master", 1, "no line like: revision"),
        ("revision: \r\nseries: master", 1, "no line like: revision"),
        ("revision: 2\r\nseries: development-build", 1, "no line like: series"),
        ("revision: 2\r\nseries: ", 1, "no line like: series"),
    ],
)
def test_a_manifest_with_no_revision_or_series_stops_the_script(
    run, tmp_path, manifest, code, says
):
    stop_at_the_app = '[ "${!#}" = timer-jar ] || exit 9'

    result, _ = run(tmp_path / "tree", ant_does=stop_at_the_app, manifest=manifest)

    assert result.returncode == code, result.stderr
    assert says in result.stderr
