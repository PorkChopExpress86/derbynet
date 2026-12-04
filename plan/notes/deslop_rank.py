"""Rank the app modules under server/ by evidence of slop (#555, D148).

Run from server/, after the commands in plan/notes/deslop.md wrote DIR:

    python3 -I ../plan/notes/deslop_rank.py DIR > ../plan/notes/deslop-ranking.tsv
    python3 -I ../plan/notes/deslop_rank.py --top 20 ../plan/notes/deslop-ranking.tsv
    python3 -I ../plan/notes/deslop_rank.py --self-check

DIR holds report.txt (coverage report -m), vulture.txt, pylint.txt
(R0801 and R0915, parseable) and jscpd/jscpd-report.json. It prints one TSV
row per app file, ranked: dead names first, then duplicate blocks, long
functions and one-caller wrappers together, then unreached statements. The
row's place is its rank; no column numbers it, so a change that moves one
module changes that module's row and no other (#556 module 2 retro).

`--top N TSV` prints the note's table of the TSV's first N rows;
plan/tests/test_deslop_rank.py checks the note's table against it.

`--self-check` runs the classifier and the wrapper finder on FIXTURE, a
small tree held below, and exits 1 on any answer that differs from
EXPECTED. plan/tests/test_deslop_rank.py runs the self-check, which stands in
for unit tests, and the note runs it before the ranking.
"""

import ast
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

TREES = ["server", "website", "testing"]
LEFT_OUT = re.compile(
    r"(^|/)(tests|migrations|vendor|node_modules)/|^tools/|conftest\.py$"
    r"|generator_tables\.py$|\.min\.js$"
)
# Names Django or a library reads by name: never dead, whatever grep finds.
HOOKS = {"Meta", "Command", "add_arguments", "handle", "pre_save", "process_exception",
         "extendMarkdown", "text_factory", "ready"}


class GitRepo:
    """The checkout: run from server/, paths from the repository root."""

    def grep(self, name):
        found = subprocess.run(["git", "grep", "-I", "-z", "-nw", "--", name, *TREES],
                               cwd="..", capture_output=True, text=True)
        if found.returncode not in (0, 1):
            sys.exit(f"git grep {name!r} failed: {found.stderr.strip()}")
        hits = []
        for line in found.stdout.split("\n")[:-1]:
            path, n, text = line.split("\0", 2)
            hits.append((path, int(n), text))
        return hits

    def text(self, path):
        return (Path("..") / path).read_text()


class FixtureRepo:
    """An in-memory tree for --self-check, grepped as `git grep -w` would."""

    def __init__(self, files):
        self.files = files

    def grep(self, name):
        word = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)")
        return [(path, n, line) for path, text in self.files.items()
                for n, line in enumerate(text.splitlines(), 1) if word.search(line)]

    def text(self, path):
        return self.files[path]


class Readers:
    """Who names a name, less Markdown, mentions inside backticks (a
    docstring's `name()`) and import lines. PHP under website/ never calls
    the port, though it often has the same name: website/ is grepped for the
    PR's evidence, not counted here."""

    def __init__(self, repo):
        self.repo, self.imports = repo, {}

    def import_lines(self, path):
        if path not in self.imports:
            lines = set()
            if path.endswith(".py"):
                try:
                    tree = ast.parse(self.repo.text(path))
                except (SyntaxError, OSError):
                    tree = None
                for node in ast.walk(tree) if tree else ():
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        lines.update(range(node.lineno, node.end_lineno + 1))
            self.imports[path] = lines
        return self.imports[path]

    def __call__(self, name):
        quoted = re.compile(rf"`[^`]*\b{re.escape(name)}\b[^`]*`")
        return [(path, n, text) for path, n, text in self.repo.grep(name)
                if not path.endswith(".md") and not path.startswith("website/")
                and not quoted.search(text) and n not in self.import_lines(path)]


def is_test(path):
    return "/tests/" in path or path.endswith("conftest.py")


def coverage(path):
    stmts, missed = {}, defaultdict(set)
    for line in open(path):
        parts = line.split()
        if len(parts) < 4 or not parts[0].endswith(".py"):
            continue
        stmts[parts[0]] = (int(parts[1]), int(parts[2]))
        for span in " ".join(parts[4:]).replace(",", " ").split():
            if "->" not in span:
                a, _, b = span.partition("-")
                missed[parts[0]].update(range(int(a), int(b or a) + 1))
    return stmts, missed


def definitions(tree):
    """Line to (node, enclosing class) for each def, class and assignment,
    at its own line and at each decorator's (vulture names the first)."""
    found = {}

    def walk(node, owner):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                                  ast.Assign, ast.AnnAssign)):
                for line in own_lines(child):
                    found.setdefault(line, (child, owner))
            walk(child, child if isinstance(child, ast.ClassDef) else owner)

    walk(tree, None)
    return found


def own_lines(node):
    """The definition's own lines: its decorators' and its `def` or `class`."""
    return {node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))}


def statements(body):
    """The first line of each statement in body, past a docstring: the lines
    coverage counts."""
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    return {n.lineno for stmt in body for n in ast.walk(stmt) if isinstance(n, ast.stmt)}


def unreached(node, missed):
    """No run reaches it: for a function, no statement of its body; for a
    class, whose body runs at import, no statement of any method's body. A
    class with no method is never unreached."""
    if isinstance(node, ast.ClassDef):
        methods = [m for m in node.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
        lines = set().union(*(statements(m.body) for m in methods)) if methods else set()
    else:
        lines = statements(node.body)
    return bool(lines) and lines <= missed


def built_prefixes(tree):
    """The literal starts of the names a `getattr` builds, such as `on_` in
    `getattr(self, f"on_{tag}")` or `_` in `getattr(self, "_" + kind)`."""
    found = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "getattr" and len(node.args) > 1):
            arg = node.args[1]
            if isinstance(arg, ast.BinOp) and isinstance(arg.left, ast.Constant):
                found.add(arg.left.value)
            if (isinstance(arg, ast.JoinedStr) and arg.values
                    and isinstance(arg.values[0], ast.Constant)):
                found.add(arg.values[0].value)
    return found


def classify(path, line, name, defs, missed, prefixes, readers):
    """'dead', 'tests' (only tests read it) or None, for one vulture finding.
    A class body's assignment is a model field, a dataclass field, an enum
    member or an interface alias, which a library reads by name: never dead."""
    node, owner = defs.get(line, (None, None))
    if (node is None or name in HOOKS or path == "derbynet/settings.py"
            or any(name.startswith(p) for p in prefixes)
            or (owner is not None and isinstance(node, (ast.Assign, ast.AnnAssign)))):
        return None, []
    if getattr(node, "decorator_list", None) and not all(
            ast.unparse(d) == "property" for d in node.decorator_list):
        return None, []
    full, own = f"server/{path}", own_lines(node)
    others = [h for h in readers(name) if not (h[0] == full and h[1] in own)]
    if any(not is_test(p) for p, _, _ in others):
        return None, []
    tests = sorted({p for p, _, _ in others})
    if tests:
        return "tests", tests
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not unreached(
            node, missed):
        return None, []
    return "dead", []


def forwards(node):
    """The function's body is one return or call that passes its own
    parameters on, and nothing else."""
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    if len(body) != 1 or not isinstance(body[0], (ast.Return, ast.Expr)):
        return False
    call = body[0].value
    if not isinstance(call, ast.Call):
        return False
    params = {a.arg for a in node.args.args + node.args.kwonlyargs + node.args.posonlyargs}
    params |= {a.arg for a in (node.args.vararg, node.args.kwarg) if a}
    passed = [a.value if isinstance(a, ast.Starred) else a for a in call.args]
    passed += [k.value for k in call.keywords]
    if isinstance(call.func, ast.Attribute) and call.func.attr == node.name:
        return False  # delegation that keeps an interface's method name
    return bool(passed) and all(isinstance(a, ast.Name) and a.id in params for a in passed)


def wrappers(path, tree, readers):
    """(name, callers outside tests, callers in tests) for each forwarding
    function with one caller outside tests. Its own lines and import lines
    are no callers."""
    found = []
    for node in ast.walk(tree):
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and not node.decorator_list and not node.name.startswith("__")
                and forwards(node)):
            own = range(node.lineno, node.end_lineno + 1)
            hits = [h for h in readers(node.name)
                    if not (h[0] == f"server/{path}" and h[1] in own)]
            app = sum(1 for p, _, _ in hits if not is_test(p))
            if app == 1:
                found.append((node.name, app, len(hits) - app))
    return found


def merged(spans):
    """The distinct blocks among (start, end) line spans: overlapping or
    touching spans are one block."""
    blocks = []
    for start, end in sorted(spans):
        if blocks and start <= blocks[-1][1] + 1:
            blocks[-1][1] = max(blocks[-1][1], end)
        else:
            blocks.append([start, end])
    return len(blocks)


def module_row(path, source, vulture, missed, readers):
    """(dead names, names only tests read, one-caller wrappers) of a module."""
    tree = ast.parse(source)
    defs, prefixes = definitions(tree), built_prefixes(tree)
    dead, tests_only = [], []
    for line, name in vulture:
        kind, tests = classify(path, line, name, defs, missed, prefixes, readers)
        if kind == "dead":
            dead.append(name)
        elif kind == "tests":
            tests_only.append(f"{name} ({', '.join(tests)})")
    wrapped = [f"{n} ({a} caller, {t} in tests)" for n, a, t in wrappers(path, tree, readers)]
    return dead, tests_only, wrapped


FIXTURE = {
    "server/app/mod.py": '''\
from app.helpers import render


class Card:
    @property
    def dead_prop(self):
        return 1

    @property
    def shown(self):
        return 2


class DeadClass:
    def method(self):
        return 3


def tail(x):
    return render(
        x,
    )


class Steps:
    def run(self, kind):
        return getattr(self, "_" + kind)()

    def _Go(self):
        return 4


def wrap(request):
    return render(request)


def tested():
    return 5
''',
    "server/app/views.py": '''\
from app.mod import (
    wrap,
)


def view(request):
    """Calls `tail` in prose only."""
    return wrap(request)
''',
    "server/app/templates/card.html": "{{ card.shown }}\n",
    "server/app/tests/test_mod.py": "from app.mod import tested\n\n\ndef test_it():\n"
                                    "    assert tested() == 5\n",
}
# The finding, by name, that vulture would report, and the lines no run
# reaches: every body but run()'s and view()'s, at each statement's first
# line, as coverage lists them.
FIXTURE_VULTURE = ["dead_prop", "shown", "DeadClass", "tail", "_Go", "tested"]
FIXTURE_MISSED = {7, 11, 16, 20, 30, 34, 38}
EXPECTED = (["dead_prop", "DeadClass", "tail"], ["tested (server/app/tests/test_mod.py)"],
            ["wrap (1 caller, 0 in tests)"])


def self_check():
    repo = FixtureRepo(FIXTURE)
    source = FIXTURE["server/app/mod.py"]
    tree = ast.parse(source)
    lines = {}
    # Vulture names a decorated definition at its first decorator's line,
    # taken here apart from own_lines(), which the check is for (#555 retro).
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            lines[node.name] = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    vulture = [(lines[name], name) for name in FIXTURE_VULTURE]
    got = module_row("app/mod.py", source, vulture, FIXTURE_MISSED, Readers(repo))
    for label, want, have in zip(("dead", "tests only", "wrappers"), EXPECTED, got):
        print(f"{label}: {'ok' if want == have else 'WRONG'}: {have}")
    if got != EXPECTED:
        sys.exit(1)


def main(out_dir):
    stmts, missed = coverage(out_dir / "report.txt")
    vulture = defaultdict(list)
    for line in open(out_dir / "vulture.txt"):
        m = re.match(r"([^:]+):(\d+): unused (\w+) '([^']+)'", line)
        if m and m[3] != "import":
            vulture[m[1]].append((int(m[2]), m[4]))
    spans, long = defaultdict(list), defaultdict(list)
    for line in open(out_dir / "pylint.txt"):
        if m := re.match(r"==([\w.]+):\[(\d+):(\d+)\]", line):
            spans[m[1].replace(".", "/") + ".py"].append((int(m[2]), int(m[3])))
        if m := re.match(r"([^:]+):\d+: \[R0915\(too-many-statements\), ([\w.]+)\] "
                         r"Too many statements \((\d+)/", line):
            long[m[1]].append(f"{m[2]} ({m[3]})")
    for clone in json.load(open(out_dir / "jscpd" / "jscpd-report.json"))["duplicates"]:
        for side in ("firstFile", "secondFile"):
            spans[clone[side]["name"]].append((clone[side]["start"], clone[side]["end"]))
    readers = Readers(GitRepo())
    out = subprocess.run(["git", "ls-files", "*.py", "*.js", "*.html", "*.css"],
                         capture_output=True, text=True, check=True).stdout
    rows = []
    for path in [f for f in out.split() if not LEFT_OUT.search(f)]:
        source = Path(path).read_text()
        dead, tests_only, wrapped = (module_row(path, source, vulture[path], missed[path], readers)
                                     if path.endswith(".py") else ([], [], []))
        dup = merged(spans[path])
        stm, miss = stmts.get(path, (0, 0))
        rows.append(((-len(dead), -(dup + len(long[path]) + len(wrapped)), -miss, path),
                     [path, len(source.splitlines()), stm, miss, len(vulture[path]), len(dead),
                      "; ".join(dead), dup, "; ".join(long[path]), len(wrapped),
                      "; ".join(wrapped), "; ".join(tests_only)]))
    rows.sort()
    print("\t".join(["module", "lines", "statements", "unreached", "vulture",
                     "dead", "dead names", "duplicate blocks", "long functions",
                     "wrappers", "one-caller wrappers", "names only tests read"]))
    for _, row in rows:
        print("\t".join(str(v) for v in row))


def top(n, tsv):
    head, *rows = [line.rstrip("\n").split("\t") for line in open(tsv)]
    print("| # | Module | Lines | Dead names | Duplicate blocks | Long functions"
          " | One-caller wrappers | Unreached | vulture |")
    print("|---|---|---|---|---|---|---|---|---|")
    for i, row in enumerate(rows[:n], 1):
        r = dict(zip(head, row))
        names = r["dead names"]
        dead = ", ".join(f"`{name}`" for name in names.split("; ")) if names else 0
        print(f"| {i} | `{r['module']}` | {r['lines']} | {dead}"
              f" | {r['duplicate blocks']} | {r['long functions'] or 0}"
              f" | {r['one-caller wrappers'] or 0} | {r['unreached']} of {r['statements']}"
              f" | {r['vulture']} |")


if sys.argv[1:] == ["--self-check"]:
    self_check()
elif sys.argv[1:2] == ["--top"]:
    top(int(sys.argv[2]), Path(sys.argv[3]))
else:
    main(Path(sys.argv[1]))
