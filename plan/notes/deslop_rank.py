"""Rank the app modules under server/ by evidence of slop (#555, D148).

Run from server/, after the commands in plan/notes/deslop.md wrote DIR:

    python3 -I ../plan/notes/deslop_rank.py DIR > ../plan/notes/deslop-ranking.tsv

DIR holds report.txt (coverage report -m), vulture.txt, pylint.txt
(R0801 and R0915, parseable) and jscpd/jscpd-report.json. It prints one TSV
row per app file, ranked: dead names first, then duplicate blocks, long
functions and one-caller wrappers together, then unreached statements.
"""

import ast
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

DIR = Path(sys.argv[1])
TREES = ["server", "website", "testing"]
LEFT_OUT = re.compile(
    r"(^|/)(tests|migrations|vendor|node_modules)/|^tools/|conftest\.py$"
    r"|generator_tables\.py$|\.min\.js$"
)
# Names Django or a library reads by name: never dead, whatever grep finds.
HOOKS = {"Meta", "Command", "add_arguments", "handle", "pre_save", "process_exception",
         "extendMarkdown", "text_factory", "ready"}


def app_files():
    out = subprocess.run(["git", "ls-files", "*.py", "*.js", "*.html", "*.css"],
                         capture_output=True, text=True, check=True).stdout
    return [f for f in out.split() if not LEFT_OUT.search(f)]


def readers(name):
    """Each `git grep -nw` hit of name over server/, website/ and testing/,
    as (path from the repository root, line, text), less mentions in
    backticks and Markdown."""
    out = subprocess.run(["git", "grep", "-I", "-z", "-nw", "--", name, *TREES], cwd="..",
                         capture_output=True, text=True).stdout
    hits = []
    for line in out.split("\n")[:-1]:
        path, n, text = line.split("\0", 2)
        if path.endswith(".md") or re.search(rf"`[^`]*\b{re.escape(name)}\b", text):
            continue
        hits.append((path, int(n), text))
    return hits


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
    """Line to (node, enclosing class) for each def, class and assignment."""
    found = {}

    def walk(node, owner):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                                  ast.Assign, ast.AnnAssign)):
                for line in [child.lineno, *(d.lineno for d in
                                             getattr(child, "decorator_list", []))]:
                    found.setdefault(line, (child, owner))
            walk(child, child if isinstance(child, ast.ClassDef) else owner)

    walk(tree, None)
    return found


def body_lines(node):
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:] or body
    return range(body[0].lineno, body[-1].end_lineno + 1)


def is_choice(owner):
    return owner is not None and any(
        re.search(r"(Choices|Enum|Flag)$", ast.unparse(base)) for base in owner.bases)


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


def classify(path, line, name, defs, missed, prefixes):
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
    # PHP under website/ never calls the port, though it often has the
    # same name: website/ is grepped for the PR's evidence, not read here.
    full = f"server/{path}"
    others = [h for h in readers(name)
              if not (h[0] == full and h[1] == line) and not h[0].startswith("website/")]
    if any(not is_test(p) for p, _, _ in others):
        return None, []
    tests = sorted({p for p, _, _ in others})
    if tests:
        return "tests", tests
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not set(
            body_lines(node)) <= missed:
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


def wrappers(path, tree):
    """(name, callers outside tests, callers in tests) for each forwarding
    function with one caller outside tests."""
    found = []
    for node in ast.walk(tree):
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and not node.decorator_list and not node.name.startswith("__")
                and forwards(node)):
            own = range(node.lineno, node.end_lineno + 1)
            hits = [h for h in readers(node.name)
                    if not (h[0] == f"server/{path}" and h[1] in own)]
            hits = [h for h in hits if not h[0].startswith("website/")]
            app = sum(1 for p, _, _ in hits if not is_test(p))
            if app == 1:
                found.append((node.name, app, len(hits) - app))
    return found


def main():
    stmts, missed = coverage(DIR / "report.txt")
    vulture = defaultdict(list)
    for line in open(DIR / "vulture.txt"):
        m = re.match(r"([^:]+):(\d+): unused (\w+) '([^']+)'", line)
        if m and m[3] != "import":
            vulture[m[1]].append((int(m[2]), m[4]))
    dup, long = Counter(), defaultdict(list)
    for line in open(DIR / "pylint.txt"):
        if m := re.match(r"==([\w.]+):\[", line):
            dup[m[1].replace(".", "/") + ".py"] += 1
        if m := re.match(r"([^:]+):\d+: \[R0915\(too-many-statements\), ([\w.]+)\] "
                         r"Too many statements \((\d+)/", line):
            long[m[1]].append(f"{m[2]} ({m[3]})")
    for clone in json.load(open(DIR / "jscpd" / "jscpd-report.json"))["duplicates"]:
        for side in ("firstFile", "secondFile"):
            dup[clone[side]["name"]] += 1
    rows = []
    for path in app_files():
        dead, tests_only, wrapped = [], [], []
        if path.endswith(".py"):
            tree = ast.parse(Path(path).read_text())
            defs, prefixes = definitions(tree), built_prefixes(tree)
            for line, name in vulture[path]:
                kind, tests = classify(path, line, name, defs, missed[path], prefixes)
                if kind == "dead":
                    dead.append(name)
                elif kind == "tests":
                    tests_only.append(f"{name} ({', '.join(tests)})")
            wrapped = [f"{n} ({a} caller, {t} in tests)" for n, a, t in wrappers(path, tree)]
        lines = len(Path(path).read_text().splitlines())
        stm, miss = stmts.get(path, (0, 0))
        rows.append(((-len(dead), -(dup[path] + len(long[path]) + len(wrapped)), -miss, path),
                     [path, lines, stm, miss, len(vulture[path]), len(dead), "; ".join(dead),
                      dup[path], "; ".join(long[path]) or "", len(wrapped), "; ".join(wrapped),
                      "; ".join(tests_only)]))
    rows.sort()
    print("\t".join(["rank", "module", "lines", "statements", "unreached", "vulture",
                     "dead", "dead names", "duplicate blocks", "long functions",
                     "wrappers", "one-caller wrappers", "names only tests read"]))
    for i, (_, row) in enumerate(rows, 1):
        print("\t".join(str(v) for v in [i, *row]))


main()
