""".githooks/pre-commit in a scratch repository: it refuses a commit while
tools/mutate.py holds a lock, and runs ruff on the staged Python under
server/, with the worktree's own ruff, or in the dev image through
server/tools/dev.sh when there is none, as on a host with docker alone
(D146, #702 retro).

Run: python3 -I -m unittest discover -s plan/tests
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / '.githooks' / 'pre-commit'
# The image's venv is the one UV_PROJECT_ENVIRONMENT names (server/tools/dev.sh).
RUFF = Path(os.environ.get('UV_PROJECT_ENVIRONMENT') or REPO / 'server' / '.venv') / 'bin' / 'ruff'
# A stand-in for server/tools/dev.sh or uv: it writes its arguments, one a
# line, to the file ARGS names, and exits with EXIT.
STAND_IN = '#! /bin/bash\nprintf "%s\\n" "$@" > "$ARGS"\nexit "${EXIT:-0}"\n'
# #400's 53dffcf2: two docstring lines of ui/kiosks/views.py joined into one
# of 93 columns, which the pre-push hook's ruff refused (#400 retro).
LINE_400 = ('(kiosk-dashboard.js:261-263), and the repeats land on the page\'s body. '
            'After a save PHP gives')

# What the hook prints when tools/dev.sh exits 2, as it does when it cannot
# start its command.
STUCK = ('pre-commit: dev.sh could not start ruff (no DERBYNET_TEST_PREFIX in a linked '
         'worktree, or Docker down, as its message says): export DERBYNET_TEST_PREFIX=<a '
         "name of this worktree's own>, or commit with `git commit --no-verify`, which "
         'leaves ruff to the pre-push hook')


class PreCommit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith('GIT_') and k != 'DERBYNET_DEV_TOOLS'}
        self.env = {**env, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
                    'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t',
                    'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1',
                    'DERBYNET_RUFF': str(RUFF)}
        self.git('init', '-q', '-b', 'master')
        hooks = self.root / '.githooks'
        hooks.mkdir()
        shutil.copy(HOOK, hooks / 'pre-commit')
        self.git('config', 'core.hooksPath', '.githooks')
        (self.root / 'server').mkdir()
        shutil.copy(REPO / 'server' / 'pyproject.toml', self.root / 'server')

    def git(self, *argv):
        return subprocess.run(['git', *argv], cwd=self.root, env=self.env,
                              capture_output=True, text=True)

    def commit(self, rel, text):
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text)
        self.git('add', '.')
        return self.git('commit', '-q', '-m', 'x')

    @unittest.skipUnless(RUFF.exists(), 'no server/.venv: run uv sync in server/')
    def test_400s_long_docstring_line_is_refused(self):
        done = self.commit('server/views.py', f'"""Docs.\n\n{LINE_400}\n"""\n')
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('E501', done.stdout + done.stderr)

    @unittest.skipUnless(RUFF.exists(), 'no server/.venv: run uv sync in server/')
    def test_clean_python_commits(self):
        done = self.commit('server/views.py', '"""Docs."""\n')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    @unittest.skipUnless(RUFF.exists(), 'no server/.venv: run uv sync in server/')
    def test_a_file_ruff_s_config_excludes_commits(self):
        """pyproject.toml excludes generator_tables.py, as the pre-push
        hook's `ruff check` of the whole tree leaves it out."""
        rel = 'server/racing/engine/scheduling/generator_tables.py'
        done = self.commit(rel, f'X = 1  # {LINE_400}\n')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_with_no_ruff_and_no_dev_sh_it_commits_and_says_so(self):
        self.env['DERBYNET_RUFF'] = str(self.root / 'no-ruff')
        done = self.commit('server/views.py', f'"""{LINE_400}"""\n')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('ruff is left to the pre-push hook', done.stderr)

    def stand_in(self, path, exit_code):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(STAND_IN)
        path.chmod(0o755)
        self.env['ARGS'] = str(self.root / 'args')
        self.env['EXIT'] = str(exit_code)

    def test_with_no_host_ruff_ruff_runs_through_dev_sh(self):
        """#702's implementer committed a probe that failed ruff 11 times over
        three edit rounds, and the hook printed `no .../server/.venv/bin/ruff,
        so ruff is left to the pre-push hook` at each commit (#702 retro)."""
        self.env['DERBYNET_RUFF'] = str(self.root / 'no-ruff')
        self.stand_in(self.root / 'server' / 'tools' / 'dev.sh', 1)
        done = self.commit('server/views.py', f'"""{LINE_400}"""\n')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('pre-commit: ruff on 1 staged file(s), in the dev image\n', done.stderr)
        self.assertNotIn(STUCK, done.stderr)
        # The script's two lines, each printed as a line of its own.
        self.assertEqual((self.root / 'args').read_text().splitlines(),
                         ['bash', '-e', '-c',
                          'uv run --locked ruff check --quiet --force-exclude -- "$@"',
                          'uv run --locked ruff format --check --quiet --force-exclude -- "$@"',
                          'ruff', 'views.py'])
        self.env['EXIT'] = '0'
        done = self.git('commit', '-q', '-m', 'x')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    READS = 'uv run --locked pytest -q -n 0 ui/tests/test_browser_one_shot_reads.py'

    def test_a_staged_browser_test_adds_the_one_shot_read_check(self):
        """#812's push was refused by that check after the whole hook had run
        (#812 retro). Only a file under ui/tests/browser/ adds it."""
        self.env['DERBYNET_RUFF'] = str(self.root / 'no-ruff')
        self.stand_in(self.root / 'server' / 'tools' / 'dev.sh', 0)
        for path, added in (('ui/tests/browser/test_a.py', [self.READS]),
                            ('ui/tests/test_browser_a.py', []),
                            ('core/ui/tests/browser/test_a.py', [])):
            done = self.commit(f'server/{path}', '"""Docs."""\n')
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual((self.root / 'args').read_text().splitlines()[5:],
                             [*added, 'ruff', path], path)

    def test_a_deleted_browser_test_runs_the_one_shot_read_check_alone(self):
        """Its entries in that check's lists must go with it."""
        self.env['DERBYNET_RUFF'] = str(self.root / 'no-ruff')
        self.stand_in(self.root / 'server' / 'tools' / 'dev.sh', 0)
        self.commit('server/ui/tests/browser/test_a.py', '"""Docs."""\n')
        self.git('rm', '-q', 'server/ui/tests/browser/test_a.py')
        done = self.git('commit', '-q', '-m', 'x')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.root / 'args').read_text().splitlines(),
                         ['bash', '-e', '-c', '', self.READS, 'ruff'])
        self.assertIn('pre-commit: the one-shot-read check, in the dev image\n', done.stderr)

    def test_the_one_shot_read_check_runs_beside_the_host_s_ruff(self):
        """The venv that holds ruff holds pytest, and its failure refuses the
        commit."""
        self.stand_in(self.root / 'bin' / 'ruff', 0)
        self.stand_in(self.root / 'bin' / 'pytest', 0)
        (self.root / 'bin' / 'ruff').write_text('#! /bin/bash\n')
        self.env['DERBYNET_RUFF'] = str(self.root / 'bin' / 'ruff')
        done = self.commit('server/ui/tests/browser/test_a.py', '"""Docs."""\n')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.root / 'args').read_text().split(), self.READS.split()[4:])
        self.env['EXIT'] = '1'
        done = self.commit('server/ui/tests/browser/test_a.py', '"""More."""\n')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)

    def test_when_dev_sh_cannot_start_the_hook_names_the_ways_past_it(self):
        """A linked worktree with no DERBYNET_TEST_PREFIX: dev.sh refuses it
        and exits 2, and the commit failed on dev.sh's message alone (PR 725's
        review). Git ends a commit its hook refuses with 1."""
        self.env['DERBYNET_RUFF'] = str(self.root / 'no-ruff')
        self.env.pop('DERBYNET_TEST_PREFIX', None)
        dev_sh = self.root / 'server' / 'tools' / 'dev.sh'
        dev_sh.parent.mkdir(parents=True)
        shutil.copy(REPO / 'server' / 'tools' / 'dev.sh', dev_sh)
        self.commit('notes.md', 'x\n')
        tree = self.root / 'wt'
        self.git('worktree', 'add', '-q', '-b', 'side', str(tree))
        (tree / 'server' / 'views.py').write_text('"""Docs."""\n')
        subprocess.run(['git', 'add', '.'], cwd=tree, env=self.env, check=True)
        done = subprocess.run(['git', 'commit', '-q', '-m', 'x'], cwd=tree, env=self.env,
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('is a linked worktree and DERBYNET_TEST_PREFIX is unset', done.stderr)
        self.assertTrue(done.stderr.endswith(STUCK + '\n'), done.stderr)
        done = subprocess.run(['git', 'commit', '-q', '--no-verify', '-m', 'x'], cwd=tree,
                              env=self.env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_in_the_dev_image_ruff_runs_through_uv(self):
        """A commit in the image (DERBYNET_DEV_TOOLS) has no docker for
        tools/dev.sh, and runs uv there."""
        self.env['DERBYNET_RUFF'] = str(self.root / 'no-ruff')
        self.env['DERBYNET_DEV_TOOLS'] = '1'
        self.stand_in(self.root / 'bin' / 'uv', 1)
        self.env['PATH'] = f"{self.root / 'bin'}{os.pathsep}{self.env['PATH']}"
        done = self.commit('server/views.py', '"""Docs."""\n')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual((self.root / 'args').read_text().splitlines(),
                         ['run', '--locked', 'ruff', 'check', '--quiet', '--force-exclude',
                          '--', 'views.py'])

    def test_a_mutate_lock_refuses_the_commit_and_names_it(self):
        git_dir = self.git('rev-parse', '--absolute-git-dir').stdout.strip()
        lock = Path(git_dir) / 'mutate-0123456789abcdef.lock'
        lock.write_text(str(os.getpid()))
        done = self.commit('notes.md', 'x\n')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f'{lock} (pid {os.getpid()}, running)', done.stderr)
        lock.write_text('999999999')
        done = self.git('commit', '-q', '-m', 'x')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f'{lock} (pid 999999999, gone)', done.stderr)
        self.assertIn('git diff shows the mutant it left', done.stderr)
        lock.unlink()
        done = self.git('commit', '-q', '-m', 'x')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_push_checking_the_branch_refuses_a_commit_on_it(self):
        """#500's implementer committed 7e50d6bd and 0e4252ca while the
        pre-push hook checked 106ef5b6, which refused the push once its
        checks ended (#500 retro). A lock whose pid is gone, or that names another
        branch, refuses nothing."""
        common = Path(self.root, '.git')
        sleeper = subprocess.Popen(['sleep', '60'])
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        lock = common / f'pre-push-{sleeper.pid}.lock'
        lock.write_text('refs/heads/other\nrefs/heads/master\n')
        done = self.commit('notes.md', 'x\n')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f'pre-push {sleeper.pid} is checking refs/heads/master', done.stderr)
        lock.write_text('refs/heads/other\nrefs/heads/master-2\n')
        done = self.git('commit', '-q', '-m', 'x')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lock.write_text('refs/heads/master\n')
        sleeper.kill()
        sleeper.wait()
        done = self.commit('notes.md', 'y\n')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_worktree_s_commit_sees_the_lock_of_a_push_from_the_main_checkout(self):
        self.commit('notes.md', 'x\n')
        tree = self.root / 'wt'
        self.git('worktree', 'add', '-q', '-b', 'side', str(tree))
        sleeper = subprocess.Popen(['sleep', '60'])
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        (self.root / '.git' / f'pre-push-{sleeper.pid}.lock').write_text('refs/heads/side\n')
        (tree / 'side.md').write_text('x\n')
        subprocess.run(['git', 'add', '.'], cwd=tree, env=self.env, check=True)
        done = subprocess.run(['git', 'commit', '-q', '-m', 'x'], cwd=tree, env=self.env,
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('is checking refs/heads/side', done.stderr)


if __name__ == '__main__':
    unittest.main()
