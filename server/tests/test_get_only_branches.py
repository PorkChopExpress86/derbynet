"""A test that a request's method is GET sits only in a view that refuses HEAD.

Django serves HEAD wherever GET is allowed (`require_safe`, #568), so a
`== "GET"` test elsewhere sends a HEAD down the other branch. #568's review
found `accept_token`, the check-in page's pre-guard, granting the QR token on
GET only: a HEAD to `/checkin/?tok=...` went to the login page where a GET
opened check-in (#568 retro). A view decorated `require_http_methods` with a
list that has no "HEAD" never sees one, so its GET test stands, and so does
a function nested in it. Anywhere else, test `request.method in ("GET",
"HEAD")`, or drop the method test.

It reads a comparison with any `.method` (`self.request.method`,
`req.method`), with `.lower()` or `.upper()` on it, or with
`request.META["REQUEST_METHOD"]`, on either side, and a `match` on one. A
name a module assigns at its top level (`METHODS = ("GET",)`) reads as its
value, and the tests of one `or` count together. It leaves unread a method
held in a variable (`method = request.method`), a name assigned anywhere but
the module's top level, and `getattr(request, "method")`.
"""

import ast
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent
DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
CASES = ("lower", "upper")


def _is_method(node) -> bool:
    """`x.method`, with `.lower()` or `.upper()`, or `x.META["REQUEST_METHOD"]`."""
    if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in CASES:
        node = node.func.value
    if isinstance(node, ast.Subscript):
        return getattr(node.slice, "value", None) == "REQUEST_METHOD"
    return isinstance(node, ast.Attribute) and node.attr == "method"


class _Reader:
    def __init__(self, tree):
        self.named = {
            target.id: node.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        self.found = []
        self.visit(tree, "<module>", False)

    def names(self, node) -> set[str]:
        """The strings in `node`, upper-cased; a top-level name's by its value."""
        node = self.named.get(getattr(node, "id", None), node)
        return {
            c.value.upper()
            for c in ast.walk(node)
            if isinstance(c, ast.Constant) and isinstance(c.value, str)
        }

    def tested(self, node) -> set[str] | None:
        """The names a comparison with a method tests it against, else None."""
        if not isinstance(node, ast.Compare):
            return None
        operands = [node.left, *node.comparators]
        if not any(map(_is_method, operands)):
            return None
        return set().union(*(self.names(o) for o in operands if not _is_method(o)))

    def refuses_head(self, function) -> bool:
        for decorator in function.decorator_list:
            if (
                isinstance(decorator, ast.Call)
                and getattr(decorator.func, "id", getattr(decorator.func, "attr", ""))
                == "require_http_methods"
            ):
                given = [*decorator.args, *(k.value for k in decorator.keywords)]
                names = set().union(*map(self.names, given))
                return "GET" in names and "HEAD" not in names
        return False

    def judge(self, names, node, scope, refuses):
        if not refuses and "GET" in names and "HEAD" not in names:
            self.found.append((node.lineno, scope))

    def visit(self, node, scope, refuses):
        if isinstance(node, DEFS):
            scope, refuses = node.name, refuses or self.refuses_head(node)
        children = list(ast.iter_child_nodes(node))
        tested = self.tested(node)
        if tested is not None:
            self.judge(tested, node, scope, refuses)
            children = []
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            parts = [self.tested(value) for value in node.values]
            self.judge(set().union(*filter(None, parts)), node, scope, refuses)
            children = [v for v, p in zip(node.values, parts, strict=True) if p is None]
        elif isinstance(node, ast.Match) and _is_method(node.subject):
            cases = set().union(*(self.names(case.pattern) for case in node.cases))
            self.judge(cases, node, scope, refuses)
        for child in children:
            self.visit(child, scope, refuses)


def head_blind_branches(source: str) -> list[tuple[int, str]]:
    """(line, function or `<module>`) of each test of a request's method
    that names GET without HEAD, outside a view that refuses HEAD."""
    return sorted(_Reader(ast.parse(source)).found)


def scanned(relative: Path) -> bool:
    """App code: neither a test nor a dependency in CI's `server/.venv`."""
    return relative.suffix == ".py" and not {".venv", "tests"} & set(relative.parts)


def test_a_get_test_outside_a_view_that_refuses_head_is_found():
    source = (
        "def accept_token(request):\n"
        '    if request.method == "GET" and "tok" in request.GET:\n'
        "        return 1\n"
        "@require_safe\n"
        "def page(request):\n"
        '    if request.method != "GET":\n'
        "        return 2\n"
        "@require_http_methods(['GET', 'HEAD', 'POST'])\n"
        "async def edit(request):\n"
        '    return request.method in ("GET",)\n'
        "@require_http_methods(METHODS)\n"
        "def unknown(request):\n"
        '    return request.method == "GET"\n'
        '@vary_on_method("GET")\n'
        "def varied(request):\n"
        '    return request.method == "GET"\n'
    )
    assert head_blind_branches(source) == [
        (2, "accept_token"),
        (6, "page"),
        (10, "edit"),
        (13, "unknown"),
        (16, "varied"),
    ]


def test_other_spellings_of_a_get_test_are_found():
    source = (
        "METHODS = ('GET',)\n"
        "def reversed_operands(request):\n"
        '    return "GET" == request.method and "tok" in request.GET\n'
        "class Page(View):\n"
        "    def dispatch(self, request):\n"
        '        return self.request.method == "GET"\n'
        "def short_name(req):\n"
        '    return req.method.lower() == "get" or req.method.upper() == "GET"\n'
        "def matched(request):\n"
        "    match request.method:\n"
        '        case "GET":\n'
        "            return 1\n"
        "def named(request):\n"
        "    return request.method in METHODS\n"
        "def meta(request):\n"
        '    return request.META["REQUEST_METHOD"] == "GET"\n'
        'AT_IMPORT = request.method == "GET"\n'
        "def lambdas(request):\n"
        '    return (lambda r: r.method == "GET")(request)\n'
        "def both(request):\n"
        '    return request.method == "GET" and request.method != "HEAD"\n'
        "def grouped(request, tok, skip):\n"
        '    return (request.method == "GET" and tok) or skip\n'
    )
    assert head_blind_branches(source) == [
        (3, "reversed_operands"),
        (6, "dispatch"),
        (8, "short_name"),
        (10, "matched"),
        (14, "named"),
        (16, "meta"),
        (17, "<module>"),
        (19, "lambdas"),
        (21, "both"),
        (23, "grouped"),
    ]


def test_a_nested_function_is_judged_once_by_its_own_and_its_view_s_decorators():
    source = (
        '@require_http_methods(["GET", "POST"])\n'
        "def edit(request):\n"
        "    def helper():\n"
        '        return request.method == "GET"\n'
        "    return helper()\n"
        "def outer(request):\n"
        "    def inner():\n"
        '        return request.method == "GET"\n'
        "    return inner()\n"
    )
    assert head_blind_branches(source) == [(8, "inner")]


def test_a_view_that_refuses_head_or_a_test_that_names_head_passes():
    source = (
        "@login_required\n"
        '@require_http_methods(["GET", "POST"])\n'
        "def edit(request):\n"
        '    if request.method == "GET":\n'
        "        return 1\n"
        "@http.require_http_methods(('GET', 'POST'))\n"
        "def other(request):\n"
        '    return request.method == "GET"\n'
        "def guard(request):\n"
        '    return request.method in ("GET", "HEAD")\n'
        "def poster(request, method):\n"
        '    return request.method in ("POST", 0) or request.method == method\n'
        "def kind(request):\n"
        '    return request.kind == "GET" or self.request.method == "POST"\n'
        "def either(request):\n"
        '    return request.method == "GET" or request.method == "HEAD"\n'
        "@require_http_methods(SAFE_AND_POST)\n"
        "def by_name(request):\n"
        '    return request.method == "GET"\n'
        "SAFE_AND_POST = ['GET', 'POST']\n"
        "def kinds(kind):\n"
        "    match kind:\n"
        '        case "GET":\n'
        "            return 1\n"
    )
    assert head_blind_branches(source) == []


def test_app_code_is_read_and_tests_and_dependencies_are_not():
    assert scanned(Path("ui/checkin/views.py"))
    assert not scanned(Path("ui/tests/test_checkin.py"))
    assert not scanned(Path(".venv/lib/django/views/generic/base.py"))
    assert not scanned(Path("ui/static/ui/kiosk.js"))


def test_every_get_test_sits_in_a_view_that_refuses_head():
    found = [
        f"{path.relative_to(SERVER)}:{line} {name}"
        for path in sorted(SERVER.rglob("*.py"))
        if scanned(path.relative_to(SERVER))
        for line, name in head_blind_branches(path.read_text(encoding="utf-8"))
    ]
    assert found == [], (
        'A HEAD takes the non-GET branch here: test request.method in ("GET",'
        ' "HEAD"), or decorate the view require_http_methods without "HEAD"'
        " (#568). Unread: a method held in a variable, a name not assigned at"
        f' the module\'s top level, getattr(request, "method"): {found}'
    )
