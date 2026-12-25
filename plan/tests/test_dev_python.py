"""plan/bin's Python tools run as the docs give them, `plan/bin/TOOL`, on a
host with no Python: each one's shebang hands it to plan/bin/dev-python,
which runs it in the dev image through server/tools/dev.sh, or right there
where DERBYNET_DEV_TOOLS says python3 is 3.14 (D146, PR #559 review, H1)."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

BIN = Path(__file__).resolve().parent.parent / 'bin'
TOOLS = {
    'affected-tests': ['--git-write'],
    'ci-failures': ['--gh'],
    'ci-load': [],
    'ci-suites': ['--gh'],
    'commit-closes': ['--gh'],
    'deleted-php-files': [],
    'pr-evidence': ['--gh'],
    'pr-overlap': ['--gh', '--git-write'],
    'ticket-overlap': ['--gh'],
    'unlogged-numbers': [],
}
# Stands in for dev.sh and the image: notes its arguments and folder, then
# runs its command where python3 is this test's Python, as the image sets
# DERBYNET_DEV_TOOLS.
DEV_SH = '''#!/bin/bash
{ echo "in $PWD"; printf '%s\\n' "$@"; } >>"$STUB_DEV_LOG"
for arg; do case $arg in --*) shift ;; *) break ;; esac; done
DERBYNET_DEV_TOOLS=1 PATH="$DEV_PATH" exec "$@"
'''
# A host's python3, python3.14 and uv: each notes its call and exits 127.
NO_HOST = '#!/bin/sh\necho "$0 $*" >>"$STUB_HOST_LOG"\nexit 127\n'


class DevPython(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        root = self.root = self.tmp / 'checkout'
        (root / 'plan').mkdir(parents=True)
        shutil.copytree(BIN, root / 'plan' / 'bin', ignore=shutil.ignore_patterns('__pycache__'))
        (root / 'server' / 'tools').mkdir(parents=True)
        self.stub(root / 'server' / 'tools' / 'dev.sh', DEV_SH)
        host, image = self.tmp / 'host', self.tmp / 'image'
        for name in ('python3', 'python3.14', 'uv'):
            self.stub(host / name, NO_HOST)
        self.stub(host / 'docker', '#!/bin/sh\nexit 0\n')
        image.mkdir()
        (image / 'python3').symlink_to(sys.executable)
        self.image = image
        self.dev_log, self.host_log = self.tmp / 'dev-ran', self.tmp / 'host-ran'
        env = dict(os.environ)
        env.pop('DERBYNET_DEV_TOOLS', None)
        self.env = {**env, 'PATH': f'{host}:{os.environ["PATH"]}',
                    'DEV_PATH': f'{image}:{os.environ["PATH"]}',
                    'STUB_DEV_LOG': str(self.dev_log), 'STUB_HOST_LOG': str(self.host_log)}

    @staticmethod
    def stub(path, text):
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def run_tool(self, argv, cwd=None, **env):
        return subprocess.run(argv, cwd=cwd or self.root, env={**self.env, **env},
                              capture_output=True, text=True, timeout=60)

    def direct(self, tool):
        """The tool's --help as python3 -I gives it, in the copy."""
        return subprocess.run([sys.executable, '-I', f'plan/bin/{tool}', '--help'],
                              cwd=self.root, capture_output=True, text=True, timeout=60)

    def ran(self, log):
        return log.read_text().splitlines() if log.exists() else []

    def test_the_hosts_python_and_uv_are_stand_ins(self):
        for name in ('python3', 'python3.14', 'uv'):
            with self.subTest(name):
                self.assertEqual(self.run_tool([name, '--version']).returncode, 127)
        self.assertEqual(len(self.ran(self.host_log)), 3)

    def test_each_tool_runs_bare_through_dev_sh_with_no_host_python(self):
        for tool, opts in TOOLS.items():
            with self.subTest(tool):
                self.dev_log.unlink(missing_ok=True)
                self.host_log.unlink(missing_ok=True)
                done = self.run_tool([f'plan/bin/{tool}', '--help'])
                want = self.direct(tool)
                self.assertEqual((done.returncode, done.stdout, done.stderr),
                                 (want.returncode, want.stdout, want.stderr))
                self.assertEqual(self.ran(self.dev_log),
                                 [f'in {self.root}', *opts, 'python3', '-I',
                                  str(self.root / 'plan' / 'bin' / tool), '--help'])
                self.assertEqual(self.ran(self.host_log), [])

    def test_from_server_the_tool_runs_by_its_relative_path(self):
        """server/README.md gives `../plan/bin/affected-tests`."""
        done = self.run_tool(['../plan/bin/affected-tests', '--help'],
                             cwd=self.root / 'server')
        self.assertEqual(done.returncode, self.direct('affected-tests').returncode, done.stderr)
        self.assertEqual(self.ran(self.dev_log)[0], f'in {self.root / "server"}')
        self.assertEqual(self.ran(self.host_log), [])

    def test_where_dev_tools_is_set_it_runs_with_no_dev_sh(self):
        """Under -I, so a module on PYTHONPATH shadows none of its own."""
        shadow = self.tmp / 'shadow'
        shadow.mkdir()
        (shadow / 'argparse.py').write_text('raise SystemExit("a PYTHONPATH module ran")\n')
        done = self.run_tool(['plan/bin/ci-load', '--help'], DERBYNET_DEV_TOOLS='1',
                             PATH=f'{self.image}:{os.environ["PATH"]}', PYTHONPATH=str(shadow))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('usage: plan/bin/ci-load', done.stdout)
        self.assertEqual(self.ran(self.dev_log), [])

    def test_with_no_docker_it_says_so(self):
        bare = self.tmp / 'bare'
        for name in ('bash', 'env', 'dirname', 'basename'):
            bare.mkdir(exist_ok=True)
            (bare / name).symlink_to(shutil.which(name))
        done = self.run_tool(['plan/bin/ci-load', '--help'], PATH=str(bare))
        self.assertEqual(done.returncode, 2)
        self.assertIn('ci-load: no docker here: outside the dev image it runs there through '
                      'server/tools/dev.sh, which needs docker', done.stderr)
        self.assertEqual(self.ran(self.dev_log), [])

    def test_every_python_tool_hands_itself_to_dev_python(self):
        """A new tool on `#!/usr/bin/env python3` fails on a host with no
        Python; a bash tool runs python3 and uv only through dev.sh."""
        python = {p.name for p in BIN.iterdir()
                  if p.is_file() and 'python' in p.read_text().partition('\n')[0]}
        self.assertEqual(python, set(TOOLS))
        for path in sorted(BIN.iterdir()):
            # dev-python runs python3 only where DERBYNET_DEV_TOOLS is set.
            if not path.is_file() or path.name in TOOLS or path.name == 'dev-python':
                continue
            for n, line in enumerate(path.read_text().splitlines(), 1):
                code = line.split('#', 1)[0]
                if re.search(r'(^|[\s;&|(])(python3(\.\d+)?|uv) ', code) and 'dev.sh' not in code:
                    self.fail(f'plan/bin/{path.name}:{n} runs {line.strip()!r} on the host')

