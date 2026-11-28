"""Each workflow job that runs plan/tests checks out the whole history
(`fetch-depth: 0`): test_skill_sync_commits reads origin/master, which a
shallow checkout leaves out.

#549's dev-image job ran plan/tests through the dev wrapper with a bare
`actions/checkout`, and CI run 46158185325 failed
test_every_sha_a_skill_names_is_on_origin_master; plan-checks.yml's job had
the line all along (#549 retro).

A job runs plan/tests when a line of it outside a comment names
`plan/tests`. Jobs are the keys two spaces in under `jobs:`.

Run: python3 -I -m unittest discover -s plan/tests
"""
import re
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / '.github' / 'workflows'
JOB = re.compile(r'^  ([\w-]+):\s*$')
FULL = re.compile(r'^\s+fetch-depth:\s*0\s*$')


def shallow_plan_jobs(text):
    """The names of the jobs that name plan/tests and fetch no full history."""
    jobs, name, inside = {}, None, False
    for line in text.splitlines():
        if line.lstrip().startswith('#'):
            continue
        if re.match(r'^\S', line):
            inside, name = line.rstrip() == 'jobs:', None
            continue
        if inside and (found := JOB.match(line)):
            name = found.group(1)
            jobs[name] = []
        elif name:
            jobs[name].append(line.split(' #', 1)[0])
    return [
        job for job, lines in jobs.items()
        if any('plan/tests' in line for line in lines)
        and not any(FULL.match(line) for line in lines)
    ]


class CheckoutDepth(unittest.TestCase):
    def test_each_job_running_plan_tests_fetches_the_whole_history(self):
        found = {
            path.name: jobs
            for path in sorted(WORKFLOWS.glob('*.y*ml'))
            if (jobs := shallow_plan_jobs(path.read_text()))
        }
        self.assertEqual(found, {}, 'give each job `fetch-depth: 0` on its checkout')

    def test_the_reader_finds_a_job_that_runs_plan_tests(self):
        # Without this, a reader that finds no job passes the test above.
        text = (WORKFLOWS / 'plan-checks.yml').read_text()
        self.assertEqual(shallow_plan_jobs(text.replace('fetch-depth: 0', '')),
                         ['plan-checks'])

    def test_549s_first_dev_image_job_is_refused(self):
        # 67b8029e's job, trimmed; the branch that held it is gone.
        text = (
            'jobs:\n'
            '  dev-image:\n'
            '    name: dev image\n'
            '    steps:\n'
            '      - uses: actions/checkout@v7\n'
            '\n'
            '      # From the checkout\'s root, as plan-checks.yml runs them.\n'
            '      - name: Test the plan tools through the wrapper\n'
            '        working-directory: .\n'
            '        run: server/tools/dev.sh python3 -I -m unittest discover -s plan/tests\n'
        )
        self.assertEqual(shallow_plan_jobs(text), ['dev-image'])
        fixed = text.replace('checkout@v7\n', 'checkout@v7\n        with:\n          fetch-depth: 0\n')
        self.assertEqual(shallow_plan_jobs(fixed), [])

    def test_a_comment_naming_plan_tests_runs_nothing(self):
        text = ('jobs:\n  a:\n    steps:\n'
                '      # plan/tests run elsewhere\n'
                '      - run: true  # not plan/tests\n')
        self.assertEqual(shallow_plan_jobs(text), [])

    def test_a_comment_at_the_margin_ends_no_job(self):
        text = 'jobs:\n  a:\n# a note\n    steps:\n      - run: plan/tests\n'
        self.assertEqual(shallow_plan_jobs(text), ['a'])

    def test_a_key_after_jobs_ends_the_last_job(self):
        text = 'jobs:\n  a:\n    steps: []\nenv:\n  b:\n    run: plan/tests\n'
        self.assertEqual(shallow_plan_jobs(text), [])


if __name__ == '__main__':
    unittest.main()
