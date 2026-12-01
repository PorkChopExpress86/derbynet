"""A step the server workflow runs against Django is not in the parity gate's
WAITING or SKIPS (`server/tools/parity_gate.py`).

A suite that passes in `.github/workflows/server.yml` waits on no ticket, and
the Django leg can run it. #203 put test-basic-racing.sh in the workflow and
left its WAITING entry, and the nightly gate went red on it a day later (#204
retro). This finds a stale entry in the pull request that makes it stale, not
in the next nightly run.
"""

import ast
import re
import sys
from pathlib import Path

from tools.parity_gate import SKIPS, WAITING

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "server.yml"
# `bash testing/<script> <url> [argument ...]`, as a step label reads it:
# the script and its arguments (`testing/steps.sh`).
RUN = re.compile(r"^\s*bash testing/([\w-]+\.sh) \S+((?: [^\s|>]+)*)\s*$", re.MULTILINE)
# " (2)": the second run of the same words (`_step_label`, `testing/steps.sh`).
NTH_RUN = re.compile(r" \(\d+\)$")

# Stale entries the lead has yet to decide on, with why. Remove an entry here
# with its entry in parity_gate.py; the test fails while one is listed that
# isn't stale any more.
KNOWN_STALE: dict[str, str] = {}


def ran_against_django(workflow: str) -> set[str]:
    return {f"{script}{arguments}" for script, arguments in RUN.findall(workflow)}


def stale(workflow: str, waiting, skips) -> dict[str, str]:
    ran = ran_against_django(workflow)
    found = {}
    for label in waiting:
        if NTH_RUN.sub("", label) in ran:
            found[label] = "WAITING"
    for label in skips:
        if NTH_RUN.sub("", label) in ran:
            found[label] = "SKIPS"
    return found


def test_it_reads_a_step_label_from_a_workflow_line():
    workflow = (
        "        run: |\n"
        "          bash testing/test-a.sh http://127.0.0.1:8080\n"
        "          bash testing/test-b.sh http://127.0.0.1:8080 basic\n"
        "          echo x \\\n"
        "            | bash testing/test-c.sh http://127.0.0.1:8080 | grep y\n"
    )
    assert ran_against_django(workflow) == {"test-a.sh", "test-b.sh basic"}


def test_a_waiting_or_skipped_step_the_workflow_runs_is_stale():
    workflow = "  bash testing/test-a.sh http://h\n  bash testing/test-b.sh http://h\n"
    waiting = {"test-a.sh (2)": None, "test-c.sh": None}
    assert stale(workflow, waiting, {"test-b.sh": "x"}) == {
        "test-a.sh (2)": "WAITING",
        "test-b.sh": "SKIPS",
    }


def test_no_step_the_workflow_runs_against_django_waits_or_is_skipped():
    found = stale(WORKFLOW.read_text(), WAITING, SKIPS)
    new = {label: where for label, where in found.items() if label not in KNOWN_STALE}
    assert new == {}, (
        "server.yml runs these against Django, so they pass there: remove each"
        " from its list in server/tools/parity_gate.py in this pull request, or"
        f" say in the PR body why the Django leg still can't run it: {new}"
    )
    assert set(KNOWN_STALE) <= set(found), (
        "KNOWN_STALE lists a step that is no longer stale; remove it:"
        f" {sorted(set(KNOWN_STALE) - set(found))}"
    )


# testing/exercise-one-database.sh's Puppeteer steps: `puppeteer_step <file.js>
# <replacement> ...`, which skips the test under DERBYNET_BACKEND=django,
# naming the tests that replace it (#240).
EXERCISE = ROOT / "testing" / "exercise-one-database.sh"
PUPPETEER_STEP = re.compile(r"^\s*puppeteer_step (\S+)((?: +\S+)+) *$", re.M)


def puppeteer_skips(script: str) -> dict[str, list[str]]:
    """Each Puppeteer step's label and the replacements it names, with the
    script's continued lines joined."""
    joined = re.sub(r"\\\n\s*", " ", script)
    return {
        f"puppeteer_test {name}": replacements.split()
        for name, replacements in PUPPETEER_STEP.findall(joined)
    }


def missing_test(replacement: str) -> str | None:
    """Why `path[::name[::name]]` names no test, or None: the file must be
    there, and each name a module-level class or function, then a method or
    function of the class before it."""
    path, *names = replacement.split("::")
    file = ROOT / path
    if not file.is_file():
        return f"{path}: no such file"
    body = ast.parse(file.read_text()).body
    for name in names:
        found = [
            node
            for node in body
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name == name
        ]
        if not found:
            return f"{replacement}: no test {name} in {path}"
        body = found[0].body if isinstance(found[0], ast.ClassDef) else []
    return None


def test_a_replacement_names_a_function_the_file_has(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    (tmp_path / "t.py").write_text(
        "def test_a():\n    pass\n\nclass TestB:\n    def test_c(self):\n        pass\n"
    )
    assert missing_test("t.py") is None
    assert missing_test("t.py::test_a") is None
    assert missing_test("t.py::TestB::test_c") is None
    assert (
        missing_test("t.py::test_renamed")
        == "t.py::test_renamed: no test test_renamed in t.py"
    )
    assert missing_test("t.py::TestB::test_a") is not None
    assert missing_test("u.py") == "u.py: no such file"


def test_it_reads_each_replacement_of_a_continued_step():
    script = (
        "    puppeteer_step a.js x.py\n"
        "    puppeteer_step b.js \\\n        y.py::f \\\n        z.py::g\n"
    )
    assert puppeteer_skips(script) == {
        "puppeteer_test a.js": ["x.py"],
        "puppeteer_test b.js": ["y.py::f", "z.py::g"],
    }


def test_the_parity_gate_skips_exactly_the_puppeteer_steps_the_script_skips():
    """Each skip in SKIPS is one the script makes on Django, naming the same
    replacement tests, and each names a test that exists."""
    skipped = puppeteer_skips(EXERCISE.read_text())
    assert len(skipped) == 4, skipped
    assert {label: reason.split(", ") for label, reason in SKIPS.items()} == skipped
    problems = [
        problem
        for replacements in skipped.values()
        for problem in map(missing_test, replacements)
        if problem
    ]
    assert problems == []


def test_nothing_waits_while_server_yml_runs_the_whole_suite_against_django():
    """The exercise job fails on any failed step, so no step can wait."""
    assert re.search(
        r"DERBYNET_BACKEND: django\n(?:.*\n){0,12}?.*"
        r"bash testing/exercise-one-database\.sh \S+ ez",
        WORKFLOW.read_text(),
    ), "server.yml no longer runs testing/exercise-one-database.sh on Django"
    assert WAITING == {}


# ----- testing/README.md's local PHP leg runs parity.yml's steps (#561) -------

PARITY = ROOT / ".github" / "workflows" / "parity.yml"
README = ROOT / "testing" / "README.md"
# `testing/docker/run-suite.sh STEP ...` on a line: its steps.
SUITE_STEPS = re.compile(r"testing/docker/run-suite\.sh((?: [a-z]+)+)")


def php_leg_steps(workflow: str) -> list[str]:
    """The run-suite.sh steps parity.yml's php job runs, in order, from the
    server's start through the parity step."""
    job = workflow[workflow.index("\n  php:\n") : workflow.index("\n  django:\n")]
    steps = [
        step
        for line in job.splitlines()
        if line.strip().startswith("run: ")
        for found in SUITE_STEPS.findall(line)
        for step in found.split()
    ]
    return steps[steps.index("server") : steps.index("parity") + 1]


def readme_leg_steps(readme: str) -> list[str]:
    """The steps of the README's local PHP leg: its run-suite.sh line that
    runs the parity step."""
    [steps] = [s.split() for s in SUITE_STEPS.findall(readme) if "parity" in s.split()]
    return steps


def test_it_reads_the_php_jobs_leg_steps():
    workflow = (
        "jobs:\n  php:\n    steps:\n"
        "      - name: a\n        run: testing/docker/run-suite.sh assets\n"
        "      - name: b\n        run: testing/docker/run-suite.sh server\n"
        "      # testing/docker/run-suite.sh harness, in a comment\n"
        "      - name: c\n        run: testing/docker/run-suite.sh autoincrement\n"
        "      - name: d\n        run: testing/docker/run-suite.sh parity\n"
        "      - name: e\n        run: testing/docker/run-suite.sh logs > x\n"
        "  django:\n    steps:\n"
        "      - name: f\n        run: testing/docker/run-suite.sh suite\n"
    )
    assert php_leg_steps(workflow) == ["server", "autoincrement", "parity"]


def test_the_readmes_local_php_leg_runs_the_steps_parity_yml_runs():
    """The README's leg skipped `autoincrement`, so PHP's SQLite tables
    could reuse a deleted row's id where Django's never do (ADR-12), and a
    local gate part on ids where CI's does not (#561 retro)."""
    assert readme_leg_steps(README.read_text()) == php_leg_steps(PARITY.read_text())
