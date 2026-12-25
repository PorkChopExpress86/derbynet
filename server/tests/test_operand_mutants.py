"""tools/operand_mutants.py lists the operand mutations of a diff's
`min()`, `max()`, `clamp()` and conditions (#283 retro)."""

import ast
import re
import subprocess
from pathlib import Path

import pytest

from tools import operand_mutants as om

ROOT = Path(__file__).resolve().parents[2]


def listed(diff: str) -> list[tuple[int, str, str, str]]:
    return [(m.line, m.kind, m.old, m.new) for m in om.mutants(diff)]


def test_283s_caps_list_each_operand_alone():
    """`min(1em, 2.85vw)` replaced by `2.85vw` alone is the mutant #283's
    first rounds missed (r01 in #287)."""
    diff = (
        "+++ b/server/ui/static/ui/kiosk.css\n"
        "@@ -372,0 +373 @@\n"
        "+  .k-deck th:not(.k-divider) { padding: 0 .5vw; "
        "font-size: min(1em, 2.85vw); }\n"
    )
    assert listed(diff) == [
        (373, "min", "min(1em, 2.85vw)", "1em"),
        (373, "min", "min(1em, 2.85vw)", "2.85vw"),
    ]


def test_a_clamp_lists_each_bound_dropped_and_its_nested_call():
    diff = (
        "+++ b/a.css\n@@ -1 +1 @@\n"
        "+.t { font-size: clamp(1.75rem, min(9vh, 11vw), 8rem); }\n"
    )
    assert [m[3] for m in listed(diff)] == [
        "min(9vh, 11vw)",
        "max(1.75rem, min(9vh, 11vw))",
        "min(min(9vh, 11vw), 8rem)",
        "9vh",
        "11vw",
    ]


@pytest.mark.parametrize(
    ("call", "news"),
    [
        ("max(xs, key=f)", []),
        ("max(a, b, key=f)", ["a", "b"]),
        ("min(a, b)", ["a", "b"]),
        # A comma in the key's lambda splits no operand.
        ("max(xs, key=lambda a, b: a)", []),
        ("min(a, b, default=0)", ["a", "b"]),
        ("max(a, *xs)", []),
        ("max(a, b, *xs)", ["a", "b"]),
        ("max(a, b, **kw)", ["a", "b"]),
        ("min(a + b, c)", ["(a + b)", "c"]),
        ("min(a.b, c[0], f(d), 's', None)", ["a.b", "c[0]", "f(d)", "'s'", "None"]),
        ("max(1, [2])", ["(1)", "([2])"]),
    ],
)
def test_a_python_call_lists_only_its_positional_operands(call, news):
    """#417 retro's `max(holders, key=lambda node: node.lineno)` listed
    `key=lambda node: node.lineno`, and `return key=...` did not parse
    (#449)."""
    diff = f"+++ b/t.py\n@@ -1 +1 @@\n+x = {call}\n"
    assert [(m.kind, m.old, m.new) for m in om.mutants(diff)] == [
        (call[:3], call, new) for new in news
    ]


@pytest.mark.parametrize(
    ("path", "line", "olds"),
    [
        ("a.js", "x = Math.max(a, b);", ["Math.max(a, b)"] * 2),
        ("t.py", "x = self.items.max(a + b, c)", ["self.items.max(a + b, c)"] * 2),
        ("a.js", "x = f().max(a, b);", []),
        ("t.py", "x = xs[0].min(a, b)", []),
    ],
)
def test_a_call_on_a_receiver_is_replaced_with_its_receiver(path, line, olds):
    """`Math.max(a, b)` with `max(a, b)` replaced read `Math.a`, and
    `obj.max(a + b, c)` read `obj.(a + b)`, which does not parse (#449)."""
    diff = f"+++ b/{path}\n@@ -1 +1 @@\n+{line}\n"
    assert [m.old for m in om.mutants(diff)] == olds


def test_a_call_in_a_python_string_that_is_no_python_lists_each_operand():
    """CSS in a Python string, as a browser test keeps it."""
    diff = '+++ b/t.py\n@@ -1 +1 @@\n+CSS = ".t { width: min(1em, 2vw); }"\n'
    assert [m.new for m in om.mutants(diff)] == ["1em", "2vw"]


@pytest.mark.parametrize(
    ("line", "news"),
    [
        # race_day_screens.py's SCROLL_TO, as it reads there.
        ('S = "Math.max(0, ...stuck.map(x => x.top))"', []),
        ('S = "Math.max(0, ...[a, b])"', []),
        ('S = "Math.max(a, b, ...xs)"', ["a", "b"]),
    ],
)
def test_a_spread_in_a_python_string_is_no_operand(line, news):
    """JavaScript in a Python string, as `server/tools/race_day_screens.py`
    keeps it: `...stuck.map(...)` is no JavaScript expression, and its
    mutant would read as KILLED for want of parsing (#449). `...[a, b]`
    parses as a Python subscript of `...`, so it is skipped there too."""
    diff = f"+++ b/t.py\n@@ -1 +1 @@\n+{line}\n"
    assert [m.new for m in om.mutants(diff)] == news


@pytest.mark.parametrize("path", ["a.js", "t.py", "a.css"])
def test_a_call_right_after_a_minus_lists_nothing(path):
    """`CALL` skips a call after `-`, so `x-max(` in CSS is no call; so is
    `-max(a, b)` (#449)."""
    diff = f"+++ b/{path}\n@@ -1 +1 @@\n+x = -max(a, b)\n"
    assert om.mutants(diff) == []


@pytest.mark.parametrize(
    ("path", "line", "news"),
    [
        ("a.js", "x = Math.max(a, key = f);", ["a", "key = f"]),
        ("a.css", ".t { width: max(1em, 2vw); }", ["1em", "2vw"]),
        ("a.css", ".t { width: min(1em); }", []),
        ("a.css", ".t { width: clamp(1em, 2vw); }", []),
        ("a.js", "x = Math.max(0, ...xs);", []),
        ("a.js", "x = Math.max(a, b, ...xs);", ["a", "b"]),
    ],
)
def test_a_javascript_or_css_call_lists_each_operand_of_two_or_more(path, line, news):
    """Neither language has a named argument, so each operand counts:
    JavaScript's `key = f` is an assignment, which stands where the call
    stood (#449). A clamp() with no three operands lists nothing, and a
    spread is no operand."""
    diff = f"+++ b/{path}\n@@ -1 +1 @@\n+{line}\n"
    assert [m.new for m in om.mutants(diff)] == news


# One sample of each expression ast has, as a call takes it for an argument.
SAMPLES = [
    (ast.BoolOp, "a or b"),
    (ast.NamedExpr, "y := 1"),
    (ast.BinOp, "a + b"),
    (ast.UnaryOp, "-a"),
    (ast.Lambda, "lambda p, q=1: p"),
    (ast.IfExp, "a if c else b"),
    (ast.Dict, "{1: 2, **d}"),
    (ast.Set, "{1, 2}"),
    (ast.ListComp, "[i for i in xs]"),
    (ast.SetComp, "{i for i in xs}"),
    (ast.DictComp, "{i: j for i, j in xs}"),
    (ast.GeneratorExp, "(i for i in xs)"),
    (ast.Await, "await a"),
    (ast.Yield, "(yield a)"),
    (ast.YieldFrom, "(yield from xs)"),
    (ast.Compare, "a < b < c"),
    (ast.Call, "f(a, *b, k=1)"),
    (ast.JoinedStr, 'f"{a!r:>{w}}, b"'),
    (ast.TemplateStr, 't"{a}"'),
    (ast.Constant, "1"),
    (ast.Constant, "1.5"),
    (ast.Constant, "'s, t'"),
    (ast.Constant, "'s' 't'"),
    (ast.Constant, "None"),
    (ast.Constant, "..."),
    (ast.Attribute, "a.b"),
    (ast.Subscript, "a[1:2, ::3]"),
    (ast.Name, "a"),
    (ast.List, "[1, *xs]"),
    (ast.Tuple, "(1, 2)"),
]
NO_ARGUMENT = {
    ast.Starred: "each argument list below takes `*xs`",
    ast.Slice: "only in a subscript",
    ast.FormattedValue: "only in an f-string",
    ast.Interpolation: "only in a t-string",
}
ARGUMENT_LISTS = [
    "{s}, z",
    "z, {s}",
    "z, {s}, w",
    "{s}, key=f",
    "{s}, z, key=lambda p, q: p",
    "{s}, *zs",
    "{s}, z, *zs",
    "*zs, {s}, z",
    "{s}, z, **kw",
]
# CALL takes `-max(` for a CSS name such as `x-max(`, so the minus is spaced.
HOSTS = [
    "x = {}",
    "x = - {}",
    "x = {} ** 2",
    "x = {}.real",
    "x = {}[0]",
    "x = {}(0)",
    "x = g({})",
    "x = obj.{}",
    "x = obj.items.{}",
]


def test_the_samples_hold_each_expression_ast_has():
    assert {cls for cls, _ in SAMPLES} | set(NO_ARGUMENT) == set(
        ast.expr.__subclasses__()
    )
    for cls, sample in SAMPLES:
        assert type(ast.parse(f"f({sample})", mode="eval").body.args[0]) is cls


def is_max(node: ast.AST) -> bool:
    """`max(...)`, or `max` called on a receiver."""
    return isinstance(node, ast.Call) and (
        getattr(node.func, "id", None) == "max"
        or getattr(node.func, "attr", None) == "max"
    )


class Stand(ast.NodeTransformer):
    """The tree with the `max()` call replaced by one of its arguments."""

    def __init__(self, arg: ast.expr):
        self.arg = arg

    def visit_Call(self, node):
        if is_max(node):
            return self.arg
        return self.generic_visit(node)


def test_each_python_operand_stands_where_the_call_stood():
    """Python's own parser is the oracle (#449): for each expression
    form, at each place in an argument list beside a keyword, `*` and
    `**`, under each host, the listing offers exactly the call's
    positional arguments when it has two or more, and the line with the
    call replaced by each parses to the tree with the call replaced by
    that argument. An argument led by `...` is none, since no max() can
    order an Ellipsis (a spread has its own test)."""
    wrong = []
    for _, sample in SAMPLES:
        for args in ARGUMENT_LISTS:
            call = "max(" + args.format(s=sample) + ")"
            for host in HOSTS:
                line = host.format(call)
                tree = ast.parse(line)
                node = next(n for n in ast.walk(tree) if is_max(n))
                operands = [
                    a
                    for a in node.args
                    if not isinstance(a, ast.Starred)
                    and not ast.get_source_segment(line, a).startswith("...")
                ]
                expected = operands if len(operands) > 1 else []
                found = [
                    m for m in om.line_mutants("t.py", line, True) if m[0] == "max"
                ]
                if len(found) != len(expected):
                    wrong.append((line, [m[2] for m in found]))
                    continue
                for (_, old, new), arg in zip(found, expected, strict=True):
                    mutated = line.replace(old, new)
                    want = ast.dump(Stand(arg).visit(ast.parse(line)))
                    try:
                        got = ast.dump(ast.parse(mutated))
                    except SyntaxError:
                        got = "SyntaxError"
                    if old != ast.get_source_segment(line, node) or got != want:
                        wrong.append((line, mutated))
    assert wrong == [], f"{len(wrong)} wrong, first: {wrong[:5]}"


def test_conditions_and_each_top_level_operand():
    diff = (
        "+++ b/t.py\n"
        "@@ -10,0 +11,3 @@\n"
        "+    held = [x for x in labels if rows[x](1, 2)]\n"
        "+    if a and (b or c):\n"
        "+  const rows = [...q()].filter(tr => !tr.x && tr.id);\n"
    )
    assert listed(diff) == [
        (11, "condition", "rows[x](1, 2)", "True"),
        (11, "condition", "rows[x](1, 2)", "False"),
        (12, "condition", "a and (b or c)", "True"),
        (12, "condition", "a and (b or c)", "False"),
        (12, "operand", "a", "True"),
        (12, "operand", "a", "False"),
        (12, "operand", "(b or c)", "True"),
        (12, "operand", "(b or c)", "False"),
        (13, "filter", "tr => !tr.x && tr.id", "tr => true"),
        (13, "filter", "tr => !tr.x && tr.id", "tr => false"),
        (13, "operand", "!tr.x", "true"),
        (13, "operand", "!tr.x", "false"),
        (13, "operand", "tr.id", "true"),
        (13, "operand", "tr.id", "false"),
    ]


def test_a_javascript_listener_is_renamed_so_it_never_fires():
    """#344's review found an untested pointercancel listener, and guards
    that htmx made moot survived round after round (#344 retro)."""
    diff = (
        "+++ b/server/ui/static/ui/kiosks.js\n"
        "@@ -1,0 +1,4 @@\n"
        '+board.addEventListener("htmx:beforeSwap", (e) => {\n'
        "+  htmx.on('htmx:afterRequest', f);\n"
        "+  el.addEventListener(`pointercancel`, g, {once: true});\n"
        "+  x.on(name, g);\n"
    )
    assert listed(diff) == [
        (1, "listener", '"htmx:beforeSwap"', '"never-htmx:beforeSwap"'),
        (2, "listener", "'htmx:afterRequest'", "'never-htmx:afterRequest'"),
        (3, "listener", "`pointercancel`", "`never-pointercancel`"),
    ]


def test_a_python_on_call_is_no_listener():
    """Playwright's `page.on("request", ...)` in a test helper is Python."""
    diff = (
        '+++ b/ui/tests/browser/test_x.py\n@@ -1,0 +1 @@\n+page.on("request", seen)\n'
    )
    assert listed(diff) == []


def test_each_old_text_is_on_its_line_and_removed_lines_are_skipped():
    diff = (
        "+++ b/x.js\n"
        "@@ -1,2 +1,2 @@\n"
        "-if (old) {}\n"
        " keep();\n"
        "+if (x > Math.max(a, b)) {}\n"
    )
    found = om.mutants(diff)
    assert {m.line for m in found} == {2}
    for m in found:
        assert m.old in "if (x > Math.max(a, b)) {}"


def test_a_python_script_with_no_extension_is_read_as_python(tmp_path):
    """#320's `plan/bin/affected-tests` has no `.py`: the tool read it as
    JavaScript, listed `if (module, name) in seen:` as a condition of
    `module, name`, and missed each Python `if`, so every condition was
    listed by hand (#320 retro). Its shebang names Python."""
    script = tmp_path / "plan" / "bin" / "tool"
    script.parent.mkdir(parents=True)
    script.write_text("#!/usr/bin/env python3\nif (module, name) in seen:\n")
    # Neither Python nor shell, so read one line at a time as JavaScript.
    hook = "#!/usr/bin/env node\nif (x) {}\necho [n for n in seen if n]\n"
    (tmp_path / "plan" / "bin" / "hook").write_text(hook)
    diff = (
        "+++ b/plan/bin/tool\n@@ -1,0 +2 @@\n+if (module, name) in seen:\n"
        "+++ b/plan/bin/hook\n@@ -1,0 +2,2 @@\n"
        "+if (x) {}\n+echo [n for n in seen if n]\n"
    )
    found = [(m.path, m.old, m.new) for m in om.mutants(diff, tmp_path)]
    assert found == [
        ("plan/bin/tool", "(module, name) in seen", "True"),
        ("plan/bin/tool", "(module, name) in seen", "False"),
        ("plan/bin/hook", "x", "true"),
        ("plan/bin/hook", "x", "false"),
    ]
    # With no tree to read, a file with no extension is no Python.
    assert [m.new for m in om.mutants(diff)][:2] == ["true", "false"]


def test_javascript_in_a_python_if_keeps_its_mutants():
    """A browser test's `if page.evaluate("...")` line holds JavaScript in a
    string: the Python condition is listed, and the JavaScript filter's
    mutants too, but not the Python `if` read as JavaScript (#340 review)."""
    line = 'if page.evaluate("() => items.filter(x => x.a && x.b).length"):'
    diff = f"+++ b/t.py\n@@ -1,0 +1 @@\n+{line}\n"
    found = [(m.kind, m.old, m.new) for m in om.mutants(diff)]
    call = 'page.evaluate("() => items.filter(x => x.a && x.b).length")'
    assert found == [
        ("condition", call, "True"),
        ("condition", call, "False"),
        ("filter", "x => x.a && x.b", "x => true"),
        ("filter", "x => x.a && x.b", "x => false"),
        ("operand", "x.a", "true"),
        ("operand", "x.a", "false"),
        ("operand", "x.b", "true"),
        ("operand", "x.b", "false"),
    ]


def added_at(path: str, needle: str) -> str:
    """A diff that adds the one line of the repository's `path` holding
    `needle`."""
    lines = om.read(ROOT / path).split("\n")
    [n] = [i for i, line in enumerate(lines, 1) if needle in line]
    return f"+++ b/{path}\n@@ -{n - 1},0 +{n} @@\n+{lines[n - 1]}\n"


def test_a_comprehension_s_if_is_python_and_a_browser_test_s_string_javascript():
    """heats.py's `next((n for n, r, h, _ in index if (r, h) == current), 0)`
    listed `r, h -> true` and `r, h -> false`, JavaScript spliced into
    Python, which `mutate.py --listed` refused (#468). Its comprehension's
    condition is listed by AST only, and a browser test's JavaScript `if (`
    in a string keeps its mutants."""
    heats = added_at("server/racing/services/heats.py", "index if (r, h) == current")
    assert [(m.kind, m.old, m.new) for m in om.mutants(heats, ROOT)] == [
        ("condition", "(r, h) == current", "True"),
        ("condition", "(r, h) == current", "False"),
    ]
    slideshow = added_at(
        "server/ui/tests/browser/test_kiosk_slideshow.py", "slides at the change"
    )
    assert [(m.kind, m.old, m.new) for m in om.mutants(slideshow, ROOT)] == [
        ("condition", "slides.length !== 1", "true"),
        ("condition", "slides.length !== 1", "false"),
    ]


def test_a_javascript_if_in_a_python_file_is_read_only_inside_a_string(tmp_path):
    """By AST, a JavaScript `if (` in a Python file is listed inside a
    string, a triple-quoted one's inner line, an f-string's text and a
    bytes literal too, and not in code: a comprehension's `if (`, a Python
    `if (`, a comment outside a literal, an f-string's `{...}` field, or a
    ternary's `if (` right after a string's closing quote (#468). ast's
    columns count UTF-8 bytes, so the `é`s before line 7's string leave it
    holding its `if (`. A line the diff adds past the file's end is read by
    line, as with no tree."""
    text = (
        "seen = [n for n in xs if (n, 1) in done]\n"
        "if (a, b) in seen:  # if (c) in a comment\n"
        '    é = page.evaluate("() => { if (ok && ready) go(); }")\n'
        'JS = """\n'
        "  if (é && b) stop();\n"
        '"""\n'
        'ééééé = "if (k) x"\n'
        'y = f"{z if (q) else w} if (v) run()"\n'
        'raw = b"if (u) go()"\n'
        'y2 = "x"if (t) else "z"\n'
    )
    (tmp_path / "t.py").write_text(text)
    diff = "+++ b/t.py\n@@ -0,0 +1,10 @@\n" + "".join(
        f"+{line}\n" for line in text.splitlines()
    )
    diff += "@@ -11,0 +12 @@\n+if (late) {}\n"
    found = om.mutants(diff, tmp_path)
    javascript = [(m.line, m.old, m.new) for m in found if m.new in ("true", "false")]
    assert javascript == [
        (3, "ok && ready", "true"),
        (3, "ok && ready", "false"),
        (3, "ok", "true"),
        (3, "ok", "false"),
        (3, "ready", "true"),
        (3, "ready", "false"),
        (5, "é && b", "true"),
        (5, "é && b", "false"),
        (5, "é", "true"),
        (5, "é", "false"),
        (5, "b", "true"),
        (5, "b", "false"),
        (7, "k", "true"),
        (7, "k", "false"),
        (8, "v", "true"),
        (8, "v", "false"),
        (9, "u", "true"),
        (9, "u", "false"),
        (12, "late", "true"),
        (12, "late", "false"),
    ]
    # The Python conditions are still listed, by AST.
    python = {(m.line, m.old) for m in found if m.new in ("True", "False")}
    assert python == {
        (1, "(n, 1) in done"),
        (2, "(a, b) in seen"),
        (8, "q"),
        (10, "t"),
    }


def test_the_string_rule_s_limits_a_concatenation_s_comment_and_no_tree(tmp_path):
    """A comment between the parts of an implicitly concatenated string
    sits inside the literal's span, so its `if (` is listed as JavaScript.
    A file with no tree keeps the line rule, so a comprehension's `if (`
    is listed as JavaScript beside its Python condition (#468)."""
    (tmp_path / "cat.py").write_text('x = ("a"  # if (c) go\n     "b")\n')
    diff = '+++ b/cat.py\n@@ -0,0 +1 @@\n+x = ("a"  # if (c) go\n'
    assert [(m.line, m.kind, m.old, m.new) for m in om.mutants(diff, tmp_path)] == [
        (1, "condition", "c", "true"),
        (1, "condition", "c", "false"),
    ]
    line = "seen = [n for n in xs if (n, 1) in done]"
    (tmp_path / "bad.py").write_text(f"{line}\ndef (:\n")
    diff = f"+++ b/bad.py\n@@ -0,0 +1 @@\n+{line}\n"
    assert [(m.line, m.kind, m.old, m.new) for m in om.mutants(diff, tmp_path)] == [
        (1, "condition", "(n, 1) in done", "True"),
        (1, "condition", "(n, 1) in done", "False"),
        (1, "condition", "n, 1", "true"),
        (1, "condition", "n, 1", "false"),
    ]


def test_a_python_file_on_disk_lists_every_condition_and_operand_by_ast(tmp_path):
    """#336's round-1 survivors sat in a `return a and b` split over lines
    (`is_docstring`), a multi-line `if not (...)` (`marks_only`) and an
    `or` inside `any(...)` (`reads_doc`), which the line reader skips, so
    they were listed by hand, and some never (#336 retro). By AST each is
    listed with the span `tools/mutate.py --listed` replaces."""
    text = (
        "def is_doc(node):\n"
        "    return isinstance(node, Expr) and isinstance(node.value, Constant) \\\n"
        "        and isinstance(node.value.value, str)\n"
        "\n"
        "\n"
        "def old(a, b):\n"
        "    return a if a and b else b\n"
        "\n"
        "\n"
        "def wait(q):\n"
        "    while q and not (q[0] or\n"
        "                     q[1]):\n"
        "        q.pop()\n"
        "    return 1 if q else 0\n"
        "    return [x for x in q if x]\n"
        "    while True:\n"
        "        break\n"
    )
    (tmp_path / "t.py").write_text(text)
    lines = text.splitlines()
    diff = "+++ b/t.py\n@@ -0,0 +1,3 @@\n" + "".join(f"+{x}\n" for x in lines[:3])
    diff += "@@ -9,0 +10,8 @@\n" + "".join(f"+{x}\n" for x in lines[9:])
    found = om.mutants(diff, tmp_path)
    for m in found:
        assert text[m.span[0] : m.span[1]] == m.old, m
    # `while True` made true changes nothing, so only its False is listed.
    assert [(m.kind, m.old, m.new) for m in found if m.line == 16] == [
        ("condition", "True", "False")
    ]
    found = [m for m in found if m.line != 16 and m.kind != "call"]
    assert [(m.line, m.kind, m.old, m.new) for m in found][::2] == [
        (2, "operand", "isinstance(node, Expr)", "True"),
        (2, "operand", "isinstance(node.value, Constant)", "True"),
        (3, "operand", "isinstance(node.value.value, str)", "True"),
        (11, "condition", "q and not (q[0] or\n                     q[1])", "True"),
        (11, "operand", "q", "True"),
        (11, "operand", "not (q[0] or\n                     q[1])", "True"),
        (11, "operand", "q[0]", "True"),
        (12, "operand", "q[1]", "True"),
        (14, "condition", "q", "True"),
        (15, "condition", "x", "True"),
    ]
    assert {m.new for m in found[1::2]} == {"False"}
    assert str(found[6]) == "t.py:11  condition  q and not (q[0] or q[1])  ->  True"
    assert 7 not in {m.line for m in found}, "line 7's condition is on no added line"


def calls_of(tmp_path, path: str) -> list[tuple[int, str, str]]:
    """The `call` mutants of a module of calls written at `path`, all of its
    lines but the last added."""
    text = """\
import sys


async def wake(self, hub, parser):
    self._woken.notify_all()
    await hub.leave()
    hub.send(
        "race",
    )
    topics = hub.topics()
    print("woken")
    parser.add_argument("--fill")
    sys.path.append("tools")
    "a string alone"
    (hub.last())
    hub.kept()
"""
    (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / path).write_text(text)
    lines = text.splitlines()[:-1]
    diff = f"+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n"
    diff += "".join(f"+{x}\n" for x in lines)
    found = [m for m in om.mutants(diff, tmp_path) if m.kind == "call"]
    assert [text[m.span[0] : m.span[1]] for m in found] == [m.old for m in found]
    return [(m.line, m.old, m.new) for m in found]


def test_a_call_made_as_a_statement_is_taken_out(tmp_path):
    """#818's `self._woken.notify_all()` was on no list, and review found that
    every test passed without it, which cost a fix round (the joint retro of
    #815 to #850). What only prints or builds a parser is left out."""
    assert calls_of(tmp_path, "app/hub.py") == [
        (5, "self._woken.notify_all()", "pass"),
        (6, "await hub.leave()", "pass"),
        (7, 'hub.send(\n        "race",\n    )', "pass"),
        (15, "(hub.last())", "pass"),
    ]


@pytest.mark.parametrize("path", ["tests/helpers.py", "tests/test_hub.py"])
def test_a_test_module_s_calls_are_left_in(tmp_path, path):
    assert calls_of(tmp_path, path) == []


def operand_mutants_of(tmp_path, path: str) -> set[tuple[int, str, str]]:
    """The operand mutants of a test with asserts and an `if`, every line
    added, written at `path`."""
    text = (
        "def test_x(a, b, c):\n"
        "    assert a and (b or c)\n"
        "    if a and b:\n"
        "        pass\n"
        "    assert a or c\n"
    )
    (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / path).write_text(text)
    lines = text.splitlines()
    diff = f"+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n"
    diff += "".join(f"+{x}\n" for x in lines)
    found = om.mutants(diff, tmp_path)
    return {(m.line, m.old, m.new) for m in found if m.kind == "operand"}


def every_operand() -> set[tuple[int, str, str]]:
    """operand_mutants_of()'s operands, each made True and made False."""
    olds = {2: ("a", "b or c", "b", "c"), 3: ("a", "b"), 5: ("a", "c")}
    return {
        (line, old, new)
        for line, names in olds.items()
        for old in names
        for new in ("True", "False")
    }


@pytest.mark.parametrize(
    "path",
    [
        "test_t.py",
        "app/t_test.py",
        "app/conftest.py",
        "app/tests/replay.py",
    ],
)
def test_a_test_module_s_assert_and_operand_is_made_false_only(tmp_path, path):
    """In a passing test each operand of an assert's `and` is true, so made
    True it changes nothing: #500's `assert raced.exists() and
    unraced.exists()` and `assert racers and heats` listed such mutants,
    which could not die (#500 retro). An `or` inside the `and`, an
    assert's own `or`, and an `and` in an `if` keep both."""
    assert operand_mutants_of(tmp_path, path) == every_operand() - {
        (2, "a", "True"),
        (2, "b or c", "True"),
    }


@pytest.mark.parametrize("path", ["tools/race_day_screens.py", "app/testing.py"])
def test_an_assert_outside_the_tests_keeps_both(tmp_path, path):
    """A tool's assert can fail, as race_day_screens.py's check of a reply
    can, so each operand made True can die (PR #517's review)."""
    assert operand_mutants_of(tmp_path, path) == every_operand()


def test_a_line_mutant_on_disk_has_its_span_where_its_text_is_once(tmp_path):
    """--listed replaces a line mutant at its span: none when its text is
    on its line twice, or when the diff names a line past the file's end,
    and a stylesheet comment's call is no mutant. A file that is no Python
    is read by line, even where its text parses as Python."""
    css = (
        ".a { font-size: min(1em, 2vw); }\n"
        "/* was min(1em, 3vw) */ .b { width: max(1px, 2px) max(1px, 2px); }\n"
    )
    (tmp_path / "a.css").write_text(css)
    (tmp_path / "notes.txt").write_text("seen = [n for n in seen if n]\n")
    diff = "+++ b/a.css\n@@ -0,0 +1,2 @@\n" + "".join(
        f"+{x}\n" for x in css.splitlines()
    )
    diff += "@@ -2,0 +5 @@\n+.c { height: min(1vh, 2vh); }\n"
    diff += "+++ b/notes.txt\n@@ -0,0 +1 @@\n+seen = [n for n in seen if n]\n"
    found = om.mutants(diff, tmp_path)
    assert [(m.line, m.old, m.new) for m in found] == [
        (1, "min(1em, 2vw)", "1em"),
        (1, "min(1em, 2vw)", "2vw"),
        (2, "max(1px, 2px)", "1px"),
        (2, "max(1px, 2px)", "2px"),
        (2, "max(1px, 2px)", "1px"),
        (2, "max(1px, 2px)", "2px"),
        (5, "min(1vh, 2vh)", "1vh"),
        (5, "min(1vh, 2vh)", "2vh"),
    ]
    for m in found[:2]:
        assert css[m.span[0] : m.span[1]] == "min(1em, 2vw)"
    assert [m.span for m in found[2:]] == [None] * 6


def test_a_javascript_if_places_its_condition_held_twice_on_its_line(tmp_path):
    """A JavaScript `if (...)` condition whose text its line holds again
    outside the condition is placed in the condition, as #723's
    `if (stream) stop_camera(stream);`, and stays placed beside another
    `if (` on its line, closed or not, behind an `else`, and around nested
    brackets. One the condition holds twice, one a `.filter()` on its line
    lists too, and one two of the line's `if (`s list, a string's included,
    stay unplaced (#723 retro)."""
    js = (
        "  if (stream) stop_camera(stream);\n"
        "  if (a && b.a) go(a);\n"
        "  if (x && y) ys.filter(z => x && z);\n"
        "  if (s) go(s); if (s\n"
        "  if (s) go(s); if (t) go(s);\n"
        "  if (g(s)) go(g(s));\n"
        "  } else if (s) go(s);\n"
        "  if (s) go(s); if (s) x(s);\n"
        "  log('if (s)'); if (s) go(s);\n"
    )
    (tmp_path / "a.js").write_text(js)
    diff = "+++ b/a.js\n@@ -0,0 +1,9 @@\n" + "".join(f"+{x}\n" for x in js.splitlines())
    placed = {
        (m.line, m.kind, m.old, m.new): m.span and js[m.span[0] : m.span[1] + 1]
        for m in om.mutants(diff, tmp_path)
    }
    assert placed == {
        (1, "condition", "stream", "true"): "stream)",
        (1, "condition", "stream", "false"): "stream)",
        (2, "condition", "a && b.a", "true"): "a && b.a)",
        (2, "condition", "a && b.a", "false"): "a && b.a)",
        (2, "operand", "a", "true"): None,
        (2, "operand", "a", "false"): None,
        (2, "operand", "b.a", "true"): "b.a)",
        (2, "operand", "b.a", "false"): "b.a)",
        (3, "condition", "x && y", "true"): "x && y)",
        (3, "condition", "x && y", "false"): "x && y)",
        (3, "operand", "x", "true"): None,
        (3, "operand", "x", "false"): None,
        (3, "operand", "y", "true"): "y)",
        (3, "operand", "y", "false"): "y)",
        (3, "filter", "z => x && z", "z => true"): "z => x && z)",
        (3, "filter", "z => x && z", "z => false"): "z => x && z)",
        (3, "operand", "z", "true"): None,
        (3, "operand", "z", "false"): None,
        (4, "condition", "s", "true"): "s)",
        (4, "condition", "s", "false"): "s)",
        (5, "condition", "s", "true"): "s)",
        (5, "condition", "s", "false"): "s)",
        (5, "condition", "t", "true"): "t)",
        (5, "condition", "t", "false"): "t)",
        (6, "condition", "g(s)", "true"): "g(s))",
        (6, "condition", "g(s)", "false"): "g(s))",
        (7, "condition", "s", "true"): "s)",
        (7, "condition", "s", "false"): "s)",
        (8, "condition", "s", "true"): None,
        (8, "condition", "s", "false"): None,
        (9, "condition", "s", "true"): None,
        (9, "condition", "s", "false"): None,
    }


def test_a_python_or_shell_line_beside_an_if_keeps_its_spans(tmp_path):
    """line_column() places nothing new in Python or shell. A Python
    `if (s):` whose string holds a JavaScript `if (s)` reads as two ifs, and
    the string's mutants stay unplaced; a call or a shell condition its line
    holds twice stays unplaced beside an `if (` (#723 retro)."""
    files = {
        "t.py": 'if (s): ev("if (s) go(s)")\ny = max(s, t) + max(s, t) if (s) else 0\n',
        "t.sh": "#!/bin/bash\n"
        "if (cd x); then (cd x); fi\n"
        "if (( n )); then echo $(( n )); fi\n",
    }
    diff = ""
    for name, text in files.items():
        (tmp_path / name).write_text(text)
        diff += f"+++ b/{name}\n@@ -0,0 +1,{text.count(chr(10))} @@\n"
        diff += "".join(f"+{x}\n" for x in text.splitlines())
    placed = [
        (
            m.path,
            m.line,
            m.old,
            m.new,
            m.span and files[m.path][m.span[0] : m.span[1] + 1],
        )
        for m in om.mutants(diff, tmp_path)
        if m.kind != "call"
    ]
    assert placed == [
        ("t.py", 1, "s", "true", None),
        ("t.py", 1, "s", "false", None),
        ("t.py", 1, "s", "True", "s)"),
        ("t.py", 1, "s", "False", "s)"),
        ("t.py", 2, "max(s, t)", "s", None),
        ("t.py", 2, "max(s, t)", "t", None),
        ("t.py", 2, "max(s, t)", "s", None),
        ("t.py", 2, "max(s, t)", "t", None),
        ("t.py", 2, "s", "True", "s)"),
        ("t.py", 2, "s", "False", "s)"),
        ("t.sh", 2, "(cd x)", "true", None),
        ("t.sh", 2, "(cd x)", "false", None),
        ("t.sh", 3, "(( n ))", "true", None),
        ("t.sh", 3, "(( n ))", "false", None),
    ]


def test_a_python_file_that_does_not_parse_is_read_by_line(tmp_path):
    (tmp_path / "t.py").write_text("if a and b:\n")
    diff = "+++ b/t.py\n@@ -0,0 +1 @@\n+if a and b:\n"
    assert [m.old for m in om.mutants(diff, tmp_path)] == [
        "a and b",
        "a and b",
        "a",
        "a",
        "b",
        "b",
    ]


def test_a_crlf_file_s_spans_are_its_own(tmp_path):
    """read_text() turned CRLF into LF, so every span fell short by a
    character a line, and --listed refused each mutant (#358 review)."""
    text = "x = 1\r\ny = 2\r\nif x and y:\r\n    w = min(x, y)\r\n"
    (tmp_path / "t.py").write_bytes(text.encode())
    diff = "+++ b/t.py\n@@ -2,0 +3,2 @@\n+if x and y:\n+    w = min(x, y)\n"
    found = om.mutants(diff, tmp_path)
    assert [(m.line, m.old) for m in found] == [
        (3, "x and y"),
        (3, "x and y"),
        (3, "x"),
        (3, "x"),
        (3, "y"),
        (3, "y"),
        (4, "min(x, y)"),
        (4, "min(x, y)"),
    ]
    for m in found:
        assert text[m.span[0] : m.span[1]] == m.old, m


def test_a_case_guard_is_a_condition(tmp_path):
    """`case _:` has no guard, and lists nothing."""
    text = (
        "match v:\n    case [a, b] if a and b:\n        pass\n"
        "    case _:\n        pass\n"
    )
    (tmp_path / "t.py").write_text(text)
    diff = "+++ b/t.py\n@@ -0,0 +1,5 @@\n" + "".join(
        f"+{x}\n" for x in text.splitlines()
    )
    found = om.mutants(diff, tmp_path)
    assert [(m.kind, m.old, m.new) for m in found][:2] == [
        ("condition", "a and b", "True"),
        ("condition", "a and b", "False"),
    ]
    assert {m.line for m in found} == {2}


def test_a_for_loop_lists_a_body_that_never_runs(tmp_path):
    """#345's scanner walked a command's continued lines in a loop, and
    `end += 1` made `break` survived review: no stand-in needed one pass
    (#345 retro). A `while` gets that mutant as its condition made False;
    a `for` loop gets its iterable made empty. A loop the diff leaves alone
    lists nothing."""
    text = (
        "def ends(lines):\n"
        "    for line in lines:\n"
        "        pass\n"
        "    async def a(xs):\n"
        "        async for x in (\n"
        "            xs\n"
        "        ):\n"
        "            pass\n"
        "    for kept in lines:\n"
        "        pass\n"
    )
    (tmp_path / "t.py").write_text(text)
    lines = text.splitlines()
    diff = "+++ b/t.py\n@@ -0,0 +1,8 @@\n" + "".join(f"+{x}\n" for x in lines[:8])
    found = om.mutants(diff, tmp_path)
    assert [(m.line, m.kind, m.old, m.new) for m in found] == [
        (2, "loop", "lines", "()"),
        (6, "loop", "xs", "()"),
    ]
    for m in found:
        assert text[m.span[0] : m.span[1]] == m.old, m


def test_a_loop_whose_header_is_unchanged_lists_nothing(tmp_path):
    """Only the body changed: the loop is older than the diff."""
    text = "for line in lines:\n    print(line)\n"
    (tmp_path / "t.py").write_text(text)
    diff = "+++ b/t.py\n@@ -2,0 +2,1 @@\n+    print(line)\n"
    assert om.mutants(diff, tmp_path) == []


def test_the_listing_reads_the_diff_from_the_merge_base(tmp_path, monkeypatch, capsys):
    """#348's listing, run after master moved, held master's own lines: from
    BASE itself, a line master changed after the branch left it reads as
    added (#348 retro)."""
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]

    def run(*args):
        return subprocess.run(
            [*git, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    (tmp_path / "mod.py").write_text("def f(a, b):\n    if a < b:\n        return 1\n")
    run("init", "-q")
    run("add", ".")
    run("commit", "-qm", "base")
    master = run("branch", "--show-current")
    run("checkout", "-qb", "branch")
    with open(tmp_path / "mod.py", "a") as f:
        f.write("    if b:\n        return 2\n")
    run("commit", "-qam", "the branch's condition")
    run("checkout", "-q", master)
    (tmp_path / "mod.py").write_text("def f(a, b):\n    if a <= b:\n        return 1\n")
    run("commit", "-qam", "master moves on")
    run("checkout", "-q", "branch")
    monkeypatch.chdir(tmp_path)
    assert om.main(["--base", master]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "mod.py:4  condition  b  ->  True",
        "mod.py:4  condition  b  ->  False",
    ]


def test_each_member_of_a_set_and_of_an_in_tuple_is_taken_away(tmp_path):
    """#356's review took `"range"` out of LOOKUPS and `"values"` out of
    `("values_list", "values")`; both survived, and no listing had them
    (#356 retro). A tuple no `in` tests, one an `==` tests, a name an `in`
    tests, a one-member tuple, a tuple with a starred member (`(*PAIR)`
    does not parse) and an unchanged line list none."""
    text = (
        'LOOKUPS = frozenset({"gt", "range"})\n'
        "def f(attr, lookup, kind):\n"
        '    return attr in ("values_list", "values") or lookup not in [1, 2,]\n'
        'PAIR = ("a", "b")\n'
        'ONE = attr in ("a",)\n'
        'SAME = kind == ("a", "b") or kind in LOOKUPS\n'
        'STAR = kind in (*PAIR, "c")\n'
        'OLD = {"x", "y"}\n'
    )
    (tmp_path / "t.py").write_text(text)
    diff = "+++ b/t.py\n@@ -0,0 +1,7 @@\n" + "".join(
        f"+{x}\n" for x in text.splitlines()[:7]
    )
    found = [m for m in om.mutants(diff, tmp_path) if m.kind == "member"]
    assert [(m.line, m.old, m.new) for m in found] == [
        (1, '"gt", ', ""),
        (1, ', "range"', ""),
        (3, '"values_list", "values"', '"values",'),
        (3, '"values_list", "values"', '"values_list",'),
        (3, "1, ", ""),
        (3, ", 2", ""),
    ]
    for m in found:
        assert text[m.span[0] : m.span[1]] == m.old, m
        mutated = text[: m.span[0]] + m.new + text[m.span[1] :]
        compile(mutated, "t.py", "exec")


def test_an_ordering_against_a_whole_number_is_moved_each_way(tmp_path):
    """#580's `run.returncode > 1` survived review's `> 5`: its test exited
    128, so only a test at 1 and one at 2 hold the bound (#580 retro). A
    chain's each ordering, a literal in parentheses, one past a line break
    and a negative literal (`-1` is a minus on 1 in the AST) count; `==`, a
    float, a bool, a name, a minus on a name, `~1`, a literal on the left and
    an unchanged line list none."""
    text = (
        "def f(run, n, x):\n"
        "    if run.returncode > 1:\n"
        "        return 0 <= n < 10\n"
        "    return (n >= (2), x <=\n"
        "            0x10)\n"
        "SKIP = n == 1, n > 1.5, n > True, n > x, 0 < n, n > -x, n > ~1\n"
        "NEG = n > -1, n <= - 2\n"
        "OLD = n > 1\n"
    )
    (tmp_path / "t.py").write_text(text)
    diff = "+++ b/t.py\n@@ -0,0 +1,7 @@\n" + "".join(
        f"+{x}\n" for x in text.splitlines()[:7]
    )
    found = [m for m in om.mutants(diff, tmp_path) if m.kind == "bound"]
    assert [(m.line, m.old, m.new) for m in found] == [
        (2, "> 1", ">= 1"),
        (2, "> 1", "> 2"),
        (3, "< 10", "<= 10"),
        (3, "< 10", "< 9"),
        (4, ">= (2", "> (2"),
        (4, ">= (2", ">= (1"),
        (5, "<=\n            0x10", "<\n            0x10"),
        (5, "<=\n            0x10", "<=\n            17"),
        (7, "> -1", ">= -1"),
        (7, "> -1", "> 0"),
        (7, "<= - 2", "< - 2"),
        (7, "<= - 2", "<= -1"),
    ]
    for m in found:
        assert text[m.span[0] : m.span[1]] == m.old, m
        compile(text[: m.span[0]] + m.new + text[m.span[1] :], "t.py", "exec")


@pytest.mark.parametrize(
    "collection",
    ['("values_list", "values")', '("a", "b",)', '("a", "b", "c")', '["a", "b"]'],
)
def test_a_member_taken_away_leaves_the_same_kind_of_collection(tmp_path, collection):
    """#370's review: `("values_list", "values")` less `, "values"` was
    `("values_list")`, a string, and `in` on it a substring test, so the
    mutant survived a test that asserts `"values"` is refused. Each mutant
    evaluates to the type it started as, one member shorter."""
    text = f"KIND = x in {collection}\n"
    (tmp_path / "t.py").write_text(text)
    found = om.mutants(f"+++ b/t.py\n@@ -0,0 +1 @@\n+{text}", tmp_path)
    start = text.index(collection)
    whole = eval(collection)
    assert len(found) == len(whole)
    for m in found:
        mutated = text[: m.span[0]] + m.new + text[m.span[1] :]
        value = eval(mutated[start:].rstrip("\n"))
        assert type(value) is type(whole), (m, value)
        assert len(value) == len(whole) - 1, m


def test_a_crowded_collection_lists_no_members_and_is_named(
    tmp_path, monkeypatch, capsys
):
    """#370's review: a set of 400 names listed 400 mutants. Over 20
    members, the listing names the collection and lists none; at 20 it
    lists each. An unchanged crowded set, a deleted file and a script that
    is not Python name nothing."""
    many = ", ".join(f'"n{i}"' for i in range(21))
    enough = ", ".join(f'"n{i}"' for i in range(20))
    (tmp_path / "mod.py").write_text(f"OLD = {{{many}}}\n")
    (tmp_path / "gone.py").write_text("x = 1\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "base"]):
        subprocess.run([*git, *args], cwd=tmp_path, check=True)
    (tmp_path / "gone.py").unlink()
    (tmp_path / "mod.py").write_text(
        f"OLD = {{{many}}}\nMANY = x in ({many})\nENOUGH = {{{enough}}}\n"
    )
    (tmp_path / "page.js").write_text(f"S = {{{many}}}\n")
    subprocess.run([*git, "add", "page.js"], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)
    assert om.main(["--base", "HEAD"]) == 0
    out, err = capsys.readouterr()
    assert [line.split("  ")[0] for line in out.splitlines()] == ["mod.py:3"] * 20
    assert err == (
        "mod.py:2: 21 members, over 20: no member rows; take away by hand the"
        " ones a rule reads\n"
    )


def test_a_file_the_diff_names_but_the_tree_lacks_is_not_crowded(tmp_path):
    """A diff read from stdin can name a file the tree does not hold."""
    many = ", ".join(f'"n{i}"' for i in range(21))
    diff = f"+++ b/gone.py\n@@ -0,0 +1 @@\n+S = {{{many}}}\n"
    assert om.crowded_in(diff, tmp_path) == []


def test_a_call_below_an_early_return_is_moved_above_it(tmp_path):
    """#383's `carryHeldKeys()` sat below `if (!opener) return;`, and
    review's hand mutant that moved it above the guard survived; no listed
    mutant moved it (#383 retro). A call below a guard that returns on
    another line, or below no guard, moves nowhere."""
    js = (
        "close() {\n"
        "  if (!opener) return;\n"
        "  carryHeldKeys();\n"
        "  if (!x) {\n"
        "    return;\n"
        "  }\n"
        "  later();\n"
        "  if (y) return 1;\n"
        "  const z = f();\n"
        "}\n"
    )
    (tmp_path / "app.js").write_text(js)
    diff = "+++ b/app.js\n@@ -0,0 +1,10 @@\n" + "".join(
        f"+{x}\n" for x in js.splitlines()
    )
    moved = [m for m in om.mutants(diff, tmp_path) if m.kind == "moved"]
    guard, call = "  if (!opener) return;", "  carryHeldKeys();"
    assert [(m.line, m.old, m.new) for m in moved] == [
        (3, f"{guard}\n{call}", f"{call}\n{guard}")
    ]
    assert js[moved[0].span[0] : moved[0].span[1]] == f"{guard}\n{call}"
    assert str(moved[0]) == (
        f"app.js:3  moved  if (!opener) return; carryHeldKeys();  ->  {call} {guard}"
    )


def test_a_call_on_the_first_line_or_past_the_end_moves_nowhere(tmp_path):
    """The first line has no line above it, though the file's last is a
    guard, and a line the diff names past the file's end has none."""
    js = "f();\nif (!x) return;"
    (tmp_path / "a.js").write_text(js)
    diff = "+++ b/a.js\n@@ -0,0 +1 @@\n+f();\n@@ -2,0 +3 @@\n+g();\n"
    assert [m for m in om.mutants(diff, tmp_path) if m.kind == "moved"] == []


@pytest.mark.parametrize("name", ["notes.md", "notes.txt", "test_page.py"])
def test_a_guard_and_call_outside_a_js_file_move_nowhere(tmp_path, name):
    """A Markdown or text file quotes such lines, and a Python string's
    JavaScript is left to hand mutants."""
    text = "  if (!opener) return;\n  carryHeldKeys();\n"
    (tmp_path / name).write_text(text)
    diff = f"+++ b/{name}\n@@ -0,0 +1,2 @@\n" + "".join(
        f"+{x}\n" for x in text.splitlines()
    )
    assert [m for m in om.mutants(diff, tmp_path) if m.kind == "moved"] == []


# ----- shell scripts (#549 retro) ---------------------------------------------
# #549's review found twelve branches of tools/dev.sh with no test: refusals
# (`die`), case arms and `||` fallbacks, which no listed mutant reached, since
# the lister read no shell (#549 retro).


def shell(*lines: str, path: str = "server/tools/x.sh") -> str:
    return f"+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + "".join(
        f"+{line}\n" for line in lines
    )


@pytest.mark.parametrize(
    ("line", "found"),
    [
        (
            'mkdir -p "$D" || die "cannot make $D"',
            [("fallback", '|| die "cannot make $D"', "|| true")],
        ),
        (
            "  docker exec x pg_isready && break",
            [("follow-on", "&& break", "&& true")],
        ),
        (
            '[ $# -gt 0 ] || { usage >&2; die "give a COMMAND"; }',
            [("fallback", '|| { usage >&2; die "give a COMMAND"; }', "|| true")],
        ),
        # A fallback that already does nothing, and a line that goes on.
        ("rm -f x || true", []),
        ("docker exec x pg_isready ||", []),
        # An operator inside quotes, a command substitution or a comment.
        ("echo 'a || b' \"c && d\" $(e || f)  # g || h", []),
        # Nested brackets close one at a time.
        ("echo $(f $(g) || h)", []),
        ("# die here || x", []),
        ("  # die here || x", []),
        ('echo "a \\" || b"', []),
        ("rm x || :", []),
        ("cmd || \\", []),
        # A backslash quotes in double quotes and outside them, not in
        # single quotes; a `#` inside a word starts no comment.
        ("echo 'a\\' || die x", [("fallback", "|| die x", "|| true")]),
        ('echo \\" || die x', [("fallback", "|| die x", "|| true")]),
        ("echo a#b || die x", [("fallback", "|| die x", "|| true")]),
        # A `;` ends the fallback, but not inside brackets.
        ("mkdir d || die x; echo y", [("fallback", "|| die x", "|| true")]),
        ("x || ( a; b )", [("fallback", "|| ( a; b )", "|| true")]),
    ],
)
def test_a_shell_fallback_never_runs(line, found):
    assert [m[1:] for m in listed(shell(line))] == found


@pytest.mark.parametrize(
    ("line", "found"),
    [
        (
            'if [ -n "$GH" ]; then',
            [
                ("condition", '[ -n "$GH" ]', "true"),
                ("condition", '[ -n "$GH" ]', "false"),
            ],
        ),
        # A while made true, or an until made false, would never end.
        ("while read -r line; do", [("condition", "read -r line", "false")]),
        # A head with no body, which plan/tests/test_stub_loops.py would read as
        # an unbounded loop if it were written whole.
        (f"{'until'} [ -s f ]; do", [("condition", "[ -s f ]", "true")]),
    ],
)
def test_a_shell_condition_is_made_true_and_false(line, found):
    assert [m[1:] for m in listed(shell(line))] == found


@pytest.mark.parametrize(
    ("line", "new"),
    [
        ("    --pg) PG_WANTED=1; shift ;;", "shift"),
        ('    -e) EXTRA+=(-e "$2"); shift 2 ;;', "shift 2"),
        ('    DERBYNET_*) ENV+=(-e "$var") ;;', ":"),
        # The stop stays, so an option loop still ends.
        ('    -*) usage >&2; die "no such option: $1" ;;', 'die "no such option: $1"'),
        ('  *) die "run it from inside $ROOT" ;;', ":"),
        # A `;` inside quotes splits no statement.
        ('    -x) die "a; b" ;;', ":"),
        ('    -x) echo "a; b"; shift ;;', "shift"),
        # A fallback inside an arm splits no statement.
        ('    -x) die "a" || true ;;', ":"),
    ],
)
def test_a_case_arm_does_nothing_but_move_on(line, new):
    body = line.split(") ", 1)[1].rsplit(" ;;", 1)[0]
    assert [m[1:] for m in listed(shell(line))] == [("arm", body, new)]


def test_an_arm_with_a_fallback_is_one_statement():
    line = '    -x) [ -n "$2" ] || die "-x needs a value"; shift 2 ;;'
    assert [m[1:] for m in listed(shell(line))] == [
        ("fallback", '|| die "-x needs a value"', "|| true"),
        ("arm", '[ -n "$2" ] || die "-x needs a value"; shift 2', "shift 2"),
    ]


@pytest.mark.parametrize(
    "line", ["    *) break ;;", '  "$ROOT"/*) ;;', "    --) shift; break ;;"]
)
def test_an_arm_that_only_moves_on_lists_nothing(line):
    assert listed(shell(line)) == []


@pytest.mark.parametrize(
    ("line", "found"),
    [
        (
            '    die "the build of $IMAGE failed"',
            [("stop", 'die "the build of $IMAGE failed"', ":")],
        ),
        ('  exit "$status"', [("stop", 'exit "$status"', ":")]),
        # A function named die is no stop, nor is a comment.
        ("die() {", []),
        ("# die here", []),
    ],
)
def test_a_shell_stop_does_nothing(line, found):
    assert [m[1:] for m in listed(shell(line))] == found


def test_a_shell_line_is_read_as_no_javascript():
    """`if ((n > 1))` is no JavaScript `if (`."""
    assert listed(shell("if ((n > 1)); then")) == [
        (1, "condition", "((n > 1))", "true"),
        (1, "condition", "((n > 1))", "false"),
    ]


def test_a_script_with_a_bash_shebang_is_shell(tmp_path):
    (tmp_path / "tool").write_text("#!/usr/bin/env bash\nx || die y\n")
    (tmp_path / "py").write_text("#!/usr/bin/env python3\nx = a or b\n")
    assert om.is_shell(tmp_path, "tool")
    assert not om.is_shell(tmp_path, "py")
    (tmp_path / "notes.txt").write_text("#!/bin/bash\nx || die y\n")
    assert not om.is_shell(tmp_path, "notes.txt")
    assert om.is_shell(None, "a.sh")
    assert not om.is_shell(None, "tool")


# Lines of tools/dev.sh at 27c4c192 that hold the branches #549's review
# round 1 found untested.
DEV_SH_549 = [
    '  [[ "${2:-}" == [A-Za-z_]*=* ]] || die "-e takes VAR=VALUE, not \'${2:-}\'"',
    '    -h|--help) usage; echo "The comment at the top of $0 says more."; exit 0 ;;',
    '    -*) usage >&2; die "no such option: $1" ;;',
    '[ $# -gt 0 ] || { usage >&2; die "give a COMMAND to run"; }',
    '    die "the build of $IMAGE failed"',
    '    die "Postgres in $PG was not ready after $WAIT s (set DERBYNET_PG_WAIT)"',
]


def test_549s_dev_sh_lists_the_branches_its_review_found_untested():
    """Round 1 of #549's review named dev.sh's -e, -h, no-COMMAND and
    unknown-option refusals, and its build and Postgres-not-ready stops,
    untested (#549 retro)."""
    found = [m[1:] for m in listed(shell(*DEV_SH_549, path="server/tools/dev.sh"))]
    assert found == [
        ("fallback", "|| die \"-e takes VAR=VALUE, not '${2:-}'\"", "|| true"),
        (
            "arm",
            'usage; echo "The comment at the top of $0 says more."; exit 0',
            "exit 0",
        ),
        ("arm", 'usage >&2; die "no such option: $1"', 'die "no such option: $1"'),
        ("fallback", '|| { usage >&2; die "give a COMMAND to run"; }', "|| true"),
        ("stop", 'die "the build of $IMAGE failed"', ":"),
        (
            "stop",
            'die "Postgres in $PG was not ready after $WAIT s (set DERBYNET_PG_WAIT)"',
            ":",
        ),
    ]


@pytest.mark.parametrize("first", ["#! /bin/bash", "#!/usr/bin/env zsh", "#!/bin/sh"])
def test_a_shebang_with_a_space_or_another_shell_is_shell(tmp_path, first):
    """.githooks/pre-push and pre-commit start `#! /bin/bash` (#560 review)."""
    (tmp_path / "hook").write_text(f"{first}\nx || die y\n")
    assert om.is_shell(tmp_path, "hook")


def repo_scripts() -> list[str]:
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    return [
        p
        for p in tracked
        if not p.startswith("website/")
        and (ROOT / p).is_file()
        and om.is_shell(ROOT, p)
    ]


def parses(text: str) -> bool:
    return not subprocess.run(["bash", "-n"], input=text.encode()).returncode


def test_each_mutant_listed_over_the_repos_scripts_parses():
    """#560's review found 7 of 1148 that `bash -n` rejected, among them
    `|| {` made `|| true` and `exit 0 ;;` made `:`, and each left a
    `--listed` round at exit 2."""
    scripts = repo_scripts()
    assert ".githooks/pre-push" in scripts
    broken = []
    for path in scripts:
        text = (ROOT / path).read_text()
        if not parses(text):
            continue
        for m in om.mutants(shell(*text.split("\n"), path=path), ROOT):
            if m.span and not parses(text[: m.span[0]] + m.new + text[m.span[1] :]):
                broken.append(str(m))
    assert broken == []


def test_a_script_that_does_not_parse_keeps_its_mutants(tmp_path):
    """Only a mutant that breaks a script that parsed is dropped; with
    nothing to compare, mutate.py's own `bash -n` check judges it."""
    (tmp_path / "x.sh").write_text('if true; then\n[ -n "$1" ] || die "no"\n')
    diff = shell("if true; then", '[ -n "$1" ] || die "no"', path="x.sh")
    found = [m[1:] for m in listed_in(diff, tmp_path)]
    assert ("fallback", '|| die "no"', "|| true") in found


def test_a_script_that_parses_keeps_each_mutant_that_does(tmp_path):
    (tmp_path / "x.sh").write_text('[ -n "$1" ] || die "no"\n')
    diff = shell('[ -n "$1" ] || die "no"', path="x.sh")
    assert [m[1:] for m in listed_in(diff, tmp_path)] == [
        ("fallback", '|| die "no"', "|| true")
    ]


def listed_in(diff: str, root: Path) -> list[tuple[int, str, str, str]]:
    return [(m.line, m.kind, m.old, m.new) for m in om.mutants(diff, root)]


def numbers_script() -> str:
    """#739's free_udp_port picked `$((61000 + RANDOM % 4536))`, and
    review's `% 4535`, `% 4537` and `61001 +` survived, since the lister
    moved no number (#739 retro). Its final version ran the loop in awk,
    whose `exit 1` the lister read as shell and made `:`, an awk syntax
    error every test failed on."""
    return (
        "x=$((61000 + RANDOM % 4536))\n"
        '(( tries < 100 )) || fail "no"\n'
        'echo "$((10#$n)) $1 $(( 0755 )) $(( $# - 1 ))"\n'
        "# $((7 + 1)) in a comment\n"
        'awk -v s="$RANDOM" \'\n'
        "    {held[substr($2, length($2) - 3)] = 1}\n"
        "    print a || b\n"
        '    END { printf "%04X 5", 61000 }   # comment 9\n'
        "        exit 1\n"
        "        n = ((s + 7))\n"
        '}\' f || fail "taken"\n'
        "y=$(( (a - 2) / 3 ))\n"
        'echo "((x 5) y)"\n'
        "bash -c '\n"
        "mkdir d || die x\n"
        "'\n"
        "echo '(('\n"
        "grep awk f | sed 's/7/8/'\n"
        "# awk 'NR > 3'\n"
    )


def test_a_shell_number_in_arithmetic_or_awk_is_moved_each_way(tmp_path):
    """A number in a `$(( ))`, an `(( ))` or an awk program gets one less and
    one more, once where an `(( ))` sits in awk; one in a string or a
    comment, a `$1`, `10#`'s base, `0755` and a `((` closed by one `)` or
    by none get none, and `$#` starts no comment. Only the program of an
    `awk` command, outside a comment, is awk."""
    (tmp_path / "x.sh").write_text(text := numbers_script())
    found = [m for m in om.mutants(shell(*text.splitlines(), path="x.sh"), tmp_path)]
    bounds = [(m.line, m.old, m.new) for m in found if m.kind == "bound"]
    assert bounds == [
        (1, "61000", "60999"),
        (1, "61000", "61001"),
        (1, "4536", "4535"),
        (1, "4536", "4537"),
        (2, "100", "99"),
        (2, "100", "101"),
        (3, "1", "0"),
        (3, "1", "2"),
        (6, "3", "2"),
        (6, "3", "4"),
        (6, "1", "0"),
        (6, "1", "2"),
        (8, "61000", "60999"),
        (8, "61000", "61001"),
        (9, "1", "0"),
        (9, "1", "2"),
        (10, "7", "6"),
        (10, "7", "8"),
        (12, "2", "1"),
        (12, "2", "3"),
        (12, "3", "2"),
        (12, "3", "4"),
    ]
    for m in found:
        assert text[m.span[0] : m.span[1]] == m.old, m


def test_an_awk_program_is_read_as_no_shell(tmp_path):
    """Its `||` and `exit 1` list no shell mutant; the line that closes it
    is shell from its quote on, and a `bash -c` script stays shell."""
    (tmp_path / "x.sh").write_text(text := numbers_script())
    diff = shell(*text.splitlines(), path="x.sh")
    assert [m[:2] for m in listed_in(diff, tmp_path) if m[1] != "bound"] == [
        (2, "fallback"),
        (11, "fallback"),
        (15, "fallback"),
    ]
    assert ("fallback", '|| fail "taken"', "|| true") in [
        m[1:] for m in listed_in(diff, tmp_path)
    ]


def test_a_shell_number_on_a_line_the_diff_keeps_is_not_moved(tmp_path):
    (tmp_path / "x.sh").write_text(text := numbers_script())
    diff = shell(*text.splitlines()[:2], path="x.sh")
    assert {m[0] for m in listed_in(diff, tmp_path)} == {1, 2}


def test_a_shell_line_past_the_file_s_end_keeps_its_line_mutants(tmp_path):
    (tmp_path / "x.sh").write_text("x || die y\n")
    diff = shell("x || die y", "z || die w", "v || die u", path="x.sh")
    assert [m[:2] for m in listed_in(diff, tmp_path)] == [
        (1, "fallback"),
        (2, "fallback"),
        (3, "fallback"),
    ]


@pytest.mark.parametrize(
    ("command", "program"),
    [
        ("awk -F'\\t' '$1 == 3 { print $2 + 7 }' f", "$1 == 3 { print $2 + 7 }"),
        ("awk -F '\\t' -v f=\"$r\" '$1 == f' f", "$1 == f"),
        ("x=$(awk -v p=\"$(printf ':%04X' \"$1\")\" '\n  NR > 3\n' f)", "\n  NR > 3\n"),
        ("awk \\\n  -va=1 \\\n  '{print 5}'", "{print 5}"),
        ("awk\\\n  'P'", "P"),
        ("a | awk -- 'NR > 1'", "NR > 1"),
        ("need 'awk' || die x", None),
        ("x-awk 'NR > 1'", None),
        ('awk "{print 3}"', None),
        ("awk -f p.awk f", None),
        ("echo x # awk 'NR > 1'", None),
        # A value's quotes, escapes and `$(...)`, as word_end() reads them.
        ('awk -v p="a\\"b c" \'P\'', "P"),
        ('awk -v p="$(f "a b")" \'P\'', "P"),
        ("awk -v p=\"x y\" 'P'", "P"),
        ("awk -v p=$(f a) 'P'", "P"),
        ("awk -v p=$(f \\) a) 'P'", "P"),
        ("awk -v p=$(f ')' a) 'P'", "P"),
        ("awk -v p=$(f \"a)\" b) 'P'", "P"),
        ("awk -v p=$( (f a) ) 'P'", "P"),
        ("awk -v p=a\\ b 'P'", "P"),
        ('awk -v p="x', None),
        ("awk -v p=$(f", None),
        ("awk -v p=$(f ')", None),
        ("awk -F'x", None),
        ("awk -F -v 'P'", "P"),
        ("awk x'P'", None),
        ("awk x'", None),
        ("awk 'P'x", None),
        ("awk -F'x y", None),
    ],
)
def test_an_awk_program_is_read_after_its_options(command, program):
    """`-F'\\t'` was once read as the program (#739 retro)."""
    found = [command[a:b] for a, b in om.awk_programs(command).values()]
    assert found == ([program] if program else [])


def test_a_bound_below_0_is_no_decrement(tmp_path):
    (tmp_path / "x.sh").write_text("y=$(( i-0 ))\n")
    diff = shell("y=$(( i-0 ))", path="x.sh")
    assert [m[2:] for m in listed_in(diff, tmp_path)] == [("0", "(-1)"), ("0", "1")]


def test_every_awk_of_the_repos_scripts_is_read_or_named():
    """Each `awk` word of the repo's scripts starts a program
    awk_programs() reads, or is named here with why it is not
    (plan/AGENT-BRIEF.md: a reader of the repo's own source). Each is
    named by a piece of its line, not its number: #600's new header line
    moved checks.sh's awk from line 481 to 482 and failed a hand-off
    (#600 retro)."""
    unread = {
        (
            "server/docker/ci/checks.sh",
            '$(awk "/^[UG]id:/',
        ): "a program in double quotes",
    }
    found = []
    for path in repo_scripts():
        text = (ROOT / path).read_text()
        read = om.awk_programs(text)
        lines = text.split("\n")
        for m in re.finditer(r"\bawk\b", text):
            first = text.rfind("\n", 0, m.start()) + 1
            line = lines[text.count("\n", 0, m.start())]
            # A comment's awk is no command, as awk_programs() reads it.
            if m.start() - first >= om.shell_operators(line)[1]:
                continue
            if m.start() not in read:
                named = [n for p, n in unread if p == path and n in line]
                found.append((path, named[0] if named else line))
    assert sorted(found) == sorted(unread)
