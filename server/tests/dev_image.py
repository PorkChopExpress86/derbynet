"""What the dev image's build reads, and what the server workflow's
dev-image job runs, for the guards that tie them together (#572 retro):
tests/test_dev_image_ships.py and plan/tests/test_affected_tests.py's
DevImage, which loads this file by path."""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEV_SH = ROOT / "server" / "tools" / "dev.sh"
DOCKERFILE = ROOT / "server" / "docker" / "dev" / "Dockerfile"
WORKFLOW = ROOT / ".github" / "workflows" / "server.yml"
# dev.sh's variables for the folders the build reads; $CONTEXT is the
# default build context.
DIRS = {"CONTEXT": "server/docker/dev", "UI": "server/ui"}


def _joined(text: str) -> str:
    return text.replace("\\\n", " ")


def copies(dockerfile: str) -> list[tuple[str, str]]:
    """(its --from, or '' for the build context; a source) for each source
    of each COPY, continued lines joined."""
    found = []
    for line in _joined(dockerfile).splitlines():
        words = line.split()
        if not words or words[0].upper() != "COPY":
            continue
        paths = [w for w in words[1:] if not w.startswith("--")]
        froms = [w.removeprefix("--from=") for w in words if w.startswith("--from=")]
        source = froms[0] if froms else ""
        found += [(source, path) for path in paths[:-1]]
    return found


def hashed(dev_sh: str) -> list[tuple[str, str]]:
    """(variable, path under it) for each file dev.sh's TAG command reads,
    on any line of it."""
    command = re.search(r'^TAG="\$\((.*?)\)"$', _joined(dev_sh), re.M | re.S)
    return re.findall(r"\$\{?(\w+)\}?/([^\s\"';}]+)", command.group(1))


def build_inputs(dev_sh: str, dockerfile: str) -> set[str]:
    """The repository path of each file the dev image's tag hashes or its
    build COPYs from a build context. A variable not in DIRS raises
    KeyError, and a --from that is no build context and names no image tag
    (a stage, or a context dev.sh doesn't name) AssertionError, so a new one
    can't be skipped."""
    contexts = {"": DIRS["CONTEXT"]} | {
        name: DIRS[var]
        for name, var in re.findall(r'--build-context "?(\w+)=\$\{?(\w+)', dev_sh)
    }
    found = {f"{DIRS[var]}/{path}" for var, path in hashed(dev_sh)}
    for source, path in copies(dockerfile):
        if source in contexts:
            found.add(f"{contexts[source]}/{path}")
        else:
            assert ":" in source, f"an unknown context: {source}"
    return found


def imports(source: str, module: str) -> bool:
    """Whether `source` imports ui.<module>, in any import shape."""
    name = f"ui.{module}"
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            if node.module == name or node.module.startswith(name + "."):
                return True
            if node.module == "ui" and any(a.name == module for a in node.names):
                return True
        elif isinstance(node, ast.Import):
            if any(a.name == name or a.name.startswith(name + ".") for a in node.names):
                return True
    return False


def job_scripts(workflow: str, job: str) -> list[str]:
    """The scripts of `job`'s steps that run."""
    from tests.workflow_steps import steps  # plan/tests load this file by path

    return [step.script for step in steps(workflow) if step.job == job and step.runs]
