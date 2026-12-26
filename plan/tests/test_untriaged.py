"""plan/bin/untriaged and plan/bin/issue-draft against a fake gh.

Run: python3 -I -m unittest discover -s plan/tests
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

BIN = Path(__file__).resolve().parent.parent / 'bin'


def issue(number, *labels):
    return {'number': number, 'title': f'Issue {number}', 'labels': [{'name': n} for n in labels]}


class FakeGh(unittest.TestCase):
    """GH_OUT is what gh prints; its arguments land in `argv`."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        gh = self.tmp / 'gh'
        gh.write_text('#!/bin/bash\necho "$*" >"${0%/*}/argv"\n'
                      '[ -z "${GH_FAILS:-}" ] || { echo "gh: no network" >&2; exit 1; }\n'
                      'cat "${0%/*}/out"\n')
        gh.chmod(0o755)
        self.env = {**os.environ, 'GH': str(gh)}

    def run_tool(self, tool, *argv, out='', **env):
        (self.tmp / 'out').write_text(out)
        return subprocess.run([BIN / tool, *argv], env={**self.env, **env},
                              capture_output=True, text=True, timeout=60)


class Untriaged(FakeGh):
    def listed(self, *issues):
        done = self.run_tool('untriaged', out=json.dumps(issues))
        self.assertEqual((done.returncode, done.stderr), (0, ''))
        return done.stdout

    def test_an_issue_with_no_state_label_is_listed_oldest_first(self):
        self.assertEqual(
            self.listed(issue(9, 'kind:ticket', 'area:ui'), issue(3)),
            '#3 Issue 3 []\n#9 Issue 9 [kind:ticket, area:ui]\n')

    def test_each_state_label_and_each_stateless_kind_is_left_out(self):
        for label in ('ready-for-agent', 'blocked', 'waiting-on-owner', 'needs-info',
                      'kind:epic', 'parity-gate'):
            with self.subTest(label):
                self.assertEqual(self.listed(issue(9, 'django-migration', label)),
                                 'none untriaged\n')

    def test_it_reads_the_open_issues_of_the_fork(self):
        self.listed()
        self.assertEqual((self.tmp / 'argv').read_text(),
                         'issue list --repo PorkChopExpress86/derbynet --state open '
                         '--limit 500 --json number,title,labels\n')

    def test_a_list_that_reaches_its_limit_exits_2(self):
        full = json.dumps([issue(n, 'blocked') for n in range(1, 501)])
        done = self.run_tool('untriaged', out=full)
        self.assertEqual((done.returncode, done.stdout), (2, ''))
        self.assertIn('may leave out the oldest', done.stderr)

    def test_a_gh_failure_exits_2(self):
        done = self.run_tool('untriaged', GH_FAILS='1')
        self.assertEqual((done.returncode, done.stdout), (2, ''))
        self.assertIn('gh: no network', done.stderr)


class IssueDraft(FakeGh):
    def setUp(self):
        super().setUp()
        self.draft = self.tmp / 'drafts' / '7.md'
        self.was = self.tmp / 'drafts' / '7.md.was'

    def test_a_new_draft_and_its_start_are_the_live_body(self):
        done = self.run_tool('issue-draft', '7', self.draft, out='Live.\n')
        self.assertEqual((done.returncode, done.stderr), (0, ''))
        self.assertEqual(done.stdout, f'wrote {self.draft} and {self.was}\n')
        self.assertEqual((self.draft.read_text(), self.was.read_text()), ('Live.\n', 'Live.\n'))
        self.assertEqual((self.tmp / 'argv').read_text(),
                         'issue view 7 --repo PorkChopExpress86/derbynet --json body --jq .body\n')
        self.assertEqual(sorted(p.name for p in self.draft.parent.iterdir()),
                         ['7.md', '7.md.was'])

    def test_an_existing_draft_is_kept_and_the_live_change_printed(self):
        self.run_tool('issue-draft', '7', self.draft, out='Live.\n')
        self.draft.write_text('Mine.\n')
        done = self.run_tool('issue-draft', '7', self.draft, out='Live.\nTheirs.\n')
        self.assertEqual((done.returncode, done.stderr), (0, ''))
        self.assertIn('\n+Theirs.\n', done.stdout)
        self.assertIn(f"kept {self.draft}; {self.was} is #7's body on GitHub now", done.stdout)
        self.assertEqual((self.draft.read_text(), self.was.read_text()),
                         ('Mine.\n', 'Live.\nTheirs.\n'))

    def test_a_gh_failure_leaves_both_files_as_they_were(self):
        self.run_tool('issue-draft', '7', self.draft, out='Live.\n')
        done = self.run_tool('issue-draft', '7', self.draft, GH_FAILS='1')
        self.assertEqual(done.returncode, 1)
        self.assertEqual((self.draft.read_text(), self.was.read_text()), ('Live.\n', 'Live.\n'))
        self.assertEqual(len(list(self.draft.parent.iterdir())), 2)

    def test_arguments_that_name_no_issue_and_path_exit_nonzero_before_gh(self):
        for argv in ((), ('7',), ('#7', 'x.md'), ('0', 'x.md'), ('7', 'x.md', 'y.md')):
            with self.subTest(argv):
                done = self.run_tool('issue-draft', *argv)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn('usage: plan/bin/issue-draft N PATH', done.stderr)
                self.assertFalse((self.tmp / 'argv').exists())


if __name__ == '__main__':
    unittest.main()
