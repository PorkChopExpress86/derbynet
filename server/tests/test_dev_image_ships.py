"""The dev image ships what it builds from server/ui (D149), and code that
finds it takes another path in the image than on a runner. #572's
test_css_build.py failed only in the image, where css_build.py found the
CLI the build shipped; CI ran it on the ui job's runner alone, and the
reviewer found it. So the dev-image job runs each test of a module the
image's Dockerfile copies from the ui context, and each test a conftest
that imports one applies to. The shape tests hold the shapes #594's review
slipped past the first version of this guard."""

import ast

import pytest

from tests import dev_image

SERVER = dev_image.ROOT / "server"


def importers(module: str) -> set[str]:
    """Each .py under a tests folder, conftest.py too, that imports
    ui.<module>."""
    return {
        str(path.relative_to(SERVER))
        for path in SERVER.rglob("*.py")
        if "tests" in path.relative_to(SERVER).parts
        and not {".venv", "node_modules"} & set(path.relative_to(SERVER).parts)
        and dev_image.imports(path.read_text(), module)
    }


def run_by(path: str, named: set[str]) -> bool:
    """A test file runs when a pytest line names it; a conftest, when one
    names a test file under its folder."""
    if path.endswith("/conftest.py"):
        folder = path.removesuffix("conftest.py")
        return any(name.startswith(folder) for name in named)
    return path in named


def test_the_dev_image_job_runs_the_tests_of_each_module_the_image_ships():
    shipped = [
        source.removesuffix(".py")
        for context, source in dev_image.copies(dev_image.DOCKERFILE.read_text())
        if context == "ui" and source.endswith(".py")
    ]
    assert "css_build" in shipped
    named = {
        word
        for script in dev_image.job_scripts(dev_image.WORKFLOW.read_text(), "dev-image")
        for line in script.splitlines()
        if "pytest" in line
        for word in line.split()
        if word.endswith(".py")
    }
    found = {path for module in shipped for path in importers(module)}
    assert "ui/tests/browser/conftest.py" in found
    assert "ui/tests/test_css_build.py" in found
    assert sorted(path for path in found if not run_by(path, named)) == []


WORKFLOW = """\
jobs:
  dev-image:
    steps:
      # run: tools/dev.sh uv run pytest -v ui/tests/test_a.py
      - name: a step whose command is only in a comment
        run: "true"
      - name: a step that never runs
        if: false
        run: tools/dev.sh uv run pytest -v ui/tests/test_c.py
  later:
    steps:
      - run: tools/dev.sh uv run pytest -v ui/tests/test_b.py
"""


def test_a_job_s_scripts_are_its_own_steps_not_a_comment_or_a_later_job():
    assert dev_image.job_scripts(WORKFLOW, "dev-image") == ['"true"']
    assert dev_image.job_scripts(WORKFLOW, "later") == [
        "tools/dev.sh uv run pytest -v ui/tests/test_b.py"
    ]


def test_the_tag_s_files_are_read_from_each_line_of_its_command():
    dev_sh = (
        'TAG="$({ cat "$CONTEXT/Dockerfile" "$CONTEXT/entrypoint.sh" \\\n'
        '  "$UI/css_build.py"\n'
        '  cat "$UI/extra_mod.py"; echo "$PLAYWRIGHT"; } | git hash-object'
        ' --stdin | cut -c1-12)"\n'
        'IMAGE="$PREFIX-dev:$TAG"\n'
    )
    assert dev_image.hashed(dev_sh) == [
        ("CONTEXT", "Dockerfile"),
        ("CONTEXT", "entrypoint.sh"),
        ("UI", "css_build.py"),
        ("UI", "extra_mod.py"),
    ]


def test_copy_reads_every_source_and_continued_line():
    dockerfile = (
        "COPY --from=ui css_build.py other_mod.py /tmp/\n"
        "\n"
        "COPY --from=ui \\\n"
        "    third.py /tmp/third.py\n"
        "COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /usr/local/bin/\n"
        "COPY --chown=dev entrypoint.sh /usr/local/bin/dev-entrypoint\n"
        "RUN echo COPY --from=ui not_a_copy.py /tmp/\n"
    )
    assert dev_image.copies(dockerfile) == [
        ("ui", "css_build.py"),
        ("ui", "other_mod.py"),
        ("ui", "third.py"),
        ("ghcr.io/astral-sh/uv:0.13.9", "/uv"),
        ("ghcr.io/astral-sh/uv:0.13.9", "/uvx"),
        ("", "entrypoint.sh"),
    ]


@pytest.mark.parametrize(
    "source",
    [
        "from ui import css_build as built\n",
        "from ui.css_build import binary_path\n",
        "import ui.css_build\n",
        "from ui import (\n    banner,\n    css_build,\n)\n",
        "from ui import banner, css_build",
        "def fixture():\n    from ui import css_build\n",
        "from ui.css_build.parts import binary\n",
        "import ui.css_build.parts\n",
    ],
)
def test_each_import_shape_counts(source):
    ast.parse(source)
    assert dev_image.imports(source, "css_build")


@pytest.mark.parametrize(
    "source",
    [
        "from ui import css_build_command\n",
        "import ui\n",
        "# from ui import css_build\n",
        "from .ui import css_build\n",
        "from racing import css_build\n",
        "from ui.css_build_command import x\n",
        "import ui.css_build_command\n",
    ],
)
def test_a_near_name_or_a_comment_is_no_import(source):
    assert not dev_image.imports(source, "css_build")


def test_a_copy_from_a_stage_or_an_unnamed_context_stops_the_read():
    dev_sh = (
        'TAG="$({ cat "$CONTEXT/Dockerfile"; } | git hash-object --stdin)"\n'
        'docker build --build-context "ui=$UI" -t "$IMAGE" "$CONTEXT"\n'
    )
    dockerfile = (
        "COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/\n"
        "COPY --from=ui css_build.py /tmp/\n"
        "COPY entrypoint.sh /usr/local/bin/\n"
    )
    assert dev_image.build_inputs(dev_sh, dockerfile) == {
        "server/docker/dev/Dockerfile",
        "server/ui/css_build.py",
        "server/docker/dev/entrypoint.sh",
    }
    for source in ("builder", "docs/site"):
        with pytest.raises(AssertionError, match=f"an unknown context: {source}"):
            dev_image.build_inputs(dev_sh, f"COPY --from={source} x.py /x.py\n")
