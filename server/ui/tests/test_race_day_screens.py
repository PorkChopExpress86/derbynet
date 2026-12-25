"""`tools/race_day_screens.py` (#61, D91): the screens it shoots are the
images the race-day guides embed.

A later ticket that changes a screen shoots it again with the script (D91),
so every picture in running-a-race, timer-operation, photo-upload and
balloting must be one the script takes, or that picture never gets taken
again. And a shot no guide embeds is a file the docs carry for nothing.

The guard is the end of each run: `report()` fails the run when the shots it
took and the images the guides embed differ, so a walk that skips a shot (an
`if` that never holds) fails there, and the tests below test `report()`.
The source checks here catch a guide image with no `s.shot()` call at all,
with no server.
"""

import ast
import re
from pathlib import Path
from types import CodeType

import pytest
from PIL import Image, ImageChops, ImageOps, ImageStat

from tools import race_day_screens as tool
from tools.opens_oracle import imported_files

SCRIPT = Path(tool.__file__).read_text()
SERVER = Path(tool.__file__).resolve().parents[1]
# Every call of `s.shot(tab, "<guide>", "<name>")`.
SHOT = re.compile(r's\.shot\(\s*\w+,\s*"([\w-]+)",\s*"([\w-]+)"')


def shots_in_source() -> list[str]:
    return [f"{guide}/{name}.png" for guide, name in SHOT.findall(SCRIPT)]


def test_the_script_shoots_each_image_the_guides_embed_and_no_other():
    shots = shots_in_source()
    assert len(shots) == len(set(shots)), "two shots write one file"
    assert set(shots) == tool.embedded()


def test_every_shot_call_names_its_guide_and_file_as_literals():
    """The check above reads each call's literals. A shot named from a
    variable would slip past it."""
    calls = len(re.findall(r"\bs\.shot\(", SCRIPT))
    assert calls == len(shots_in_source())


def test_each_guide_folder_holds_only_the_images_its_guide_embeds():
    docs = tool.REPO / "docs" / "img"
    on_disk = {
        f"{guide}/{path.name}"
        for guide in tool.GUIDES
        for path in (docs / guide).glob("*")
    }
    assert on_disk == tool.embedded()


def test_unmatched_names_a_stray_shot_a_missing_shot_and_a_leftover_file(
    tmp_path,
):
    used = sorted(tool.embedded())
    (tmp_path / "balloting").mkdir()
    (tmp_path / "balloting" / "old.png").write_bytes(b"")
    shots = [*used[1:], "balloting/extra.png"]
    for name in shots:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(b"")
    assert tool.unmatched(shots, tmp_path) == [
        "shot, but no guide embeds it: balloting/extra.png",
        f"a guide embeds it, but it was not shot: {used[0]}",
        "left over from an earlier run: balloting/old.png",
    ]
    assert tool.unmatched(used, tmp_path / "none") == []


def test_a_lower_car_is_faster_in_every_lane():
    cars = [n for n in range(101, 111)] + [n for n in range(201, 208)]
    for lane in (1, 2, 3, 4):
        times = [float(tool.car_time(car, lane)) for car in cars]
        assert times == sorted(times) and len(set(times)) == len(cars)


def test_report_fails_a_run_with_an_error_or_a_shot_missing(tmp_path, capsys):
    used = sorted(tool.embedded())
    for name in used:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(b"")
    assert tool.report([], used, tmp_path) == 0
    assert capsys.readouterr().err == ""
    assert tool.report([], used[1:], tmp_path) == 1
    assert f"was not shot: {used[0]}" in capsys.readouterr().err
    assert tool.report(["phone 404: /x"], used, tmp_path) == 1
    assert capsys.readouterr().err == "phone 404: /x\n"


def test_placeholders_take_the_shapes_in_turn(tmp_path):
    names = [("Ava", "Adams"), ("Ben", "Brooks"), ("Cara", "Cole")]

    def sizes(*shapes):
        paths = tool.placeholders(tmp_path, names, *shapes)
        return [Image.open(path).size for path in paths]

    assert sizes() == [(600, 800)] * 3
    assert sizes((tool.LANDSCAPE, tool.PORTRAIT)) == [
        (800, 533),
        (600, 800),
        (800, 533),
    ]


def test_a_landscape_placeholder_holds_the_whole_figure(tmp_path):
    """The portrait scaled to the landscape photo's height, in the middle of
    the same ground, but for JPEG's noise."""
    names = [("Ava", "Adams")]
    (tmp_path / "wide").mkdir()
    [path] = tool.placeholders(tmp_path, names)
    [wide_path] = tool.placeholders(tmp_path / "wide", names, (tool.LANDSCAPE,))
    portrait, wide = Image.open(path), Image.open(wide_path)
    figure = ImageOps.contain(portrait, tool.LANDSCAPE)
    assert figure.height == wide.height
    expected = Image.new("RGB", tool.LANDSCAPE, portrait.getpixel((5, 5)))
    expected.paste(figure, ((wide.width - figure.width) // 2, 0))
    difference = ImageStat.Stat(ImageChops.difference(wide, expected))
    assert max(difference.mean) < 2, difference.mean


REAL = tool.REPO / "testing" / "data" / "headshots"
BROWSER = "ui/tests/browser"


def strings(constant) -> list[str]:
    """Each string in a constant of compiled code: a string itself, and
    those in a tuple, a set, or a function's code."""
    if isinstance(constant, str):
        return [constant]
    if isinstance(constant, CodeType):
        constant = constant.co_consts
    if not isinstance(constant, tuple | frozenset):
        return []
    return [text for item in constant for text in strings(item)]


def named_headshots(source: str) -> list[str]:
    """The strings of a module that name the folder of real photos or a file
    in it, but for the module's docstring. They are read from the compiled
    code, where Python has joined the parts of `"head" + "shots"`."""
    tree = ast.parse(source)
    if ast.get_docstring(tree) is not None:
        del tree.body[0]
    names = ["headshots", *(path.name for path in REAL.glob("*"))]
    found = strings(compile(tree, "<module>", "exec"))
    return [text for text in found if any(name in text for name in names)]


def headshot_readers(server: Path) -> dict[str, list[str]]:
    """The modules a run of the browser tests loads that name the real
    photos, each with its strings that do: the files of the tests' folder,
    each conftest above it, and what any of them imports, at any depth."""
    conftests = [server / above / "conftest.py" for above in Path(BROWSER).parents]
    starts = [
        str(path.relative_to(server))
        for path in [*(server / BROWSER).rglob("*.py"), *conftests]
        if path.is_file()
    ]
    modules = {*starts, *imported_files(server, *starts)}
    assert f"{BROWSER}/conftest.py" in modules
    found = {name: named_headshots((server / name).read_text()) for name in modules}
    return {name: texts for name, texts in found.items() if texts}


@pytest.mark.parametrize(
    "script", sorted(p.name for p in (SERVER / "tools").glob("*.py")), ids=str
)
def test_no_tool_reads_the_real_headshots(script):
    """testing/data/headshots are real children's photos. The owner chose
    drawn placeholders for the race-day guides, so a reshoot shows no real
    child's face (#61), and so does any other screenshot a tool in `tools/`
    takes. #61's first push shot them before anyone asked. A module
    docstring may name the folder; no other string of the script may."""
    assert not named_headshots((SERVER / "tools" / script).read_text())


def test_no_browser_test_reads_the_real_headshots():
    """The browser tests save screenshots that a ticket's comment shows
    (D75), so they draw their racers' photos with `placeholders()` (#816).
    A docstring of a module may name the folder; no other string may, in
    their files or in a module of the port that a run of them loads.

    A walk of a folder above the photos, such as `rglob`, names nothing, so
    this check does not see one; `tools/opens_oracle.py` records each file
    of testing/ that a run opens."""
    assert headshot_readers(SERVER) == {}


# `test_photos.py`'s own line before #816, then other ways to write it.
MASTERS = (
    'HEADSHOTS = Path(__file__).resolve().parents[4] / "testing" / "data"'
    ' / "headshots"\n'
)


@pytest.mark.parametrize(
    "source",
    [
        MASTERS,
        'PHOTOS = ROOT / "testing/data/headshots"',
        'PHOTOS = ROOT / "data" / ("head" + "shots")',
        'PHOTOS = ROOT.joinpath(*("data", "headshots"))',
        'PHOTOS = [ROOT / name for name in ("carphotos", "headshots")]',
        'PHOTO = f"{ROOT}/headshots/{name}"',
        'PHOTO = next(ROOT.rglob("Cub-0033.jpg"))',
        'def photo(folder="headshots"):\n    return folder',
        'def photo():\n    return ROOT / "headshots"',
        'if name in {"headshots", "carphotos"}:\n    pass',
    ],
)
def test_a_module_that_names_the_real_headshots_is_found(source):
    assert named_headshots(source)


@pytest.mark.parametrize(
    "source",
    [
        '"""Draws its photos, not those of testing/data/headshots."""',
        "HEADSHOTS = placeholders(folder, names)  # not testing/data/headshots",
        'racer.headshot = "racer-01.jpg"',
        'PHOTO = ROOT / "data" / "carphotos" / "Car-1637.jpg"',
    ],
)
def test_a_module_that_only_mentions_headshots_is_not_found(source):
    assert not named_headshots(source)


TEST = f"{BROWSER}/test_a.py"
# Where the folder can be named, and the imports that lead a browser test to it.
ROUTES = {
    "test": (TEST, {}),
    "folder-in-folder": (f"{BROWSER}/more/test_a.py", {}),
    "conftest": (f"{BROWSER}/conftest.py", {}),
    "conftest-above": ("ui/tests/conftest.py", {}),
    "conftest-at-the-top": ("conftest.py", {}),
    "import": ("tests/kinds.py", {TEST: "from tests.kinds import PHOTOS"}),
    "module": ("tests/kinds.py", {TEST: "from tests import kinds"}),
    "dotted": ("tests/kinds.py", {TEST: "import tests.kinds"}),
    "package": ("media/tests/__init__.py", {TEST: "import media.tests"}),
    "relative": ("ui/tests/race.py", {TEST: "from ..race import photos"}),
    "relative-module": ("ui/tests/race.py", {TEST: "from .. import race"}),
    "in-a-function": (
        "tests/kinds.py",
        {TEST: "def photos():\n    from tests.kinds import PHOTOS"},
    ),
    "two-imports-deep": (
        "tests/kinds.py",
        {
            "conftest.py": "from ui.tests.race import photos",
            "ui/tests/race.py": "from tests.kinds import PHOTOS",
        },
    ),
}


@pytest.mark.parametrize("route", ROUTES)
def test_each_way_to_the_real_headshots_is_followed(tmp_path, route):
    names_them, imports = ROUTES[route]
    files = {f"{BROWSER}/conftest.py": "", "tests/other.py": MASTERS, **imports}
    for name, source in (files | {names_them: MASTERS}).items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    assert headshot_readers(tmp_path) == {names_them: ["headshots"]}
