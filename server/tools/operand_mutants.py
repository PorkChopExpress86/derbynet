"""Lists the operand mutations of each `min()`, `max()` and `clamp()` and
each condition a diff adds, for the mutation table (plan/AGENT-BRIEF.md:
"mutate each operand").

#283's caps were `min(1em, 2.85vw)` and `min(1em, 2.5vw)`. Its mutations
removed whole caps or resized them, and none kept `2.85vw` alone, so the
`1em` operand went untested until review (#283 retro). This lists those
mutants, and `tools/mutate.py --listed` runs every one (#336 retro).

    tools/dev.sh uv run python tools/operand_mutants.py   # from the merge base
    tools/dev.sh uv run python tools/operand_mutants.py --base REV \\
        -- ui/static/ui/kiosk.css
    git diff A B | tools/dev.sh uv run python tools/operand_mutants.py --stdin

Each output line is `path:line  kind  old  ->  new`, where `old` occurs on
that line of the new file. For each added line it lists:

- `min(a, b, ...)` and `max(...)` (CSS, `Math.min`, Python): the call
  replaced by each operand alone. In Python an operand is a positional
  argument, and a call needs two: `key=`, `default=`, `*xs` and `**kw`
  are none, so `max(xs, key=f)` lists nothing, and an operand that is no
  atom keeps its own parentheses, `(a + b)`, so it stands where the call
  stood (#449: `key=lambda ...` made `return key=...`). A JavaScript or
  CSS call takes no named argument, so each of its operands is one. A
  call on a receiver of dotted names, `Math.max(...)`, is replaced with
  its receiver; one on any other receiver, `f().max(...)`, lists nothing.
  A JavaScript spread, `...xs`, is no operand, so `Math.max(0, ...xs)`
  lists nothing. A call written right after a minus, `-max(a, b)`, lists
  nothing either (`x-max(` in CSS is a name, not a call);
- `clamp(lo, x, hi)`: `x` alone, `max(lo, x)` (no upper bound) and
  `min(x, hi)` (no lower bound);
- a nested call's own mutants too, so `clamp(1rem, min(9vh, 11vw), 8rem)`
  lists `min(9vh, 11vw)`'s;
- a condition, JavaScript's `if (...)` and `.filter(x => ...)` and, when
  the file can't be read or parsed, Python's `if ...:`, `elif ...:` and a
  one-line comprehension's `if`, made true and made false (Python: a `.py`
  file, or a script with no extension whose shebang names Python, such as
  `plan/bin/affected-tests`), and, when
  it splits at the top level into `&&`/`||` (or `and`/`or`) operands, each
  operand made true and made false;
- in a JavaScript file, each listener an `addEventListener('name'` or
  `.on('name'` (htmx's, jQuery's) adds, its event renamed `never-name`, so
  it never fires. #344's review found an untested pointercancel listener,
  which no listed mutant removed (#344 retro). A registration that spans
  lines, takes its event from a variable, or sits in JavaScript inside a
  Python string (a browser test's helper) is left to hand mutants;
- in a `.js` file on disk, each call statement on one line right
  below a one-line `if (...) return` guard, moved above it (`moved`), so
  the call runs where the guard returns: #383's `carryHeldKeys()` below
  `if (!opener) return;` was moved by hand in review, and survived.

A Python file on disk is read by its AST instead, for its conditions:
each `if`, `elif`, `while`, ternary, comprehension and `case` guard
condition, and each
operand of every `and` and `or` (a `return a and b` too), wherever it
spans lines, when it touches an added line. In a test module (test_*.py,
*_test.py, conftest.py, or under a `tests` folder) an operand of an
`assert`'s top-level `and` is made False only, since a passing test holds
it true already (#500 retro). Its `old` is then the text of
its span, which can hold a newline, printed on one line; the line printed
is the span's first. A loop whose header touches an added line gets a
mutant whose body never runs: a `while` its condition made False, a `for`
its iterable made `()` (#345's scanner loop survived `break` in review).
A call made as a statement, `self._woken.notify_all()` or `await f()`, is
taken out (made `pass`), outside the test modules: #818's was on no list, and
review found that every test passed without it. One that only prints, or adds
an argument to a parser or a folder to `sys.path`, is left in (CALLS_LEFT_IN).
The rest is read one line at a time, so a JavaScript call or condition that
spans lines, a ternary, and a condition in a `while`, a `return` or an
arrow function outside `.filter()` are left out, and so is every branch
that is no condition in either language (a tuple element such as
`(ast.Global, ast.Nonlocal)`, a loop's bound): list those by hand.

In a Python file read by its AST, a JavaScript `if (...)` is listed only
inside a string literal, where the browser tests keep their JavaScript:
heats.py's `next((n for n, r, h, _ in index if (r, h) == current), 0)`
listed `r, h -> true`, JavaScript spliced into Python (#468). A literal
runs from its first quote to its last, so a comment between the parts of
an implicitly concatenated string counts as its text, and an `if (` there
is listed. A Python file with no tree, one that can't be read or parsed,
keeps the line rule: every `if (` but a line's leading Python `if` is read
as JavaScript, a comprehension's too, beside its Python rows.

A shell script (a `.sh` file, or a script whose shebang names a shell,
`#!/bin/bash` or `#!/usr/bin/env bash`) is read one line at a time, as
shell and no JavaScript, for each branch #549's review found untested in
tools/dev.sh, which no listed mutant reached (#549 retro):

- a `|| ...` fallback and an `&& ...` follow-on, outside quotes and
  brackets, made `|| true` and `&& true`, so it never runs; one that is
  `true` or `:` already, or ends the line to go on below, lists nothing;
- an `if`, `elif`, `while` or `until` condition on one line with its
  `then` or `do`, made true and made false, but a `while` is only made
  false and an `until` only true, which would never end;
- a case arm on one line, `pattern) ... ;;`, with each statement but a
  `shift`, `break`, `continue`, `exit`, `die`, `fail` or `return` taken
  out, so an option loop still moves on and stops; an arm that holds
  only a stop gets `:`, and one that only moves on lists nothing;
- a line that is a `die`, `fail` or `exit` alone, made `:`.

A mutant that `bash -n` rejects, where the script passes, is not listed:
#560's review found 7 of 1148, among them `|| {` made `|| true` and
`exit 0 ;;` made `:`. A shebang may hold a space, `#! /bin/bash`, as the
git hooks' do. A shell line inside a string that spans lines, such as a
`bash -c` script, is read as shell too, but an `awk` program in single
quotes is not, after options such as `-F'\\t'` or `-v a="$(f)"` and line
continuations, and the line that closes one is read from its quote on:
#739's `exit 1` in one was made `:`, an awk syntax error that every test
failed on, and read KILLED, and the `|| fail` after it went unlisted
(#739 retro). A condition or fallback that spans lines, a `[[ ... ]]`'s
own operators and a function's body as a whole are left to hand mutants.

In a shell script each whole number in a `$(( ))`, an `(( ))` or an awk
program, on one line or spanning lines, gets two `bound` mutants, the
number one less and one more, so a test sits at each value beside it:
#739's `$((61000 + RANDOM % 4536))` survived review's `% 4535`, `% 4537`
and `61001 +` (#739 retro). A number in a string or a comment, a `$1`, a
base's `10#` and a number with a leading zero get none; one less than 0
is written `(-1)`, since `x-0` made `x--1` is a decrement. An awk program
in double quotes, one read with `-f`, and an `awk` in a comment are not
read: test_every_awk_of_the_repos_scripts_is_read_or_named names each.

A Python file read by its AST also lists each member of a set literal
(`frozenset({...})`'s too) and of the tuple or list an `in` or `not in`
tests, taken away with its comma (#356's review took `"range"` out of a
lookup set, and the mutant survived). And for each `x > n`, `>=`, `<` or
`<=` whose right side is a whole-number literal, `-1` too, two `bound`
mutants: the operator flipped (`> n` made `>= n`) and the literal moved
one away from the values it lets through (`> n` made `> n+1`), so a test
sits at each value beside the bound (#580's `returncode > 1` survived
review's `> 5`).
A literal on the left, `0 < x`, is left to hand mutants.
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import Path

# A receiver of dotted names, `Math.` or `self.items.`, is part of the call,
# so a `Math.` call becomes its operand `a`, not `Math.a`; a call after
# any other receiver, `f().` or `xs[0].`, is no match (#449).
CALL = re.compile(r"(?<![\w.$-])((?:[A-Za-z_$][\w$]*\.)*)(min|max|clamp)\(")
JS_IF = re.compile(r"\b(?:if|else if)\s*\(")
FILTER = re.compile(r"\.filter\(\s*(\(?[\w, ]*\)?)\s*=>\s*")
LISTENER = re.compile(r"(?:\baddEventListener|\.on)\(\s*(['\"`])([^'\"`]+)\1")
# A JavaScript guard that ends its function early, on one line, and a call
# made as a statement of its own, on one line.
JS_GUARD = re.compile(r"^\s*if\s*\(.*\)\s*return\b[^;]*;?\s*$")
JS_CALL = re.compile(r"^\s*(?!(?:if|return|while|for|switch)\b)[\w$.]+\(.*\);?\s*$")
PY_IF = re.compile(r"^\s*(?:if|elif)\s+(.+):\s*(?:#.*)?$")
# A shell condition on one line with its `then` or `do`, a case arm on one
# line, and a line that ends the script.
SH_IF = re.compile(r"^\s*(if|elif|while|until)\s+(.+?)\s*;\s*(?:then|do)\b")
SH_ARM = re.compile(r"^\s*[^\s()#][^()]*\)\s+(.+?)\s*;;\s*(?:#.*)?$")
SH_STOP = re.compile(r"^\s*((?:die|fail|exit)(?:\s.*?)?)\s*$")
# An arm's statements that move an option loop on, or stop it.
SH_KEEP = re.compile(r"^(?:shift|break|continue|exit|die|fail|return)(?:\s|$)")
SH_SHEBANG = re.compile(rb"^#!\s*\S*/(?:env\s+)?(?:ba|da|k|z)?sh\b")
# The word `awk` where a shell command starts, not `'awk'` or `x-awk`; a
# whole number in shell arithmetic or awk, no part of a name, a `$1`, a
# decimal or a base's `10#`, and with no leading zero; and a string or a
# comment in either, whose `#` starts a word (`$#` is a count).
AWK = re.compile(r"(?<![^\s(|;&{`])awk(?=[ \t]|\\\n)")
# A string in single quotes, to the text's end when nothing closes it.
SINGLE_QUOTED = re.compile(r"'[^']*'?")
SH_NUMBER = re.compile(r"(?<![\w.$#\\])(?:0|[1-9]\d*)(?![\w.#])")
SH_NOT_CODE = re.compile(r'"(?:\\.|[^"\\\n])*"|(?<!\S)#[^\n]*')
OPEN, CLOSE = "([{", ")]}"


@dataclass(frozen=True)
class Mutant:
    path: str
    line: int
    kind: str
    old: str
    new: str
    # Where `old` sits in the file, as (start, end) offsets into its text;
    # None when the file was not read, the line is past its end, or `old` is
    # on its line more than once and not once in the JavaScript `if (...)`
    # that made the mutant (line_column()).
    span: tuple[int, int] | None = field(default=None, compare=False)

    def __str__(self) -> str:
        old = " ".join(self.old.split())
        new = self.new.replace("\n", " ")
        return f"{self.path}:{self.line}  {self.kind}  {old}  ->  {new}"


def closing(text: str, start: int) -> int | None:
    """The index of the bracket that closes the one opened just before
    `start`, skipping strings; None when the line ends first."""
    depth, quote = 1, None
    i = start
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = None
        elif c in "'\"`":
            quote = c
        elif c in OPEN:
            depth += 1
        elif c in CLOSE:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def split_top(text: str, seps: list[str]) -> list[str]:
    """`text` split at each separator outside brackets and strings."""
    parts, depth, quote, last, i = [], 0, None, 0, 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = None
        elif c in "'\"`":
            quote = c
        elif c in OPEN:
            depth += 1
        elif c in CLOSE:
            depth -= 1
        elif depth == 0:
            for sep in seps:
                if text.startswith(sep, i):
                    parts.append(text[last:i].strip())
                    last = i + len(sep)
                    i = last - 1
                    break
        i += 1
    parts.append(text[last:].strip())
    return parts


# Operands that stand where a call stood with no parentheses added; any
# other keeps its own. An int is no atom here: with the call's `.real`
# after it, it would read `1.real`.
ATOMS = (ast.Name, ast.Attribute, ast.Subscript, ast.Call)


def python_operands(call: str) -> list[str] | None:
    """A Python `min()` or `max()` call's operands, each as it can stand
    for the call, or [] when it has fewer than two; None when `call` is no
    Python, such as CSS in a Python string."""
    try:
        node = ast.parse(call, mode="eval").body
    except SyntaxError:
        return None
    args = [a for a in node.args if not isinstance(a, ast.Starred)]
    if len(args) < 2:
        return []
    out = []
    for a in args:
        text = ast.get_source_segment(call, a)
        atom = isinstance(a, ATOMS) or (
            isinstance(a, ast.Constant) and type(a.value) is not int
        )
        out.append(text if atom else f"({text})")
    return out


def call_mutants(text: str, python: bool = False) -> list[tuple[str, str, str]]:
    out = []
    for m in CALL.finditer(text):
        end = closing(text, m.end())
        if end is None:
            continue
        name, inner = m.group(2), text[m.end() : end]
        call = text[m.start() : end + 1]
        args = split_top(inner, [","])
        if name == "clamp" and len(args) == 3:
            lo, x, hi = args
            out.append(("clamp", call, x))
            out.append(("clamp", call, f"max({lo}, {x})"))
            out.append(("clamp", call, f"min({x}, {hi})"))
        elif name in ("min", "max"):
            operands = python_operands(call) if python else None
            if operands is None:
                operands = args
            # A spread, `...xs`, is no operand, as `*xs` is none in Python:
            # `Math.max(0, ...xs)` has one (#449). `...[a, b]` in a Python
            # string parses as Python, so this runs on both readers.
            operands = [a for a in operands if not a.startswith("...")]
            if len(operands) > 1:
                out += [(name, call, a) for a in operands]
    return out


def condition_mutants(cond: str, js: bool) -> list[tuple[str, str, str]]:
    true, false = ("true", "false") if js else ("True", "False")
    seps = [" && ", " || "] if js else [" and ", " or "]
    out = [("condition", cond, true), ("condition", cond, false)]
    operands = split_top(cond, seps)
    if len(operands) > 1:
        for op in operands:
            out.append(("operand", op, true))
            out.append(("operand", op, false))
    return out


def comprehension_mutants(text: str) -> list[tuple[str, str, str]]:
    """A one-line comprehension's filter, `[x for x in xs if COND]`."""
    out = []
    for m in re.finditer(r"\sfor\s.+?\sin\s.+?\sif\s+", text):
        depth, start = 0, None
        for i in range(m.start(), -1, -1):
            if text[i] in CLOSE:
                depth += 1
            elif text[i] in OPEN:
                if depth == 0:
                    start = i
                    break
                depth -= 1
        if start is None:
            continue
        end = closing(text, start + 1)
        if end is None or end < m.end():
            continue
        out += condition_mutants(text[m.end() : end].strip(), js=False)
    return out


def is_python(root: Path | None, path: str) -> bool:
    """A `.py` file, or a script whose shebang names Python, such as
    `plan/bin/affected-tests` (#320 retro)."""
    if path.endswith(".py"):
        return True
    if root is None or Path(path).suffix:
        return False
    try:
        with open(root / path, "rb") as f:
            first = f.readline()
    except OSError:
        return False
    return first.startswith(b"#!") and b"python" in first


def is_shell(root: Path | None, path: str) -> bool:
    """A `.sh` file, or a script with no extension whose shebang names a
    shell, such as `plan/bin/pr-wait`."""
    if path.endswith(".sh"):
        return True
    if root is None or Path(path).suffix:
        return False
    try:
        with open(root / path, "rb") as f:
            first = f.readline()
    except OSError:
        return False
    return bool(SH_SHEBANG.match(first))


def shell_parses(text: str) -> bool:
    """Whether `bash -n` reads the script without a syntax error."""
    done = subprocess.run(["bash", "-n"], input=text.encode(), capture_output=True)
    return done.returncode == 0


def shell_operators(text: str) -> tuple[list[tuple[int, str]], int]:
    """(column, operator) of each `||`, `&&` and `;` outside quotes and
    brackets, and the column a comment starts at, or the line's length."""
    found, depth, quote, i = [], 0, None, 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 1
            elif c == quote:
                quote = None
        elif c == "\\":
            i += 1
        elif c in "'\"":
            quote = c
        elif c == "#" and (i == 0 or text[i - 1] in " \t"):
            return found, i
        elif c in "({[":
            depth += 1
        elif c in ")}]":
            # A case arm's pattern ends in a `)` that opened nothing.
            depth = max(depth - 1, 0)
        elif depth == 0 and text[i : i + 2] in ("||", "&&"):
            found.append((i, text[i : i + 2]))
            i += 1
        elif depth == 0 and c == ";":
            found.append((i, ";"))
        i += 1
    return found, len(text)


def shell_mutants(text: str) -> list[tuple[str, str, str]]:
    """The mutants one line of a shell script holds (#549 retro)."""
    found = []
    ops, end = shell_operators(text)
    for n, (at, op) in enumerate(ops):
        if op == ";":
            continue
        stop = ops[n + 1][0] if n + 1 < len(ops) else end
        rest = text[at + 2 : stop].strip()
        # `|| true` is its own mutant, which mutants() drops.
        if rest and rest != ":" and not rest.endswith("\\"):
            kind = "fallback" if op == "||" else "follow-on"
            found.append((kind, f"{op} {rest}", f"{op} true"))
    if m := SH_IF.match(text):
        kind, condition = m.group(1), m.group(2)
        for value in {"while": ["false"], "until": ["true"]}.get(
            kind, ["true", "false"]
        ):
            found.append(("condition", condition, value))
    if m := SH_ARM.match(text):
        body = m.group(1)
        # Split where shell_operators() finds a `;`, not inside quotes.
        cuts = [at for at, op in shell_operators(body)[0] if op == ";"]
        parts = [
            body[a + 1 : b].strip()
            for a, b in zip([-1, *cuts], [*cuts, len(body)], strict=True)
        ]
        kept = [part for part in parts if SH_KEEP.match(part)]
        if len(kept) < len(parts):
            found.append(("arm", body, "; ".join(kept) or ":"))
        elif not any(re.match(r"(?:shift|break|continue)\b", k) for k in kept):
            found.append(("arm", body, ":"))
    elif m := SH_STOP.match(text):
        found.append(("stop", m.group(1), ":"))
    return found


def quoted_end(text: str, i: int) -> int:
    """Where the double-quoted string opened just before `i` ends, past a
    `$(...)` inside it, whose own quotes start again."""
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == '"':
            return i + 1
        elif text.startswith("$(", i):
            i = paren_end(text, i + 2)
        else:
            i += 1
    return i


def paren_end(text: str, i: int) -> int:
    """Where the `(` opened just before `i` closes, past quotes."""
    depth = 1
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "'":
            i = SINGLE_QUOTED.match(text, i).end()
            continue
        if c == '"':
            i = quoted_end(text, i + 1)
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return i


def word_end(text: str, i: int) -> int:
    """Where the shell word that starts at `i` ends."""
    while i < len(text) and text[i] not in " \t\n;|&<>()":
        c = text[i]
        if c == "\\":
            i += 2
        elif c == "'":
            i = SINGLE_QUOTED.match(text, i).end()
        elif c == '"':
            i = quoted_end(text, i + 1)
        elif text.startswith("$(", i):
            i = paren_end(text, i + 2)
        else:
            i += 1
    return i


def awk_programs(text: str) -> dict[int, tuple[int, int]]:
    """For each `awk` command of a shell script whose program is one word
    in single quotes, the offset of `awk` and the (start, end) offsets of
    the program, on one line or spanning lines. Its options, `-F x`,
    `-F'x'`, `-v a="$(...)"`, come first, across line continuations; an
    `awk` in a comment, one with `-f` and a program in double quotes are
    not read (#739 retro)."""
    out = {}
    for m in AWK.finditer(text):
        first = text.rfind("\n", 0, m.start()) + 1
        if m.start() - first >= shell_operators(text[first:].split("\n", 1)[0])[1]:
            continue
        i, arg = m.end(), False
        while True:
            while text.startswith((" ", "\t", "\\\n"), i):
                i += 2 if text[i] == "\\" else 1
            end = word_end(text, i)
            word = text[i:end]
            if not word:
                break
            if arg or word.startswith(("-F", "-v")) or word == "--":
                arg = not arg and word in ("-F", "-v")
                i = end
                continue
            if word[0] == "'" and text.find("'", i + 1) == end - 1:
                out[m.start()] = (i + 1, end - 1)
            break
    return out


def shell_arithmetic(text: str) -> list[tuple[int, int]]:
    """The (start, end) offsets of what each `$(( ))` and `(( ))` of a shell
    script holds, outside comments."""
    out = []
    for m in re.finditer(r"\(\(", text):
        first = text.rfind("\n", 0, m.start()) + 1
        line = text[first:].split("\n", 1)[0]
        if m.start() - first >= shell_operators(line)[1]:
            continue
        end = closing(text, m.end())
        if end is not None and text[end + 1 : end + 2] == ")":
            out.append((m.end(), end))
    return out


def shell_bounds(text: str, added: set[int]) -> list[tuple]:
    """(line, "bound", old, new, span): each whole number on a line in
    `added` of a shell script's arithmetic or awk programs, one less and
    one more (#739 retro)."""
    starts = offsets(text)
    out, seen = [], set()
    for a, b in sorted(shell_arithmetic(text) + [*awk_programs(text).values()]):
        code = SH_NOT_CODE.sub(lambda m: " " * len(m[0]), text[a:b])
        for m in SH_NUMBER.finditer(code):
            start, end = a + m.start(), a + m.end()
            line = bisect_right(starts, start) - 1
            if line not in added or start in seen:
                continue
            seen.add(start)
            # `x-0` made `x--1` is a decrement; `x-(-1)` is no syntax error.
            for new in (int(m[0]) - 1, int(m[0]) + 1):
                new = f"({new})" if new < 0 else str(new)
                out.append((line, "bound", m[0], new, (start, end)))
    return out


def line_mutants(
    path: str,
    text: str,
    python: bool,
    by_ast: bool = False,
    strings: list[tuple[int, int]] | None = None,
) -> list[tuple[str, str, str]]:
    """The mutants one line holds; with `by_ast`, its Python conditions are
    left to python_conditions(). With `strings`, the (start, end) columns,
    counted from the line's start, of the module's string literals, a
    JavaScript `if (` is read only inside one."""
    found = call_mutants(text, python)
    py_if = None
    if python and (m := PY_IF.match(text)):
        if not by_ast:
            found += condition_mutants(m.group(1).strip(), js=False)
        py_if = len(text) - len(text.lstrip())
    if python and not by_ast:
        found += comprehension_mutants(text)
        # With `strings`, a JavaScript `if (...)` is read only inside a
        # Python string literal, as the browser tests keep it; with none,
        # every `if (` is, but a line's leading Python `if (a, b) in seen:`.
    if not path.endswith(".css"):
        for m in JS_IF.finditer(text):
            if m.start() == py_if:
                continue
            if strings is not None and not any(a <= m.start() < b for a, b in strings):
                continue
            end = closing(text, m.end())
            if end is not None:
                found += condition_mutants(text[m.end() : end].strip(), js=True)
        for m in FILTER.finditer(text):
            end = closing(text, text.index("(", m.start()) + 1)
            if end is None:
                continue
            param, body = m.group(1).strip(), text[m.end() : end].strip()
            whole = text[m.start(1) : end].strip()
            found.append(("filter", whole, f"{param} => true"))
            found.append(("filter", whole, f"{param} => false"))
            found += condition_mutants(body, js=True)[2:]
    if not python:
        for m in LISTENER.finditer(text):
            quote, event = m.group(1), m.group(2)
            found.append(
                (
                    "listener",
                    text[m.start(1) : m.end()],
                    f"{quote}never-{event}{quote}",
                )
            )
    return found


def line_column(text: str, mutant: tuple[str, str, str], each: list) -> int | None:
    """Where a line mutant's text starts on its line: where the line holds
    it once, or where the condition of the one JavaScript if that made the
    mutant, the only mutant of the line with its text and value, holds it
    once. Replay.js's `stream` guard on `stop_camera(stream)` holds `stream`
    twice on its line, and #723's four such `--listed` mutants were REFUSED
    and run by hand, as about thirty were in earlier rounds (#723 retro).
    The `if (` is written out of this docstring, which would list it."""
    old = mutant[1]
    if text.count(old) == 1:
        return text.index(old)
    if each.count(mutant) != 1:
        return None
    found = []
    for m in JS_IF.finditer(text):
        end = closing(text, m.end())
        if end is None:
            continue
        cond = text[m.end() : end]
        if mutant in condition_mutants(cond.strip(), js=True):
            found.append(m.end() + cond.index(old) if cond.count(old) == 1 else None)
    return found[0] if len(found) == 1 else None


def offsets(text: str) -> list[int]:
    """The offset of each line's start in `text`, for 1-based line numbers."""
    starts = [0, 0]
    for i, c in enumerate(text):
        if c == "\n":
            starts.append(i + 1)
    return starts


def ast_offset(lines: list[str], starts: list[int], line: int, col: int) -> int:
    """The offset in the text of ast's `line` and `col`; ast's columns count
    UTF-8 bytes."""
    return starts[line] + len(lines[line - 1].encode()[:col].decode())


def string_spans(text: str) -> list[tuple[int, int]]:
    """The (start, end) offsets of each literal in a Python module, its
    strings and bytes (no other literal holds an `if (`): an f-string's
    text parts, not its `{...}` fields. An implicitly concatenated string
    spans its parts and any comment between them."""
    lines, starts = text.split("\n"), offsets(text)
    return [
        (
            ast_offset(lines, starts, n.lineno, n.col_offset),
            ast_offset(lines, starts, n.end_lineno, n.end_col_offset),
        )
        for n in ast.walk(ast.parse(text))
        if isinstance(n, ast.Constant)
    ]


# More members than this in one collection make a table, not a rule: its
# members get no rows, and main() names it (#370 review: a 400-name set
# listed 400 mutants).
MAX_MEMBERS = 20


def collections(tree: ast.AST) -> list[ast.Set | ast.Tuple | ast.List]:
    """Each set literal, `frozenset({...})`'s too, and each tuple or list an
    `in` or `not in` tests: #356's review took `"range"` out of LOOKUPS and
    `"values"` out of `("values_list", "values")`, and both survived."""
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Set):
            found[id(node)] = node
        elif isinstance(node, ast.Compare):
            for op, right in zip(node.ops, node.comparators, strict=True):
                if isinstance(op, (ast.In, ast.NotIn)) and isinstance(
                    right, (ast.Tuple, ast.List, ast.Set)
                ):
                    found[id(right)] = right
    return list(found.values())


def crowded(text: str, added: set[int]) -> list[tuple[int, int]]:
    """(line, members) of each of collections() that touches a line in
    `added` and has more than MAX_MEMBERS members."""
    return sorted(
        (node.lineno, len(node.elts))
        for node in collections(ast.parse(text))
        if len(node.elts) > MAX_MEMBERS
        and any(n in added for n in range(node.lineno, node.end_lineno + 1))
    )


def is_test(path: str) -> bool:
    """Whether `path` holds tests or their helpers: test_*.py, *_test.py,
    conftest.py, or any file under a `tests` folder."""
    parts = Path(path).parts
    name = parts[-1]
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
        or "tests" in parts[:-1]
    )


# Each ordering against a whole-number literal: the operator it flips to, so
# the literal itself changes sides, and the step that moves the literal so
# the value on its other side does.
BOUNDS = {
    ast.Gt: (">", ">=", 1),
    ast.GtE: (">=", ">", -1),
    ast.Lt: ("<", "<=", -1),
    ast.LtE: ("<=", "<", 1),
}


def whole(node: ast.expr) -> int | None:
    """The whole number a literal `n` or `-n` holds, or None."""
    sign = 1
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        node, sign = node.operand, -1
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return sign * node.value
    return None


def bounds(tree: ast.AST, text: str, at, touches) -> list[tuple]:
    """Two `bound` mutants for each `x > n`, `>=`, `<` and `<=` whose right
    side is a whole-number literal, `-n` too: the operator flipped, and `n`
    moved one away from the values it lets through. Together they hold a test at each
    value beside the bound. #580's `run.returncode > 1` survived review's
    `> 5`, since its test exited 128; `> 2` dies only by a test that exits 2
    (#580 retro)."""
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        left = node.left
        for op, right in zip(node.ops, node.comparators, strict=True):
            prev, left = left, right
            value = whole(right)
            if not (type(op) in BOUNDS and value is not None and touches(right)):
                continue
            sym, flipped, step = BOUNDS[type(op)]
            gap_start = at(prev.end_lineno, prev.end_col_offset)
            literal = at(right.lineno, right.col_offset)
            start = text.index(sym, gap_start, literal)
            end = at(right.end_lineno, right.end_col_offset)
            between = text[start + len(sym) : literal]
            old = text[start:end]
            for new in (
                flipped + between + text[literal:end],
                sym + between + str(value + step),
            ):
                out.append((right.lineno, "bound", old, new, (start, end)))
    return out


# Calls whose result nobody reads and no test is owed: the last name of each.
CALLS_LEFT_IN = {"print", "add_argument"}


def statement_calls(tree: ast.AST) -> list[ast.Expr]:
    """Each statement that is a call alone, awaited or not, its parentheses
    included."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Expr):
            continue
        call = node.value.value if isinstance(node.value, ast.Await) else node.value
        if not isinstance(call, ast.Call):
            continue
        name = ast.unparse(call.func)
        if name.rpartition(".")[2] in CALLS_LEFT_IN or name.startswith("sys.path."):
            continue
        found.append(node)
    return found


def python_conditions(
    text: str, added: set[int], test: bool = False
) -> list[tuple[int, str, str, str, tuple[int, int]]]:
    """(line, kind, old, new, span) for each condition and `and`/`or` operand
    of a Python module that touches a line in `added`; [] when it does not
    parse, which mutants() takes as no AST. In a `test` module an assert's
    `and` operands are made False only."""
    tree = ast.parse(text)
    lines = text.split("\n")
    starts = offsets(text)

    def at(line: int, col: int) -> int:
        return ast_offset(lines, starts, line, col)

    def entry(node: ast.expr | ast.Expr, kind: str, new: str):
        span = (
            at(node.lineno, node.col_offset),
            at(node.end_lineno, node.end_col_offset),
        )
        return (node.lineno, kind, text[span[0] : span[1]], new, span)

    def touches(node: ast.expr | ast.Expr) -> bool:
        return any(n in added for n in range(node.lineno, node.end_lineno + 1))

    tests, ops, loops = [], [], []
    # In a passing test each operand of an assert's top-level `and` is true,
    # so made True it changes nothing and can't die: #500's two `assert a and
    # b` listed four such mutants (#500 retro). An assert outside the tests,
    # such as a tool's check of a reply, can fail, so it keeps both (PR #517's
    # review).
    true_in_assert = set()
    for node in ast.walk(tree):
        if (
            test
            and isinstance(node, ast.Assert)
            and isinstance(node.test, ast.BoolOp)
            and isinstance(node.test.op, ast.And)
        ):
            true_in_assert.update(map(id, node.test.values))
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            loops.append(node)
        elif isinstance(node, (ast.If, ast.While, ast.IfExp)):
            tests.append(node.test)
        elif isinstance(node, ast.comprehension):
            tests += node.ifs
        elif isinstance(node, ast.match_case) and node.guard is not None:
            tests.append(node.guard)
        elif isinstance(node, ast.BoolOp):
            ops += node.values
    out = []
    for node in tests:
        if touches(node):
            out += [entry(node, "condition", "True"), entry(node, "condition", "False")]
    for node in ops:
        if touches(node):
            if id(node) not in true_in_assert:
                out.append(entry(node, "operand", "True"))
            out.append(entry(node, "operand", "False"))
    if not test:
        calls = filter(touches, statement_calls(tree))
        out += [entry(node, "call", "pass") for node in calls]
    out += bounds(tree, text, at, touches)
    # A loop's body that never runs (#345 retro); a `while` has it above.
    for node in loops:
        header = range(node.lineno, node.iter.end_lineno + 1)
        if any(n in added for n in header):
            out.append(entry(node.iter, "loop", "()"))
    # Each member taken away, with the comma beside it: the one after it,
    # or for the last, the one before it. A lone member's span is empty,
    # so mutants() drops it (old == new). A starred member is left whole:
    # `(*a, b)` less `b` no longer parses. A tuple of two keeps its comma,
    # since `("values_list")` is a string, and `in` on it a substring test
    # that `"values"` passes (#370 review). A collection of more than
    # MAX_MEMBERS is a table, not a rule: crowded() names it instead.
    for node in collections(tree):
        elts = node.elts
        if any(isinstance(e, ast.Starred) for e in elts) or len(elts) > MAX_MEMBERS:
            continue
        pair = (
            isinstance(node, ast.Tuple)
            and len(elts) == 2
            and not text[at(elts[1].end_lineno, elts[1].end_col_offset) :]
            .lstrip()
            .startswith(",")
        )
        for i, elt in enumerate(elts):
            if not touches(elt):
                continue
            if pair:
                span = (
                    at(elts[0].lineno, elts[0].col_offset),
                    at(elts[1].end_lineno, elts[1].end_col_offset),
                )
                other = elts[1 - i]
                kept = text[
                    at(other.lineno, other.col_offset) : at(
                        other.end_lineno, other.end_col_offset
                    )
                ]
                out.append(
                    (elt.lineno, "member", text[span[0] : span[1]], kept + ",", span)
                )
                continue
            if i + 1 < len(elts):
                span = (
                    at(elt.lineno, elt.col_offset),
                    at(elts[i + 1].lineno, elts[i + 1].col_offset),
                )
            else:
                before = elts[i - 1]
                span = (
                    at(before.end_lineno, before.end_col_offset),
                    at(elt.end_lineno, elt.end_col_offset),
                )
            out.append((elt.lineno, "member", text[span[0] : span[1]], "", span))
    return sorted(out, key=lambda e: (e[4][0], e[1] != "condition", -e[4][1]))


def added_lines(diff: str):
    """(path, new line number, text) for each line the diff adds."""
    path, line = None, 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            target = raw[4:]
            path = None if target == "/dev/null" else re.sub(r"^b/", "", target)
        elif raw.startswith("@@"):
            m = re.match(r"@@ -\S+ \+(\d+)", raw)
            line = int(m.group(1)) if m else 0
        elif path and raw.startswith("+"):
            yield path, line, raw[1:]
            line += 1
        elif path and not raw.startswith("-") and not raw.startswith("\\"):
            line += 1


def read(path: Path) -> str:
    """A file's text as `tools/mutate.py` reads it, bytes decoded as UTF-8
    with no newline translation, so a CRLF file's spans are its own (#358
    review: `read_text()` made them LF, and every mutant was refused)."""
    return path.read_bytes().decode()


def css_code(root: Path | None, path: str) -> list[str] | None:
    """A stylesheet's lines with its comments blanked, so the values a
    comment quotes are not listed; None when the file is not on disk."""
    if root is None or not path.endswith(".css"):
        return None
    try:
        text = read(root / path)
    except OSError, UnicodeDecodeError:
        return None

    def spaces(m: re.Match) -> str:
        return re.sub(r"[^\n]", " ", m.group(0))

    blanked = re.sub(r"/\*.*?\*/", spaces, text, flags=re.S)
    return blanked.splitlines()


def source(root: Path | None, path: str) -> str | None:
    if root is None:
        return None
    try:
        return read(root / path)
    except OSError, UnicodeDecodeError:
        return None


def mutants(diff: str, root: Path | None = None) -> list[Mutant]:
    """Each mutant the diff's added lines hold, by file and then by line;
    with `root`, the tree the diff's new side is checked out in, a Python
    file's conditions come from its AST, and each mutant has its span."""
    added: dict[str, list[tuple[int, str]]] = {}
    for path, line, text in added_lines(diff):
        added.setdefault(path, []).append((line, text))
    out = []
    for path, rows in added.items():
        code, python, shell, text = (
            css_code(root, path),
            is_python(root, path),
            is_shell(root, path),
            source(root, path),
        )
        conditions, spans = [], None
        if python and text is not None:
            try:
                conditions = python_conditions(
                    text, {line for line, _ in rows}, is_test(path)
                )
                spans = string_spans(text)
                by_ast = True
            except SyntaxError:
                by_ast = False
        else:
            by_ast = False
        starts = offsets(text) if text is not None else None
        lines = text.split("\n") if text is not None else None
        found = []
        # A shell mutant that `bash -n` rejects, where the script passed, is
        # dropped: #560's review found 7 of 1148, `|| {` made `|| true` among
        # them, and each left a `--listed` round at exit 2.
        check_shell = shell and text is not None and shell_parses(text)
        awk = []
        if shell and text is not None:
            awk = awk_programs(text).values()
            conditions = shell_bounds(text, {line for line, _ in rows})
        for line, row in rows:
            if code is not None and line <= len(code):
                row = code[line - 1]
            strings = None
            if spans is not None and line <= len(lines):
                strings = [(a - starts[line], b - starts[line]) for a, b in spans]
            if shell:
                # A line an awk program spans is shell only after its quote.
                at = starts[line] if lines is not None and line <= len(lines) else -1
                for start, end in awk:
                    if start <= at < end:
                        row = " " * (end - at + 1) + row[end - at + 1 :]
                each = shell_mutants(row)
            else:
                each = line_mutants(path, row, python, by_ast, strings)
            for kind, old, new in each:
                span = None
                if lines is not None and line <= len(lines):
                    col = line_column(lines[line - 1], (kind, old, new), each)
                    if col is not None:
                        start = starts[line] + col
                        span = (start, start + len(old))
                        if check_shell and not shell_parses(
                            text[:start] + new + text[start + len(old) :]
                        ):
                            continue
                found.append((line, 0, Mutant(path, line, kind, old, new, span)))
        for line, kind, old, new, span in conditions:
            found.append((line, 1, Mutant(path, line, kind, old, new, span)))
        # A moved call in JavaScript inside a Python string is left to hand
        # mutants.
        if lines is not None and path.endswith(".js"):
            for line, old, new, span in moved_calls(lines, starts, rows):
                found.append((line, 0, Mutant(path, line, "moved", old, new, span)))
        found.sort(key=lambda f: (f[0], f[1]))
        out += [m for _, _, m in found if m.old != m.new]
    return out


def moved_calls(lines: list[str], starts: list[int], rows) -> list[tuple]:
    """For each added JavaScript call statement right below a one-line
    `if (...) return` guard, the two lines swapped, so the call runs before
    the guard: (line, old, new, span). #383's `carryHeldKeys()` sat below
    `if (!opener) return;`, its move above the guard survived review's
    hand mutant, and no listed mutant moved it (#383 retro)."""
    out = []
    for line, _ in rows:
        if line < 2 or line > len(lines):
            continue
        guard, call = lines[line - 2], lines[line - 1]
        if JS_GUARD.match(guard) and JS_CALL.match(call):
            start = starts[line - 1]
            span = (start, start + len(guard) + 1 + len(call))
            out.append((line, f"{guard}\n{call}", f"{call}\n{guard}", span))
    return out


def crowded_in(diff: str, root: Path | None) -> list[tuple[str, int, int]]:
    """(path, line, members) of each crowded() collection in the diff's
    Python files on disk."""
    added: dict[str, set[int]] = {}
    for path, line, _ in added_lines(diff):
        added.setdefault(path, set()).add(line)
    out = []
    for path, lines in added.items():
        text = source(root, path)
        if text is None or not is_python(root, path):
            continue
        try:
            out += [(path, line, n) for line, n in crowded(text, lines)]
        except SyntaxError:
            continue
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/master")
    parser.add_argument("--stdin", action="store_true", help="read the diff from stdin")
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(argv)
    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True
    )
    root = Path(top.stdout.strip()) if top.returncode == 0 else None
    if args.stdin:
        diff = sys.stdin.read()
    else:
        diff = subprocess.run(
            # From the merge base, as affected-tests diffs: from BASE itself,
            # a line master changed after the branch left it read as added
            # (#348 retro).
            ["git", "diff", "-U0", "--merge-base", args.base, "--", *args.paths],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    found = mutants(diff, root)
    for m in found:
        print(m)
    for path, line, members in crowded_in(diff, root):
        print(
            f"{path}:{line}: {members} members, over {MAX_MEMBERS}: no member rows;"
            " take away by hand the ones a rule reads",
            file=sys.stderr,
        )
    if not found:
        print("no min(), max(), clamp() or condition on an added line", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
