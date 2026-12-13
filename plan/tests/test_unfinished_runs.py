"""plan/bin/unfinished-runs, and pr-wait's wait on it, against a fake gh
that answers the runs API and `pr checks` with real responses run through
jq with the tools' own --jq filters, so the filters are tested.

Run: python3 -I -m unittest discover -s plan/tests
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

BIN = Path(__file__).resolve().parent.parent / 'bin'
UNFINISHED = BIN / 'unfinished-runs'
PR_WAIT = BIN / 'pr-wait'

A20B = 'a20bed3397ca5855980ac2503d1553dd232342f5'
RUNS_URL = 'https://github.com/PorkChopExpress86/derbynet/actions/runs/'
IMAGE_QUEUED = (f'unfinished .github/workflows/image.yml queued {RUNS_URL}49057436682')


def run(run_id, workflow, status='completed', event='pull_request'):
    return {'id': run_id, 'path': f'.github/workflows/{workflow}.yml', 'event': event,
            'status': status, 'html_url': f'{RUNS_URL}{run_id}'}


def a20b_runs(image_status):
    """#755's runs on its head a20bed33, fields trimmed, the image run's
    status as given: `gh run rerun 49057436682 --failed` set it queued."""
    return [run(49057436689, 'plan-checks'), run(49057436700, 'server'),
            run(49057436682, 'image', image_status)]


def check(name, run_id):
    return {'bucket': 'pass', 'name': name, 'link': f'{RUNS_URL}{run_id}/job/1',
            'workflow': 'x', 'event': 'pull_request'}


# What `gh pr checks 755` listed when pr-wait exited 0 early: plan-checks and
# server passed, and no check of the image run, being rerun (two of the 18).
A20B_CHECKS = [check('plan-checks', 49057436689), check('lint', 49057436700)]

# Answers `api` from RUNS through the caller's --jq, or fails when RUNS is
# None, the --jq names FAIL, or for its first DROPS calls; `pr view` and
# `pr checks` (for pr-wait) from HEAD and CHECKS.
FAKE_GH = '''#!{python}
import json, pathlib, subprocess, sys
args = sys.argv[1:]
runs, head, checks, fail, drops = {runs!r}, {head!r}, {checks!r}, {fail!r}, {drops!r}

def jq(data):
    filt = args[args.index('--jq') + 1]
    sys.stdout.write(subprocess.run(['jq', '-r', filt], input=json.dumps(data),
                                    check=True, capture_output=True, text=True).stdout)

if args[0] == 'api':
    calls = pathlib.Path(sys.argv[0] + '.calls')
    n = int(calls.read_text()) if calls.exists() else 0
    calls.write_text(str(n + 1))
    if n < drops:
        sys.exit(1)
    if runs is None or (fail and fail in args[args.index('--jq') + 1]):
        sys.exit(1)
    assert args[1].endswith('runs?head_sha=' + head + '&per_page=100'), args[1]
    jq({{'total_count': len(runs), 'workflow_runs': runs}})
elif args[:2] == ['pr', 'view']:
    print(head, 'no-such-branch')
elif args[:2] == ['pr', 'checks']:
    jq(checks)
'''


@unittest.skipUnless(shutil.which('jq'), "jq runs the fake gh's --jq filters")
class UnfinishedRuns(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def gh(self, runs, checks=(), fail='', drops=0):
        gh = self.tmp / 'gh'
        gh.write_text(FAKE_GH.format(python=sys.executable, runs=runs, head=A20B,
                                     checks=list(checks), fail=fail, drops=drops))
        gh.chmod(0o755)
        return {**os.environ, 'GH': str(gh), 'PR_WAIT_RETRY_SLEEP': '0'}

    def unfinished(self, runs):
        return subprocess.run(['bash', str(UNFINISHED), A20B], env=self.gh(runs),
                              capture_output=True, text=True, timeout=60)

    def test_a_run_being_rerun_is_printed(self):
        done = self.unfinished(a20b_runs('queued'))
        self.assertEqual((done.returncode, done.stdout), (0, IMAGE_QUEUED + '\n'), done.stderr)

    def test_every_status_but_completed_is_unfinished(self):
        done = self.unfinished([run(1, 'server', 'queued'), run(2, 'server', 'in_progress'),
                                run(3, 'server', 'waiting'), run(4, 'server', 'requested'),
                                run(5, 'server', 'pending'), run(6, 'server', 'completed')])
        self.assertEqual([line.split()[2] for line in done.stdout.splitlines()],
                         ['queued', 'in_progress', 'waiting', 'requested', 'pending'])

    def test_finished_runs_print_nothing(self):
        done = self.unfinished(a20b_runs('completed'))
        self.assertEqual((done.returncode, done.stdout), (0, ''), done.stderr)

    def test_a_parity_check_push_run_is_left_out_as_pr_wait_leaves_its_checks_out(self):
        done = self.unfinished([run(1, 'parity', 'in_progress', 'push'),
                                run(2, 'parity', 'in_progress', 'workflow_dispatch'),
                                run(3, 'server', 'in_progress', 'push')])
        self.assertEqual(done.stdout,
                         f'unfinished .github/workflows/parity.yml in_progress {RUNS_URL}2\n'
                         f'unfinished .github/workflows/server.yml in_progress {RUNS_URL}3\n')

    def test_a_read_that_answers_on_its_third_try_counts(self):
        """Two dropped requests, then the runs: the 3 tries the header states."""
        done = subprocess.run(['bash', str(UNFINISHED), A20B],
                              env=self.gh(a20b_runs('queued'), drops=2),
                              capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout), (0, IMAGE_QUEUED + '\n'), done.stderr)

    def test_runs_gh_cannot_read_fail_naming_the_commit(self):
        done = self.unfinished(None)
        self.assertEqual((done.returncode, done.stdout), (1, ''))
        self.assertIn(f'gh could not read the runs on {A20B} after 3 tries', done.stderr)

    def pr_wait(self, runs, fail='', checks=A20B_CHECKS):
        return subprocess.run(['bash', str(PR_WAIT), '755', '--timeout-min', '0'],
                              env=self.gh(runs, checks, fail),
                              capture_output=True, text=True, timeout=60)

    def test_pr_wait_waits_for_a_run_being_rerun_whose_checks_do_not_show(self):
        """#755: every listed check passed while the image run, rerun, had
        none listed; pr-wait exited 0 (#753 retro)."""
        done = self.pr_wait(a20b_runs('queued'))
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertEqual(done.stdout, '')
        self.assertTrue(done.stderr.endswith(
            'each check listed has finished, but these runs have not, and their checks'
            f' may not all show on the PR yet:\n{IMAGE_QUEUED}\n'), done.stderr)
        self.assertNotIn('still pending', done.stderr)

    def test_pr_wait_names_a_pending_check_as_pending(self):
        done = self.pr_wait(a20b_runs('queued'),
                            checks=[{**A20B_CHECKS[0], 'bucket': 'pending'}])
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertTrue(done.stderr.endswith(
            f'still pending:\npending plan-checks {RUNS_URL}49057436689/job/1\n'), done.stderr)

    def test_pr_wait_passes_once_every_run_finished(self):
        done = self.pr_wait(a20b_runs('completed'))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout.count('pass '), 2, done.stdout)

    def test_pr_wait_fails_on_runs_it_cannot_read(self):
        """rejected-workflows reads them first; here only this read fails."""
        done = self.pr_wait(a20b_runs('completed'), fail='unfinished')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f'could not read the workflow runs on {A20B}', done.stderr)
