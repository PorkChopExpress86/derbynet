"""plan/bin/deleted-php-files, which writes the list of the files #62 deletes,
in scratch repositories, and plan/deleted-php-files.tsv against the checkout
(#831, D171).

Run: python3 -I -m unittest discover -s plan/tests
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

ROOT = Path(__file__).resolve().parents[2]
TOOL_PATH = ROOT / 'plan' / 'bin' / 'deleted-php-files'


def load_tool():
    loader = importlib.machinery.SourceFileLoader('deleted_php_files_tool', str(TOOL_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Tool(unittest.TestCase):
    def setUp(self):
        self.tool = load_tool()


class ScratchList(Tool):
    """The rows for a scratch repository's files."""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.env = {'PATH': os.environ['PATH'], 'GIT_CONFIG_GLOBAL': os.devnull,
                    'GIT_CONFIG_NOSYSTEM': '1'}
        self.git('init', '-q')

    def git(self, *argv):
        subprocess.run(['git', *argv], cwd=self.root, env=self.env, check=True)

    def add(self, files):
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.git('add', '.')

    def test_each_tracked_file_an_entry_names_is_listed_with_its_lines(self):
        """The entries' own order is not kept: the rows sort by path. A last
        line with no newline counts, as an editor numbers it."""
        self.add({'web/b.php': '1\n2\n3', 'web/inc/a.inc': '1\n2\n', 'web/none.txt': '',
                  'docs/Old Guide.fodt': '1\n', 'docs/new.md': '1\n', 'web.txt': '1\n',
                  'installer.txt': '1\n', 'installer.txt.md': '1\n'})
        (self.root / 'web' / 'untracked.php').write_text('1\n')
        self.assertEqual(
            self.tool.rows(self.root, '', ('web/', 'docs/*.fodt', 'installer.txt')),
            ['1\tdocs/Old Guide.fodt', '1\tinstaller.txt', '3\tweb/b.php', '2\tweb/inc/a.inc',
             '0\tweb/none.txt'])

    def test_an_entry_deleted_ahead_of_the_rest_keeps_its_rows(self):
        """#62 lets php-suite.yml go in an earlier pull request than website/.
        Its row stays, so a cite of it still passes. An entry with files left
        is read from the checkout alone."""
        old = '1\tdemo/a.php\n2\tdemo/b/c.php\n7\tother/d.php\n9\tsuite.yml\n5\tweb/gone.php\n'
        self.add({'web/a.php': '1\n'})
        self.assertEqual(self.tool.rows(self.root, old, ('web/', 'demo/', 'suite.yml')),
                         ['1\tdemo/a.php', '2\tdemo/b/c.php', '9\tsuite.yml', '1\tweb/a.php'])

    def test_a_file_deleted_from_disk_alone_counts_as_gone(self):
        self.add({'web/a.php': '1\n', 'web/b.php': '1\n', 'suite.yml': '1\n'})
        (self.root / 'web' / 'b.php').unlink()
        (self.root / 'suite.yml').unlink()
        self.assertEqual(self.tool.rows(self.root, '4\tsuite.yml\n', ('web/', 'suite.yml')),
                         ['4\tsuite.yml', '1\tweb/a.php'])

    def test_an_entry_that_names_no_file_here_or_on_the_list_is_refused(self):
        self.add({'web/a.php': '1\n'})
        with self.assertRaises(SystemExit) as stop:
            self.tool.rows(self.root, '1\twebsite.php\n', ('web/', 'website/'))
        self.assertEqual(stop.exception.code,
                         'deleted-php-files: website/ in DELETED names no tracked file and no '
                         'row of plan/deleted-php-files.tsv, so nothing was written')

    def test_the_tool_writes_the_list_and_keeps_it_on_a_second_run(self):
        """The second run finds demo/ deleted, and the list as it was."""
        self.add({'web/a.php': '1\n', 'demo/b.php': '1\n2\n', 'plan/README.md': ''})
        out = io.StringIO()
        with (unittest.mock.patch.object(self.tool, 'DELETED', ('web/', 'demo/')),
              contextlib.redirect_stdout(out)):
            self.tool.main([], self.root)
            self.git('rm', '-q', '-f', 'demo/b.php')
            self.tool.main([], self.root)
        self.assertEqual((self.root / 'plan' / 'deleted-php-files.tsv').read_text(),
                         '2\tdemo/b.php\n1\tweb/a.php\n')
        self.assertEqual(out.getvalue(), 'plan/deleted-php-files.tsv: 2 files\n' * 2)

    def test_the_readme_s_command_deletes_the_listed_files(self):
        """suite.yml is gone already, and web/[ab].php reads as a glob."""
        self.add({'docs/Old Guide.fodt': '', 'web/a.php': '', 'web/[ab].php': '',
                  'web/b.php': '', 'plan/deleted-php-files.tsv':
                  '1\tdocs/Old Guide.fodt\n1\tsuite.yml\n1\tweb/[ab].php\n'})
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', 'all')
        readme = (ROOT / 'plan' / 'README.md').read_text()
        commands = re.findall(r'^cut -f2 plan/deleted-php-files\.tsv \| .*$', readme, re.M)
        self.assertEqual(len(commands), 1)
        subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', commands[0]], cwd=self.root,
                       env=self.env, check=True)
        left = subprocess.run(['git', 'ls-files'], cwd=self.root, env=self.env, check=True,
                              capture_output=True, text=True).stdout.splitlines()
        self.assertEqual(left, ['plan/deleted-php-files.tsv', 'web/a.php', 'web/b.php'])

    def test_the_command_line_takes_no_argument_but_help(self):
        for argv, code, words in ((['--help'], 0, 'Writes plan/deleted-php-files.tsv'),
                                  (['website/'], 2, 'unrecognized arguments: website/')):
            with self.subTest(argv):
                done = subprocess.run([sys.executable, '-I', str(TOOL_PATH), *argv],
                                      capture_output=True, text=True)
                self.assertEqual(done.returncode, code)
                self.assertIn(words, done.stdout + done.stderr)


class TheList(Tool):
    @unittest.skipUnless((ROOT / 'website').is_dir(),
                         '#62 deleted website/, so there is nothing to compare the list with')
    def test_the_list_is_what_the_tool_writes(self):
        old = (ROOT / self.tool.LIST).read_text()
        self.assertEqual(old.splitlines(), self.tool.rows(ROOT, old, self.tool.DELETED),
                         f'{self.tool.LIST} is out of date: run plan/bin/deleted-php-files and '
                         'commit what it writes')
