"""Each PHP file and line the port cites (`vote.php:67`, `kiosks.inc:27-31`)
names a file of the PHP tree and a line with code on it. It reads the
server's sources and the testing/ scripts and READMEs, and a cite may name a
testing/ file too (`testing/puppeteer/ondeck-columns-test.js:12`): #240 cited
PHP from test-visit-each-page.sh, which this never read, and lost three
rounds to a puppeteer cite this called "no such PHP file" (#240 retro).

#54 wrote seven cites from memory of an earlier read, and three landed on a
blank line or a lone brace (`voterid.inc:34`, `vote.php:146`). This finds
those and a file that was renamed or never existed. A cite one line off onto
other code still passes, as #240's `action.replay.message.inc:3` (copied from
the lead's message; the TODO is on line 4) did: copy cites from `grep -n`, not
memory or a message.
`tests/test_php_claims.py` (#53 retro) checks that a claim has a cite at all.

A cite may name a file of the port too (`kiosk.css:353`,
`server/accounts/defaults.py:15`), and may be written in prose
(`` `kiosk.css` line 353 ``). #250 wrote "kiosk.css line 351" because this
called `kiosk.css:351` "no such PHP file", and nothing read the prose form; a
CSS edit above it had moved the rule to line 353 (#250 retro). The browser
timer's sources under timer/ are read as cite targets too
(`timer/derbynet-timer/src/js/host_poller.js:216`, #307 retro). A `.py` cite
needs a folder (`accounts/defaults.py:15`), since tests print made-up ones
(`test_late.py:3`).

A cite whose lines are all comments names the comment above the code, not
the code: #494 cited `now-racing.js:11`, the comment over the linger call on
line 12, and review found it. A comment is a line comment (`//` in
JavaScript, PHP and kiosk files, `#` in PHP, Python and kiosk files) or
inside a block comment (`/* */`, and `<!-- -->` in HTML and kiosk files),
middle lines included. Where `/* */` is read, a one-line string is skipped,
so its `/*` opens no block: setup.js:6's `'text/*,.conf,.pref'` read lines 6
to 51 as one comment and made #48 drop setup.js:41 from two true cites (#48
retro). A string that spans lines can still read as a comment, and a Python
docstring reads as code. A comment is cited on purpose
with "comment", "commented" or "TODO" within a few words of the cite
(`action.photo.rotate.inc:5`, its header comment).

#62 deletes the PHP tree at the cutover, and the cites of it stay (D171). A
cite of a file the checkout lacks passes when plan/deleted-php-files.tsv lists
the file with at least that many lines (#831). The list holds no text, so it
shows no blank line, brace or comment: those are checked only while the file
is in the checkout, as every PHP cite's was up to the deletion. A port file
with the name of a deleted one (`vote.js`) is then checked less strictly too:
a cite of less than the whole path passes on a line that either has.
"""

import re
import unittest
from collections import defaultdict
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent
ROOT = SERVER.parent
# The PHP tree, the templates build.xml makes some of its files from, and the
# suites in testing/, whose puppeteer scripts a replacement test cites
# (`testing/puppeteer/ondeck-columns-test.js:12`; #240 retro).
# The port's own files are cited too (#250 retro), and the browser timer the
# port serves unchanged (ADR 0011), whose cite #307 had to rewrite as a
# function name because this called it "no such file" (#307 retro).
PHP_TREES = (
    ROOT / "website",
    ROOT / "templates",
    ROOT / "testing",
    ROOT / "timer",
    SERVER,
)
SUFFIXES = (".php", ".inc", ".js", ".kiosk", ".css", ".html")
SKIP = {".venv", "node_modules", "var", "__pycache__", "vendor"}
# The testing/ scripts and READMEs cite PHP too (#240's test-visit-each-page.sh).
TESTING_SUFFIXES = (".sh", ".md", ".js")
# `file:12`, `file:12-15`, or in prose `file` line 12 / `file`, lines 12-15.
WHERE = r"(?:`?:|`?,? lines? )(?P<first>\d+)(?:-(?P<last>\d+))?\b"
CITE = re.compile(
    r"(?<![\w/.-])(?P<file>(?:(?:[\w-]+/)*[\w.-]+(?:"
    + "|".join(re.escape(s) for s in SUFFIXES)
    + r")|(?:[\w-]+/)+[\w.-]+\.py))"
    + WHERE
)
# A line with no letter, digit or quote on it: blank, or a lone brace.
NO_CODE = re.compile(r"[^\w'\"$]*")
# Comments by the cited file's suffix (#494 retro): block comments, and
# what starts a line comment.
# A one-line string comes first in the `/* */` pass, so that a `/*` in it
# opens no comment (#48 retro). The `<!-- -->` pass reads no strings, since
# an apostrophe in HTML prose opens none (PR 771 review); a kiosk file runs
# it first.
STRING = r"'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\""
SLASH_STAR = STRING + r"|/\*.*?\*/"
ANGLE = r"<!--.*?-->"
BLOCK = {
    ".php": (SLASH_STAR,),
    ".inc": (SLASH_STAR,),
    ".js": (SLASH_STAR,),
    ".css": (SLASH_STAR,),
    ".html": (ANGLE,),
    ".kiosk": (ANGLE, SLASH_STAR),
}
LINE_COMMENT = {
    ".php": ("//", "#"),
    ".inc": ("//", "#"),
    ".js": ("//",),
    ".py": ("#",),
    ".kiosk": ("//", "#"),
}
# Near the cite, the citing text says it cites a comment: up to 40
# characters before it or 20 after.
NAMES_A_COMMENT = re.compile(r"\b[Cc]omment(?:s|ed)?\b|\bTODO\b")


def comment_lines(text: str, suffix: str) -> set[int]:
    """The 1-based numbers of the lines of `text` that hold only comments."""
    for block in BLOCK.get(suffix, ()):
        text = re.sub(
            block,
            lambda m: m[0] if m[0][0] in "'\"" else re.sub(r"[^\n]", " ", m[0]),
            text,
            flags=re.DOTALL,
        )
    starts = LINE_COMMENT.get(suffix, ())
    return {
        number
        for number, line in enumerate(text.splitlines(), 1)
        if not line.strip() or line.lstrip().startswith(starts)
    }


def php_files() -> dict[str, list[Path]]:
    found = defaultdict(list)
    for tree in PHP_TREES:
        for path in tree.rglob("*"):
            if (
                path.suffix in (*SUFFIXES, ".py")
                and path.is_file()
                and not SKIP.intersection(path.parts)
            ):
                found[path.name].append(path)
    return found


def listed_files(text: str) -> dict[str, int]:
    """The files of a plan/deleted-php-files.tsv that reads `text`, each with
    its line count."""
    rows = (row.split("\t") for row in text.splitlines())
    return {path: int(count) for count, path in rows}


def deleted_files(root: Path = ROOT) -> dict[str, int]:
    """The listed files that the checkout lacks."""
    text = (root / "plan" / "deleted-php-files.tsv").read_text()
    return {
        path: count
        for path, count in listed_files(text).items()
        if not (root / path).exists()
    }


def problem(
    cite: re.Match,
    files: dict[str, list[Path]],
    deleted: dict[str, int],
    line: str,
) -> str | None:
    """Why the cite points nowhere, or None. `line` is the citing line."""
    file = cite["file"]
    rel = (
        file.removeprefix("website/").removeprefix("templates/").removeprefix("server/")
    )
    first = int(cite["first"])
    last = int(cite["last"] or first)
    # A cite names a file by its path or by the end of it.
    gone = {
        path: count
        for path, count in deleted.items()
        if f"/{path}".endswith(f"/{file}")
    }
    # Before the port's files, whose names a deleted file may share.
    if any(0 < first <= last <= count for count in gone.values()):
        return None
    # The whole path of a deleted file never means the port's.
    named = [] if file in gone else files.get(Path(rel).name, [])
    matches = [p for p in named if p.as_posix().endswith("/" + rel)]
    if not matches:
        return "past the end of the deleted file" if gone else "no such file"
    why = "no code on that line"
    near = line[max(cite.start() - 40, 0) : cite.end() + 20]
    for path in matches:
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        cited = [
            n
            for n in range(first, last + 1)
            if n <= len(lines) and not NO_CODE.fullmatch(lines[n - 1])
        ]
        if not 0 < first <= last <= len(lines) or not cited:
            continue
        if set(cited) <= comment_lines(text, path.suffix):
            if NAMES_A_COMMENT.search(near):
                return None
            why = "a comment, not code (cite the code, or say comment)"
            continue
        return None
    return why


def sources():
    for tree, suffixes in (
        (SERVER, (".py", ".js", ".html", ".md", ".css")),
        (ROOT / "testing", TESTING_SUFFIXES),
    ):
        for path in sorted(tree.rglob("*")):
            if path.suffix not in suffixes or path == Path(__file__):
                continue
            if SKIP.intersection(path.relative_to(tree).parts[:-1]):
                continue
            yield path


def checker(files, deleted):
    def check(text):
        return problem(CITE.search(text), files, deleted, text)

    return check


COMMENT = "a comment, not code (cite the code, or say comment)"


def test_a_cite_to_a_blank_line_a_brace_or_no_file_is_found(tmp_path):
    page = tmp_path / "page.php"
    page.write_text("<?php\n// The names.\n$a = 1;\n\nif ($a) {\n  show($a);\n}\n")
    files = {"page.php": [page]}
    check = checker(files, {})
    assert check("page.php:3") is None
    assert check("page.php:5-6") is None
    assert check("page.php:4") == "no code on that line"
    assert check("page.php:7") == "no code on that line"
    assert check("page.php:8") == "no code on that line"
    assert check("page.php:0") == "no code on that line"
    assert check("page.php:3-8") == "no code on that line"
    assert check("no-such-page.php:3") == "no such file"
    # A comment line, unless the citing line says so (#494 retro).
    assert check("page.php:2") == COMMENT
    assert check("page.php:2-3") is None
    assert check("the comment, page.php:2") is None
    assert check("its TODO, page.php:2") is None
    assert check("`page.php:2` is commented out") is None
    # The word is near the cite, so it excuses no other cite on the line;
    # TODO is matched in capitals, so "mastodon" is no TODO (#512 review).
    far = "a comment at `page.php:2`, and code at "
    line = far + "x" * 40 + " page.php:2"
    assert problem(CITE.search(line, len(far) + 40), files, {}, line) == COMMENT
    assert check("mastodon, page.php:2") == COMMENT


def test_a_cite_of_a_deleted_file_is_checked_against_its_listed_count(tmp_path):
    """The list says how many lines a deleted file had, not what they held."""
    (tmp_path / "plan").mkdir()
    (tmp_path / "plan" / "deleted-php-files.tsv").write_text(
        "2\twebsite/here.php\n4\twebsite/js/vote.js\n3\twebsite/vote.php\n"
    )
    here = tmp_path / "website" / "here.php"
    here.parent.mkdir()
    here.write_text("a();\n\n")
    port = tmp_path / "server" / "js" / "vote.js"
    port.parent.mkdir(parents=True)
    port.write_text("\n\n\n\na();\n\n")
    files = {"here.php": [here], "vote.js": [port]}
    check = checker(files, deleted_files(tmp_path))
    assert check("vote.php:3") is None
    assert check("`website/vote.php:1-3`") is None
    past = "past the end of the deleted file"
    assert check("vote.php:4") == past
    assert check("vote.php:3-4") == past
    assert check("vote.php:0") == past
    assert check("vote.php:3-2") == past
    # Never there, and not in that folder.
    assert check("never.php:1") == "no such file"
    assert check("inc/vote.php:1") == "no such file"
    assert check("s/vote.js:1") == "no such file"
    # The port's js/vote.js has code on line 5, past the deleted one's count. A
    # cite of the deleted one's whole path never means the port's.
    assert check("website/js/vote.js:4") is None
    assert check("website/js/vote.js:5") == past
    assert check("js/vote.js:4") is None
    assert check("js/vote.js:5") is None
    assert check("vote.js:5") is None
    assert check("vote.js:6") == "no code on that line"
    # The checkout still holds this one, so its text is read.
    assert check("here.php:1") is None
    assert check("here.php:2") == "no code on that line"


def test_each_form_of_a_cite_finds_each_listed_file():
    """Its whole path, its path without the top folder and its bare name, as
    if every file on the list were deleted."""
    listed = listed_files((ROOT / "plan" / "deleted-php-files.tsv").read_text())
    check = checker({}, listed)
    tops = set()
    for path, count in listed.items():
        for form in (path, path.partition("/")[2], Path(path).name):
            # The pattern reads no name with a space or another suffix, and no
            # .py with no folder.
            if count and CITE.fullmatch(f"{form}:{count}"):
                assert check(f"{form}:{count}") is None, form
                tops.add(path.partition("/")[0])
        if CITE.fullmatch(f"{path}:1"):
            assert check(f"{path}:{count + 1}") == "past the end of the deleted file"
    assert tops == {
        "demo",
        "extras",
        "installer",
        "server",
        "templates",
        "testing",
        "website",
    }


def test_a_cite_to_the_port_or_the_timer_is_checked():
    check = checker(php_files(), deleted_files())
    # The browser timer the port serves unchanged (#307 retro).
    assert check("timer/derbynet-timer/src/js/host_poller.js:216-222") is None
    assert check("timer/derbynet-timer/src/js/no_such_poller.js:1") == "no such file"
    # The port's own files, and the prose form (#250 retro).
    assert check("`server/accounts/defaults.py:15`") is None
    assert check("accounts/no_such_module.py:1") == "no such file"
    assert check("`kiosk.css` line 7") is None
    assert check("kiosk.css, lines 6") == "no code on that line"
    assert check("`kiosk.css` lines 6-8") is None
    assert check("`kiosk.css` line 1") == COMMENT
    assert check("ui/static/ui/kiosk.css:6") == "no code on that line"
    # A block comment's middle line, with no `*` (#512 review).
    assert check("`kiosk.css` line 3") == COMMENT


# unittest's skip, since plan/php_cites.py loads this module with no pytest, and
# a file git tracks, since the built files .gitignore names keep the folder.
@unittest.skipUnless(
    (ROOT / "website" / "index.php").exists(), "#62 deleted the PHP files"
)
def test_a_cite_to_php_or_a_puppeteer_script_is_checked():
    check = checker(php_files(), deleted_files())
    assert check("website/inc/voterid.inc:34") == "no code on that line"
    assert check("vote.php:146") == "no code on that line"
    assert check("vote.php:99999") == "no code on that line"
    assert check("`website/vote.php:67`") is None
    assert check("kiosks.inc:27-31") is None
    # A replacement test cites the puppeteer script it replaces (#240 retro).
    assert check("testing/puppeteer/ondeck-columns-test.js:1") is None
    assert check("testing/puppeteer/no-such-test.js:1") == "no such file"
    assert check("website/js/now-racing.js:11") == COMMENT
    assert check("website/js/now-racing.js:11-12") is None
    assert check("website/js/setup.js:41") is None
    assert check("website/js/now-racing.js:6-7") == COMMENT
    assert check("its TODO, now-racing.js:6-7") is None
    assert check("the header comment, `action.photo.rotate.inc:5`") is None
    assert check("the echo is commented out, `website/vote.php:152`") is None


def test_comment_lines_are_read_by_suffix():
    """Line and block comments, a block's middle lines too (#512 review)."""
    js = "a();\n/* one\n   two */\nb(); // c\n// d\nx = 2 *\n  * 2;\n/* e */ f();\n"
    assert comment_lines(js, ".js") == {2, 3, 5}
    # A string's `/*` opens no comment (#48 retro).
    js = "a('text/*');\nb(\"*/\");\n/* c */\nd('\\'/*');\n'e'\n"
    assert comment_lines(js, ".js") == {3}
    html = "<p>\n<!-- a\nb -->\n<p>\n"
    assert comment_lines(html, ".html") == {2, 3}
    # An apostrophe in prose opens no string (PR 771 review).
    html = "<p>Don't</p> <!-- it's\nb\n-->\n"
    assert comment_lines(html, ".html") == {2, 3}
    kiosk = html + "<?php a('/*'); ?>\n/* c */\n"
    assert comment_lines(kiosk, ".kiosk") == {2, 3, 5}
    php = "<?php\n# a\n/*\n b\n*/\n$c = 1;\n"
    assert comment_lines(php, ".php") == {2, 3, 4, 5}
    assert comment_lines("a {\n/* b\n c */\n}\n", ".css") == {2, 3}
    assert comment_lines("# a\nb = 1\n", ".py") == {1}
    # A test's made-up output names no folder, and is no cite.
    assert CITE.search("test_late.py:3 gallery") is None


def test_the_testing_scripts_are_read():
    """test-visit-each-page.sh cites action.replay.message.inc (#240)."""
    read = {path.relative_to(ROOT).as_posix() for path in sources()}
    assert "testing/test-visit-each-page.sh" in read
    assert "testing/README.md" in read


def test_every_php_cite_names_a_line_of_code():
    files, deleted = php_files(), deleted_files()
    wrong = [
        f"{path.relative_to(ROOT)}:{number}: {cite[0]}: {why}"
        for path in sources()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        for cite in CITE.finditer(line)
        if (why := problem(cite, files, deleted, line))
    ]
    assert wrong == []
