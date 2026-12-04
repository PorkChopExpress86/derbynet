"""plan/notes/delete_only.py decides which #556 module PRs skip the
coverage runs (D154): an added line under server/ makes a PR run them.

Run: python3 -I -m unittest discover -s plan/tests
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

SCRIPT = Path(__file__).resolve().parents[1] / 'notes' / 'delete_only.py'


class DeleteOnly(unittest.TestCase):
    """A scratch repository whose origin/master holds server/app/mod.py and
    server/app/other.py, which reads a name of mod.py."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        self.env.update(GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                        GIT_COMMITTER_EMAIL='t@t', GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_CONFIG_NOSYSTEM='1')
        self.git('init', '-q', '-b', 'master')
        self.write('server/app/mod.py', 'A = 1\nB = 2\n\n\ndef keep():\n    return A\n')
        self.write('server/app/other.py', 'from app.mod import B\n\nC = B\n')
        self.commit()
        self.git('update-ref', 'refs/remotes/origin/master', 'HEAD')

    def git(self, *argv):
        subprocess.run(['git', *argv], cwd=self.dir, env=self.env, check=True,
                       capture_output=True, text=True)

    def write(self, path, text):
        (self.dir / path).parent.mkdir(parents=True, exist_ok=True)
        (self.dir / path).write_text(text)

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'c')

    def run_script(self):
        return subprocess.run([sys.executable, '-I', str(SCRIPT)], cwd=self.dir / 'server',
                              env=self.env, capture_output=True, text=True)

    def test_a_deleted_line_is_delete_only(self):
        self.write('server/app/mod.py', 'A = 1\n\n\ndef keep():\n    return A\n')
        self.commit()
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout, 'deletes 1 lines: app/mod.py\ndelete-only: yes\n')

    def test_one_added_line_is_not(self):
        self.write('server/app/mod.py', 'A = 1\n\n\ndef keep():\n    return A  # x\n')
        self.commit()
        done = self.run_script()
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('adds 1 lines: app/mod.py', done.stdout)
        self.assertIn('delete-only: no', done.stderr)

    def test_a_name_and_its_reader_in_another_module_name_both_rows(self):
        """Deleting B takes its only reader in other.py with it; both rows
        move, so the PR body names other.py's row too (D154)."""
        self.write('server/app/mod.py', 'A = 1\n\n\ndef keep():\n    return A\n')
        (self.dir / 'server/app/other.py').unlink()
        self.commit()
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('deletes 1 lines: app/mod.py', done.stdout)
        self.assertIn('deletes 3 lines: app/other.py', done.stdout)

    def test_lines_added_outside_server_do_not_count(self):
        self.write('server/app/mod.py', 'A = 1\n\n\ndef keep():\n    return A\n')
        self.write('plan/notes/deslop.md', 'a row\n')
        self.commit()
        self.assertEqual(self.run_script().returncode, 0)

    def test_a_renamed_module_is_not(self):
        self.git('mv', 'server/app/other.py', 'server/app/moved.py')
        self.commit()
        done = self.run_script()
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('adds 3 lines: app/moved.py', done.stdout)

    def test_no_change_under_server_is_not(self):
        self.write('plan/x', 'y\n')
        self.commit()
        done = self.run_script()
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('deletes nothing under server/', done.stdout)


if __name__ == '__main__':
    unittest.main()
