"""A `wait_for_function` returns a plain value, not a promise (#736 retro).

Playwright awaits a promise the function returns and ends the wait when it
settles, false included, so the wait never retries (the retro PR's probe):
#736's `shows_live` passed a function returning `new Promise(...)` and
passed with a mutant that never showed a frame. Poll `page.evaluate`,
which awaits the promise, as `test_replay_livestream.py`'s `shows_live`
does.

It reads every `wait_for_function` call in the Python files of server/,
none under a dot folder, var/ or node_modules/, its function given first
or as `expression=`: a string, an f-string or a `+` of strings, where a
name the file binds once to such a value, or to a number, stands for that
value. A call whose text holds a
name it can't resolve, such as a parameter, is unread, and READ_BY_HAND
names every such call and what a reader found there.
"""

import ast
import re
from pathlib import Path

SERVER = Path(__file__).resolve().parents[2]

# (file, the unresolved part of the call's text): what a reader found in
# every value it takes. An entry no call needs fails, as an unread call
# with no entry does.
READ_BY_HAND = {
    ("ui/tests/browser/test_checkin.py", "corner"): "a corner name, a value",
    ("ui/tests/browser/test_harness.py", "ready"): (
        "REPLY_POLLS's ready strings, each `() => true` or a plain test"
    ),
    ("ui/tests/browser/test_kiosk_banner.py", "until"): (
        "callers' conditions on MEASURE's m, plain comparisons"
    ),
    ("ui/tests/browser/test_kiosk_ondeck_labels.py", "problems(sel)"): (
        "problems() builds MEASURE(...).flatMap(...), an array"
    ),
    ("ui/tests/browser/test_kiosk_ondeck_labels.py", "master"): "a share, a number",
    (
        "ui/tests/browser/test_kiosk_ondeck_labels.py",
        "(0.15 if page.size == 'phone' else 0.09) * width",
    ): "a number",
    ("ui/tests/browser/test_replay.py", "round(0.1 * 640 * 480 * 30)"): "a number",
    ("ui/tests/browser/test_replay.py", "round(0.1 * width * height * 30)"): (
        "a number"
    ),
    (
        "ui/tests/browser/test_replay.py",
        "page.evaluate('g_recorder.frames_captured()')",
    ): ("a number the page answered"),
    ("ui/tests/browser/test_table_columns.py", "script"): (
        "callers' plain functions, the chart's fields and HEAT_SHAPE"
    ),
}

# Folders of server/ that hold no source of the repo's own.
OUTSIDE = {"var", "node_modules"}

PROMISE = re.compile(r"\basync\b|\bPromise\b|\.then\s*\(|\bfetch\s*\(")
JS_STRING = re.compile(r"'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\"")


class Unread(Exception):
    """A part of the call's text that names no value the file binds."""


def _bindings(tree: ast.AST) -> dict[str, list[ast.expr]]:
    bound: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value:
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                bound.setdefault(target.id, []).append(value)
    return bound


def _text(node: ast.expr, bound: dict, seen: tuple[str, ...] = ()) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str | int | float):
        return str(node.value)
    if isinstance(node, ast.JoinedStr):
        return "".join(
            _text(v.value if isinstance(v, ast.FormattedValue) else v, bound, seen)
            for v in node.values
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _text(node.left, bound, seen) + _text(node.right, bound, seen)
    if (
        isinstance(node, ast.Name)
        and node.id not in seen
        and len(bound.get(node.id, [])) == 1
    ):
        return _text(bound[node.id][0], bound, (*seen, node.id))
    raise Unread(ast.unparse(node))


def read_waits(source: str) -> tuple[list[str], list[str]]:
    """The calls whose function text is async or names a promise, and the
    unresolved part of each call this can't read."""
    tree = ast.parse(source)
    bound = _bindings(tree)
    found, unread = [], []
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "wait_for_function"
    ]
    for node in sorted(calls, key=lambda call: (call.lineno, call.col_offset)):
        given = node.args[0] if node.args else None
        given = next((k.value for k in node.keywords if k.arg == "expression"), given)
        if given is None:
            unread.append(ast.unparse(node))
            continue
        try:
            text = _text(given, bound)
        except Unread as part:
            unread.append(str(part))
            continue
        if PROMISE.search(JS_STRING.sub("''", text)):
            found.append(f"{node.lineno}: {ast.unparse(node)}")
    return found, unread


def test_a_function_that_returns_a_promise_is_found():
    source = '''
SHOWS_LIVE = """([w, h]) => new Promise((resolve) => resolve(true))"""
SHOWS = "() => new Promise(r => r(false))"
READY = "() => window.ready"
WIDTH = 640
page.wait_for_function(SHOWS_LIVE, arg=[1, 2])
page.wait_for_function("async () => (await fetch('/x')).ok")
page.wait_for_function(f"() => fetch('/{WIDTH}').then(r => r.ok)")
page.wait_for_function(f"({SHOWS})()")
page.wait_for_function(expression=SHOWS)
page.wait_for_function("() => fetch" + "('/x')")
page.wait_for_function(READY)
page.wait_for_function("() => document.title == 'async Promise'")
page.wait_for_function(f"() => innerWidth > {WIDTH}")

def local():
    waiting = "() => new Promise(r => r(false))"
    page.wait_for_function(waiting)
'''
    found, unread = read_waits(source)
    assert [line.split(":")[0] for line in found] == [
        "6",
        "7",
        "8",
        "9",
        "10",
        "11",
        "18",
    ]
    assert unread == []


def test_a_name_with_no_single_value_is_unread():
    source = """
def wait(page, js, n):
    page.wait_for_function(js)
    page.wait_for_function(f"() => count() > {n}")
    page.wait_for_function(f"() => {n * 2}")
TWICE = "a"
TWICE = "b"
page.wait_for_function(TWICE)
page.wait_for_function()
"""
    assert read_waits(source) == (
        [],
        ["js", "n", "n * 2", "TWICE", "page.wait_for_function()"],
    )


def test_no_wait_for_function_waits_on_a_promise():
    found, unread = [], set()
    for path in sorted(SERVER.rglob("*.py")):
        name = str(path.relative_to(SERVER))
        if any(part.startswith(".") or part in OUTSIDE for part in Path(name).parts):
            continue
        source = path.read_text()
        if "wait_for_function" not in source:
            continue
        waits, parts = read_waits(source)
        found += [f"{name}:{line}" for line in waits]
        unread |= {(name, part) for part in parts}
    assert found == [], (
        "wait_for_function ends when a returned promise settles, false "
        "included, so it never retries: poll page.evaluate, which awaits it, "
        "as test_replay_livestream.py's shows_live does (#736 retro)"
    )
    assert sorted(unread - READ_BY_HAND.keys()) == [], (
        "these calls hold a name this reads no value for: read each value it "
        "takes and add it to READ_BY_HAND with what you found"
    )
    assert sorted(READ_BY_HAND.keys() - unread) == [], "an entry no call needs"
