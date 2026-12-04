"""A branch on `request.method == "GET"` sits only in a view that refuses HEAD.

Django serves HEAD wherever GET is allowed (`require_safe`, #568), so a
`== "GET"` test elsewhere sends a HEAD down the other branch. #568's review
found `accept_token`, the check-in page's pre-guard, granting the QR token on
GET only: a HEAD to `/checkin/?tok=...` went to the login page where a GET
opened check-in (#568 retro). A view decorated `require_http_methods` with a
list that has no "HEAD" never sees one, so its GET test stands. Anywhere
else, test `request.method in ("GET", "HEAD")`, or drop the method test.
"""

import ast
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent


def _constants(node) -> set:
    return {c.value for c in ast.walk(node) if isinstance(c, ast.Constant)}


def _get_without_head(node) -> bool:
    if not isinstance(node, ast.Compare) or ast.unparse(node.left) != "request.method":
        return False
    names = set().union(*map(_constants, node.comparators))
    return "GET" in names and "HEAD" not in names


def _refuses_head(function) -> bool:
    for decorator in function.decorator_list:
        names = _constants(decorator)
        if "require_http_methods(" in ast.unparse(decorator) and "GET" in names:
            return "HEAD" not in names
    return False


def head_blind_branches(source: str) -> list[tuple[int, str]]:
    """(line, function) of each GET-without-HEAD test in a function that is
    not a view refusing HEAD."""
    return sorted(
        (node.lineno, function.name)
        for function in ast.walk(ast.parse(source))
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not _refuses_head(function)
        for node in ast.walk(function)
        if _get_without_head(node)
    )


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
        '    return request.method == "POST" or request.method == method\n'
        "def kind(request):\n"
        '    return request.kind == "GET" or self.request.method == "POST"\n'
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
        f" (#568): {found}"
    )
