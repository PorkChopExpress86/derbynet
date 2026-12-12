"""A browser test's `wait_for_function` returns a plain value, not a promise
(#736 retro).

Playwright awaits a promise the function returns and ends the wait when it
settles, false included, in Chromium and WebKit alike, so the wait never
retries: #736's `shows_live` passed a function returning `new Promise(...)`
and passed with a mutant that never showed a frame. Poll `page.evaluate`,
which awaits the promise, as `test_replay_livestream.py`'s `shows_live`
does.

It reads the function's text where the call gives it: a string, an
f-string's literal parts, or a name the file binds to a string.
"""

import ast
import re
from pathlib import Path

BROWSER = Path(__file__).resolve().parent / "browser"


def promise_waits(source: str) -> list[str]:
    """Each `.wait_for_function(...)` whose function text is async or
    names a promise."""
    tree = ast.parse(source)
    strings: dict[str, str] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    strings[target.id] = strings.get(target.id, "") + node.value.value
    found = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "wait_for_function"
            and node.args
        ):
            continue
        given = node.args[0]
        if isinstance(given, ast.Constant) and isinstance(given.value, str):
            text = given.value
        elif isinstance(given, ast.JoinedStr):
            text = "".join(
                part.value for part in given.values if isinstance(part, ast.Constant)
            )
        elif isinstance(given, ast.Name):
            text = strings.get(given.id, "")
        else:
            continue
        if re.search(r"\basync\b|\bPromise\b|\.then\s*\(", text):
            found.append(f"{node.lineno}: {ast.unparse(node)}")
    return found


def test_a_function_that_returns_a_promise_is_found():
    source = '''
SHOWS_LIVE = """([w, h]) => new Promise((resolve) => resolve(true))"""
READY = "() => window.ready"
page.wait_for_function(SHOWS_LIVE, arg=[1, 2])
page.wait_for_function("async () => (await fetch('/x')).ok")
page.wait_for_function(f"() => fetch('/{path}').then(r => r.ok)")
page.wait_for_function(READY)
page.wait_for_function("() => document.title == 'Async'")
page.wait_for_function(f"() => count() > {n}")
page.wait_for_function(made_elsewhere)

def local():
    waiting = "() => new Promise(r => r(false))"
    page.wait_for_function(waiting)
'''
    assert promise_waits(source) == [
        "4: page.wait_for_function(SHOWS_LIVE, arg=[1, 2])",
        "5: page.wait_for_function(\"async () => (await fetch('/x')).ok\")",
        "6: page.wait_for_function(f\"() => fetch('/{path}').then(r => r.ok)\")",
        "14: page.wait_for_function(waiting)",
    ]


def test_no_browser_test_waits_on_a_promise():
    found = [
        f"{path.name}:{line}"
        for path in sorted(BROWSER.glob("*.py"))
        for line in promise_waits(path.read_text())
    ]
    assert found == [], (
        "wait_for_function ends when a returned promise settles, false "
        "included, so it never retries: poll page.evaluate, which awaits it, "
        "as test_replay_livestream.py's shows_live does (#736 retro)"
    )
