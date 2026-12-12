"""A browser test that cuts a page's timer names its slack in its docstring
(#742 retro).

plan/AGENT-BRIEF.md (UI pages) has a browser test's wall-clock bound,
a stand-in page's timer raced against a check included, write its slack
as a formula in the docstring. A test cuts a page's timer when a script it
passes to `evaluate`, `add_init_script` or `wait_for_function` assigns a
page global named `*_MS` anywhere in the script (`CAMERA_SETTLE_MS =
settle_ms` inside a branch, `window['X_MS'] = 1`), and the script is a
string, an f-string, or a name the module or the test binds to one. A
test method of a class counts as `Class.test_name`. #742's test that cut
`CAMERA_FIRST_FRAME_MS` waited for its row with no slack written, and
review found it; its neighbour that cuts `CAMERA_SETTLE_MS` had none
either, and review passed it (#742 retro). The check reads no script a
helper passes, or one built by `+` or `.format()`.

A test whose docstring states a wait (a duration such as `5 s`, `1.5 s` or
`5000 ms` in a sentence with "within", "waits", "bound", "timeout", "up
to" or "deadline") and passes that duration as a number literal of ms to a
call's `timeout=` waits that bound, and its docstring names its slack too:
the word slack, headroom or margin, or a worked formula in time units
(`15 - 6.9 = 8.1 s`). #743's first head (e441c306) said the picker lists
its sources "within 5 s" and waited `timeout=5000`, with no slack written,
after #742's retro had added the check above (#743 retro). A duration that
names no wait, such as a past bug's "a 5 s longest clip cut (#724)", is no
bound (PR 749's review). The check reads a duration in digits only, not
"five seconds", and the tests under `ui/tests/browser/` only.
"""

import ast
import re
from pathlib import Path

import pytest

BROWSER = Path(__file__).resolve().parent / "browser"

# Tests that cut a timer before this check (#742 retro), not reviewed
# against the rule. Remove an entry when its test changes; never add one.
KNOWN = {
    (
        "test_replay_camera_test.py",
        "test_a_remote_measurement_ends_its_size_wait_and_times_its_window",
    ),
    (
        "test_replay_camera_test.py",
        "test_the_remote_cameras_test_keeps_the_pickers_size",
    ),
}

# Tests from before the bound's check (#743 retro) that wait a duration
# their docstring states and write no slack: misses of the rule, left to
# fix. Remove an entry when its test changes; never add one.
KNOWN_BOUNDS = {
    ("test_replay_camera_test.py", "test_a_viewers_bye_waits_for_its_solicitation"),
}

# The page calls whose script runs in the page.
CALLS = {"evaluate", "add_init_script", "wait_for_function"}
# An assignment to a global named `*_MS`, bare, through `window.`,
# `globalThis.` or `self.`, or as a key (`window['X_MS'] =`); not a
# comparison.
CUT = re.compile(
    r"(?:\b(?:window|globalThis|self)\s*\.\s*)?"
    r"\b[A-Z][A-Z0-9_]*_MS\b(?:['\"]\s*\])?\s*[-+*/]?=(?![=>])"
)
# What makes the name no global: a declaration, or another object's `.`.
NOT_GLOBAL = re.compile(r"(?:\b(?:const|let|var)\s+|\.\s*)$")
SLACK = re.compile(r"\bslack\b", re.IGNORECASE)
# A duration in prose, by its number and unit: `5 s`, `1.5 s`, `5-second`,
# `3 sec`, `5_000 ms`, `1,500 ms`; not a cite's number (`#724`).
DURATION = re.compile(r"(?<![\w#])(\d[\d_,]*(?:\.\d+)?)\s*-?\s*(ms|s|secs?|seconds?)\b")
# A sentence, and a word that makes a duration in it a wait.
SENTENCE = re.compile(r"(?<=[.!?;])\s+")
WAIT = re.compile(
    r"\b(?:within|wait(?:s|ed|ing)?|bound|timeout|up to|deadline)\b", re.I
)
# Slack written as a word, or as a worked formula in time units: `15 - 6.9 =
# 8.1 s`, `5000 ms - 1200 ms = 3800 ms`.
SLACK_WORD = re.compile(r"\b(?:slack|headroom|margin)\b", re.IGNORECASE)
TERM = r"\d+(?:\.\d+)?(?:\s*m?s)?"
FORMULA = re.compile(rf"{TERM}\s*[-+]\s*{TERM}\s*=\s*\d+(?:\.\d+)?\s*m?s\b")


def _strings(statements) -> dict[str, str | None]:
    """Each name `statements` bind to a string or an f-string, by its text."""
    found = {}
    for statement in statements:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                if isinstance(target, ast.Name):
                    found[target.id] = _script(statement.value, {})
    return found


def _script(node: ast.expr, names: dict[str, str | None]) -> str | None:
    """The text of a string, an f-string with its fields left out, or a
    name bound to either."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value for v in node.values if isinstance(v, ast.Constant))
    if isinstance(node, ast.Name):
        return names.get(node.id)
    return None


def cuts(script: str) -> bool:
    return any(not NOT_GLOBAL.search(script[: m.start()]) for m in CUT.finditer(script))


def _tests(tree: ast.Module):
    """Each test function, and each test method of a class, with its name."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test_"):
                yield node.name, node
        elif isinstance(node, ast.ClassDef):
            for method in node.body:
                if isinstance(
                    method, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and method.name.startswith("test_"):
                    yield f"{node.name}.{method.name}", method


def unslacked_cuts(source: str) -> list[tuple[str, int]]:
    """`(test, line)` of each test whose page script assigns a `*_MS`
    global and whose docstring has no word `slack`."""
    tree = ast.parse(source)
    module = _strings(tree.body)
    found = []
    for name, test in _tests(tree):
        if SLACK.search(ast.get_docstring(test) or ""):
            continue
        names = module | _strings(ast.walk(test))
        for call in ast.walk(test):
            if not (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr in CALLS
            ):
                continue
            given = [*call.args, *(k.value for k in call.keywords)]
            if any(cuts(_script(arg, names) or "") for arg in given):
                found.append((name, call.lineno))
                break
    return found


def durations_ms(text: str) -> set[float]:
    """Each duration `text` states, in ms."""
    return {
        float(number.replace("_", "").replace(",", "")) * (1 if unit == "ms" else 1000)
        for number, unit in DURATION.findall(text)
    }


def waited_ms(docstring: str) -> set[float]:
    """Each duration of a sentence of `docstring` that names a wait, in ms."""
    return {
        ms
        for sentence in SENTENCE.split(docstring)
        if WAIT.search(sentence)
        for ms in durations_ms(sentence)
    }


def names_slack(docstring: str) -> bool:
    return bool(SLACK_WORD.search(docstring) or FORMULA.search(docstring))


def unslacked_bounds(source: str) -> list[tuple[str, int]]:
    """`(test, line)` of each test that passes a `timeout=` its docstring
    states as a wait, and whose docstring names no slack."""
    found = []
    for name, test in _tests(ast.parse(source)):
        docstring = ast.get_docstring(test) or ""
        if names_slack(docstring):
            continue
        stated = waited_ms(docstring)
        for call in ast.walk(test):
            if isinstance(call, ast.Call) and any(
                k.arg == "timeout"
                and isinstance(k.value, ast.Constant)
                and k.value.value in stated
                for k in call.keywords
            ):
                found.append((name, call.lineno))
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
    page.evaluate()
    page.evaluate(1)
    page.evaluate(script)
    helper(page)
    log.info("CAMERA_TEST_MS = 1")


def test_by_name(page):
    page.evaluate(SCRIPT, {"settle_ms": 1500})


def test_by_local_name(page):
    script = f"CAMERA_TEST_MS = {n}"
    page.add_init_script(script=script)


class TestCamera:
    def test_method(self, page):
        page.wait_for_function("() => (CAMERA_TEST_MS = 5) > 0")

    def helper(self, page):
        page.evaluate("CAMERA_TEST_MS = 5")


def helper(page):
    page.evaluate("CAMERA_SETTLE_MS = 2000")
'''
    assert unslacked_cuts(source) == [
        ("test_cut", 5),
        ("test_cut_f_string", 9),
        ("test_by_name", 27),
        ("test_by_local_name", 32),
        ("TestCamera.test_method", 37),
    ]


@pytest.mark.parametrize(
    "script, cut",
    [
        ("CAMERA_TEST_MS = 1", True),
        ("window.CAMERA_TEST_MS = 1", True),
        ("globalThis.CAMERA_TEST_MS = 1", True),
        ("window['CAMERA_TEST_MS'] = 1", True),
        ('window["CAMERA_TEST_MS"]=1', True),
        ("const s = CAMERA_TEST_MS; CAMERA_TEST_MS = 1", True),
        ("async () => {\n  if (ms) CAMERA_SETTLE_MS = ms;\n}", True),
        ("CAMERA_TEST_MS += 500", True),
        ("CAMERA_TEST_MS == 1", False),
        ("CAMERA_TEST_MS <= 1", False),
        ("CAMERA_TEST_MS === 1", False),
        ("const saved = CAMERA_TEST_MS;", False),
        ("const LOCAL_MS = 1", False),
        ("let LOCAL_MS = 1", False),
        ("var LOCAL_MS = 1", False),
        ("camera_ms = 1", False),
        ("window.camera_ms = 1", False),
        ("config.CAMERA_TEST_MS = 1", False),
    ],
)
def test_a_cut_is_an_assignment_to_a_page_ms_global(script, cut):
    source = f"def test_x(page):\n    page.evaluate({script!r})\n"
    assert unslacked_cuts(source) == ([("test_x", 2)] if cut else [])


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


def test_a_stated_bound_with_no_slack_is_found():
    source = '''
def test_first_head(page):
    """Acceptance: the picker lists Remote Camera and Livestream within
    5 s."""
    expect(options(page)).to_have_text(["Remote Camera"], timeout=5000)
    expect(options(page)).to_have_count(1, timeout=5000)


def test_underscored(page):
    """The row shows within 10 s."""
    page.wait_for_function("ready()", timeout=10_000)


def test_fraction(page):
    """The row fades in within 1.5 s."""
    page.wait_for_selector("#row", timeout=1500.0)


def test_slack_given(page):
    """Within 5 s. Its slack is 5 s less the first fill's time."""
    expect(row).to_be_visible(timeout=5000)


def test_another_wait(page):
    """Within 5 s."""
    expect(row).to_be_visible(timeout=30000)
    expect(row).to_be_visible(timeout=WAIT_MS)
    expect(row).to_be_visible(5000)
    page.mouse.click(0, 0, delay=5000)


def test_no_duration(page):
    """The row shows."""
    expect(row).to_be_visible(timeout=5000)


class TestPicker:
    def test_method(self, page):
        """Within 2000 ms."""
        expect(row).to_be_visible(timeout=2000)


def test_formula(page):
    """The log shows within 15 s: a slow machine took 6.9 s, which leaves
    `15 - 6.9 = 8.1 s`."""
    expect(log).to_be_visible(timeout=15000)


def test_headroom(page):
    """Within 5 s, with 2 s of headroom."""
    expect(row).to_be_visible(timeout=5000)


def test_a_cited_bug(page):
    """The clip starts 1 s before the start. A loaded machine's page heard
    the finish 2.3 s after, which a 5 s longest clip cut (#724)."""
    expect(row).to_be_visible(timeout=5000)
'''
    assert unslacked_bounds(source) == [
        ("test_first_head", 5),
        ("test_underscored", 11),
        ("test_fraction", 16),
        ("TestPicker.test_method", 40),
    ]


@pytest.mark.parametrize(
    "text, ms",
    [
        ("within 5 s", {5000}),
        ("held 4.5 s, then 6 s.", {4500, 6000}),
        ("a 5s wait", {5000}),
        ("every 500 ms", {500}),
        ("2 seconds or 1 second", {2000, 1000}),
        ("a 5-second wait, 3 sec, 2 secs", {5000, 3000, 2000}),
        ("5_000 ms, then 1,500 ms", {5000, 1500}),
        ("5 sizes, 2 msgs, #724 s, D159, lanes 1, 2", set()),
    ],
)
def test_a_duration_is_a_number_with_its_unit(text, ms):
    assert durations_ms(text) == ms


@pytest.mark.parametrize(
    "docstring, ms",
    [
        ("Acceptance: the list shows within 5 s.", {5000}),
        ("The bye gets 20 s, as the other waits give.", {20000}),
        ("A bound of 3 s. The clip is 9 s long.", {3000}),
        ("Its timeout is 2 s; up to 4 s here.", {2000, 4000}),
        ("A 5 s longest clip cut it (#724).", set()),
        ("It waited 2 s. Waiting 4 s. A deadline of 3 s.", {2000, 4000, 3000}),
        (
            "Is it 2 s? The bound is 3 s! The clip is 9 s; the wait is 1 s.",
            {3000, 1000},
        ),
    ],
)
def test_a_waited_duration_shares_a_sentence_with_a_wait(docstring, ms):
    assert waited_ms(docstring) == ms


@pytest.mark.parametrize(
    "docstring, named",
    [
        ("Its slack is 1 s.", True),
        ("Its Slack: 1 s.", True),
        ("2 s of headroom.", True),
        ("a margin of 1 s", True),
        ("`15 - 6.9 = 8.1 s` past that", True),
        ("`12 - 2 - 1 = 9 s`", True),
        ("5000 ms - 1200 ms = 3800 ms", True),
        ("`4 s + 1 s = 5 s` of the 6 s wait", True),
        ("lanes 1 - 2 = 3", False),
        ("within 5 s, 2 - 1 lanes", False),
        ("the marginal case", False),
    ],
)
def test_slack_is_a_word_or_a_worked_formula(docstring, named):
    assert names_slack(docstring) is named


def _bounds() -> set[tuple[str, str]]:
    return {
        (path.name, test)
        for path in sorted(BROWSER.rglob("test_*.py"))
        for test, _ in unslacked_bounds(path.read_text())
    }


def test_every_stated_bound_names_its_slack():
    found = sorted(_bounds() - KNOWN_BOUNDS)
    assert found == [], (
        "a timeout= the docstring states is the test's bound: write its slack "
        "as a formula in the docstring, with a should-pass mutation a bit "
        f"less late than the slack (plan/AGENT-BRIEF.md, UI pages): {found}"
    )


def test_each_known_bound_is_still_there():
    """A KNOWN_BOUNDS entry whose test names its slack, or waits no stated
    duration, is removed, so the list only shrinks."""
    assert sorted(KNOWN_BOUNDS - _bounds()) == []
