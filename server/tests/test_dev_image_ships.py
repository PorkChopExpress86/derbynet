"""The dev image ships what it builds from server/ui (D149), and code that
finds it takes another path in the image than on a runner. #572's
test_css_build.py failed only in the image, where css_build.py found the
CLI the build shipped; CI ran it on the ui job's runner alone, and the
reviewer found it. So the dev-image job runs the tests of each module the
image's Dockerfile copies from the ui context."""

import re
from pathlib import Path

from tests.test_dev_wrapper import CONTEXT, ROOT, SHIPPED_TESTS, WORKFLOW

SERVER = ROOT / "server"


def test_the_dev_image_job_runs_the_tests_of_each_module_the_image_ships():
    dockerfile = (CONTEXT / "Dockerfile").read_text()
    copied = re.findall(r"^COPY --from=ui (\S+\.py) ", dockerfile, re.M)
    modules = [Path(source).stem for source in copied]
    assert "css_build" in modules
    importers = {
        str(path.relative_to(SERVER))
        for path in SERVER.rglob("test_*.py")
        if not {".venv", "node_modules"} & set(path.relative_to(SERVER).parts)
        for module in modules
        if f"from ui import {module}\n" in path.read_text()
    }
    assert importers
    assert set(SHIPPED_TESTS.split()) >= importers
    assert SHIPPED_TESTS in WORKFLOW.read_text().split("\n  dev-image:\n", 1)[1]
