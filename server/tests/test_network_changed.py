"""`tools/network_changed.py`'s decisions, in process: which failures of a
load run count as a changed network, the rerun's arguments, and the
script's status after the rerun (D122, #373). `test_pytest_under_load.py`
runs the script on them."""

import ast
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from tools import network_changed as nc

# The two forms #348's load runs failed with
# (~/.cache/derbynet-drafts/348/load-noto-racer/junit.xml and
# load3-dejavu-scale2/junit.xml): a raised Playwright error, whose junit
# message starts with its class,
PAGE_LOAD = (
    "playwright._impl._errors.Error: Page.goto: net::ERR_NETWORK_CHANGED at"
    " http://localhost:52751/kiosk.php?address=kiosk-test52"
)
# and the harness's teardown assert in ui/tests/browser/conftest.py, which
# pytest writes as an <error> "failed on teardown with ...".
REQUEST_FAILED = (
    "Left contains one more item: 'request failed:"
    " http://localhost:52751/kiosk.php?address=kiosk-test52"
    " net::ERR_NETWORK_CHANGED'"
)
TEARDOWN = (
    "failed on teardown with &quot;AssertionError: assert"
    " ['request fai...WORK_CHANGED']"
    " == []&#10;  &#10;  " + REQUEST_FAILED.replace("'", "&apos;") + "&quot;"
)
# The traceback's last line at the `page` fixture's teardown assert.
TEARDOWN_END = "ui/tests/browser/conftest.py:1313: AssertionError"
HARNESS_TRACEBACK = (
    "        yield page\n"
    "        try:\n"
    "            no_sideways_scroll(page)\n"
    "        finally:\n"
    "            context.close()\n"
    "&gt;       assert page_errors.final() == []\n"
    "E       AssertionError: assert ['request fai...WORK_CHANGED'] == []\n"
    "E         \n"
    f"E         {REQUEST_FAILED}\n"
    "E         Use -v to get more diff\n"
    "\n" + TEARDOWN_END
)
SUMMARY = (
    "=== short test summary info ===\n"
    "FAILED ui/tests/browser/test_a.py::test_one[phone-chromium-7-25]\n"
    "ERROR ui/tests/browser/test_b.py::test_two[desktop-chromium]\n"
    "FAILED ui/tests/browser/test_a.py::test_three\n"
    "=== 2 failed, 1 error in 9.1s ===\n"
)


def junit(*elements):
    cases = "".join(
        f'<testcase classname="c" name="t{n}">{element}</testcase>'
        for n, element in enumerate(elements)
    )
    return f"<testsuites><testsuite>{cases}</testsuite></testsuites>"


def failure(message="", text="", tag="failure"):
    return f'<{tag} message="{message}">{text}</{tag}>'


HARNESS = failure(message=TEARDOWN, text=HARNESS_TRACEBACK, tag="error")

# The harness's teardown assert since #373 prints every item, one per
# line, before pytest's own diff, which shows only the first: 2 of the 3
# real runs whose only failure was a failed request (#348's
# load3-dejavu-scale2, #316's load2) listed more items than they showed.
SECOND = "request failed: http://localhost:52751/static/ui/kiosk.js"


def every_item(*items, count=None):
    """The teardown's traceback in the shape that prints every item."""
    listed = "".join(f"E         {item}\n" for item in items)
    return (
        "&gt;       assert errors == [], (\n"
        f"E       AssertionError: {len(items) if count is None else count}"
        " page errors, one per line:\n"
        f"{listed}"
        "E       assert ['request fai...WORK_CHANGED'] == []\n"
        "E         \n"
        f"E         Left contains {len(items)} more items,"
        f" first extra item: {items[0]}\n"
        "E         Use -v to get more diff\n"
        "\n" + TEARDOWN_END
    )


FIRST_ITEM = REQUEST_FAILED.removeprefix("Left contains one more item: ")
SECOND_ITEM = f"'{SECOND} net::ERR_NETWORK_CHANGED'"
# Chromium's console error for each resource that failed, which names no
# URL: a load run of #366 listed one after each failed request (REAL_366
# below).
CONSOLE_ITEM = "'console: Failed to load resource: net::ERR_NETWORK_CHANGED'"


# The harness's own line for an event stream that ended (`KEEP_STREAMS` in
# ui/tests/browser/conftest.py), beside the failed request of the stream.
STREAM_URL = "http://localhost:45757/events?topics=kiosk,race"
STREAM_FAILED = f"'request failed: {STREAM_URL} net::ERR_NETWORK_CHANGED'"
STREAM_ENDED = f"'console: event stream ended: {STREAM_URL}'"


def listing(*items):
    """The harness's teardown <error> listing `items`, one per line."""
    return failure(message=TEARDOWN, text=every_item(*items), tag="error")


@pytest.mark.parametrize(
    "element",
    [
        failure(message=PAGE_LOAD),
        failure(message=f"{PAGE_LOAD}&#10;Call log:&#10;  - navigating to"),
        failure(message=PAGE_LOAD, tag="error"),
        failure(message=f"failed on setup with &quot;{PAGE_LOAD}&quot;", tag="error"),
        HARNESS,
        failure(message=PAGE_LOAD.replace("http://", "https://")),
        failure(
            message=TEARDOWN, text=every_item(FIRST_ITEM, SECOND_ITEM), tag="error"
        ),
        failure(message=TEARDOWN, text=HARNESS_TRACEBACK + "\n\n", tag="error"),
        listing(FIRST_ITEM, CONSOLE_ITEM, SECOND_ITEM, CONSOLE_ITEM),
        listing(CONSOLE_ITEM, FIRST_ITEM),
        listing(FIRST_ITEM, SECOND_ITEM, CONSOLE_ITEM),
        listing(STREAM_FAILED, CONSOLE_ITEM, STREAM_ENDED),
        listing(STREAM_ENDED, STREAM_FAILED),
    ],
    ids=[
        "page-load",
        "page-load-call-log",
        "page-load-error",
        "page-load-at-setup",
        "harness",
        "https",
        "harness-every-item",
        "harness-trailing-blank-lines",
        "every-item-each-request-with-its-console-line",
        "every-item-console-line-first",
        "every-item-fewer-console-lines-than-requests",
        "an-event-stream-that-ended",
        "an-event-stream-that-ended-first",
    ],
)
def test_a_changed_network_is_rerun(element):
    args, reason = nc.rerun_args(junit(element), SUMMARY, [])
    assert reason == ""
    assert args == [
        "-n",
        "0",
        "ui/tests/browser/test_a.py",
        "ui/tests/browser/test_b.py",
    ]


def harness(**change):
    """HARNESS with one of its parts changed."""
    parts = {"message": TEARDOWN, "text": HARNESS_TRACEBACK, "tag": "error"}
    return failure(**{**parts, **change})


@pytest.mark.parametrize(
    "element",
    [
        # This file's own asserts, `assert code == 1, out`, print the bare text.
        failure(message="AssertionError: net::ERR_NETWORK_CHANGED in the log;"),
        failure(text="E   AssertionError: net::ERR_NETWORK_CHANGED at app.css\n"),
        # A raised line or a later message line: an assert's diff can print
        # the page-load text there (`assert out == expected`).
        failure(text=f"E           {PAGE_LOAD}\n"),
        failure(message=f"AssertionError: first line&#10;{PAGE_LOAD}"),
        failure(message=f"AssertionError: {PAGE_LOAD}"),
        failure(message=PAGE_LOAD.replace(" at http://", " at app.css")),
        failure(message=PAGE_LOAD.replace("Page.goto", "Page goto")),
        failure(message=PAGE_LOAD.replace("_errors.Error", "_errors.")),
        failure(message=f"failed on call with &quot;{PAGE_LOAD}&quot;"),
        failure(message=f"x failed on setup with &quot;{PAGE_LOAD}&quot;"),
        # #373 review: a test body's `assert "..." in OUT`, where OUT holds the
        # harness's line, is a <failure>, not the harness's teardown <error>.
        failure(
            message="AssertionError: assert 'x' in &quot;...&quot;",
            text="E       AssertionError: assert 'x' in OUT\n"
            f"E         {REQUEST_FAILED}"
            "\n\ntest_x.py:9: AssertionError",
        ),
        harness(tag="failure"),
        harness(message=TEARDOWN.replace("teardown", "setup")),
        harness(text=HARNESS_TRACEBACK.replace("ui/tests/browser/", "tests/")),
        harness(text=HARNESS_TRACEBACK.replace("\nui/tests/", "\nx/ui/tests/")),
        harness(text=""),
        harness(text=HARNESS_TRACEBACK.replace(": AssertionError", ": Error")),
        harness(text=HARNESS_TRACEBACK + "\n\ntest_x.py:5: Error"),
        # A source line the traceback quotes, not a raised one.
        harness(
            text=HARNESS_TRACEBACK.replace(
                f"E         {REQUEST_FAILED}", f"    allowed = [{REQUEST_FAILED}]"
            )
        ),
        harness(text=HARNESS_TRACEBACK.replace("'request", "request")),
        harness(text=HARNESS_TRACEBACK.replace("CHANGED'", "CHANGEDX'")),
        harness(text=HARNESS_TRACEBACK.replace("CHANGED'", "ABORTED'")),
        harness(text=HARNESS_TRACEBACK.replace("failed: http://", "failed: ")),
        # pytest's diff alone names only the first of several items.
        harness(
            text=HARNESS_TRACEBACK.replace(
                "Left contains one more item:",
                "Left contains 8 more items, first extra item:",
            )
        ),
        harness(text=every_item(FIRST_ITEM, "'console: TypeError: x is null'")),
        harness(text=every_item(FIRST_ITEM, f"{SECOND_ITEM} (again)")),
        harness(text=every_item(FIRST_ITEM, SECOND_ITEM, count=3)),
        harness(
            text="E       AssertionError: 3 page errors, one per line:\n"
            f"E         {FIRST_ITEM}\nE         {SECOND_ITEM}\n\n" + TEARDOWN_END
        ),
        harness(text=every_item(FIRST_ITEM, count=0)),
        listing(CONSOLE_ITEM),
        listing(FIRST_ITEM, CONSOLE_ITEM, CONSOLE_ITEM),
        listing(FIRST_ITEM, CONSOLE_ITEM.replace("CHANGED'", "CHANGEDX'")),
        listing(FIRST_ITEM, CONSOLE_ITEM.replace("CHANGED'", "ABORTED'")),
        listing(FIRST_ITEM, CONSOLE_ITEM.replace("'console: ", "'pageerror: ")),
        listing(FIRST_ITEM, CONSOLE_ITEM.replace("'console", "'x console")),
        listing(FIRST_ITEM, CONSOLE_ITEM.replace("'", "")),
        # A stream that ended with no failed request of its own: the server
        # ended it.
        listing(STREAM_ENDED),
        listing(FIRST_ITEM, STREAM_ENDED),
        listing(STREAM_FAILED, STREAM_ENDED, STREAM_ENDED),
        listing(STREAM_FAILED, STREAM_ENDED.replace("ended", "refused")),
        harness(
            text=every_item(FIRST_ITEM, SECOND_ITEM).replace(
                "one per line:", "one per line: (cut)"
            )
        ),
        harness(text=HARNESS_TRACEBACK.replace("CHANGED'\n", "CHANGED' (cut)\n")),
        # The traceback's source, not a raised line, as a diff's line.
        harness(
            text=HARNESS_TRACEBACK.replace("E         Left contains", "  Left contains")
        ),
        failure(),
    ],
    ids=[
        "bare-text-message",
        "bare-text-raised-line",
        "page-load-raised-line",
        "page-load-second-message-line",
        "page-load-inside-another-error",
        "no-url",
        "no-playwright-call",
        "no-error-class",
        "page-load-other-wrapper",
        "page-load-wrapper-not-first",
        "request-failed-in-a-test-body-assert",
        "harness-as-failure",
        "harness-at-setup",
        "harness-elsewhere",
        "harness-under-another-folder",
        "harness-no-traceback",
        "harness-other-error",
        "harness-not-last",
        "request-failed-source-line",
        "request-failed-unquoted",
        "request-failed-longer-error",
        "request-failed-other-error",
        "request-failed-no-scheme",
        "first-of-several-items",
        "every-item-a-later-one-not",
        "every-item-a-later-one-longer",
        "every-item-fewer-than-counted",
        "every-item-fewer-than-counted-at-the-end",
        "every-item-none-counted",
        "console-line-alone",
        "more-console-lines-than-requests",
        "console-line-longer-error",
        "console-line-other-error",
        "console-line-as-a-page-error",
        "console-line-not-first",
        "console-line-unquoted",
        "a-stream-ended-alone",
        "a-stream-ended-beside-another-request",
        "a-stream-ended-twice-and-failed-once",
        "a-stream-refused",
        "every-item-header-with-text-after",
        "one-item-with-text-after",
        "request-failed-not-raised",
        "empty",
    ],
)
def test_another_failure_is_not_rerun(element):
    args, reason = nc.rerun_args(junit(element), SUMMARY, [])
    assert args is None
    first, *named = reason.splitlines()
    assert first == (
        "1 of 1 failures and errors are not a changed network"
        " (a Playwright net::ERR_NETWORK_CHANGED, or the browser harness's"
        " teardown naming one): no rerun, and the status stays pytest's."
    )
    assert len(named) == 1
    assert named[0].startswith(f"  {ET.fromstring(element).tag} c::t0: ")


def test_the_refusal_names_a_stream_that_ended_with_no_failed_request():
    _, reason = nc.rerun_args(junit(listing(FIRST_ITEM, STREAM_ENDED)), SUMMARY, [])
    assert reason.endswith(f"; first item not a changed network: {STREAM_ENDED}")


def test_one_other_failure_among_changed_networks_is_not_rerun():
    found = junit(
        failure(message=PAGE_LOAD),
        failure(message="TimeoutError: Page.wait_for_function: Timeout"),
        HARNESS,
    )
    args, reason = nc.rerun_args(found, SUMMARY, [])
    assert args is None
    assert reason.startswith("1 of 3 failures and errors are not")


CONFTEST = Path(__file__).parents[1] / "ui" / "tests" / "browser" / "conftest.py"


def teardown_junit(tmp_path, items):
    """The junit.xml pytest writes when the `page` fixture's teardown, run
    from ui/tests/browser/conftest.py's own source after its `try`, finds
    `items` in `page_errors`."""
    tree = ast.parse(CONFTEST.read_text())
    fixture = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "page"
    )
    last_try = max(
        n for n, node in enumerate(fixture.body) if isinstance(node, ast.Try)
    )
    teardown = [ast.unparse(node) for node in fixture.body[last_try + 1 :]]
    assert teardown, "no teardown after the page fixture's try"
    browser = tmp_path / "ui" / "tests" / "browser"
    browser.mkdir(parents=True)
    (tmp_path / "pytest.ini").write_text("")
    (browser / "conftest.py").write_text(
        "import pytest\n\n\n"
        "def _raise_kill(page, guard):\n"
        "    pass\n\n\n"
        "class PageErrors:\n"
        "    def final(self):\n"
        f"        return {items!r}\n\n\n"
        "@pytest.fixture\n"
        "def page():\n"
        "    page_errors = PageErrors()\n"
        "    tab = guard = None\n"
        "    yield None\n"
        + "".join(f"    {line}\n" for node in teardown for line in node.splitlines())
    )
    (browser / "test_x.py").write_text("def test_x(page):\n    pass\n")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            "pytest.ini",
            "-p",
            "no:django",
            "-p",
            "no:xdist",
            "-p",
            "no:cacheprovider",
            "--junitxml",
            "junit.xml",
            "-rfE",
            "ui/tests/browser/test_x.py",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    return (tmp_path / "junit.xml").read_text(), result.stdout


CHANGED = [
    f"request failed: http://localhost:1/{name} net::ERR_NETWORK_CHANGED"
    for name in ("kiosk.js", "app.css", "htmx.min.js")
]


def test_the_harness_teardown_names_every_item_so_all_changed_networks_rerun(
    tmp_path,
):
    """pytest's diff names only the first of several items ("Left contains
    8 more items, first extra item: ..."), so the harness's teardown names
    every one (#373): the real teardown, run by pytest, reruns a run whose
    every item is a changed network."""
    found, log = teardown_junit(tmp_path, CHANGED)
    for item in CHANGED:
        assert repr(item) in found.replace("&apos;", "'")
    args, reason = nc.rerun_args(found, log, [])
    assert reason == ""
    assert args == ["-n", "0", "ui/tests/browser/test_x.py"]


def test_the_harness_teardown_with_a_later_item_not_a_changed_network_starts_no_rerun(
    tmp_path,
):
    found, log = teardown_junit(tmp_path, [*CHANGED, "console: TypeError: x"])
    args, reason = nc.rerun_args(found, log, [])
    assert args is None
    assert reason.startswith("1 of 1 failures and errors are not")


# The page errors one teardown of #366's load run 11 listed: each failed
# request beside Chromium's console line for it.
REAL_366 = [
    "request failed: http://localhost:45757/static/ui/kiosk/derbynet-300.png"
    " net::ERR_NETWORK_CHANGED",
    "console: Failed to load resource: net::ERR_NETWORK_CHANGED",
    "request failed: http://localhost:45757/static/ui/kiosk-now-racing.js"
    " net::ERR_NETWORK_CHANGED",
    "console: Failed to load resource: net::ERR_NETWORK_CHANGED",
]
# A page error run 07 listed after app.js failed to load (366-load-07).
PAGE_ERROR = "pageerror: Cannot read properties of undefined (reading 'modal')"


def test_the_real_teardown_with_console_lines_beside_its_requests_reruns(tmp_path):
    """#366's runs 07, 11 and 15 listed a console line after each failed
    request: the real teardown, run by pytest on run 11's page errors
    alone, reruns. Run 11 itself starts none, since its call failures are
    no changed network (test_the_refusal_names_each_failure_by_its_test)."""
    found, log = teardown_junit(tmp_path, REAL_366)
    args, reason = nc.rerun_args(found, log, [])
    assert reason == ""
    assert args == ["-n", "0", "ui/tests/browser/test_x.py"]


def test_the_real_teardown_with_a_page_error_names_it(tmp_path):
    found, log = teardown_junit(tmp_path, [*REAL_366, PAGE_ERROR])
    args, reason = nc.rerun_args(found, log, [])
    assert args is None
    assert reason.splitlines()[1] == (
        "  error ui.tests.browser.test_x::test_x: failed on teardown with"
        ' "AssertionError: 5 page errors, one per line:; first item not a'
        f" changed network: {PAGE_ERROR!r}"
    )


def test_the_refusal_names_each_failure_by_its_test():
    """The refusal names each failure that is not a changed network, and
    says when its test also failed on one, which pytest writes as a second
    <testcase> of the same name."""
    call = '<failure message="AssertionError: count 0&#10;Actual value: 0"/>'
    found = (
        "<testsuites><testsuite>"
        f'<testcase classname="k" name="test_w[a]">{call}</testcase>'
        f'<testcase classname="k" name="test_w[a]">{listing(*map(repr, REAL_366))}'
        "</testcase>"
        '<testcase classname="k" name="test_v">'
        '<failure message="TimeoutError: x"/></testcase>'
        '<testcase classname="k" name="test_u">'
        f"{listing(CONSOLE_ITEM)}</testcase>"
        f"{failure(message='Error: y')}"
        "</testsuite></testsuites>"
    )
    args, reason = nc.rerun_args(found, SUMMARY, [])
    assert args is None
    assert reason.splitlines() == [
        "4 of 5 failures and errors are not a changed network (a Playwright"
        " net::ERR_NETWORK_CHANGED, or the browser harness's teardown naming"
        " one): no rerun, and the status stays pytest's.",
        "  failure k::test_w[a]: AssertionError: count 0;"
        " its test also failed on a changed network",
        "  failure k::test_v: TimeoutError: x",
        "  failure (no test): Error: y",
        '  error k::test_u: failed on teardown with "AssertionError: assert'
        " ['request fai...WORK_CHANGED'] == []; first item not a changed"
        " network: none, but more console lines than failed requests",
    ]


def test_a_changed_network_in_no_testcase_shares_no_test_with_another_failure():
    """A failure outside every <testcase> has no test to share, so a
    changed network there leaves another such failure named alone."""
    found = (
        "<testsuites><testsuite>"
        f"{failure(message=PAGE_LOAD)}{failure(message='Error: y')}"
        "</testsuite></testsuites>"
    )
    args, reason = nc.rerun_args(found, SUMMARY, [])
    assert args is None
    assert reason.splitlines() == [
        "1 of 2 failures and errors are not a changed network (a Playwright"
        " net::ERR_NETWORK_CHANGED, or the browser harness's teardown naming"
        " one): no rerun, and the status stays pytest's.",
        "  failure (no test): Error: y",
    ]


def test_no_junit_no_parse_no_failure_and_no_summary_are_not_rerun():
    assert nc.rerun_args(None, SUMMARY, []) == (
        None,
        "no junit.xml to read: no rerun.",
    )
    args, reason = nc.rerun_args("<testsuites>", SUMMARY, [])
    assert args is None
    assert reason.startswith("junit.xml does not parse (")
    no_file = "No failed file is named in the summary: rerun the run's own command."
    assert nc.rerun_args(junit("<skipped/>"), SUMMARY, []) == (None, no_file)
    page_load = junit(failure(message=PAGE_LOAD))
    assert nc.rerun_args(page_load, "FAILED test_a.py::t\n", []) == (None, no_file)
    assert nc.rerun_args(page_load, "short test summary info\n= 1 failed =\n", []) == (
        None,
        no_file,
    )


def test_the_rerun_keeps_the_run_s_marks_keywords_and_plugins_only():
    args, _ = nc.rerun_args(
        junit(failure(message=PAGE_LOAD)),
        SUMMARY,
        [
            "-m",
            "browser",
            "-n",
            "4",
            "--count",
            "25",
            "-k",
            "phone",
            "-pno:randomly",
            "-mnot slow",
            "--timeout",
            "60",
            "ui/tests/browser/test_a.py",
            "-p",
        ],
    )
    assert args == [
        "-m",
        "browser",
        "-k",
        "phone",
        "-pno:randomly",
        "-mnot slow",
        "-n",
        "0",
        "ui/tests/browser/test_a.py",
        "ui/tests/browser/test_b.py",
    ]


@pytest.mark.parametrize(
    "status, veth, rerun, flake, expected",
    [
        (1, 3, 0, False, 0),
        (1, 1, 0, False, 0),
        (1, 3, 0, True, 1),
        (1, 0, 0, False, 1),
        (1, None, 0, False, 1),
        (1, 3, 1, False, 1),
        (1, 3, 5, False, 1),
        (3, 3, 1, False, 3),
        (3, None, 0, True, 3),
    ],
)
def test_only_a_clean_rerun_with_veth_lines_passes_a_run(
    status, veth, rerun, flake, expected
):
    assert nc.outcome(status, veth, rerun, flake)[0] == expected


def test_the_outcome_names_the_first_run_the_veth_count_and_the_rerun():
    assert nc.outcome(1, 3, 0, False)[1] == (
        "The first run exited 1, with 3 veth lines in its window; the rerun"
        " passed: the run counts as passed for D101's repeats only (D122),"
        " never for a flake ticket; its failures stay in pytest.log."
    )
    assert nc.outcome(1, 3, 0, True)[1] == (
        "The first run exited 1, with 3 veth lines in its window; the rerun"
        " passed, and --flake-ticket keeps pytest's status 1: a race keeps its"
        " 25 runs (D122)."
    )
    assert nc.outcome(1, None, 0, False)[1] == (
        "The first run exited 1, with no veth count in its window; the rerun"
        " passed, but with no veth lines counted the status stays pytest's 1"
        " (D122)."
    )
    assert nc.outcome(1, 0, 5, False)[1] == (
        "The first run exited 1, with 0 veth lines in its window; the rerun"
        " failed too (exit 5)."
    )


@pytest.mark.parametrize(
    "status, veth, rerun, flake, expected",
    [
        (1, 3, 0, False, 0),
        (1, 1, 0, False, 0),
        (1, 3, 0, True, 1),
        (1, 0, 0, False, 1),
        (1, None, 0, False, 1),
        (1, 3, 1, False, 1),
        (3, None, 0, True, 3),
    ],
)
def test_a_hand_off_step_with_no_load_keeps_d122_s_conditions(
    status, veth, rerun, flake, expected
):
    """D138 amends D122's scope, not its conditions: a hand-off step run
    with no load passes on the same clean rerun with veth lines, and a
    flake ticket keeps pytest's status."""
    assert nc.outcome(status, veth, rerun, flake, no_load=True)[0] == expected


@pytest.mark.parametrize("no_load", [False, True], ids=["load-run", "no-load"])
@pytest.mark.parametrize("status", [0, 2, 3, 4, 5])
def test_only_a_first_run_whose_tests_ran_and_failed_is_passed(status, no_load):
    """pytest exits 1 only when tests ran and some failed; 2 (interrupted),
    3 (internal error), 4 (usage) and 5 (no tests) keep their status
    whatever the rerun does (#506 review)."""
    code, line = nc.outcome(status, 3, 0, False, no_load=no_load)
    assert code == status
    assert line == (
        f"The first run exited {status}, with 3 veth lines in its window; the"
        f" rerun passed, but only a first run that exited 1 (tests ran, some"
        f" failed) is passed: the status stays pytest's {status}."
    )


@pytest.mark.parametrize(
    "run_args",
    [
        ["-x"],
        ["--exitfirst"],
        ["-xv"],
        ["-vx"],
        ["--maxfail", "1"],
        ["--maxfail=2"],
        ["-m", "browser", "-n", "4", "-x"],
    ],
)
def test_a_run_that_stops_early_starts_no_rerun(run_args):
    """-x or --maxfail stops the run before every test ran, so a rerun of
    the files that failed cannot pass it (#506 review: `-x` stopped at a
    flake, and a test that always fails never ran)."""
    args, reason = nc.rerun_args(junit(failure(message=PAGE_LOAD)), SUMMARY, run_args)
    assert args is None
    assert reason == (
        "The run stops at its first failures (-x or --maxfail), so tests it"
        " never ran could fail: no rerun, and the status stays pytest's."
    )


@pytest.mark.parametrize("run_args", [["-k", "x"], ["-v"], ["-p", "xdist"], ["-rx"]])
def test_an_option_that_only_looks_like_x_still_reruns(run_args):
    args, _ = nc.rerun_args(junit(failure(message=PAGE_LOAD)), SUMMARY, run_args)
    assert args is not None


def test_a_hand_off_step_s_pass_names_d138_not_d101_s_repeats():
    assert nc.outcome(1, 3, 0, False, no_load=True)[1] == (
        "The first run exited 1, with 3 veth lines in its window; the rerun"
        " passed: the hand-off step counts as passed (D138, amending D122),"
        " never for a flake ticket; its failures stay in pytest.log."
    )
    assert nc.outcome(1, 3, 0, True, no_load=True)[1] == nc.outcome(1, 3, 0, True)[1]


@pytest.mark.parametrize(
    "run_args",
    [["-p", "no:xdist"], ["-pno:xdist"]],
    ids=["two-words", "one-word"],
)
def test_a_run_without_xdist_reruns_without_n(run_args):
    """`-n 0` beside `-p no:xdist` exits 4, "unrecognized arguments: -n"
    (#373 review); server/README.md names both ways to run without xdist."""
    args, _ = nc.rerun_args(junit(failure(message=PAGE_LOAD)), SUMMARY, run_args)
    assert args == [
        *run_args,
        "ui/tests/browser/test_a.py",
        "ui/tests/browser/test_b.py",
    ]


def test_the_command_line(tmp_path, capsys):
    """rerun-args writes the arguments to a file of their own, and prints
    only a reason; outcome prints its line, then `exit N` (#373 review)."""
    (tmp_path / "junit.xml").write_text(junit(failure(message=PAGE_LOAD)))
    (tmp_path / "pytest.log").write_text(SUMMARY)
    files = [str(tmp_path / "junit.xml"), str(tmp_path / "pytest.log")]
    args_file = tmp_path / "rerun-args"
    command = ["rerun-args", *files, str(args_file)]
    assert nc.main([*command, "--", "-m", "browser", "x.py"]) == 0
    assert capsys.readouterr().out == ""
    assert args_file.read_text() == (
        "-m\nbrowser\n-n\n0\nui/tests/browser/test_a.py\nui/tests/browser/test_b.py\n"
    )
    # The run's arguments may follow with no `--`.
    assert nc.main([*command, "-k", "phone"]) == 0
    assert args_file.read_text().startswith("-k\nphone\n-n\n0\n")
    args_file.unlink()
    none = str(tmp_path / "none")
    assert nc.main(["rerun-args", none, files[1], str(args_file)]) == 1
    assert capsys.readouterr().out == "no junit.xml to read: no rerun.\n"
    assert nc.main(["rerun-args", files[0], none, str(args_file)]) == 1
    assert capsys.readouterr().out.startswith("No failed file is named")
    assert not args_file.exists()

    assert nc.main(["outcome", "1", "3", "0"]) == 0
    out = capsys.readouterr().out
    assert "counts as passed" in out and out.endswith("\nexit 0\n")
    assert nc.main(["outcome", "1", "3", "0", "--flake-ticket"]) == 0
    out = capsys.readouterr().out
    assert "--flake-ticket keeps" in out and out.endswith("\nexit 1\n")
    assert nc.main(["outcome", "2", "", "0"]) == 0
    out = capsys.readouterr().out
    assert "no veth count" in out and out.endswith("\nexit 2\n")
    for options in (["--no-load"], ["--no-load", "--flake-ticket"]):
        assert nc.main(["outcome", "1", "3", "0", *options]) == 0
        out = capsys.readouterr().out
        assert ("hand-off step counts" in out) == (options == ["--no-load"]), options
        assert out.endswith("\nexit 0\n" if len(options) == 1 else "\nexit 1\n")
    assert nc.main(["outcome", "1", "3", "0", "--flake-ticket", "--no-load"]) == 0
    assert capsys.readouterr().out.endswith("\nexit 1\n")

    for wrong in (
        ["outcome", "1", "3", "0", "--flake"],
        ["outcome", "1", "3"],
        ["outcome", "1", "3", "0", "--flake-ticket", "x"],
        ["outcome", "1", "3", "0", "--no-load", "--no-load"],
        ["outcome", "1", "3", "0", "--no-load", "--flake-ticket", "x"],
        ["rerun-args", *files],
        ["status", "1", "3", "0"],
    ):
        assert nc.main(wrong) == 2, wrong
        assert capsys.readouterr().out == ""
    nc.main(["outcome", "1", "3", "0", "--flake"])
    assert "unknown option --flake" in capsys.readouterr().err
    nc.main(["outcome", "1", "3"])
    assert "network_changed.py rerun-args JUNIT LOG" in capsys.readouterr().err


def test_the_script_runs_it(tmp_path):
    """pytest-under-load.sh runs the file as a script, with python3 -I."""
    script = Path(nc.__file__)
    result = subprocess.run(
        ["python3", "-I", str(script), "outcome", "1", "3", "0"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith("\nexit 0\n")
