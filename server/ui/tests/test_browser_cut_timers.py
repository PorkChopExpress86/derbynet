"""A browser test that cuts a page's timer names its slack in its docstring
(#742 retro).

plan/AGENT-BRIEF.md (UI pages) has a browser test's wall-clock bound,
a stand-in page's timer raced against a check included, write its slack
as a formula in the docstring. A test cuts a page's timer when it sets a
global named `*_MS` through `page.evaluate`, as `CAMERA_FIRST_FRAME_MS =
1000` does, and then waits on the page with a timeout of its own. #742's
test that cut `CAMERA_FIRST_FRAME_MS` waited for its row with no slack
written, and review found it; its neighbour that cuts `CAMERA_SETTLE_MS`
had none either, and review passed it (#742 retro).
"""

import ast
import re
from pathlib import Path

BROWSER = Path(__file__).resolve().parent / "browser"

# Tests that cut a timer before this check (#742 retro), not reviewed
# against the rule. Remove an entry when its test changes; never add one.
KNOWN = {
    (
        "test_replay_camera_test.py",
        "test_the_remote_cameras_test_keeps_the_pickers_size",
    ),
}

# A statement that sets a page global named `*_MS`, at the script's start.
CUT = re.compile(r"\s*(?:window\.)?[A-Z][A-Z0-9_]*_MS\s*=")
SLACK = re.compile(r"\bslack\b", re.IGNORECASE)


def _script(node: ast.expr) -> str | None:
    """The text of a string or f-string, its fields left out."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value for v in node.values if isinstance(v, ast.Constant))
    return None


def unslacked_cuts(source: str) -> list[tuple[str, int]]:
    """`(test, line)` of each test function that sets a page's `*_MS`
    global through `evaluate` and whose docstring has no word `slack`."""
    found = []
    for test in ast.parse(source).body:
        if not (
            isinstance(test, (ast.FunctionDef, ast.AsyncFunctionDef))
            and test.name.startswith("test_")
        ):
            continue
        if SLACK.search(ast.get_docstring(test) or ""):
            continue
        for call in ast.walk(test):
            if (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr == "evaluate"
                and CUT.match(_script(call.args[0]) or "")
            ):
                found.append((test.name, call.lineno))
                break
    return found


def test_a_cut_timer_with_no_slack_is_found():
    source = '''
SCRIPT = "CAMERA_TEST_MS = 1"
def test_cut(page):
    """Waits for the row."""
    page.evaluate("CAMERA_FIRST_FRAME_MS = 1000")


def test_cut_f_string(page):
    page.evaluate(f"window.CAMERA_TEST_MS = {window_ms}")


def test_slack_given(page):
    """Waits 30 s for the row against a 1 s timer: 29 s of slack."""
    page.evaluate("CAMERA_FIRST_FRAME_MS = 1000")


def test_reads_only(page):
    page.evaluate("CAMERA_TEST_MS")
    page.evaluate("() => { seen = CAMERA_TEST_MS }")
    page.evaluate("camera_ms = 1")
    page.evaluate(SCRIPT)
    helper(page)
    log.info("CAMERA_TEST_MS = 1")


def helper(page):
    page.evaluate("CAMERA_SETTLE_MS = 2000")
'''
    assert unslacked_cuts(source) == [("test_cut", 5), ("test_cut_f_string", 9)]


def _cuts() -> set[tuple[str, str]]:
    return {
        (path.name, test)
        for path in sorted(BROWSER.rglob("test_*.py"))
        for test, _ in unslacked_cuts(path.read_text())
    }


def test_every_cut_timer_names_its_slack():
    found = sorted(_cuts() - KNOWN)
    assert found == [], (
        "write the test's slack as a formula in its docstring, with a "
        "should-pass mutation of the timer a bit less late than the slack "
        f"(plan/AGENT-BRIEF.md, UI pages): {found}"
    )


def test_each_known_cut_is_still_there():
    """A KNOWN entry whose test names its slack, or cuts no timer, is
    removed, so the list only shrinks."""
    assert sorted(KNOWN - _cuts()) == []
