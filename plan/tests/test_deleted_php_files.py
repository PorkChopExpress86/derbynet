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
            self.tool.rows(self.root, '', ('web/', 'docs/*.fodt', 'installer.txt'), []),
            ['1\tdocs/Old Guide.fodt', '1\tinstaller.txt', '3\tweb/b.php', '2\tweb/inc/a.inc',
             '0\tweb/none.txt'])

    def refusal(self, *argv):
        """What the tool says when it writes nothing."""
        with self.assertRaises(SystemExit) as stop:
            self.tool.rows(self.root, *argv)
        return stop.exception.code

    def test_a_file_deleted_early_keeps_its_row_once_gone_names_it(self):
        """#62 lets php-suite.yml go in an earlier pull request than website/.
        Its row stays, so a cite of it still passes, whether or not DELETED
        still has an entry for it."""
        old = '4\tgolden.yml\n9\tsuite.yml\n1\tweb/a.php\n5\tweb/early.php\n'
        self.add({'web/a.php': '1\n2\n'})
        for how, change in (('git rm', lambda: self.git('rm', '-qf', 'suite.yml')),
                            ('rm', (self.root / 'suite.yml').unlink)):
            with self.subTest(how):
                self.add({'suite.yml': ''})
                change()
                self.assertEqual(self.tool.rows(self.root, old, ('web/', 'suite.yml'),
                                                ['suite.yml', 'golden.yml', 'web/early.php']),
                                 ['4\tgolden.yml', '9\tsuite.yml', '2\tweb/a.php',
                                  '5\tweb/early.php'])

    def test_gone_takes_only_a_single_file_that_is_gone_and_listed(self):
        """A folder or a glob would hide a file that went for another reason,
        and could list one that stays."""
        old = '1\tweb/a.php\n5\tweb/early/b.php\n'
        self.add({'web/a.php': '1\n', 'web/stays.php': '1\n'})
        wrong = ['web/early/', 'web/early', 'web/early/*.php', 'web/a.php', 'web/stays.php',
                 'web/never.php']
        self.assertEqual(self.refusal(old, ('web/',), ['web/early/b.php', *wrong]),
                         'deleted-php-files: GONE takes the path of a single file that is gone '
                         'from the checkout and has a row in plan/deleted-php-files.tsv. These '
                         'do not fit, so nothing was written:\n  ' + '\n  '.join(wrong))

    def test_a_listed_file_that_is_gone_and_not_in_gone_is_refused(self):
        """Renamed, removed for another reason, or deleted early: the tool
        cannot tell, so it drops no row and keeps none."""
        old = '1\tweb/a.php\n5\tweb/early.php\n4\tweb/old.php\n'
        self.add({'web/a.php': '1\n', 'web/new.php': '1\n'})
        self.assertEqual(self.refusal(old, ('web/',), ['web/early.php']),
                         'deleted-php-files: these listed files are gone from the checkout, so '
                         'nothing was written:\n  web/old.php\nIf #62 deleted one, name the '
                         'file, not its folder, in GONE in the tool. If it went for another '
                         'reason, delete its row from plan/deleted-php-files.tsv, and its entry '
                         'in DELETED in the tool if it has one. Then run '
                         'plan/bin/deleted-php-files.')

    def test_an_entry_of_deleted_that_names_no_file_is_refused(self):
        self.add({'web/a.php': '1\n'})
        self.assertEqual(self.refusal('', ('web/', 'website/'), []),
                         'deleted-php-files: website/, in DELETED, names no file here or in '
                         'GONE, so nothing was written')

    def test_the_tool_writes_the_list_and_keeps_it_on_a_second_run(self):
        """The second run finds demo.php deleted and in GONE."""
        self.add({'web/a.php': '1\n', 'demo.php': '1\n2\n', 'plan/README.md': ''})
        self.tool.DELETED, self.tool.GONE = ('web/', 'demo.php'), []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.tool.main([], self.root)
            self.git('rm', '-q', '-f', 'demo.php')
            self.tool.GONE = ['demo.php']
            self.tool.main([], self.root)
        self.assertEqual((self.root / 'plan' / 'deleted-php-files.tsv').read_text(),
                         '2\tdemo.php\n1\tweb/a.php\n')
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
    # A file git tracks, since the built files .gitignore names keep the folder.
    @unittest.skipUnless((ROOT / 'website' / 'index.php').exists(),
                         '#62 deleted website/, so there is nothing to compare the list with')
    def test_the_list_is_what_the_tool_writes(self):
        old = (ROOT / self.tool.LIST).read_text()
        rows = self.tool.rows(ROOT, old, self.tool.DELETED, self.tool.GONE)
        self.assertEqual(old, ''.join(f'{row}\n' for row in rows),
                         f'{self.tool.LIST} is out of date: run plan/bin/deleted-php-files and '
                         'commit what it writes')
