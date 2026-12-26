"""plan/bin/pr-evidence against a fake gh that prints an issue body.

Run: python3 -I -m unittest discover -s plan/tests
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import unittest.mock
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

PR_EVIDENCE = Path(__file__).resolve().parent.parent / 'bin' / 'pr-evidence'


def load_tool():
    """plan/bin/pr-evidence as a module, so the checks that take text run in
    process (the pre-push hook runs these tests)."""
    loader = importlib.machinery.SourceFileLoader('pr_evidence_tool', str(PR_EVIDENCE))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


TOOL = load_tool()

# #399's body draft as the implementer wrote it, before the lead's edit,
# cut to the lines the checks read.
DRAFT_399 = textwrap.dedent('''\
    Closes #399.

    ## Evidence

    - The script passes 25 runs in a row after the fix: all 25 pass at 8726c4ef, the head that holds this body. The loop's output:

      ```
      LOOP-OUTPUT
      ```

    ## Still open

    - Why the jar was quiet for about 150 s at its start in run 44181424925.
    ''')

# #61's boxes as the PR found them, one asking for nothing in the PR, one
# ticked by an earlier PR, and a Scope line.
ISSUE = textwrap.dedent('''\
    ## Scope

    - Embedded images make up most of the `.fodt` size. Compress the
      extracted images. Record the size in the PR.
    - The hosted PDFs stay up for PHP users.

    ## Acceptance criteria

    - [ ] Every row in the table has its Markdown file merged. Evidence is the docs check passing in CI.
    - [ ] `install-docker.md` was followed end to end on three machines. The PR lists the OS and the result for each.
    - [ ] `dev-timer-protocol.md` lists every message. Evidence is a reviewer's checklist in the PR.
    - [ ] `/docs/quick-reference` loads offline. Attach a screenshot at 390x844.
    - [x] The help link opens the quick reference. Evidence is a link to the run in the PR.
    - [ ] The workflow is green on this pull request. Link the run.
    - [ ] The fixture list is in the PR description.
    - [ ] A measurement report, attached to this issue with its scripts.
    - [ ] Manual check on a Pi 4. The timer races three heats. Attach the jar log.
    - [ ] Manual check on a Pi 4. The photo stand takes a photo. Attach the log.
    - [ ] The workflow is green on this pull request. Link the run.
    ''')

# Each open line that asks, once: #56's "attached to this issue" is not the
# PR's, and #59's two lines that start alike take their second sentence.
KEYS = [
    'Embedded images make up most of the `.fodt` size.',
    '`install-docker.md` was followed end to end on three machines.',
    '`dev-timer-protocol.md` lists every message.',
    '`/docs/quick-reference` loads offline.',
    'The workflow is green on this pull request.',
    'The fixture list is in the PR description.',
    'Manual check on a Pi 4. The timer races three heats.',
    'Manual check on a Pi 4. The photo stand takes a photo.',
]


def evidence(keys):
    return ''.join(f'- {k.rstrip(".")}: shown below.\n' for k in keys)


class IssueStandIn:
    """A `gh` that prints ISSUE as #61, and the tool run against it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / 'issue.md').write_text(ISSUE)
        gh = self.tmp / 'gh'
        gh.write_text(f'#!{sys.executable}\n'
                      'import sys\n'
                      f'assert sys.argv[1:4] == ["issue", "view", "61"], sys.argv\n'
                      f'print("https://github.com/o/r/issues/61")\n'
                      f'print(open({str(self.tmp / "issue.md")!r}).read(), end="")\n')
        gh.chmod(0o755)
        # The claims check reads this checkout's diff (ClaimsCheck tests it):
        # a stand-in that passes keeps these tests on the checks they name.
        claims = self.tmp / 'claims'
        claims.write_text('#!/bin/sh\nexit 0\n')
        claims.chmod(0o755)
        self.env = {**os.environ, 'GH': str(gh), 'CLAIMS_CHECK': str(claims)}

    def run_tool(self, *argv):
        return subprocess.run([sys.executable, '-I', str(PR_EVIDENCE), '61', *argv],
                              capture_output=True, text=True, env=self.env)

    def check(self, body, *argv, link=True):
        """The tool's --check on `body`, with a last line `Closes #61.`
        unless `link` is false (TicketLink)."""
        (self.tmp / 'body.md').write_text(body + ('\nCloses #61.\n' if link else ''))
        return self.run_tool('--check', str(self.tmp / 'body.md'), *argv)


class PrEvidence(IssueStandIn, unittest.TestCase):
    def test_it_lists_each_open_line_that_asks_as_a_line_to_fill_in(self):
        done = self.run_tool()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines(),
                         [*(f'- {k.rstrip(".")}: ' for k in KEYS),
                          '8 open lines of #61 ask for evidence in the PR, '
                          'in a body of at most 40 lines'])

    def test_a_pull_request_s_number_is_refused(self):
        """#550's lead was briefed `pr-evidence 603 --check`; gh reads a PR
        as an issue, so PR #603's body stood in for #550's (#550 retro)."""
        gh = self.tmp / 'gh-pr'
        gh.write_text(f'#!{sys.executable}\n'
                      'print("https://github.com/o/r/pull/61")\n'
                      f'print(open({str(self.tmp / "issue.md")!r}).read(), end="")\n')
        gh.chmod(0o755)
        self.env['GH'] = str(gh)
        (self.tmp / 'body.md').write_text(evidence(KEYS) + 'Closes #61.\n')
        for argv in ([], ['--check', str(self.tmp / 'body.md')]):
            with self.subTest(argv=argv):
                done = self.run_tool(*argv)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertEqual(done.stdout, '')
                self.assertIn('pr-evidence: #61 is a pull request; give its ticket\'s number, '
                              'and the PR with --pr 61', done.stderr)

    def test_a_body_without_the_checklist_is_refused(self):
        """#61's draft left out the timer guide's checklist (#61 retro)."""
        done = self.check(evidence(k for k in KEYS if 'dev-timer' not in k))
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(done.stdout.splitlines(), [
            'no evidence in the body: `dev-timer-protocol.md` lists every message.',
            '7 of 8 open lines of #61 that ask for evidence in the PR have it in the body, '
            'of 9 lines of 40'])

    def test_each_line_given_evidence_or_left_open_passes(self):
        body = ('## Verification\n\n' + evidence(KEYS[:2])
                + '- `DEV-TIMER-PROTOCOL.md`   lists every message.: the checklist below\n'
                + '  <details>12 rows</details>\n\n'
                + '## Still open\n\n' + ''.join(f'- {k} Waits on #59.\n' for k in KEYS[3:]))
        done = self.check(body)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('8 of 8', done.stdout)

    def test_a_quote_with_no_evidence_is_refused(self):
        """The review's body, "Not done: manual hardware smoke test on the
        release candidate.", passed as a quote anywhere in the body."""
        for item in ('Not done: {k}', '{k}', '{k}:', '{k}: Not done.', '{k}: TODO',
                     'See {k}: below'):
            with self.subTest(item=item):
                body = evidence(KEYS[1:]) + '- ' + item.format(k=KEYS[0].rstrip('.')) + '\n'
                done = self.check(body)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn('no evidence in the body: Embedded images', done.stdout)

    def test_a_run_not_ended_is_no_evidence(self):
        """#347's draft read "STILL RUNNING, the line is filled in when the
        detached run ends", and passed (#347 retro)."""
        for rest in ('STILL RUNNING, the line is filled in when the detached run ends',
                     'running (see Still open)', 'Pending.', 'queued; the lead reads it',
                     'in progress', 'Waiting'):
            with self.subTest(rest=rest):
                body = evidence(KEYS[1:]) + f'- {KEYS[0].rstrip(".")}: {rest}\n'
                done = self.check(body)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn('no evidence in the body: Embedded images', done.stdout)
        for rest in ('25 of 25 passed (the run took 40 min)', 'runs at 17fd0994 passed',
                     'queue-free run: 25 passed', 'Running `pytest` gives 5 passed.',
                     'pending migrations apply cleanly (0 errors).',
                     'waiting-room page passes 25 of 25.', 'queued runs all passed, 12 of 12.'):
            with self.subTest(rest=rest):
                body = evidence(KEYS[1:]) + f'- {KEYS[0].rstrip(".")}: {rest}\n'
                done = self.check(body)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_line_whose_result_is_a_run_not_ended_is_refused(self):
        """#437's draft read "Results: pending. The hand-off chain runs
        detached", and #347's "under load: STILL RUNNING, the line is filled
        in" (#437 retro)."""
        for line in ('Results: pending. The hand-off chain runs detached, and the lead reads '
                     'its exit codes.',
                     '- `test_harness.py` under load: STILL RUNNING, the line is filled in',
                     '**Load run:** in progress', '* Postgres: not yet run',
                     '- Hand-off: queued (see Still open)'):
            with self.subTest(line=line):
                done = self.check(evidence(KEYS) + '\n' + line + '\n')
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f'a run not ended as a result, line 10: {line.strip()}: fill in '
                              'its result, or move it under ## Still open', done.stdout)
        for line in ('Writers, red on master: running them all, then the tool, loses R3.',
                     'PR 2 of 2 (D91). It adds the guides: running-a-race, timer-operation.',
                     'Results: 25 of 25 passed; none pending.', '`Results: pending`',
                     "Tradeoffs: pending the owner's decision on D85.",
                     '- Follow-up: queued as #9 for later.',
                     'Migrations: pending migrations apply cleanly (0 errors).', '- Owner: TBD',
                     '- Hand-off: queued by `server/tools/detach.sh` at 394028ea',
                     '```\nResults: pending\n```', '    Results: pending',
                     '<!-- Results: pending -->'):
            with self.subTest(line=line):
                done = self.check(evidence(KEYS) + '\n' + line + '\n')
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_key_under_another_section_than_still_open_is_no_evidence(self):
        body = evidence(KEYS[1:]) + '\n## Left for later\n\n- ' + KEYS[0] + '\n'
        done = self.check(body)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)

    def test_a_line_that_asks_in_each_or_every_pr_is_listed(self):
        """#556's box "Evidence is in each PR." asked of a ticket split over
        many PRs, and the tool listed 0 of 0 lines (#556 retro), as it did
        #580's "Evidence is the PR's list." (#580 retro). Its other
        box, "the PR link beside the box", is ticked by the lead after the
        merge, so no body can show it."""
        (self.tmp / 'issue.md').write_text(textwrap.dedent('''\
            ## Acceptance criteria

            - [ ] Each module's PR gives the evidence. Evidence is in each PR.
            - [ ] Each fix passes its runs. Evidence is in every PR.
            - [ ] Each box is ticked once its PR merges. Evidence is the PR link beside the box.
            - [ ] Each command found is fixed or listed. Evidence is the PR's list.
            '''))
        done = self.run_tool()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines(), [
            "- Each module's PR gives the evidence: ",
            '- Each fix passes its runs: ',
            '- Each command found is fixed or listed: ',
            '3 open lines of #61 ask for evidence in the PR, in a body of at most 40 lines'])

    def test_a_box_whose_evidence_is_the_comment_is_listed(self):
        """#815's screenshot box: the tool did not list it, and the body named
        no step that posts them until review (the joint retro of #815 to
        #850)."""
        (self.tmp / 'issue.md').write_text(
            '- [ ] Screenshots of the flag are posted on this ticket (D75). '
            'Evidence is the comment.\n'
            '- [ ] The owner answers. Evidence is the comment on this issue.\n')
        done = self.run_tool()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines()[0],
                         '- Screenshots of the flag are posted on this ticket (D75): ')
        self.assertIn('1 open lines of #61', done.stdout)

    def test_an_issue_gh_cannot_read_exits_with_its_message(self):
        gh = self.tmp / 'gh'
        gh.write_text('#!/bin/sh\necho "no such issue" >&2\nexit 1\n')
        done = self.run_tool()
        self.assertEqual(done.returncode, 1)
        self.assertIn('gh could not read #61:\nno such issue', done.stderr)

    def test_a_wrong_argument_prints_the_usage(self):
        done = self.run_tool('--body', 'x.md')
        self.assertIn('Usage: plan/bin/pr-evidence', done.stderr)
        self.assertNotEqual(done.returncode, 0)


HEAD = '19fea1fb0000000000000000000000000000beef'
RUN = 'https://github.com/PorkChopExpress86/derbynet/actions/runs/'
# The fields pr-evidence reads, as the runs API answers for a ci-load run.
CI_LOAD_RUN = {'path': '.github/workflows/ci-load.yml', 'event': 'workflow_dispatch',
               'head_branch': 'master', 'run_attempt': 1,
               'display_title': f'CI load at {HEAD}', 'status': 'completed',
               'conclusion': 'success'}
PR_HEAD = '0123456789abcdef0123456789abcdef01234567'


class CiLoad(IssueStandIn, unittest.TestCase):
    """A `- CI load: <run URL>` item, read through a `gh` that also answers
    the runs API from runs.json and PR 421's head (#415)."""

    def setUp(self):
        super().setUp()
        (self.tmp / 'runs.json').write_text('{}')
        self.commits([PR_HEAD])
        gh = self.tmp / 'gh'
        gh.write_text(f'#!{sys.executable}\n'
                      'import json, sys\n'
                      'if sys.argv[1] == "api" and "/pulls/421/commits" in sys.argv[2]:\n'
                      f'    open({str(self.tmp / "commit-reads")!r}, "a").write("read\\n")\n'
                      f'    print(open({str(self.tmp / "commits.json")!r}).read())\n'
                      '    sys.exit(0)\n'
                      'if sys.argv[1] == "api":\n'
                      f'    runs = json.load(open({str(self.tmp / "runs.json")!r}))\n'
                      '    run = runs.get(sys.argv[2].rsplit("/", 1)[1])\n'
                      '    if run is None:\n'
                      '        sys.exit("HTTP 404: Not Found")\n'
                      '    print(json.dumps(run))\n'
                      '    sys.exit(0)\n'
                      'if sys.argv[1:3] == ["pr", "view"]:\n'
                      '    if sys.argv[3] != "421":\n'
                      '        sys.exit("no pull requests found")\n'
                      f'    print(json.dumps({{"headRefOid": {PR_HEAD!r}}}))\n'
                      '    sys.exit(0)\n'
                      'assert sys.argv[1:4] == ["issue", "view", "61"], sys.argv\n'
                      f'print("https://github.com/o/r/issues/61")\n'
                      f'print(open({str(self.tmp / "issue.md")!r}).read(), end="")\n')

    def commits(self, shas, merges=()):
        """PR 421's commits, oldest first; each of `merges` has two parents."""
        (self.tmp / 'commits.json').write_text(json.dumps(
            [{'sha': sha, 'parents': [{}, {}] if sha in merges else [{}]} for sha in shas]))

    def runs(self, **by_id):
        (self.tmp / 'runs.json').write_text(json.dumps(by_id))

    def check_at(self, items, head=HEAD, pr=None, flake_ticket=False):
        (self.tmp / 'body.md').write_text('Closes #61.\n\n' + evidence(KEYS) + items)
        argv = ['--check', str(self.tmp / 'body.md')] + (['--head', head] if head else [])
        return self.run_tool(*argv, *(['--pr', pr] if pr else []),
                             *(['--flake-ticket'] if flake_ticket else []))

    def test_a_passed_run_at_the_head_is_accepted_as_ci_load(self):
        self.runs(**{'101': CI_LOAD_RUN})
        done = self.check_at(f'- CI load: {RUN}101\n')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'CI load at {HEAD}, passed: {RUN}101 (extra evidence until the '
                      'owner amends D85', done.stdout)

    def test_each_wrong_field_is_refused_with_its_reason(self):
        cases = {'path': ('.github/workflows/server.yml', 'not a run of'),
                 'event': ('push', 'started by push'),
                 'head_branch': ('issue-415-ci-load-runs',
                                 "ran the workflow of issue-415-ci-load-runs, not master's"),
                 'run_attempt': (2, 'attempt 2, not the first'),
                 'display_title': ('CI load at ' + '0' * 40, "is not at the PR's head"),
                 'conclusion': ('failure', 'completed, failure: not passed'),
                 'status': ('in_progress', 'in_progress, success: not passed')}
        for field, (value, why) in cases.items():
            with self.subTest(field=field):
                self.runs(**{'102': {**CI_LOAD_RUN, field: value}})
                done = self.check_at(f'- CI load: {RUN}102\n')
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn('not load evidence, ', done.stdout)
                self.assertIn(why, done.stdout)

    def test_no_head_no_url_or_another_repo_is_refused(self):
        self.runs(**{'103': CI_LOAD_RUN})
        for items, head, why in (
                (f'- CI load: {RUN}103\n', None, 'no --head or --pr to check it at'),
                ('- CI load: the run below\n', HEAD, 'no run URL'),
                ('- CI load: https://github.com/jeffpiazza/derbynet/actions/runs/103\n',
                 HEAD, 'a run of jeffpiazza/derbynet')):
            with self.subTest(why=why):
                done = self.check_at(items, head)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(why, done.stdout)

    def test_a_trial_at_the_head_is_refused(self):
        """The workflow names a run with any non-default input a trial."""
        trial = f'CI load trial at {HEAD} (files x.py, base origin/master, flake ticket false)'
        self.runs(**{'107': {**CI_LOAD_RUN, 'display_title': trial}})
        done = self.check_at(f'- CI load: {RUN}107\n')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"not load evidence, {trial!r} is not at the PR's head {HEAD}",
                      done.stdout)

    def test_a_flake_ticket_run_at_the_head_is_accepted_for_any_ticket(self):
        """D101 and D122 ask a flake ticket for its whole-file repeats with
        --flake-ticket; the workflow names that run `(flake ticket)`, and a
        ticket not said to be a flake ticket takes it too."""
        title = f'CI load at {HEAD} (flake ticket)'
        self.runs(**{'109': {**CI_LOAD_RUN, 'display_title': title}})
        for flake_ticket in (False, True):
            with self.subTest(flake_ticket=flake_ticket):
                done = self.check_at(f'- CI load: {RUN}109\n', flake_ticket=flake_ticket)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'{title}, passed: {RUN}109 (extra evidence until the owner '
                              'amends D85', done.stdout)

    def test_a_plain_run_is_refused_for_a_flake_ticket_with_the_reason(self):
        self.runs(**{'110': CI_LOAD_RUN})
        done = self.check_at(f'- CI load: {RUN}110\n', flake_ticket=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"not load evidence, 'CI load at {HEAD}' ran without flake_ticket, and "
                      'this ticket is a flake ticket: D101 asks its whole-file 25 with '
                      f'--flake-ticket (D122): {RUN}110', done.stdout)

    def test_a_flake_ticket_run_must_still_be_at_the_head_and_no_trial(self):
        """The `(flake ticket)` name opens no other door: the head, the
        trial name and every other field are checked as for a plain run, and
        the verdict is the same whether or not the ticket is a flake ticket."""
        trial = f'CI load trial at {HEAD} (files x.py; base origin/master; flake ticket true)'
        flake = f'CI load at {HEAD} (flake ticket)'
        for fields, why in (
                ({'display_title': f'CI load at {"0" * 40} (flake ticket)'}, "is not at the PR's head"),
                ({'display_title': trial}, "is not at the PR's head"),
                ({'display_title': None}, "None is not at the PR's head"),
                ({'display_title': flake + ' '}, "is not at the PR's head"),
                ({'display_title': flake, 'run_attempt': 2}, 'attempt 2, not the first'),
                ({'display_title': flake, 'conclusion': 'failure'}, 'completed, failure: not passed'),
                ({'display_title': flake, 'status': 'in_progress'}, 'in_progress, success: not passed')):
            for flake_ticket in (False, True):
                with self.subTest(fields=fields, flake_ticket=flake_ticket):
                    verdict = TOOL.ci_load_verdict({**CI_LOAD_RUN, **fields}, HEAD, flake_ticket)
                    self.assertIn(why, verdict)

    def test_the_verdict_names_the_run_each_kind_of_ticket_takes(self):
        flake = f'CI load at {HEAD} (flake ticket)'
        for title, flake_ticket, verdict in (
                (f'CI load at {HEAD}', False, None),
                (flake, False, None),
                (flake, True, None),
                (f'CI load at {HEAD}', True, 'ran without flake_ticket')):
            with self.subTest(title=title, flake_ticket=flake_ticket):
                got = TOOL.ci_load_verdict({**CI_LOAD_RUN, 'display_title': title}, HEAD,
                                           flake_ticket)
                self.assertTrue(got is None if verdict is None else verdict in got, got)

    def test_pr_gives_the_head_and_a_head_that_is_not_the_prs_is_refused(self):
        self.runs(**{'108': {**CI_LOAD_RUN, 'display_title': f'CI load at {PR_HEAD}'}})
        for head in (None, PR_HEAD):
            with self.subTest(head=head):
                done = self.check_at(f'- CI load: {RUN}108\n', head=head, pr='421')
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'CI load at {PR_HEAD}, passed: {RUN}108', done.stdout)
        done = self.check_at(f'- CI load: {RUN}108\n', head=HEAD, pr='421')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f'--head {HEAD} is not the head of PR #421, {PR_HEAD}', done.stderr)

    def test_a_short_head_counts_as_the_prs_head_it_starts(self):
        """PR 716's `--head 2d7d39ff --pr 716` was refused as not the head
        2d7d39ff1eba...; a short head is 7 hex digits or more, as a hand-off
        header's sha is (#556 module 15 retro)."""
        self.runs(**{'108': {**CI_LOAD_RUN, 'display_title': f'CI load at {PR_HEAD}'}})
        for head in (PR_HEAD[:7], PR_HEAD[:8], PR_HEAD[:12].upper()):
            with self.subTest(head=head):
                done = self.check_at(f'- CI load: {RUN}108\n', head=head, pr='421')
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'CI load at {PR_HEAD}, passed: {RUN}108', done.stdout)
        for head in (PR_HEAD[:6], PR_HEAD[:7] + '0', PR_HEAD + '0', PR_HEAD[1:9]):
            with self.subTest(head=head):
                done = self.check_at(f'- CI load: {RUN}108\n', head=head, pr='421')
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f'--head {head} is not the head of PR #421, {PR_HEAD}, nor its '
                              'first 7 or more hex digits', done.stderr)

    def test_a_short_head_with_no_pr_accepts_the_run_at_the_head_it_starts(self):
        """A run's name holds the full sha; `--head 0a68d752` with no `--pr`
        refused it as not at the PR's head (#556 module 15 retro)."""
        self.runs(**{'109': CI_LOAD_RUN})
        for head in (HEAD[:7], HEAD[:8], HEAD.upper()):
            with self.subTest(head=head):
                done = self.check_at(f'- CI load: {RUN}109\n', head=head)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'CI load at {HEAD}, passed: {RUN}109', done.stdout)
        for head in (HEAD[:6], HEAD[1:9], HEAD[:7] + '0'):
            with self.subTest(head=head):
                done = self.check_at(f'- CI load: {RUN}109\n', head=head)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f"not load evidence, 'CI load at {HEAD}' is not at the PR's head "
                              f"{head}: {RUN}109", done.stdout)

    def test_a_body_naming_only_commits_before_the_last_is_refused(self):
        """#347's draft named c355c7c5 and described its barrier after
        9ae2c6a4 had changed it; the merge of master after it is no code of
        the PR's (#347 retro)."""
        old, last, merge = 'c355c7c5' + '0' * 32, '9ae2c6a4' + '0' * 32, PR_HEAD
        self.commits([old, last, merge], merges=[merge])
        for named, refused in (('c355c7c5', True), ('c355c7c', True), ('9ae2c6a4', False),
                               ('0123456789ab', False), ('c355c7c5 and 9ae2c6a4', False),
                               ('no commit', False), ('deadbeef', False),
                               ('Xc355c7c5', False)):
            with self.subTest(named=named):
                done = self.check_at(f'Summary at {named}.\n', head=None, pr='421')
                self.assertEqual(done.returncode, 1 if refused else 0,
                                 done.stdout + done.stderr)
                line = ('names commits of the PR only before its last that is no merge, '
                        '9ae2c6a4 (the newest it names is c355c7c5)')
                self.assertEqual(line in done.stdout, refused, done.stdout)
        self.commits([old, merge], merges=[merge, old])
        done = self.check_at('Summary at c355c7c5.\n', head=None, pr='421')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_with_pr_a_header_names_the_last_commit_before_a_merge_from_one_read(self):
        """With --pr, the commits D113 lets a hand-off header name come from
        the PR's commit list the stale-commit refusal reads, read once, not
        from the checkout's git, which need not hold them (#427)."""
        old, last, merge = 'c355c7c5' + '0' * 32, '9ae2c6a4' + '0' * 32, '5e1f0b9d' + '0' * 32
        self.commits([old, last, merge, PR_HEAD], merges=[merge, PR_HEAD])
        for sha, refused in ((last, False), (last[:8], False), (merge[:8], False),
                             (PR_HEAD[:8], False), (old[:8], True)):
            with self.subTest(sha=sha):
                (self.tmp / 'commit-reads').write_text('')
                done = self.check_at(fenced(f'cwd /x HEAD {sha}'), head=None, pr='421')
                self.assertEqual(done.returncode, 1 if refused else 0,
                                 done.stdout + done.stderr)
                self.assertEqual(f"hand-off head not the PR's, " in done.stdout, refused,
                                 done.stdout)
                self.assertEqual((self.tmp / 'commit-reads').read_text(), 'read\n')

    def test_without_pr_no_commits_are_read_from_github(self):
        (self.tmp / 'commits.json').write_text('not json')
        done = self.check_at('Summary at c355c7c5.\n')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_pr_gh_cannot_read_exits_with_its_message(self):
        done = self.check_at('', head=None, pr='999')
        self.assertEqual(done.returncode, 1)
        self.assertIn('gh could not read PR #999:\nno pull requests found', done.stderr)

    def test_head_or_pr_without_check_prints_the_usage(self):
        for option, value in (('--head', [HEAD]), ('--pr', ['421']), ('--flake-ticket', []),
                              ('--closes', ['7']), ('--logs', [str(self.tmp)]),
                              ('--comment', [str(self.tmp / 'comment.md')])):
            with self.subTest(option=option):
                done = self.run_tool(option, *value)
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn('--head, --pr, --flake-ticket, --closes, --logs and --comment go '
                              'with --check', done.stderr)
                self.assertIn('Usage: plan/bin/pr-evidence', done.stderr)

    def test_other_run_links_and_still_open_items_are_not_read(self):
        """This PR's own body cites a failing run for its failing-shard box."""
        done = self.check_at(f'- A failing shard: {RUN}104 failed, as it should\n'
                             f'\n## Still open\n\n- CI load: {RUN}105 waits on D85\n')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('CI load', done.stdout)

    def test_a_misspelt_head_option_prints_the_usage(self):
        (self.tmp / 'body.md').write_text(evidence(KEYS))
        done = self.run_tool('--check', str(self.tmp / 'body.md'), '--hed', HEAD)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('Usage: plan/bin/pr-evidence', done.stderr)

    def test_a_run_gh_cannot_read_exits_with_its_message(self):
        done = self.check_at(f'- CI load: {RUN}106\n')
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'gh could not read {RUN}106:\nHTTP 404', done.stderr)


class Placeholders(unittest.TestCase):
    def test_399s_loop_output_is_found(self):
        self.assertEqual(TOOL.placeholders(DRAFT_399), ['line 8: LOOP-OUTPUT'])

    def test_each_placeholder_shape_from_the_drafts_is_found(self):
        # From the #399 drafts, and each word of SUFFIXES.
        tokens = ('PROBE-PENDING', 'PUSH-RESULT', 'CASES-OUTPUT', 'X-RESULTS',
                  'HANDOFF-RUNS', 'MUTANT-TABLE', 'HANDOFF-TODO', 'NOTES-TBD',
                  'LOAD-RUN-PENDING', 'CLAIMS-PLACEHOLDER')
        self.assertEqual({t.rsplit('-', 1)[1] for t in tokens}, set(TOOL.SUFFIXES))
        for token in tokens:
            with self.subTest(token=token):
                self.assertEqual(TOOL.placeholders(f'| R13 | none | ({token}). |'),
                                 [f'line 1: {token}'])

    def test_a_placeholder_in_any_punctuation_is_found(self):
        # The #408 review's probes, outside inline code.
        for text in ('LOOP-OUTPUT.', 'LOOP-OUTPUT,', 'LOOP-OUTPUT:', '{LOOP-OUTPUT}',
                     '_LOOP-OUTPUT_', '**LOOP-OUTPUT**', '<LOOP-OUTPUT>', '[LOOP-OUTPUT]',
                     '`a` LOOP-OUTPUT `b`', '`a LOOP-OUTPUT'):
            with self.subTest(text=text):
                self.assertEqual(TOOL.placeholders(text), ['line 1: LOOP-OUTPUT'])

    def test_code_names_and_inline_code_pass(self):
        # A name joined by _ that server/ or testing/ assigns is a code name:
        # the #408 review found VIEW_RACE_RESULTS (a permission in server/).
        # From merged bodies: #355's OUTPUT_CURL, #185's MAX_RUNS_PER_LANE,
        # #333's HEAD_SHA. Each is looked up in this checkout by git grep.
        body = ('OUTPUT_CURL and MAX_RUNS_PER_LANE, VIEW_RACE_RESULTS_PERMISSION, HEAD_SHA,\n'
                'The VIEW_RACE_RESULTS permission, see "VIEW_RACE_RESULTS".\n'
                'HAS_RESULT, RENDER_RACER_RESULTS, PURGE_RESULTS, ROUND_TABLE, DEFAULT_OUTPUT,\n'
                'TIMER_TEST_RESULT ok, `HANDOFF_RUNS` in code,\n'
                '`X-RESULT` in code, $LOOP_OUTPUT, ${HANDOFF-RUNS}, path/LOOP-OUTPUT,\n'
                'LOOP-OUTPUTS, TABLE, OUTPUT, LOOP-OUTPUT.txt, LOOP-OUTPUT/x, DRY-RUN,\n'
                '$X-OUTPUT, x.X-OUTPUT, a-X-OUTPUT, LOOP-OUTPUT-FILE, a_X_OUTPUT, x.X_OUTPUT\n')
        self.assertEqual(TOOL.placeholders(body), [])

    def test_406s_handoff_runs_is_found_in_the_real_tree(self):
        # #406's draft and #399's held HANDOFF_RUNS; no file under server/
        # or testing/ assigns it.
        body = 'The hand-off ran HANDOFF_RUNS at the head.\nVIEW_RACE_RESULTS stays.\n'
        self.assertEqual(TOOL.placeholders(body), ['line 1: HANDOFF_RUNS'])

    def test_each_joined_placeholder_from_the_drafts_is_found(self):
        # Tokens from #399's, #407's, retro-65's and #511's drafts, one or
        # more for each word of SUFFIXES.
        tokens = ('HANDOFF_RUNS', 'HANDOFF_RESULTS', 'CLAIMS_TABLE', 'HEAD_PENDING',
                  'LISTED_RESULT', 'LOAD_RUN_PENDING', 'LOAD_RUN_RESULT', 'MUTANT_TABLE',
                  'MUTATIONS_PENDING', 'MUTATION_RESULT', 'PROBE_PENDING', 'NOTES_TBD',
                  'X_OUTPUT', 'HANDOFF_TODO', 'HANDOFF_PLACEHOLDER',
                  'PHP_PROBE_PLACEHOLDER', 'CLAIMS_PLACEHOLDER')
        self.assertEqual({t.rsplit('_', 1)[1] for t in tokens}, set(TOOL.SUFFIXES))
        for token in tokens:
            for text in (f'| R13 | none | ({token}). |', f'**{token}**', f'{token}:'):
                with self.subTest(text=text):
                    self.assertEqual(TOOL.placeholders(text, defined=lambda t: set()),
                                     [f'line 1: {token}'])

    def test_a_joined_token_the_tree_names_passes_and_one_it_lacks_is_kept(self):
        asked = []

        def defined(tokens):
            asked.append(tokens)
            return {'HAS_RESULT'}

        body = 'HAS_RESULT and LOOP_OUTPUT, then LOOP-OUTPUT.\nMAX_RUNS_PER_LANE, $X_OUTPUT\n'
        self.assertEqual(TOOL.placeholders(body, defined=defined),
                         ['line 1: LOOP_OUTPUT', 'line 1: LOOP-OUTPUT'])
        self.assertEqual(asked, [{'HAS_RESULT', 'LOOP_OUTPUT'}])

    def test_defined_names_reads_the_checkout_without_a_hooks_git_dir(self):
        # Under a pre-push hook GIT_DIR names the main clone's git folder;
        # defined_names drops it and reads its own checkout.
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.dict(os.environ, {'GIT_DIR': str(Path(tmp) / 'nowhere')}):
            self.assertEqual(TOOL.defined_names({'VIEW_RACE_RESULTS', 'HANDOFF_RUNS'}),
                             {'VIEW_RACE_RESULTS'})

    def test_defined_names_keeps_the_environment_but_git_s_own(self):
        # git keeps PATH and HOME (its config) and loses only GIT_*.
        seen = []

        def run(argv, **kwargs):
            seen.append(kwargs['env'])
            return subprocess.CompletedProcess(argv, 1, '', '')

        with unittest.mock.patch.dict(os.environ, {'GIT_DIR': '/nowhere', 'HOME': '/home/x'}), \
                unittest.mock.patch.object(TOOL.subprocess, 'run', run):
            TOOL.defined_names({'HANDOFF_RUNS'})
        self.assertEqual(seen[0]['HOME'], '/home/x')
        self.assertNotIn('GIT_DIR', seen[0])

    def test_defined_names_with_no_match_is_empty(self):
        # git grep exits 1 when it finds none of the tokens.
        self.assertEqual(TOOL.defined_names({'HANDOFF_RUNS'}), set())

    def test_defined_names_runs_no_git_for_no_tokens(self):
        with unittest.mock.patch.object(TOOL.subprocess, 'run', side_effect=AssertionError):
            self.assertEqual(TOOL.defined_names(set()), set())

    def test_a_tree_git_cannot_read_exits_with_its_message(self):
        with tempfile.TemporaryDirectory() as tmp, unittest.mock.patch.object(TOOL, 'ROOT', tmp):
            with self.assertRaises(SystemExit) as stop:
                TOOL.defined_names({'HANDOFF_RUNS'})
        self.assertIn('pr-evidence: git grep could not read the tree', str(stop.exception))

    def test_the_shapes_it_leaves_out(self):
        # The #408 review's probes the rule does not take: a placeholder that
        # is no capitalised token joined by -.
        for text in ('<LOOP OUTPUT>', '<<PENDING>>', 'TBD', 'TODO: fill', 'XXX',
                     '(paste output here)', 'Loop-Output', 'loop-output'):
            with self.subTest(text=text):
                self.assertEqual(TOOL.placeholders(text), [])


class DefinedNames(unittest.TestCase):
    """defined_names against a small repository, since the rule is which
    files and which lines count."""

    FILES = {
        'plan/README.md': '| `bin/x` | HANDOFF_RUNS |\nHANDOFF_RUNS = 1\n',
        'plan/bin/tool': 'PLAN_ONLY_RESULT = 1\n',
        'server/vendor.js': 'var LOG_TABLE = [];\n',
        'server/notes.md': 'EXP_TABLE is a table\n',
        'server/a.py': (
            'TIMER_TEST_RESULT = re.compile("tt")\n'
            'class Purge:\n'
            '    PURGE_RESULTS = 90\n'
            '# COMMENT_RESULT = 1\n'
            '    SAME_RESULT == 1\n'
            'x = INLINE_RESULT = 2\n'
            'def f(): return DEF_OUTPUT\n'
        ),
        'testing/c.sh': 'export OUTPUT_CURL=/x\nreadonly HEAD_SHA=\nCI_OUTPUT=$(x)\n',
    }

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'repo'
        # Under a hook GIT_DIR names another repository.
        patched = unittest.mock.patch.dict(os.environ, {'GIT_DIR': str(Path(tmp.name) / 'hook.git')})
        patched.start()
        self.addCleanup(patched.stop)
        for name, text in self.FILES.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)
        env = dict(os.environ)
        del env['GIT_DIR']
        for argv in (['init', '-q'], ['add', '.']):
            subprocess.run(['git', '-C', str(self.root), *argv], check=True, env=env)

    def defined(self, *tokens):
        with unittest.mock.patch.object(TOOL, 'ROOT', str(self.root)):
            return TOOL.defined_names(set(tokens))

    def test_a_name_a_file_under_server_or_testing_assigns_is_defined(self):
        names = ('TIMER_TEST_RESULT', 'PURGE_RESULTS', 'OUTPUT_CURL', 'HEAD_SHA', 'CI_OUTPUT')
        self.assertEqual(self.defined(*names), set(names))

    def test_a_name_only_a_longer_name_is_assigned_as_is_not_defined(self):
        # TEST_RESULT ends TIMER_TEST_RESULT, PURGE_RESULT starts
        # PURGE_RESULTS, and OUTPUT_CUR starts OUTPUT_CURL.
        self.assertEqual(self.defined('TEST_RESULT', 'PURGE_RESULT', 'OUTPUT_CUR'), set())

    def test_a_name_only_plan_mentions_or_assigns_is_not_defined(self):
        # plan/README.md quotes HANDOFF_RUNS, as a row once did.
        self.assertEqual(self.defined('HANDOFF_RUNS', 'PLAN_ONLY_RESULT'), set())

    def test_a_mention_that_is_no_assignment_is_not_defined(self):
        # Prose, a comment, a comparison, a use, a name `x = NAME = 2`
        # assigns second, and a name JavaScript declares with `var`.
        names = ('EXP_TABLE', 'COMMENT_RESULT', 'SAME_RESULT', 'DEF_OUTPUT',
                 'INLINE_RESULT', 'LOG_TABLE')
        self.assertEqual(self.defined(*names), set())

    def test_a_placeholder_these_files_do_not_assign_is_refused_end_to_end(self):
        body = 'HANDOFF_RUNS, TEST_RESULT, TIMER_TEST_RESULT, PURGE_RESULTS, LOG_TABLE\n'
        with unittest.mock.patch.object(TOOL, 'ROOT', str(self.root)):
            found = TOOL.placeholders(body)
        self.assertEqual(found, ['line 1: HANDOFF_RUNS', 'line 1: TEST_RESULT',
                                 'line 1: LOG_TABLE'])


class CheckRefuses(IssueStandIn, unittest.TestCase):
    def test_399s_draft_is_refused_for_its_placeholder(self):
        done = self.check(evidence(KEYS) + '\n' + DRAFT_399.replace('## Evidence', '## Why'),
                          '--closes', '399')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:],
                         ['unfilled placeholder, line 17: LOOP-OUTPUT'])

    def test_406s_joined_placeholder_is_refused(self):
        body = evidence(KEYS) + '\n## Verification\n\nHANDOFF_RUNS\n'
        line = body.splitlines().index('HANDOFF_RUNS') + 1
        done = self.check(body)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:],
                         [f'unfilled placeholder, line {line}: HANDOFF_RUNS'])

    def test_the_draft_with_its_output_filled_in_passes(self):
        # Its "Closes #399." above its "## Still open" passes: the lead
        # dropped that check (AGENT-BRIEF puts undecided divergences there).
        filled = DRAFT_399.replace('LOOP-OUTPUT', '25 of 25 ok').replace('## Evidence', '## Why')
        done = self.check(evidence(KEYS) + '\n' + filled, '--closes', '399')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_body_with_crlf_line_ends_is_refused_for_its_placeholder(self):
        # The #408 review's crlf.md, as bytes.
        (self.tmp / 'body.md').write_bytes(
            (evidence(KEYS) + 'x\n- Manual check\nLOOP-OUTPUT\nCloses #61.\n').replace('\n', '\r\n').encode())
        done = self.run_tool('--check', str(self.tmp / 'body.md'))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:],
                         ['unfilled placeholder, line 11: LOOP-OUTPUT'])


class LeadChoice(IssueStandIn, unittest.TestCase):
    # A line that rests a choice on the lead's message: #272's docstring
    # (AGENT-BRIEF quotes it), PR 716's draft, and PR 711's merged line,
    # which cites D148 as PR 716's first line does (#556 module 15 retro).
    REFUSED = (
        "- The banner title wraps on a phone (the lead's choice B).",
        "- The loop body moves to `_standings_line()` (D148; the lead chose this split, option A).",
        "- It takes `groups` and `subgroups` apart, since the lead preferred the two maps.",
        "- `import_derbynet()` calls three helpers (D148; the lead approved the split and the names):",
    )

    def test_272s_716s_and_711s_wordings_are_refused(self):
        for line in self.REFUSED:
            with self.subTest(line=line):
                done = self.check(evidence(KEYS) + '\n' + line + '\n')
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertEqual(done.stdout.splitlines()[1:], [
                    f"rests a choice on the lead's message, line 10: {line}: cite the decision "
                    "it rests on and the ticket instead (`D10`, `#272`), since a reviewer sees "
                    "no message from the lead (plan/AGENT-BRIEF.md)"])

    def test_a_bare_option_letter_is_refused(self):
        for line in ('Option B wraps the title.', 'We took choice C.', "The lead picked it."):
            with self.subTest(line=line):
                self.assertEqual(TOOL.lead_choices(line + '\n'), [f'line 1: {line}'])

    def test_each_word_for_the_lead_s_choice_is_refused(self):
        for words in ("the lead chose", "the lead's chosen", "the lead's choice", "the lead picked",
                      "the lead's pick", "the lead preferred", "the lead prefers",
                      "the lead's preference", "the lead approved", "the lead's approval",
                      "the lead’s choice"):
            with self.subTest(words=words):
                self.assertEqual(TOOL.lead_choices(f'It is as {words} it.\n'),
                                 [f'line 1: It is as {words} it.'])

    def test_a_ruling_a_decision_and_the_present_tense_are_refused(self):
        # From merged bodies, PRs 280 (two), 428, 353 and 313; 428's and 313's cut down.
        for line in ("That is the lead's ruling on #273.",
                     "The lead ruled each of these under D10/ADR-10 on #273.",
                     "They ran on CI's arm runner (no arm64 binfmt handler, lead's decision).",
                     "- **Calls approved by the lead (D101 doesn't spell these out):**",
                     "Per the lead, it is read as the pages of #41 to #50.",
                     "(D148; the lead decided this split)", "(D148; lead chose it)",
                     "It is as the lead chooses.", "It is as the lead picks.",
                     "It is as the lead approves.", "It was chosen by the lead.",
                     "It was picked by the lead.", "It was preferred by the lead.",
                     "It was decided by the lead.", "It was ruled by the lead."):
            with self.subTest(line=line):
                self.assertEqual(TOOL.lead_choices(line + '\n'), [f'line 1: {line}'])

    def test_a_line_indented_under_a_list_item_is_read(self):
        # `gh api markdown` draws each line of the first four bodies inside
        # the item, and the indented line after a paragraph and a blank as code.
        for body, n in (("- Outer item:\n    - the lead chose option A for the split.\n", 2),
                        ("- Outer item.\n\n    the lead chose this split.\n", 3),
                        ("- Outer item.\n\n\n    the lead chose this split.\n", 4),
                        ("- Outer item\nlazy line\n\tthe lead chose this split.\n", 3)):
            with self.subTest(body=body):
                self.assertEqual([found.split(':')[0] for found in TOOL.lead_choices(body)],
                                 [f'line {n}'])
        for body in ("A paragraph.\n\n    the lead chose this split.\n",
                     "- An item.\n\nA paragraph.\n\n    the lead chose this split.\n"):
            with self.subTest(body=body):
                self.assertEqual(TOOL.lead_choices(body), [])

    def test_other_lines_that_name_the_lead_or_an_option_pass(self):
        """The first three are merged bodies' lines (PRs 701, 690, 708)."""
        body = ("The lead's wait loops were blocked by the hook.\n"
                "They are listed in the lead's report.\n"
                "Memory: `lead-blocking-wait` is folded into `lead-waits-in-turn`.\n"
                'PR 716\'s draft said "the lead preferred the two maps".\n'
                "It said “the lead chose this split” too.\n"
                "AGENT-BRIEF's example, `the lead's choice B`, is in a code span.\n"
                "The choice I see is D148, and option -n stays.\n"
                "A mislead decision could lead to a ruling.\n"
                "```\nthe lead chose option A\n```\n"
                "~~~\nthe lead chose option A\n~~~\n")
        self.assertEqual(TOOL.lead_choices(body), [])


class OptionLetter(IssueStandIn, unittest.TestCase):
    def test_782s_option_letter_is_told_to_say_what_was_chosen(self):
        line = "- [x] Owner decision. The owner chose option A on 2026-12-14, recorded as D167."
        done = self.check(evidence(KEYS) + '\n' + line + '\n')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:], [
            f"names an option by its letter alone, line 10: {line}: say what was chosen, in the "
            "decision's words, beside its number (`D10`); a letter means nothing outside the "
            "ticket, even beside the number (#782 retro)"])


class SelfChoice(IssueStandIn, unittest.TestCase):
    """A ticket PR's body that rests a choice on the author's own call: a
    behaviour the ticket does not state goes to the lead while the code is
    built (#805 retro)."""

    def test_805s_and_770s_lines_are_refused(self):
        """#805's first body kept a data-dir fallback under Tradeoffs as the
        author's own call; the second line is cut down from a merged body's."""
        for line in ("- A place it cannot reach is then read under the data dir: my call, "
                     "since the old machine's path is often gone.",
                     "My choice beyond the Scope: a shared image that Django's config dir has "
                     "stays."):
            with self.subTest(line=line):
                done = self.check(evidence(KEYS) + '\n' + line + '\n')
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertEqual(done.stdout.splitlines()[1:], [
                    f"rests a choice on the author's own call, line 10: {line}: a behaviour or "
                    "trade-off the ticket does not state goes to the lead while you build, "
                    "before the code rests on it (plan/AGENT-BRIEF.md, Rules for every agent); "
                    "cite the decision or ticket that settles it (`D10`, `#272`)"])

    def test_each_word_for_the_author_s_choice_is_refused(self):
        for words in ("my call", "My call", "my own call", "my choice", "my decision",
                      "my pick", "my judgement", "my judgment", "our call", "I chose",
                      "I decided", "I judged", "I picked", "I opted", "we chose", "We decided"):
            with self.subTest(words=words):
                self.assertEqual(TOOL.self_choices(f'It stays, {words} here.\n'),
                                 [f'line 1: It stays, {words} here.'])

    def test_other_lines_pass(self):
        body = ("The lead decides, and I choose nothing.\n"
                "It was my calling to port it.\n"
                'The first body said "my call" there.\n'
                'It said “I chose” in curly quotes.\n'
                "AGENT-BRIEF's example, `I chose`, is in a code span.\n"
                "I see the choice D148 makes.\n"
                "```\nmy call\n```\n")
        self.assertEqual(TOOL.self_choices(body), [])

    def test_a_blockquote_and_single_quotes_are_read_as_prose(self):
        for line in ('> I chose to read the data dir too.', "The body said 'my call' there."):
            with self.subTest(line=line):
                self.assertEqual(TOOL.self_choices(line + '\n'), [f'line 1: {line}'])

    def test_a_retro_body_is_not_read_for_it(self):
        (self.tmp / 'body.md').write_text('## Why\n\nA retro, my call.\n')
        done = subprocess.run([sys.executable, '-I', str(PR_EVIDENCE), '--check',
                               str(self.tmp / 'body.md')],
                              capture_output=True, text=True, env=self.env)
        self.assertEqual((done.returncode, done.stdout, done.stderr),
                         (0, "no issue given: no ticket's evidence lines were checked\n", ''))


class Headings(IssueStandIn, unittest.TestCase):
    """A PR body's `## ` headings are the six, in their order, with `## Still
    open` anywhere (plan/implement-all-tickets.md, the PR step); #805's
    round-2 body swapped them for the pr skill's (#805 retro)."""

    SIX = ('Why', 'What changed', 'Scope', 'Tradeoffs', 'Blast Radius', 'Verification')

    def test_805s_round_2_headings_are_refused(self):
        body = (evidence(KEYS) + '\n## Summary\n\nIt stops.\n\n## Evidence\n\nRuns.\n\n'
                '## Merge Danger\n\nNone.\n')
        done = self.check(body)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        rest = (': the headings are ## Why, ## What changed, ## Scope, ## Tradeoffs, ## Blast '
                'Radius and ## Verification, in that order, empty ones dropped, with ## Still '
                'open when the ticket stays open (plan/implement-all-tickets.md, PR step 1)')
        self.assertEqual(done.stdout.splitlines()[1:], [
            f'a heading the body may not use there, line {n}: ## {name}: not one of the six{rest}'
            for n, name in ((10, 'Summary'), (14, 'Evidence'), (18, 'Merge Danger'))])

    def test_the_six_in_order_with_still_open_anywhere_pass(self):
        for names in (self.SIX, self.SIX[::2], ('Still open', *self.SIX),
                      ('Why', 'Still open', 'Scope'), (*self.SIX, 'Still open'), ()):
            with self.subTest(names=names):
                body = ''.join(f'## {name}\n\nText.\n\n' for name in names)
                self.assertEqual(TOOL.misplaced_headings(body), [])
        body = ('## Why ##\n\n### Reproduction on the base\n\n```\n## Summary\n```\n\n'
                '<!-- ## Summary -->\n\n`## Summary` and # Summary\n\n#### Evidence\n')
        self.assertEqual(TOOL.misplaced_headings(body), [])
        # What GitHub draws as code or not at all, which only the strict reading leaves out.
        for body in ('~~~\n## Summary\n~~~\n', '<pre>\n## Summary\n</pre>\n',
                     'Text.\n\n```\n## Summary\n', 'Text.\n\n    ## Summary\n'):
            with self.subTest(body=body):
                self.assertEqual(TOOL.misplaced_headings(body), [])

    def test_one_out_of_order_or_twice_is_refused(self):
        self.assertEqual(TOOL.misplaced_headings('## Verification\n\n## Scope\n'),
                         ['line 3: ## Scope: after ## Verification'])
        self.assertEqual(TOOL.misplaced_headings('## Why\n## Still open\n## Why\n'),
                         ['line 3: ## Why: a second time'])
        self.assertEqual(TOOL.misplaced_headings('## Scope\n## Why\n## Tradeoffs\n'),
                         ['line 2: ## Why: after ## Scope'])
        self.assertEqual(TOOL.misplaced_headings('## Verification\n## Scope\n## Tradeoffs\n'),
                         ['line 2: ## Scope: after ## Verification',
                          'line 3: ## Tradeoffs: after ## Verification'])
        self.assertEqual(TOOL.misplaced_headings('> ## Summary\n'),
                         ['line 1: ## Summary: not one of the six'])

    def test_a_retro_body_is_read_for_them(self):
        (self.tmp / 'body.md').write_text('## Summary\n\nA retro.\n')
        done = subprocess.run([sys.executable, '-I', str(PR_EVIDENCE), '--check',
                               str(self.tmp / 'body.md')],
                              capture_output=True, text=True, env=self.env)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertTrue(done.stdout.splitlines()[1].startswith(
            'a heading the body may not use there, line 1: ## Summary: not one of the six'),
            done.stdout)


class LocalPaths(IssueStandIn, unittest.TestCase):
    """LINE_538 is #538's reproduction line, which cited a log in the drafts folder."""

    LINE_538 = ("- Reproduction, with a 0.5 s sleep between `making`'s create and its write. Before "
                "the change, all 3 cases fail (`~/.cache/derbynet-drafts/529/logs/repro-before.log`).")

    def test_538s_cited_log_is_refused(self):
        done = self.check(evidence(KEYS) + '\n' + self.LINE_538 + '\n')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:], [
            'a local file no reviewer can open, line 10: '
            '~/.cache/derbynet-drafts/529/logs/repro-before.log: paste what it holds in a '
            'fence (in a PR comment, which --comment checks, for long output), or link the '
            'PR comment that holds it'])

    def test_each_store_of_local_evidence_is_refused_in_prose(self):
        for path in ('/home/u/.cache/derbynet-drafts/retro-9/push1.log',
                     'server/var/load-runs/20261126-120000-1/pytest.log',
                     '/mnt/x/derbynet-wt-9/server/var/load-runs/a/junit.xml',
                     '/tmp/claude-1000/-mnt-x/abc/scratchpad/probe.py',
                     'retro-529/backtest.txt in ~/.cache/derbynet-drafts/9/bodies/b1.md',
                     '~/.cache/derbynet-drafts/9/RUN.LOG',
                     '~/.cache/derbynet-drafts/9/clip.mp4',
                     '~/.cache/derbynet-drafts/DESIGN/x.log'):
            with self.subTest(path=path):
                self.assertTrue(TOOL.local_paths(f'Run: see {path}.\n'), path)

    def test_a_fenced_paste_a_folder_and_other_paths_pass(self):
        body = ('```\nLog: /mnt/x/server/var/load-runs/a/pytest.log\n```\n'
                'Logs go under `~/.cache/derbynet-drafts/N/`, and `~/.cache/derbynet-drafts/**`.\n'
                '`assert PosixPath(\'.\') == PosixPath(\'/tmp/pytest-of-u/pytest-1/tmp3\')`\n'
                'The lock is `~/.cache/derbynet/load-run.lock`; see `server/tools/mutate.py`.\n'
                '    indented: ~/.cache/derbynet-drafts/9/x.log\n'
                'A release folder `~/.cache/derbynet-drafts/v1.2/` and `~/derbynet-draftsy/x.log`.\n')
        self.assertEqual(TOOL.local_paths(body), [])

    def test_rule_text_a_quote_and_a_comment_pass(self):
        """Review of PR #541: a glob or placeholder path is rule text, a
        blockquote quotes output, and a comment is not drawn."""
        body = ('Logs go under `~/.cache/derbynet-drafts/N/push.log`, '
                '`~/.cache/derbynet-drafts/*.log`, `~/.cache/derbynet-drafts/<N>/push.log`, '
                '`~/.cache/derbynet-drafts/.../push.log` and `/tmp/claude-1000/x/?.txt`.\n'
                '> FileNotFoundError: ~/.cache/derbynet-drafts/9/x.log\n'
                'Text <!-- ~/.cache/derbynet-drafts/9/x.log --> here.\n'
                'Text <!-- ~/.cache/derbynet-drafts/9/y.log\nstill the comment -->\n')
        self.assertEqual(TOOL.local_paths(body), [])
        self.assertEqual(TOOL.local_paths('See <!-- a --> ~/.cache/derbynet-drafts/9/N.log.\n'),
                         ['line 1: ~/.cache/derbynet-drafts/9/N.log'])


class OwnerMachine(IssueStandIn, unittest.TestCase):
    """PR 706's body kept its probes on the owner's machine, and PR 722's
    first body followed it with counts from probes no commit held (#702
    retro)."""

    LINE_706 = ("- The stacks, the probe, the plugin, and an upstream report drafted but not "
                "sent (contacting an outside project needs the owner's approval) are on the "
                "owner's machine, not in this repository.")
    LINE_722 = "- The probes and their logs are on the owner's machine, not in this repository."

    def test_706s_and_722s_lines_are_refused(self):
        done = self.check(evidence(KEYS) + '\n' + self.LINE_706 + '\n')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:], [
            "evidence on the owner's machine, which no reviewer can open, line 10: "
            f"{self.LINE_706}: commit the probe or script that gives each number "
            "(plan/AGENT-BRIEF.md, Evidence), or paste its output in a fence (in a PR "
            "comment, which --comment checks, for long output); a line that only names "
            "the phrase passes with it in double quotes or a code span"])
        # A line that only names the phrase, as a retro's does, is refused
        # too, and the refusal names the way past it.
        for line in (self.LINE_722, "It is on the owner\u2019s computer.",
                     "Kept on the Owner's disk.",
                     "No probe is kept on the owner's machine any more."):
            with self.subTest(line=line):
                self.assertEqual(TOOL.owner_machine(line + '\n'), [f'line 1: {line}'])

    def test_a_quote_a_comment_a_fence_and_other_owners_pass(self):
        body = ("> The probes are on the owner's machine.\n"
                "Text <!-- on the owner's machine --> here.\n"
                "```\non the owner's machine\n```\n"
                "The owner's approval is needed, and the machine is CI's.\n"
                'PR 706 kept its probes "on the owner\'s machine", which is now refused.\n'
                "PR 706 kept its probes `on the owner's machine`, which is now refused.\n"
                "Text <!-- probes kept\non the owner's machine --> here.\n"
                "`probe_webkit_hang.py` is committed.\n")
        self.assertEqual(TOOL.owner_machine(body), [])


# The lines of #444's body that named #434, which its merge left open (#434
# retro), with #434 as the stand-in's #61.
BODY_444 = ('## Why\n\n`test_kiosk_results_by_racer.py`\'s give-up test should pass every '
            'run, on CI and under load (#61).\n\n## What changed\n\nThe test only.\n')
UNLINKED = ('no "Closes #61" or "Part of #61" outside code: the merge leaves #61 open '
            'with no link to the PR (an HTML comment, <pre>, <code>, a ~~~ fence and an '
            'indented line count as code)')


class TicketLink(IssueStandIn, unittest.TestCase):
    """A body names #61 in a closing keyword or "Part of #61". The cases call
    `TOOL.links_ticket` in process (plan/AGENT-BRIEF.md); the command line,
    for the exit code and the message, runs only in
    `test_444s_body_naming_the_ticket_in_prose_is_refused` and
    `test_a_body_with_no_issue_needs_no_link`."""

    def test_444s_body_naming_the_ticket_in_prose_is_refused(self):
        done = self.check(evidence(KEYS) + BODY_444, link=False)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:], [UNLINKED])

    def test_each_link_outside_code_passes(self):
        for line in ('Closes #61.', 'Fixes: #61', 'resolves #61', 'Part of #61.',
                     'This is part of #61, as its Still open says.',
                     'Closes PorkChopExpress86/derbynet#61',
                     'Closes https://github.com/PorkChopExpress86/derbynet/issues/61'):
            with self.subTest(line=line):
                self.assertTrue(TOOL.links_ticket(BODY_444 + line + '\n', '61'))

    def test_a_link_in_code_another_number_or_repo_or_a_bare_mention_is_refused(self):
        for line in ('`Closes #61`', '```\nPart of #61\n```', 'Part of #610', 'Part of #6',
                     'Part of `#61`', 'Refs #61', 'Issue #61.', 'counterpart of #61',
                     'Closes jeffpiazza/derbynet#61', 'Closes #610', 'Fixes #59',
                     'Closes https://github.com/jeffpiazza/derbynet/issues/61'):
            with self.subTest(line=line):
                self.assertFalse(TOOL.links_ticket(BODY_444 + line + '\n', '61'))

    def test_a_link_github_draws_as_code_or_not_at_all_is_refused(self):
        """`gh api markdown` linked #61 in none of these (an HTML comment, a
        ~~~ fence, an indented block, a fence with no end, <pre> and <code>,
        a quoted fence); the PR body pastes the runs."""
        for lines in ('<!-- Part of #61 -->', 'a <!-- Part of #61 --> b',
                      '<!--\nPart of #61\n-->', '<!--\nxxPart of #61\nxx\n-->', '<!--\nCloses #61',
                      'a <!-- Part of #61\ny --> b', '<pre>\nxxCloses #61\n</pre>',
                      '~~~\nPart of #61\n~~~', '~~~~\nCloses #61\n~~~~', '~~~\nCloses #61',
                      '```\nPart of #61', '    Part of #61', '\tCloses #61',
                      '- item\n\n      Part of #61',
                      '~~~\nx\n~~~ y\nPart of #61\n~~~', '~~~\n```\nPart of #61\n```\n~~~',
                      '```\n~~~\nPart of #61\n~~~\n```',
                      '<pre>Part of #61</pre>', '<PRE>\nPart of #61\n</PRE>',
                      '<code>Part of #61</code>', 'x <pre>Part of #61', 'x <code>Part of #61',
                      '> ```\n> Part of #61\n> ```', '> quote\n>\n>     Part of #61'):
            with self.subTest(lines=lines):
                self.assertFalse(TOOL.links_ticket(BODY_444 + lines + '\n', '61'))

    def test_a_link_after_such_code_ends_passes(self):
        """`gh api markdown` linked #61 in each of these too."""
        for lines in ('<!-- note -->\nPart of #61', '<!-- note --> Part of #61',
                      '<!--\nnote\n--> Closes #61', '~~~\nx\n~~~\nPart of #61',
                      '~~~~\n~~~\nx\n~~~~\nPart of #61', '~~~\nx\n~~~~\nPart of #61',
                      '   Part of #61', '- Part of #61', '<!--\n```\n-->\nPart of #61',
                      '<!-- a --> Part of #61 <!-- b -->', 'a <!-- x\ny --> Part of #61',
                      '<pre>x</pre> Part of #61', '<code>x</code>\nPart of #61',
                      '<precious>Part of #61</precious>', '<script>Part of #61</script>',
                      '> Part of #61', '> ```\n> x\n> ```\n\nPart of #61'):
            with self.subTest(lines=lines):
                self.assertTrue(TOOL.links_ticket(BODY_444 + lines + '\n', '61'))

    def test_the_limit_left_is_a_false_refusal_never_a_missed_one(self):
        """`gh api markdown` linked #61 in each of these, and the strict
        reading refuses them: it leaves out a lazy continuation line, which
        it cannot tell from a code block without parsing the paragraph above,
        and a comment opened mid-line and never closed."""
        for lines in ('text\n    Part of #61', 'x <!-- Closes #61'):
            with self.subTest(lines=lines):
                self.assertFalse(TOOL.links_ticket(BODY_444 + lines + '\n', '61'))

    def test_a_close_foreign_closes_must_refuse_is_still_read_in_that_code(self):
        """The default view keeps what GitHub might act on: only a closed
        backtick fence and a code span are quoted."""
        for lines in ('<!-- Closes #59 -->', '~~~\nCloses #59\n~~~', '    Closes #59',
                      '```\nCloses #59', '> ```\n> Closes #59\n> ```'):
            with self.subTest(lines=lines):
                self.assertEqual(len(TOOL.foreign_closes(lines + '\n', {'61'})), 1)

    def test_still_open_alone_is_no_link(self):
        body = evidence(KEYS[1:]) + '\n## Still open\n\n- ' + KEYS[0] + '\n'
        self.assertFalse(TOOL.links_ticket(body, '61'))
        self.assertTrue(TOOL.links_ticket(body + 'Part of #61.\n', '61'))

    def test_a_body_with_no_issue_needs_no_link(self):
        (self.tmp / 'body.md').write_text('## Why\n\nA retro.\n')
        done = subprocess.run([sys.executable, '-I', str(PR_EVIDENCE), '--check',
                               str(self.tmp / 'body.md')],
                              capture_output=True, text=True, env=self.env)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, NO_ISSUE + '\n', ''))


# The lines of #667's body that left #665 open, so the lead closed it by
# hand (#665 retro), with #61 as the stand-in's #665.
BODY_667 = ("## Why\n\nThe replay operator's clip should run from 1 s before the gate opens. "
            "Part of #61: the owner's-webcam run is the lead's.\n\n## Still open\n\n"
            "- Nothing.\n\n<details><summary>Docstring claims</summary>\n\n"
            "| where | claim | assert that reads it |\n|---|---|---|\n"
            "| test_snapshot.py:192 `module` | two references | test_snapshot.py:286 |\n\n"
            "</details>\n\n\U0001f916 Generated with [Claude Code](https://claude.com/claude-code)\n")
EMPTY_PART_OF = ('"Part of #61" with nothing under ## Still open: the merge leaves #61 open '
                 'with nothing left on it; write "Closes #61", or list what stays open '
                 '(#665 retro)')


class PartOfOverNothing(IssueStandIn, unittest.TestCase):
    """A body that links #61 only by "Part of #61" lists what stays open
    under `## Still open`, or the merge leaves #61 open with nothing on it."""

    def test_667s_body_is_refused_and_passes_with_closes(self):
        done = self.check(evidence(KEYS) + BODY_667, link=False)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:], [EMPTY_PART_OF])
        done = self.check(evidence(KEYS) + BODY_667.replace('Part of #61', 'Closes #61'),
                          link=False)
        self.assertEqual((done.returncode, done.stdout.splitlines()[1:]), (0, []),
                         done.stdout + done.stderr)

    def test_each_still_open_that_says_nothing_is_refused(self):
        for lines in ('', '- Nothing.', 'Nothing.', '- None', '* nothing', 'None.\n\n- Nothing',
                      '<!-- the webcam run -->\n- Nothing.'):
            with self.subTest(lines=lines):
                body = f'Part of #61.\n\n## Still open\n\n{lines}\n\n## Verification\n\nx\n'
                self.assertTrue(TOOL.part_of(body, '61'))
                self.assertTrue(TOOL.still_open_lists_nothing(body))

    def test_a_listed_item_or_prose_passes(self):
        """#644's Still open is one line of prose."""
        for lines in ('## Still open\n\n- The owner\'s-webcam run.',
                      '## Still open\n\nThe other #556 modules, each its own PR.',
                      '## Still open\n\n- Nothing new: the box for the webcam run.'):
            with self.subTest(lines=lines):
                self.assertFalse(TOOL.still_open_lists_nothing(f'Part of #61.\n\n{lines}\n'))

    def test_748s_body_with_no_still_open_is_refused(self):
        """PR 748 said "Part of #744" with every box done and no Still open,
        so its merge left #744 open and the lead closed it by hand (#744
        retro). It passes with "Closes #61", or with a line under Still open."""
        body = evidence(KEYS) + ('## Why\nPart of #61: the replay page times a clip by when '
                                 'frames arrive.\n\n## What changed\n- A Django-only setting.\n')
        done = self.check(body, link=False)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:], [EMPTY_PART_OF])
        for passing in (body.replace('Part of #61', 'Closes #61'),
                        body + '\n## Still open\n\n- The owner\'s phone run.\n'):
            with self.subTest(passing=passing[-40:]):
                done = self.check(passing, link=False)
                self.assertEqual((done.returncode, done.stdout.splitlines()[1:]), (0, []),
                                 done.stdout + done.stderr)

    def test_a_retro_body_checked_with_no_issue_is_not_read_for_it(self):
        (self.tmp / 'body.md').write_text('## Why\n\nPart of #61, its retro.\n')
        done = subprocess.run([sys.executable, '-I', str(PR_EVIDENCE), '--check',
                               str(self.tmp / 'body.md')],
                              capture_output=True, text=True, env=self.env)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, NO_ISSUE + '\n', ''))


class HeldTicket(IssueStandIn, unittest.TestCase):
    """A body that closes #61 while #61's own body has a `## Still open`
    section is refused, as pr-merge refuses its merge (#48 retro)."""

    def held(self, still_open):
        (self.tmp / 'issue.md').write_text(ISSUE + f'\n## Still open\n\n{still_open}\n')

    def test_766s_sentence_is_refused_and_passes_with_part_of(self):
        self.held('- The owner\'s hosted run.')
        sentence = 'The lead ticks it and closes #61 after this merges.\n'
        done = self.check(evidence(KEYS) + sentence, link=False)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:],
                         ['closes #61, whose body has a "## Still open" section, line 9: '
                          'closes #61: pr-merge refuses the merge; write "Part of #61", and '
                          'put a quoted keyword in backticks (#48 retro)'])
        for passing in ('Part of #61. The lead ticks it after this merges.\n',
                        'Part of #61. The lead ticks it and `closes #61` after this merges.\n'):
            with self.subTest(passing=passing):
                done = self.check(evidence(KEYS) + passing + '\n## Still open\n\n- x\n',
                                  link=False)
                self.assertEqual((done.returncode, done.stdout.splitlines()[1:]), (0, []),
                                 done.stdout + done.stderr)

    def test_a_close_of_another_issue_or_repo_is_not_read_as_61s(self):
        """--closes lets #62 close, and o/r#61 is another repo's #61, which
        the foreign-close check alone refuses."""
        self.held('- The owner\'s hosted run.')
        part_of = 'Part of #61.\n\n## Still open\n\n- x\n'
        done = self.check(evidence(KEYS) + 'Closes #62.\n' + part_of, '--closes', '62',
                          link=False)
        self.assertEqual((done.returncode, done.stdout.splitlines()[1:]), (0, []),
                         done.stdout + done.stderr)
        done = self.check(evidence(KEYS) + 'Closes o/r#61.\n' + part_of, link=False)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual([line[:28] for line in done.stdout.splitlines()[1:]],
                         ['closes another issue, line 9'])

    def test_an_issue_still_open_with_no_line_holds_nothing(self):
        """pr-merge holds an issue only when its Still open has a line."""
        self.held('')
        done = self.check(evidence(KEYS))
        self.assertEqual((done.returncode, done.stdout.splitlines()[1:]), (0, []),
                         done.stdout + done.stderr)


class MissingBody(IssueStandIn, unittest.TestCase):
    def test_a_body_the_container_cannot_see_names_the_drafts_folder(self):
        """#670's implementer gave a body in the session scratchpad, which
        dev.sh does not mount, and got a FileNotFoundError traceback (#670
        retro)."""
        done = self.run_tool('--check', str(self.tmp / 'nowhere.md'))
        self.assertEqual((done.returncode, done.stdout), (1, ''))
        self.assertEqual(done.stderr,
                         f"pr-evidence: no body at {self.tmp / 'nowhere.md'}: the tool runs in"
                         " server/tools/dev.sh, which mounts the checkout and"
                         " ~/.cache/derbynet-drafts/ only; draft the body there\n")


class BodyLength(IssueStandIn, unittest.TestCase):
    """A ticket PR's body runs 40 lines at most (plan/implement-all-tickets.md,
    PR step 1); #556 module 10's draft ran to 42 after its own --check passed."""

    def body(self, lines):
        """evidence(KEYS)'s 8 lines and filler, to `lines` with check()'s 2."""
        return evidence(KEYS) + ''.join(f'Line {n}.\n' for n in range(lines - 10))

    def test_40_lines_pass_and_41_are_refused(self):
        """The summary line gives the count either way: #702's drafts found
        the limit by trial, one at 52 lines (#702 retro)."""
        done = self.check(self.body(40))
        self.assertEqual((done.returncode, done.stdout.splitlines()[1:]), (0, []),
                         done.stdout + done.stderr)
        self.assertTrue(done.stdout.splitlines()[0].endswith(', of 40 lines of 40'), done.stdout)
        done = self.check(self.body(41))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertTrue(done.stdout.splitlines()[0].endswith(', of 41 lines of 40'), done.stdout)
        self.assertEqual(done.stdout.splitlines()[1:],
                         ["the body runs 41 lines, over the 40 a ticket PR's body may run "
                          "(plan/implement-all-tickets.md, PR step 1): cut it; <details> blocks count "
                          "too, so long output goes in a PR comment, which --comment checks"])

    def test_the_attribution_line_and_the_blank_above_it_are_not_counted(self):
        """#670's body passed at 40 lines, and the footer every PR body
        carries, which the implementer never sees, made the posted body 42
        (#670 retro)."""
        footer = '\n\U0001f916 Generated with [Claude Code](https://claude.com/claude-code)\n'
        done = self.check(self.body(40) + '\nCloses #61.\n' + footer, link=False)
        self.assertEqual((done.returncode, done.stdout.splitlines()[1:]), (0, []),
                         done.stdout + done.stderr)
        done = self.check(self.body(41) + '\nCloses #61.\n' + footer, link=False)
        self.assertEqual(done.stdout.splitlines()[1:],
                         ["the body runs 41 lines, over the 40 a ticket PR's body may run "
                          "(plan/implement-all-tickets.md, PR step 1): cut it; <details> blocks count "
                          "too, so long output goes in a PR comment, which --comment checks"])

    def test_a_body_with_no_issue_has_no_limit(self):
        (self.tmp / 'body.md').write_text(self.body(60))
        done = subprocess.run([sys.executable, '-I', str(PR_EVIDENCE), '--check',
                               str(self.tmp / 'body.md')],
                              capture_output=True, text=True, env=self.env)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, NO_ISSUE + '\n', ''))


# The line of #421's body draft that pr-merge refused at merge time, since
# GitHub read it as closing #399 (#415 retro), and the line as it merged.
LINE_421 = ('- `test_pr_evidence.py::CheckRefuses` "Closes #399." and "## Still open": '
            'DRAFT_399 holds both lines, and the class\'s tests check that draft.')
MERGED_421 = LINE_421.replace('"Closes #399."', '"`Closes #399.`"').replace(
    '"## Still open"', '"`## Still open`"')
NO_ISSUE = "no issue given: no ticket's evidence lines were checked"
CLOSES_421 = ('closes another issue, line {n}: Closes #399: GitHub closes it on merge; '
              'put a quote in backticks, or write "Part of #N"')


class CommentDraft(IssueStandIn, unittest.TestCase):
    """`--comment COMMENT.md`: a PR comment drafted for output too long for
    the body. #764's acceptance output went in a comment no tool read, and
    `<details>` blocks count toward the body's limit (#764 retro)."""

    def setUp(self):
        super().setUp()
        (self.tmp / 'comments.json').write_text('[]')
        (self.tmp / 'commits.json').write_text(
            json.dumps([{'sha': PR_HEAD, 'parents': [{}]}]))
        gh = self.tmp / 'gh'
        gh.write_text(f'#!{sys.executable}\n'
                      'import json, sys\n'
                      'if sys.argv[1] == "api" and "/pulls/421/commits" in sys.argv[2]:\n'
                      f'    print(open({str(self.tmp / "commits.json")!r}).read())\n'
                      '    sys.exit(0)\n'
                      'if sys.argv[1:4] == ["pr", "view", "421"]:\n'
                      f'    comments = json.load(open({str(self.tmp / "comments.json")!r}))\n'
                      f'    print(json.dumps({{"headRefOid": {PR_HEAD!r},\n'
                      '                      "comments": [{"body": b} for b in comments]}))\n'
                      '    sys.exit(0)\n'
                      'assert sys.argv[1:4] == ["issue", "view", "61"], sys.argv\n'
                      f'print("https://github.com/o/r/issues/61")\n'
                      f'print(open({str(self.tmp / "issue.md")!r}).read(), end="")\n')

    def comment(self, text, *argv):
        """The tool's --check on a passing body, with `text` as the comment."""
        (self.tmp / 'comment.md').write_text(text)
        return self.check(evidence(KEYS), '--comment', str(self.tmp / 'comment.md'), *argv)

    def test_a_comment_s_lines_are_not_counted_toward_the_body_s_40(self):
        long = f'```\ncwd /x HEAD {PR_HEAD} 0 modified\n' + 'line\n' * 600 + '```\n'
        done = self.comment(long, '--head', PR_HEAD)
        self.assertEqual((done.returncode, done.stdout.splitlines()[1:]), (0, []),
                         done.stdout + done.stderr)

    def test_a_comment_over_github_s_65536_characters_is_refused(self):
        for size, said in ((65536, []), (65537, [
                'the comment runs 65537 characters, over the 65536 a GitHub comment holds: '
                'split it into several comment files, each checked with --comment and posted '
                '(#802 retro)'])):
            with self.subTest(size=size):
                # In lines, as a comment is: LOCAL_PATH and SENTENCES take time
                # that grows with the square of a text with no blank, which made
                # this test most of the file's time (#833 retro).
                text = ('a' * 63 + '\n') * 1024 + 'a' * (size - 65536)
                self.assertEqual(len(text), size)
                done = self.comment(text, '--head', PR_HEAD)
                self.assertEqual((done.returncode, done.stdout.splitlines()[1:]),
                                 (1 if said else 0, said), done.stdout + done.stderr)

    def test_each_check_the_body_gets_refuses_its_shape_in_the_comment(self):
        logs = self.tmp / 'drafts'
        logs.mkdir()
        (logs / 'run.log').write_text(log_at(PR_HEAD, '5 passed in 1.00s'))
        lines = {
            'LOOP-OUTPUT': 'unfilled placeholder, line 1: LOOP-OUTPUT',
            'Results: pending': 'a run not ended as a result, line 1: Results: pending',
            'See ~/.cache/derbynet-drafts/9/x.log.':
                'a local file no reviewer can open, line 1: ~/.cache/derbynet-drafts/9/x.log',
            "The probes are on the owner's machine.":
                "evidence on the owner's machine, which no reviewer can open, line 1: "
                "The probes are on the owner's machine.",
            f'cwd /x HEAD {OLDER} 0 modified':
                f"hand-off head not the PR's, line 1: cwd /x HEAD {OLDER} 0 modified: "
                f"the PR's head is {PR_HEAD}",
            'It gave `6 passed`.': 'a result no log at the head printed, line 1: `6 passed`: ',
        }
        for line, found in lines.items():
            with self.subTest(line=line):
                done = self.comment(line + '\n', '--head', PR_HEAD, '--logs', str(logs))
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                said = done.stdout.splitlines()[1:]
                self.assertEqual(len(said), 1, said)
                self.assertTrue(said[0].startswith(f'in the comment, {found}'), said)
        done = self.comment('It gave `5 passed`.\n', '--head', PR_HEAD, '--logs', str(logs))
        self.assertEqual((done.returncode, done.stdout.splitlines()[1:]), (0, []),
                         done.stdout + done.stderr)

    def test_with_pr_a_comment_not_posted_is_refused_and_a_posted_one_passes(self):
        text = f'Output at {PR_HEAD[:8]}.\n\n```\nexit 0\n```\n'
        done = self.comment(text, '--pr', '421')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        path = self.tmp / 'comment.md'
        self.assertEqual(done.stdout.splitlines()[1:], [
            f'no comment on PR #421 holds {path}: post it with `gh pr comment 421 '
            f'--repo PorkChopExpress86/derbynet --body-file {path}`'])
        (self.tmp / 'comments.json').write_text(json.dumps(
            ['Another comment.', text.replace('\n', '\r\n').strip()]))
        done = self.comment(text, '--pr', '421')
        self.assertEqual((done.returncode, done.stdout.splitlines()[1:]), (0, []),
                         done.stdout + done.stderr)
        (self.tmp / 'comments.json').write_text(json.dumps([text.replace('exit 0', 'exit 1')]))
        self.assertEqual(self.comment(text, '--pr', '421').returncode, 1)

    def test_a_posted_comment_with_a_progress_meter_s_lone_cr_passes(self):
        text = f'Output at {PR_HEAD[:8]}.\n\n```\n  0     0\r100 25.5M\nexit 0\n```\n'
        (self.tmp / 'comments.json').write_text(json.dumps([text.replace('\r', '').strip()]))
        done = self.comment(text, '--pr', '421')
        self.assertEqual((done.returncode, done.stdout.splitlines()[1:]), (0, []),
                         done.stdout + done.stderr)

    def test_a_comment_posted_with_crlf_or_lf_line_ends_passes(self):
        text = f'Output at {PR_HEAD[:8]}.\n\n```\nexit 0\n```\n'
        for draft in (text, text.replace('\n', '\r\n')):
            with self.subTest(draft=draft):
                (self.tmp / 'comments.json').write_text(json.dumps([text.strip()]))
                done = self.comment(draft, '--pr', '421')
                self.assertEqual((done.returncode, done.stdout.splitlines()[1:]), (0, []),
                                 done.stdout + done.stderr)

    def test_a_lone_cr_above_a_claims_block_keeps_the_block_s_lines(self):
        logs = self.tmp / 'drafts'
        logs.mkdir()
        (logs / 'run.log').write_text(log_at(PR_HEAD, '5 passed in 1.00s'))
        text = ('0\r1\r2\r3\r4\r<details><summary>Docstring claims</summary>\n'
                '| test_x | 3 passed in 1.00s |\n</details>\n')
        done = self.comment(text, '--head', PR_HEAD, '--logs', str(logs))
        self.assertEqual((done.returncode, done.stdout.splitlines()[1:]), (0, []),
                         done.stdout + done.stderr)

    def test_a_comment_the_container_cannot_see_names_the_drafts_folder(self):
        done = self.check(evidence(KEYS), '--comment', str(self.tmp / 'nowhere.md'))
        self.assertEqual((done.returncode, done.stdout), (1, ''))
        self.assertEqual(done.stderr,
                         f"pr-evidence: no comment at {self.tmp / 'nowhere.md'}: the tool runs"
                         " in server/tools/dev.sh, which mounts the checkout and"
                         " ~/.cache/derbynet-drafts/ only; draft the comment there\n")


class ClosingKeywords(IssueStandIn, unittest.TestCase):
    """A closing keyword for an issue other than the PR's own, outside code."""

    def body(self, *lines):
        """The #61 stand-in's evidence, `Closes #61.` and `lines`, and the
        number of the first of `lines`."""
        head = 'Closes #61.\n\n' + evidence(KEYS) + '\n'
        return head + ''.join(f'{line}\n' for line in lines), head.count('\n') + 1

    def test_421s_quoted_fixture_line_is_refused(self):
        body, n = self.body(LINE_421)
        done = self.check(body)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:], [CLOSES_421.format(n=n)])

    def test_421s_line_as_it_merged_passes(self):
        body, _n = self.body(MERGED_421)
        done = self.check(body)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:], [])

    def test_the_prs_own_issue_and_each_closes_option_pass(self):
        body, _n = self.body('Fixes #64 C5 (Q3), as #404 did.', 'Resolves: #65')
        done = self.check(body, '--closes', '64', '--closes', '65')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        done = self.check(body, '--closes', '64')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual([line.split(':')[0] for line in done.stdout.splitlines()[1:]],
                         [f'closes another issue, line {_n + 1}'])

    def test_each_form_github_reads_is_found(self):
        for words in ('close #59', 'closes #59', 'closed #59', 'fix #59', 'fixes #59',
                      'fixed #59', 'resolve #59', 'resolves #59', 'resolved #59',
                      'CLOSES #59', 'Closes: #59', 'Closes\t#59', 'Closes owner/repo#59',
                      'Closes https://github.com/PorkChopExpress86/derbynet/issues/59',
                      '(closes #59)', 'see "Fixes #59."', 'closes#59', 'closes-#59',
                      'closes #59a', 'closes #59-b', 'closes - #59', '-fixes #59'):
            with self.subTest(words=words):
                found = TOOL.foreign_closes(f'Text {words} here.\n', {'61'})
                self.assertEqual(len(found), 1, found)
                self.assertTrue(found[0].startswith('line 1: '), found)
                self.assertTrue(found[0].endswith('59'), found)

    def test_the_shapes_that_close_nothing_pass(self):
        for words in ('disclosed #59', 'prefixes #59', 'closes the #59 thread', 'closes #61',
                      'closes #61a', 'see #59', 'Closes `#59`', '`Closes #59`', 'Part of #59'):
            with self.subTest(words=words):
                self.assertEqual(TOOL.foreign_closes(f'Text {words} here.\n', {'61'}), [])

    def test_a_longer_number_is_another_issue(self):
        self.assertEqual(TOOL.foreign_closes('Closes #610.\nCloses #6.\n', {'61'}),
                         ['line 1: Closes #610', 'line 2: Closes #6'])

    def test_a_closed_fence_is_quoted_and_an_open_one_is_read(self):
        closed = 'Before.\n```\nCloses #59\n```\nAfter.\n'
        self.assertEqual(TOOL.foreign_closes(closed, {'61'}), [])
        indented = '- a log:\n\n  ```\n  Fixes #59\n  ```\n'
        self.assertEqual(TOOL.foreign_closes(indented, {'61'}), [])
        unclosed = 'Closes #58.\n```\nFixes #59\nCloses #57\n'
        self.assertEqual(TOOL.foreign_closes(unclosed, {'61'}),
                         ['line 1: Closes #58', 'line 3: Fixes #59', 'line 4: Closes #57'])
        reopened = '```\nCloses #59\n```\nFixes #58\n```\nCloses #57\n'
        self.assertEqual(TOOL.foreign_closes(reopened, {'61'}),
                         ['line 4: Fixes #58', 'line 6: Closes #57'])

    def test_the_gh_prefix_is_read_as_an_issue_reference(self):
        """GitHub's autolinked references include GH-N; whether its closing
        keywords honour that form is unverified, so it fails closed."""
        for words in ('Closes GH-59', 'closes gh-59', 'Fixes: GH-59', 'resolved GH-59'):
            with self.subTest(words=words):
                self.assertEqual(TOOL.foreign_closes(f'Text {words}.\n', {'61'}),
                                 [f'line 1: {words}'])
        self.assertEqual(TOOL.foreign_closes('Closes GH-61.\n', {'61'}), [])
        self.assertEqual(TOOL.foreign_closes('Closes `GH-59`, see GH-59.\n', {'61'}), [])

    def test_a_fence_opener_has_no_backtick_in_its_info_string(self):
        """CommonMark: "```code``` here" is inline code, not a fence, so the
        prose after it is read."""
        for line in ('```code``` here', '```Closes #58``` here', '````code``` here'):
            with self.subTest(line=line):
                self.assertEqual(TOOL.foreign_closes(f'{line}\nFixes #59\n```\nAfter.\n', {'61'}),
                                 ['line 2: Fixes #59'])
        self.assertEqual(TOOL.foreign_closes('```Closes #58``` here\n', {'61'}), [])
        self.assertEqual(TOOL.foreign_closes('```python\nFixes #59\n```\n', {'61'}), [])

    def test_only_a_bare_fence_at_least_as_long_closes_one(self):
        inside = '```\n```code``` x\nCloses #59\n```\nAfter.\n'
        self.assertEqual(TOOL.foreign_closes(inside, {'61'}), [])
        longer = '````\n```\nCloses #59\n````\nFixes #58\n'
        self.assertEqual(TOOL.foreign_closes(longer, {'61'}), ['line 5: Fixes #58'])
        titled = '```\n```python\nCloses #59\n```\nAfter.\n'
        self.assertEqual(TOOL.foreign_closes(titled, {'61'}), [])
        trailing = '```\nCloses #59\n``` \nFixes #58\n'
        self.assertEqual(TOOL.foreign_closes(trailing, {'61'}), ['line 4: Fixes #58'])

    def test_a_code_span_ends_at_the_backticks_that_opened_it(self):
        for words in ('``Closes #59``', '``Closes `x` #59``', 'Closes `x` #59',
                      'Clo`x`ses #59', '```Closes #59```', '`` Closes #59 ``'):
            with self.subTest(words=words):
                self.assertEqual(TOOL.foreign_closes(f'Text {words} here.\n', {'61'}), [])
        self.assertEqual(TOOL.foreign_closes('`x` Closes #59 `y`\n', {'61'}),
                         ['line 1: Closes #59'])
        self.assertEqual(TOOL.foreign_closes('``x` Closes #59\n', {'61'}),
                         ['line 1: Closes #59'])

    def test_backtick_runs_of_different_lengths_are_no_span(self):
        for words in ('` Closes #59 ``', '`` Closes #59 `', '```` Closes #59 ``'):
            with self.subTest(words=words):
                self.assertEqual(TOOL.foreign_closes(f'{words}\n', {'61'}),
                                 ['line 1: Closes #59'])

    def test_a_reference_into_another_repo_is_refused_whatever_its_number(self):
        for words in ('Closes other/repo#61', 'Closes jeffpiazza/derbynet#61',
                      'Fixes https://github.com/jeffpiazza/derbynet/issues/61'):
            with self.subTest(words=words):
                self.assertEqual(TOOL.foreign_closes(f'{words}\n', {'61'}),
                                 [f'line 1: {words}'])
        for words in ('Closes PorkChopExpress86/derbynet#61', 'closes porkchopexpress86/DerbyNet#61',
                      'Fixes https://github.com/PorkChopExpress86/derbynet/issues/61'):
            with self.subTest(words=words):
                self.assertEqual(TOOL.foreign_closes(f'{words}\n', {'61'}), [])
        self.assertEqual(TOOL.foreign_closes('Closes PorkChopExpress86/derbynet#59\n', {'61'}),
                         ['line 1: Closes PorkChopExpress86/derbynet#59'])

    def test_closes_takes_a_positive_issue_number(self):
        body = evidence(KEYS) + '\nFixes #64.\n'
        for given in ('64', '#64'):
            with self.subTest(given=given):
                done = self.check(body, '--closes', given)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for given in ('abc', '0', '064', '6 4', '', '##64', '-1', '64a', '#'):
            with self.subTest(given=given):
                done = self.check(body, '--closes', given)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertEqual(done.stdout, '')
                self.assertIn(f'argument --closes: takes an issue number such as 64 or #64, not {given!r}',
                              done.stderr)

    def test_a_prs_number_is_refused_too(self):
        """The limit left: #377's "The fake gh's closed #325" names a PR,
        which GitHub does not close."""
        line = "- The fake gh's closed #325 makes the claim, and the run gives 0 findings."
        self.assertEqual(TOOL.foreign_closes(line, {'346'}), ['line 1: closed #325'])

    def test_a_body_with_no_issue_refuses_any_close(self):
        (self.tmp / 'body.md').write_text('## Why\n\nA retro.\n\n' + LINE_421 + '\n')
        done = subprocess.run([sys.executable, '-I', str(PR_EVIDENCE), '--check',
                               str(self.tmp / 'body.md')],
                              capture_output=True, text=True, env=self.env)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines(), [NO_ISSUE, CLOSES_421.format(n=5)])
        (self.tmp / 'body.md').write_text('## Why\n\nA retro.\n\n' + MERGED_421 + '\n')
        done = subprocess.run([sys.executable, '-I', str(PR_EVIDENCE), '--check',
                               str(self.tmp / 'body.md'), '--closes', '61'],
                              capture_output=True, text=True, env=self.env)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, NO_ISSUE + '\n', ''))

    def test_no_issue_and_no_check_or_closes_without_check_prints_the_usage(self):
        for argv in ([], ['61', '--closes', '64']):
            with self.subTest(argv=argv):
                done = subprocess.run([sys.executable, '-I', str(PR_EVIDENCE), *argv],
                                      capture_output=True, text=True, env=self.env)
                self.assertEqual(done.returncode, 1)
                self.assertIn('Usage: plan/bin/pr-evidence', done.stderr)


CURRENT = '19fea1fb0000000000000000000000000000beef'
OLDER = '0badc0de0000000000000000000000000000f00d'

# Each shape of hand-off header the fork's bodies paste, one line per shape,
# from the merged PR bodies (the PR number in each comment) and the saved logs
# under ~/.cache/derbynet-drafts. `{sha}` takes the head the header names.
HEADER_SHAPES = {
    'cwd HEAD': 'cwd /home/specter/dev/projects/derbynet-wt-366/server HEAD {sha}',  # #393
    'cwd: HEAD: changed': 'cwd: /home/specter/dev/projects/derbynet-wt-414/server HEAD: {sha} changed: 0',  # #428
    '# HEAD': '# HEAD {sha}',  # #386
    '# cwd HEAD load': '# cwd .../server HEAD {sha} load 20.93',  # #433
    'HEAD:': 'HEAD: {sha}',  # #365
    'HEAD status': 'HEAD {sha} status: 0 changes',  # #416
    'head (tools/detach.sh)': 'head {sha}',  # server/tools/detach.sh's line
    'cwd head;': 'cwd /home/specter/dev/projects/derbynet-wt-65/server head {sha}; deviations.json broken',  # #404
    'worktree head;': 'worktree /home/specter/dev/projects/derbynet-431-oracle head {sha}; uncommitted: no',  # #462
    'cwd run head': 'cwd /home/specter/.cache/derbynet-drafts/442 run 44643454086 head {sha} (PR files at 79ae178a)',  # #467
    'cwd= HEAD=': 'cwd=/home/specter/dev/projects/derbynet-wt-retro-307/server HEAD={sha}',  # a saved log
    'cwd: wt HEAD:': 'cwd: ~/dev/projects/derbynet  wt HEAD: {sha}',  # #333
    'cwd tree head': 'cwd /home/specter/dev/projects/derbynet-wt-371 tree /tmp/wt head {sha}',  # a saved log
    'cwd: WT: HEAD:': 'cwd: /x/derbynet-wt-59 WT: /x/derbynet-wt-59 HEAD: {sha} changed: 0',  # a saved log
    '$ HEAD': '$ HEAD {sha}',
    '> HEAD': '> HEAD {sha}',
    'indented head': '    head {sha}',
}


def fenced(header, caption='Hand-off, committed head:'):
    return f'{caption}\n\n```\n{header}\n== uv run pytest\n3 passed\n```\n'


AFFECTED_TESTS = PR_EVIDENCE.parent / 'affected-tests'
DOCSTRING_CLAIMS = PR_EVIDENCE.parents[2] / 'server' / 'tools' / 'docstring_claims.py'
# A test file a branch adds, with one claim: the 4 of its docstring.
LANES_TEST = textwrap.dedent('''\
    """The lanes of a track."""


    def test_four_lanes():
        """A track has 4 lanes."""
        assert len(['a', 'b', 'c', 'd']) == 4
    ''')
LANES_ROW = '| test_lanes.py:5 `test_four_lanes` | 4 | L6 |'


class ClaimsCheck(unittest.TestCase):
    """`--check` runs docstring_claims.py --check --base origin/master on the
    body over the test files the diff changes (D151, #574), which #553's
    posted body failed. main() runs in process against a repo whose
    branch adds LANES_TEST, with this checkout's affected-tests and
    docstring_claims.py, the tools the check runs."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = self.tmp / 'repo'
        for tool, rel in ((AFFECTED_TESTS, 'plan/bin/affected-tests'),
                          (DOCSTRING_CLAIMS, 'server/tools/docstring_claims.py')):
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(tool, self.repo / rel)
        (self.repo / '.gitignore').write_text('__pycache__/\n')
        self.git('init', '-q', '-b', 'master')
        self.git('add', '.')
        self.git('commit', '-q', '-m', 'base')
        self.git('update-ref', 'refs/remotes/origin/master', 'HEAD')
        self.git('checkout', '-q', '-b', 'issue-1-lanes')
        self.lanes = self.repo / 'server' / 'racing' / 'tests' / 'test_lanes.py'
        self.lanes.parent.mkdir(parents=True)
        self.lanes.write_text(LANES_TEST)
        self.git('add', '.')
        self.git('commit', '-q', '-m', 'Lanes (#1)')
        self.head = self.git('rev-parse', 'HEAD')
        # Under a hook GIT_DIR names another repository.
        patched = unittest.mock.patch.dict(os.environ, {'GIT_DIR': str(self.tmp / 'hook.git')})
        patched.start()
        self.addCleanup(patched.stop)

    def git(self, *argv):
        # No GIT_DIR from a pre-push hook, and no global git config.
        env = {'PATH': os.environ['PATH'], 'HOME': str(self.tmp)}
        return subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=t', '-c',
                               'user.email=t@example.com', '-c', 'commit.gpgsign=false', *argv],
                              check=True, env=env, capture_output=True, text=True).stdout.strip()

    def check(self, rows, *argv):
        """main()'s exit code and output on a body whose <details> holds `rows`."""
        body = self.tmp / 'body.md'
        body.write_text('## Verification\n\n<details>\n\n' + ''.join(f'{r}\n' for r in rows)
                        + '\n</details>\n')
        out = io.StringIO()
        with unittest.mock.patch.object(TOOL, 'ROOT', str(self.repo)), \
                contextlib.redirect_stdout(out):
            code = TOOL.main(['--check', str(body), *argv])
        return code, out.getvalue()

    def test_a_body_missing_a_row_fails_and_one_with_every_row_passes(self):
        for argv in ([], ['--head', self.head]):
            with self.subTest(argv=argv):
                code, out = self.check([], *argv)
                self.assertEqual(code, 1, out)
                self.assertIn('the docstring claims check failed (D151)', out)
                self.assertIn('racing/tests/test_lanes.py:5: test_four_lanes: 4 is in no '
                              '<details> block', out)
                code, out = self.check([LANES_ROW], *argv)
                self.assertEqual(code, 0, out)
                self.assertNotIn('claims check failed', out)

    def test_a_checkout_at_another_commit_than_the_head_is_refused(self):
        """The check reads this checkout, so it must hold the head."""
        self.git('checkout', '-q', 'master')
        code, out = self.check([LANES_ROW], '--head', self.head[:8])
        self.assertEqual(code, 1, out)
        self.assertIn(f'not the head {self.head[:8]}: run the pr-evidence of a checkout of '
                      'the head', out)

    def test_a_body_that_names_only_an_older_commit_of_the_branch_is_refused_with_no_pr(self):
        """#831's body passed with --head, and --pr refused it once its
        comment was posted (#831 retro). The commits come from the checkout,
        and neither the base nor what a merge of master brings is one, with
        an origin/master older than the merge too."""
        base = self.git('rev-parse', 'origin/master')
        self.git('commit', '-q', '--allow-empty', '-m', 'More lanes (#1)')
        last = self.git('rev-parse', 'HEAD')
        self.git('checkout', '-q', 'master')
        self.git('commit', '-q', '--allow-empty', '-m', 'Other (#9)')
        merged = self.git('rev-parse', 'HEAD')
        self.git('checkout', '-q', 'issue-1-lanes')
        self.git('merge', '-q', '--no-ff', '-m', 'Merge master', 'master')
        head = self.git('rev-parse', 'HEAD')
        for named, refused in ((self.head, True), (last, False), (head, False),
                               (base, False), (merged, False)):
            for master, argv in ((merged, []), (merged, ['--head', head]), (base, [])):
                self.git('update-ref', 'refs/remotes/origin/master', master)
                with self.subTest(named=named, master=master, argv=argv):
                    code, out = self.check([LANES_ROW, f'All at {named[:8]}.'], *argv)
                    self.assertEqual(code, 1 if refused else 0, out)
                    line = ('names commits of the PR only before its last that is no merge, '
                            f'{last[:8]} (the newest it names is {self.head[:8]}): describe '
                            f'the code at {last[:8]} and name it\n')
                    self.assertEqual(line in out, refused, out)

    def test_a_checkout_with_no_origin_master_exits_with_gits_message(self):
        self.git('update-ref', '-d', 'refs/remotes/origin/master')
        with self.assertRaises(SystemExit) as stop:
            self.check([LANES_ROW])
        self.assertIn(f'origin/master...HEAD failed in {self.repo}:\n', stop.exception.code)

    def test_an_edited_or_untracked_test_file_is_refused_at_a_head(self):
        """With no head the working tree is what the check reads, as
        docstring_claims.py reads it: the untracked file's claim counts."""
        self.lanes.write_text(LANES_TEST.replace('4 lanes', '5 lanes'))
        code, out = self.check([LANES_ROW], '--head', self.head)
        self.assertEqual(code, 1, out)
        self.assertIn('the claims check reads racing/tests/test_lanes.py, which differ from '
                      f'the head {self.head}', out)
        self.git('checkout', '--', '.')
        new = self.lanes.with_name('test_wide.py')
        new.write_text(LANES_TEST.replace('test_four_lanes', 'test_wide_lanes'))
        code, out = self.check([LANES_ROW], '--head', self.head)
        self.assertEqual(code, 1, out)
        self.assertIn('the claims check reads racing/tests/test_wide.py, which differ', out)
        code, out = self.check([LANES_ROW])
        self.assertEqual(code, 1, out)
        self.assertIn('racing/tests/test_wide.py:5: test_wide_lanes: 4 is in no', out)

    def test_an_edit_the_check_does_not_read_passes_at_the_head(self):
        """Such as a tool copied in to run against an older head, as the
        PR's runs on #553's body did."""
        (self.repo / 'notes.md').write_text('A note.\n')
        (self.repo / 'plan' / 'bin' / 'affected-tests').write_text(
            AFFECTED_TESTS.read_text() + '\n')
        code, out = self.check([LANES_ROW], '--head', self.head)
        self.assertEqual(code, 0, out)

    def test_the_stand_in_s_failure_fails_the_check_with_its_output(self):
        stand_in = self.tmp / 'claims'
        stand_in.write_text('#!/bin/sh\necho "body $1 head $2"\nexit 1\n')
        stand_in.chmod(0o755)
        with unittest.mock.patch.dict(os.environ, {'CLAIMS_CHECK': str(stand_in)}):
            code, out = self.check([LANES_ROW], '--head', self.head)
        self.assertEqual(code, 1, out)
        self.assertIn(f'body {self.tmp / "body.md"} head {self.head}\n', out)


class HandOffHeads(IssueStandIn, unittest.TestCase):
    """A hand-off header names a head the PR's is a prefix of (or that an
    abbreviated `--head` is a prefix of) and says of no edits on top, or
    carries `[before run]`, or names the commit before a merge at the head
    (#427). The
    cases call `TOOL.stale_headers` in process (plan/AGENT-BRIEF.md); the
    command line runs in `test_the_command_line_refuses_and_names_the_line`."""

    def stale(self, body, head=CURRENT, chain=lambda head: []):
        return TOOL.stale_headers(body, head, chain)

    def test_a_header_at_the_head_passes_in_each_shape(self):
        for name, shape in HEADER_SHAPES.items():
            with self.subTest(name):
                self.assertEqual(self.stale(fenced(shape.format(sha=CURRENT))), [])

    def test_an_older_header_is_refused_in_each_shape_and_names_its_line(self):
        for name, shape in HEADER_SHAPES.items():
            with self.subTest(name):
                header = shape.format(sha=OLDER)
                found = self.stale(fenced(header))
                self.assertEqual(len(found), 1, found)
                self.assertTrue(
                    found[0].startswith(f"line 4: {header.strip()}: the PR's head is {CURRENT}"), found)

    def test_a_header_sha_that_is_a_prefix_of_the_head_passes_from_7_digits(self):
        for n in (7, 8, 12, 39, 40):
            with self.subTest(n=n):
                self.assertEqual(self.stale(fenced(f'HEAD {CURRENT[:n]}')), [])
        self.assertEqual(self.stale(fenced(f'HEAD {CURRENT[:12].upper()}')), [])
        self.assertEqual(self.stale(fenced(f'HEAD {CURRENT}'), head=CURRENT.upper()), [])

    def test_an_abbreviated_head_passes_a_longer_header_for_the_same_commit(self):
        for n in (8, 12, 40):
            with self.subTest(n=n):
                self.assertEqual(self.stale(fenced(f'HEAD {CURRENT[:n]}'), head=CURRENT[:8]), [])
        self.assertEqual(self.stale(fenced(f'HEAD {CURRENT}'), head=CURRENT[:8].upper()), [])
        for sha in (OLDER, CURRENT[:7] + 'f' + CURRENT[8:]):
            with self.subTest(sha=sha):
                self.assertEqual(len(self.stale(fenced(f'HEAD {sha}'), head=CURRENT[:8])), 1)

    def test_a_sha_that_is_no_prefix_of_the_head_is_refused_at_each_end(self):
        """Near misses: the last digit of a 40-digit sha, the 7th of a 7-digit
        one, a longer sha that leaves the head's digits at its 13th."""
        wrong_last = CURRENT[:39] + ('0' if CURRENT[39] != '0' else '1')
        wrong_seventh = CURRENT[:6] + ('0' if CURRENT[6] != '0' else '1')
        for sha in (wrong_last, wrong_seventh, CURRENT[:12] + 'ff'):
            with self.subTest(sha=sha):
                self.assertEqual(len(self.stale(fenced(f'HEAD {sha}'))), 1)

    def test_fewer_than_7_or_more_than_40_digits_is_no_header(self):
        self.assertEqual(self.stale(fenced('HEAD 0bad0c')), [])
        self.assertEqual(len(self.stale(fenced('HEAD 0bad0c0'))), 1)
        self.assertEqual(len(self.stale(fenced('HEAD ' + OLDER))), 1)
        self.assertEqual(self.stale(fenced('HEAD ' + OLDER + '0')), [])

    def test_a_line_that_only_names_a_head_is_no_header(self):
        """Prose, a round's history, git's own words and the load lock's line
        for another run's head are not the pasted run's header."""
        for line in (
                f"Round 1's head {OLDER}, before the review.",
                f'- Red, head {OLDER}: 20 of 20 failed.',
                f'The mutants ran at HEAD {OLDER} in a detached worktree.',
                f'HEAD is now at {OLDER} The settle stops a page',
                f'HEAD detached at {OLDER}',
                f'commit {OLDER}',
                f'abcdef0 (HEAD -> master) {OLDER}',
                'load run: tools/pytest-under-load.sh holds /home/x/load-run.lock (pid 7, since '
                f'2026-11-18 23:44:44; cwd /x/server; head {OLDER}; args -m browser)',
                f'pid 7, since 2026-11-18 23:44:44; cwd /x/server; head {OLDER}; args -m browser',
                f'Place 2 in line, behind: pid 7 cwd /x head {OLDER}',
                f'ahead {OLDER}',
                f'cwd /x/server and the ahead {OLDER}',
                f'headers {OLDER}',
                'head unknown',
        ):
            with self.subTest(line=line):
                self.assertEqual(self.stale(fenced(line)), [])
                self.assertEqual(self.stale(line + '\n'), [])

    def test_a_header_outside_a_fence_is_read_too(self):
        self.assertEqual(len(self.stale(f'Hand-off:\n\nHEAD {OLDER}\n')), 1)
        self.assertEqual(len(self.stale(f'cwd /x/server HEAD {OLDER}\n')), 1)

    def test_each_header_in_a_fence_is_checked(self):
        body = f'x\n\n```\ncwd /x HEAD {CURRENT}\n...\ncwd /y HEAD {OLDER}\n```\n'
        self.assertEqual([f.split(':')[0] for f in self.stale(body)], ['line 6'])

    def test_the_marker_on_the_header_line_passes_it(self):
        for header in (f'# HEAD {OLDER} [before run]', f'# HEAD {OLDER}  ([Before Run], master)',
                       f'cwd /x HEAD {OLDER} [BEFORE RUN]'):
            with self.subTest(header=header):
                self.assertEqual(self.stale(fenced(header)), [])

    def test_the_marker_on_the_caption_above_the_fence_passes_every_header_in_it(self):
        body = (f'<details><summary>[before run] the test on master</summary>\n\n```\n'
                f'cwd /x HEAD {OLDER}\n1 failed\ncwd /x HEAD {OLDER[:9]}\n```\n</details>\n')
        self.assertEqual(self.stale(body), [])
        self.assertEqual(self.stale(fenced(f'HEAD {OLDER}', caption='**Reproduction** [before run]:')), [])
        self.assertEqual(self.stale(f'[before run] on master:\n\nHEAD {OLDER}\n'), [])

    def test_a_marker_that_is_not_the_header_line_or_the_line_above_its_fence_does_not_count(self):
        """Below the fence, inside it on another line, two captions up, in
        the caption of another fence, or the words alone without brackets."""
        for body in (
                fenced(f'HEAD {OLDER}') + '[before run]\n',
                f'x\n\n```\n[before run]\nHEAD {OLDER}\n```\n',
                f'[before run]\nHand-off:\n\n```\nHEAD {OLDER}\n```\n',
                fenced(f'HEAD {OLDER}', caption='A before run, a reproduction on master:'),
                fenced(f'HEAD {OLDER}', caption='before run'),
                fenced(f'HEAD {OLDER}', caption='(before run)'),
                f'[before run]\n\n```\nHEAD {CURRENT}\n```\n\nHand-off:\n\n```\nHEAD {OLDER}\n```\n',
        ):
            with self.subTest(body=body):
                self.assertEqual(len(self.stale(body)), 1)

    def test_a_marked_fence_leaves_the_next_fence_checked(self):
        body = (f'[before run]\n```\nHEAD {OLDER}\n```\n```\nHEAD {OLDER}\n```\n'
                f'[before run] again\n\n```\nHEAD {OLDER}\n```\n')
        self.assertEqual([f.split(':')[0] for f in self.stale(body)], ['line 6'])

    def test_a_fence_ends_at_a_bare_line_of_as_many_backticks_and_a_header_after_it_is_read(self):
        """The caption of the first fence reaches a header after a shorter
        fence line and after one with an info string, both inside it; the
        header after its close is outside and has no caption of its own."""
        body = (f'[before run]\n````\n```\nHEAD {OLDER}\n````text\nHEAD {OLDER}\n```\n'
                f'HEAD {OLDER}\n````\nHEAD {OLDER}\n')
        self.assertEqual([f.split(':')[0] for f in self.stale(body)], ['line 10'])

    def test_a_tilde_fence_takes_its_caption_as_a_backtick_fence_does(self):
        self.assertEqual(self.stale(f'[before run] on master:\n\n~~~\nHEAD {OLDER}\n~~~\n'), [])
        self.assertEqual(self.stale(f'[before run]\n~~~text\n```\nHEAD {OLDER}\n~~~\n'), [])
        body = f'[before run]\n~~~\nHEAD {OLDER}\n~~~\n~~~\nHEAD {OLDER}\n~~~\n'
        self.assertEqual([f.split(':')[0] for f in self.stale(body)], ['line 6'])

    def test_a_marked_header_line_captions_no_header_below_it(self):
        for body in (f'HEAD {OLDER} [before run]\nHEAD {OLDER}\n',
                     f'HEAD {OLDER} [before run]\n\nHEAD {OLDER}\n',
                     f'HEAD {OLDER} [before run]\n```\nHEAD {OLDER}\n```\n'):
            with self.subTest(body=body):
                found = self.stale(body)
                self.assertEqual(len(found), 1, found)
                self.assertFalse(found[0].startswith('line 1:'), found)

    def test_a_header_with_edits_on_top_of_its_commit_is_refused_at_the_head_too(self):
        """The run read edits no commit holds, as the fork's merged bodies
        wrote it (the PR number in each comment), so no head can be right."""
        for tail in (
                '+ staged round-2 edits',  # #393
                '(+ staged: the two new cases)',  # #393
                'plus the uncommitted fix round',  # #327
                '+ working tree',  # #376
                '+ untracked testing/zz-probe-356.sh',  # #361
                'with uncommitted changes',  # #456
                '(probe testing/zz-probe-406.sh uncommitted; PHP unchanged)',  # #410
                '+ scratch edit:',  # #416
                '3 modified',  # the brief's header (#719)
                '12 modified',
        ):
            with self.subTest(tail=tail):
                header = f'cwd /x HEAD {CURRENT} {tail}'
                found = self.stale(fenced(header))
                self.assertEqual(len(found), 1, found)
                self.assertTrue(found[0].startswith(
                    f'line 4: {header}: the run read edits no commit holds'), found)
                self.assertEqual(self.stale(fenced(f'cwd /x HEAD {OLDER} {tail} [before run]')), [])

    def test_a_header_that_says_there_were_no_edits_passes(self):
        for tail in ('; uncommitted: 0 files', '; uncommitted: no', 'dirty=0 port 18399',
                     'changed: 0', 'status: 0 changes', 'load 19.41 18.95 16.63',
                     '(no uncommitted changes)', 'uncommitted: none', '0 uncommitted files',
                     'nothing staged', 'staged: none', '(committed, git status clean: 0 files)',
                     '0 modified'):
            with self.subTest(tail=tail):
                self.assertEqual(self.stale(fenced(f'cwd /x HEAD {CURRENT} {tail}')), [])

    def test_a_marker_inside_a_fence_does_not_caption_a_header_after_it(self):
        body = f'x\n\n```\n[before run]\n```\nHEAD {OLDER}\n'
        self.assertEqual([f.split(':')[0] for f in self.stale(body)], ['line 6'])

    def test_no_head_refuses_an_unmarked_header_and_passes_the_rest(self):
        found = self.stale(fenced(f'HEAD {CURRENT}'), head=None)
        self.assertEqual(found, [f'line 4: HEAD {CURRENT}: no --head or --pr to check it at'])
        self.assertEqual(self.stale(fenced(f'HEAD {CURRENT}'), head=''), found)
        self.assertEqual(self.stale(fenced(f'HEAD {OLDER} [before run]'), head=None), [])
        self.assertEqual(self.stale('No header here.\n', head=None), [])

    def test_a_header_naming_the_commit_before_a_merge_at_the_head_passes(self):
        asked = []

        def chain(head):
            asked.append(head)
            return ['aaaaaaa1' + '0' * 32, OLDER]

        self.assertEqual(self.stale(fenced(f'HEAD {OLDER}'), chain=chain), [])
        self.assertEqual(self.stale(fenced('HEAD aaaaaaa1'), chain=chain), [])
        self.assertEqual(asked, [CURRENT, CURRENT])
        other = self.stale(fenced(f'HEAD {OLDER[:6]}f{OLDER[7:]}'), chain=chain)
        self.assertEqual(len(other), 1, other)

    def test_the_merge_chain_is_read_only_for_a_header_not_at_the_head(self):
        def chain(head):
            raise AssertionError('git read for a body whose headers are at the head')

        self.assertEqual(self.stale(fenced(f'HEAD {CURRENT[:10]}'), chain=chain), [])
        self.assertEqual(self.stale(fenced(f'HEAD {OLDER} [before run]'), chain=chain), [])
        self.assertEqual(self.stale('No header.\n', chain=chain), [])

    def merged_repo(self):
        """A repository whose branch took two merges of master: the shas of
        `work`, the branch's commit, `master_one`, `merge_one` and `merge_two`."""
        repo = self.tmp / 'repo'
        repo.mkdir()

        def run(*args):
            # No GIT_DIR from a pre-push hook, and no global git config.
            env = {'PATH': os.environ['PATH'], 'HOME': str(self.tmp)}
            done = subprocess.run(
                ['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com',
                 '-c', 'commit.gpgsign=false', *args],
                capture_output=True, text=True, env=env)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout.strip()

        run('init', '-q', '-b', 'master')
        run('commit', '-q', '--allow-empty', '-m', 'base')
        run('checkout', '-q', '-b', 'branch')
        run('commit', '-q', '--allow-empty', '-m', 'branch work')
        work = run('rev-parse', 'HEAD')
        run('checkout', '-q', 'master')
        run('commit', '-q', '--allow-empty', '-m', 'master one')
        master_one = run('rev-parse', 'HEAD')
        run('commit', '-q', '--allow-empty', '-m', 'master two')
        master_two = run('rev-parse', 'HEAD')
        run('checkout', '-q', 'branch')
        run('merge', '-q', '--no-ff', '-m', 'merge one', master_one)
        merge_one = run('rev-parse', 'HEAD')
        run('merge', '-q', '--no-ff', '-m', 'merge two', master_two)
        merge_two = run('rev-parse', 'HEAD')
        return repo, {'work': work, 'master_one': master_one, 'merge_one': merge_one,
                      'merge_two': merge_two}

    def test_the_merge_chain_is_the_first_parents_down_to_the_first_non_merge(self):
        repo, sha = self.merged_repo()
        work, merge_one, merge_two = sha['work'], sha['merge_one'], sha['merge_two']
        root = str(repo)
        self.assertEqual(TOOL.merge_chain(merge_two, root), [merge_one, work])
        self.assertEqual(TOOL.merge_chain(merge_one, root), [work])
        self.assertEqual(TOOL.merge_chain(work, root), [])
        self.assertEqual(TOOL.merge_chain('0' * 40, root), [])

    def test_the_merge_chain_reads_the_checkout_without_a_hooks_git_dir(self):
        """Under a pre-push hook GIT_DIR names another repository, as
        `defined_names` is tested; the checkout's own commits are read."""
        head = subprocess.run(['git', '-C', str(PR_EVIDENCE.parent), 'rev-parse', 'HEAD'],
                              capture_output=True, text=True).stdout.strip()
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.dict(os.environ, {'GIT_DIR': str(Path(tmp) / 'nowhere')}):
            self.assertIsInstance(TOOL.merge_chain(head), list)
            seen = []

            def run(argv, **kwargs):
                seen.append(kwargs['env'])
                return subprocess.CompletedProcess(argv, 1, '', '')

            with unittest.mock.patch.dict(os.environ, {'HOME': '/home/x'}), \
                    unittest.mock.patch.object(TOOL.subprocess, 'run', run):
                TOOL.merge_chain(head)
        self.assertEqual(seen[0]['HOME'], '/home/x')
        self.assertNotIn('GIT_DIR', seen[0])

    def test_the_command_line_refuses_and_names_the_line(self):
        body = evidence(KEYS) + '\n' + fenced(f'cwd /x HEAD {OLDER}', caption='Hand-off:')
        line = body.splitlines().index(f'cwd /x HEAD {OLDER}') + 1
        done = self.check(body, '--head', CURRENT)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"hand-off head not the PR's, line {line}: cwd /x HEAD {OLDER}: the PR's head is "
                      f'{CURRENT}', done.stdout)
        for ok in (fenced(f'cwd /x HEAD {CURRENT}'),
                   fenced(f'cwd /x HEAD {OLDER[:9]}', '[before run]')):
            done = self.check(evidence(KEYS) + '\n' + ok, '--head', CURRENT)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        done = self.check(evidence(KEYS) + '\n' + fenced(f'cwd /x HEAD {CURRENT}'))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('no --head or --pr to check it at', done.stdout)
        done = self.check(evidence(KEYS))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        done = self.check(evidence(KEYS) + '\n' + fenced(f'cwd /x HEAD {CURRENT}'),
                          '--head', CURRENT[:8])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_the_command_line_reads_the_merge_chain_of_a_merge_head_from_the_checkout(self):
        """Without --pr, the commit before a merge at --head comes from the
        git of the checkout the tool sits in, here a copy of it in a repository
        whose head is a merge."""
        repo, sha = self.merged_repo()
        tool = repo / 'plan' / 'bin' / 'pr-evidence'
        tool.parent.mkdir(parents=True)
        shutil.copy(PR_EVIDENCE, tool)
        for named, refused in (('work', False), ('merge_one', False), ('master_one', True)):
            for short in (False, True):
                with self.subTest(named=named, short=short):
                    at = sha['merge_two'][:8] if short else sha['merge_two']
                    (self.tmp / 'body.md').write_text(fenced(f'cwd /x HEAD {sha[named][:10]}'))
                    done = subprocess.run(
                        [sys.executable, '-I', str(tool), '--check', str(self.tmp / 'body.md'),
                         '--head', at], capture_output=True, text=True, env=self.env)
                    self.assertEqual(done.returncode, 1 if refused else 0,
                                     done.stdout + done.stderr)

class RankingRows(unittest.TestCase):
    """A body names each module whose top-table rank or TSV row the diff
    changes (#556 module 13 retro): PR 707's draft said no row outside its
    files moved, as module 11's left a moved row out."""

    @staticmethod
    def top(modules):
        """plan/notes/deslop.md's top table of `modules`, ranked in that order."""
        return ('| # | Module | Lines |\n|---|---|---|\n'
                + ''.join(f'| {rank} | `{module}` | 1 |\n'
                          for rank, module in enumerate(modules, 1)))

    @staticmethod
    def tsv(rows):
        """deslop-ranking.tsv of `rows`, each `module` or (`module`, its lines)."""
        return 'module\tlines\n' + ''.join(
            f'{row}\t1\n' if isinstance(row, str) else f'{row[0]}\t{row[1]}\n' for row in rows)

    def test_pr_707s_draft_is_refused_for_each_row_it_left_out_and_its_merged_body_passes(self):
        # PR 707's top table at its base, c212441a, and at its code commit,
        # 7c8d9046: its four modules leave, 14 rows move up and 4 enter.
        stays = ['racing/models.py', 'ui/static/timer/js/mobile.js', 'transfer/importer.py',
                 'racing/services/workbook.py', 'racing/services/schedule.py', 'core/models.py',
                 'racing/services/heats.py', 'ui/dashboard/presenter.py', 'awards/models.py',
                 'racing/services/reschedule.py', 'racing/services/standings.py',
                 'roster/services/structure.py', 'ui/static/ui/camera.js',
                 'ui/static/ui/replay.js', 'ui/templates/ui/awards/list.html',
                 'ui/templates/ui/groups/editor.html']
        before = (stays[:2] + ['racing/services/playlist.py'] + stays[2:4]
                  + ['awards/presentation.py'] + stays[4:9] + ['ui/playlist/state.py', stays[9],
                                                               'racing/services/rounds.py']
                  + stays[10:])
        after = stays + ['roster/services/preferences.py', 'legacy_api/history_formatter.py',
                         'media/photos.py', 'transfer/legacy/tables.py']
        # Its TSV: the rows of the PR's five files change, and the rest do not.
        files = {'racing/services/playlist.py', 'awards/presentation.py', 'ui/playlist/state.py',
                 'racing/services/rounds.py', 'roster/services/groups.py'}
        rows = before + after[16:] + ['roster/services/groups.py']
        tsvs = (self.tsv(rows), self.tsv([(m, 2) if m in files else m for m in rows]))
        # The lines of PR 707's first draft that name modules, and the
        # merged body's sentence in place of the draft's.
        draft = textwrap.dedent("""\
            ```diff
            +roster/services/groups.py      aggregate_ids(event) -> set[int]
            -roster/services/groups.py      reorder_groups()  copy -> aggregate_ids(event)
            -racing/services/playlist.py    cuts_needed()     copy -> aggregate_ids(event)
            -racing/services/rounds.py      round_counts()    copy -> aggregate_ids(event)
            -awards/presentation.py         _aggregates()     copy -> pk__in=aggregate_ids(event)
            -ui/playlist/state.py           _aggregates()     one-caller wrapper of the copy
            ```

            - Only the five rows below move: the four modules leave the top 20, and `racing/services/schedule.py` and the rows after it move up. No row outside this PR's files moves.
            """)
        merged = draft.replace(
            "Only the five rows below move: the four modules leave the top 20, and `racing/services/schedule.py` and the rows after it move up. No row outside this PR's files moves.",
            "In the note's top 20, the four modules (3, 6, 12, 14) leave. 14 of the 16 rows that stay move up: `transfer/importer.py` 4→3, `workbook.py` 5→4, `schedule.py` 7→5, `core/models.py` 8→6, `heats.py` 9→7, `presenter.py` 10→8, `awards/models.py` 11→9, `reschedule.py` 13→10, `standings.py` 15→11, `structure.py` 16→12, `camera.js` 17→13, `replay.js` 18→14, `awards/list.html` 19→15, `groups/editor.html` 20→16. Four rows enter at 17 to 20: `roster/services/preferences.py`, `legacy_api/history_formatter.py`, `media/photos.py` and `transfer/legacy/tables.py`.")
        notes = (self.top(before), self.top(after))
        self.assertEqual(TOOL.unnamed_rows(draft, notes, tsvs), [
            'transfer/importer.py 4→3', 'racing/services/workbook.py 5→4', 'core/models.py 8→6',
            'racing/services/heats.py 9→7', 'ui/dashboard/presenter.py 10→8',
            'awards/models.py 11→9', 'racing/services/reschedule.py 13→10',
            'racing/services/standings.py 15→11', 'roster/services/structure.py 16→12',
            'ui/static/ui/camera.js 17→13', 'ui/static/ui/replay.js 18→14',
            'ui/templates/ui/awards/list.html 19→15', 'ui/templates/ui/groups/editor.html 20→16',
            'roster/services/preferences.py in→17', 'legacy_api/history_formatter.py in→18',
            'media/photos.py in→19', 'transfer/legacy/tables.py in→20'])
        self.assertEqual(TOOL.unnamed_rows(merged, notes, tsvs), [])

    def test_a_row_that_leaves_is_named_with_out(self):
        notes = (self.top(['a/one.py', 'a/two.py']), self.top(['a/two.py']))
        self.assertEqual(TOOL.unnamed_rows('No module.', notes, ('', '')),
                         ['a/two.py 2→1', 'a/one.py 1→out'])

    def test_a_path_that_names_two_modules_names_neither(self):
        notes = (self.top(['core/models.py', 'awards/models.py']),
                 self.top(['awards/models.py', 'core/models.py']))
        self.assertEqual(TOOL.unnamed_rows('`models.py` swap.', notes, ('', '')),
                         ['awards/models.py 2→1', 'core/models.py 1→2'])
        self.assertEqual(
            TOOL.unnamed_rows('`server/core/models.py` and awards/models.py swap.', notes, ('', '')),
            [])

    def test_a_module_s_own_path_names_it_though_another_ends_in_it(self):
        """`awards/__init__.py` is a tail of `ui/awards/__init__.py`, which
        no path named alone (PR 708's review)."""
        tsvs = (self.tsv(['awards/__init__.py', 'ui/awards/__init__.py']),
                self.tsv([('awards/__init__.py', 2), ('ui/awards/__init__.py', 2)]))
        for body in ('`ui/awards/__init__.py`.', '`server/ui/awards/__init__.py`.'):
            with self.subTest(body=body):
                self.assertEqual(TOOL.unnamed_rows(body, ('', ''), tsvs),
                                 ['awards/__init__.py cells changed'])
        self.assertEqual(TOOL.unnamed_rows('`awards/__init__.py`.', ('', ''), tsvs),
                         ['ui/awards/__init__.py cells changed'])
        self.assertEqual(TOOL.unnamed_rows('`__init__.py`.', ('', ''), tsvs),
                         ['awards/__init__.py cells changed', 'ui/awards/__init__.py cells changed'])

    def test_a_tsv_row_the_drift_changed_is_refused_until_named(self):
        """PR 703's TSV row for message-poller.js changed by master's drift,
        and its body named it only after review."""
        tsvs = (self.tsv(['ui/static/ui/message-poller.js', 'ui/static/ui/poller.js']),
                self.tsv([('ui/static/ui/message-poller.js', 188), 'ui/static/ui/poller.js',
                     'ui/new.js']))
        self.assertEqual(TOOL.unnamed_rows('`poller.js`.', ('', ''), tsvs),
                         ['ui/static/ui/message-poller.js cells changed', 'ui/new.js added'])
        self.assertEqual(TOOL.unnamed_rows('`message-poller.js`, ui/new.js.', ('', ''), tsvs), [])
        self.assertEqual(TOOL.unnamed_rows('`message-poller.js`.', ('', ''), tsvs[::-1]),
                         ['ui/new.js removed'])

    def test_rows_that_keep_their_rank_and_cells_need_no_name(self):
        notes, tsvs = (self.top(['a/one.py', 'a/two.py']),) * 2, (self.tsv(['a/one.py']),) * 2
        self.assertEqual(TOOL.unnamed_rows('Nothing named.', notes, tsvs), [])


class RankingCheck(unittest.TestCase):
    """Given #556, main() reads the note and the TSV at the head and at its
    merge base with origin/master, from the git of the checkout it sits in,
    with that checkout's affected-tests. The issue has no line that asks for
    evidence."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = self.tmp / 'repo'
        (self.repo / 'plan' / 'bin').mkdir(parents=True)
        shutil.copy(AFFECTED_TESTS, self.repo / 'plan' / 'bin' / 'affected-tests')
        (self.repo / '.gitignore').write_text('__pycache__/\n')
        self.write(RankingRows.top(['a/one.py', 'a/two.py']),
                   RankingRows.tsv(['a/one.py', 'a/two.py']))
        self.git('init', '-q', '-b', 'master')
        self.git('add', '.')
        self.git('commit', '-q', '-m', 'base')
        self.git('update-ref', 'refs/remotes/origin/master', 'HEAD')
        self.git('checkout', '-q', '-b', 'issue-556-one')
        self.write(RankingRows.top(['a/two.py']), RankingRows.tsv([('a/one.py', 2), 'a/two.py']))
        self.git('commit', '-q', '-am', 'One (#556)')
        self.head = self.git('rev-parse', 'HEAD')
        claims = self.tmp / 'claims'
        claims.write_text('#!/bin/sh\nexit 0\n')
        claims.chmod(0o755)
        patched = unittest.mock.patch.dict(os.environ, {'CLAIMS_CHECK': str(claims),
                                                        'GIT_DIR': str(self.tmp / 'hook.git')})
        patched.start()
        self.addCleanup(patched.stop)
        issue = unittest.mock.patch.object(TOOL, 'issue_body', lambda number: '')
        issue.start()
        self.addCleanup(issue.stop)

    def write(self, note, rows):
        (self.repo / 'plan' / 'notes').mkdir(parents=True, exist_ok=True)
        (self.repo / 'plan' / 'notes' / 'deslop.md').write_text(note)
        (self.repo / 'plan' / 'notes' / 'deslop-ranking.tsv').write_text(rows)

    def git(self, *argv, committer='t@example.com'):
        env = {'PATH': os.environ['PATH'], 'HOME': str(self.tmp),
               'GIT_COMMITTER_EMAIL': committer}
        return subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=t', '-c',
                               'user.email=t@example.com', '-c', 'commit.gpgsign=false', *argv],
                              check=True, env=env, capture_output=True, text=True).stdout.strip()

    def check(self, text, *argv, issue='556'):
        body = self.tmp / 'body.md'
        body.write_text(f'{text}\n\nPart of #{issue}.\n\n## Still open\n\n'
                        '- The other modules, each its own PR.\n')
        out = io.StringIO()
        with unittest.mock.patch.object(TOOL, 'ROOT', str(self.repo)), \
                contextlib.redirect_stdout(out):
            code = TOOL.main([issue, '--check', str(body), *argv])
        return code, out.getvalue()

    def test_a_body_missing_a_moved_row_fails_and_one_naming_each_passes(self):
        for argv in ([], ['--head', self.head]):
            with self.subTest(argv=argv):
                code, out = self.check('`a/two.py` moves up.', *argv)
                self.assertEqual(code, 1, out)
                self.assertIn('a ranking row the diff changes, not named in the body, '
                              'a/one.py 1→out\n', out)
                self.assertIn('not named in the body, a/one.py cells changed\n', out)
                self.assertIn('the names can all go on one line of the body (git diff '
                              f'origin/master...{argv[-1] if argv else "HEAD"} -- plan/notes/',
                              out)
                code, out = self.check('`a/one.py` leaves, `two.py` moves up.', *argv)
                self.assertEqual(code, 0, out)

    def test_another_ticket_s_body_is_not_read(self):
        """Nor a retro's: a change to the ranking tool reranks hundreds of
        rows, and PR 708's review saw ticket 61 refused for master's rows."""
        code, out = self.check('No module.', issue='61')
        self.assertEqual(code, 0, out)
        self.assertNotIn('ranking', out)

    def test_a_branch_that_changes_neither_file_passes(self):
        """Over a stale origin/master too, when master's PR since changed
        neither."""
        self.git('checkout', '-q', 'master')
        (self.repo / 'other.txt').write_text('x\n')
        self.git('add', '.')
        self.git('commit', '-q', '-m', 'Other (#9)', committer='noreply@github.com')
        self.git('checkout', '-q', '-b', 'issue-556-two')
        (self.repo / 'unrelated.txt').write_text('x\n')
        self.git('add', '.')
        self.git('commit', '-q', '-m', 'Two (#556)')
        code, out = self.check('No module.')
        self.assertEqual(code, 0, out)

    def test_a_stale_origin_master_asks_for_a_fetch(self):
        """PR 708's review: a branch cut from a master whose merged PR moved
        rows, checked against an origin/master from before that PR, was
        refused for those rows. A merged PR's commit is GitHub's."""
        self.git('checkout', '-q', 'master')
        self.write(RankingRows.top(['a/two.py', 'a/one.py']), RankingRows.tsv(['a/two.py']))
        self.git('commit', '-q', '-am', 'Moved (#9)', committer='noreply@github.com')
        self.git('checkout', '-q', '-b', 'issue-556-two')
        (self.repo / 'unrelated.txt').write_text('x\n')
        self.git('add', '.')
        self.git('commit', '-q', '-m', 'Two (#556)')
        code, out = self.check('No module.')
        self.assertEqual(code, 1, out)
        self.assertIn('origin/master is older than the branch\'s base: run `git fetch origin`',
                      out)
        self.assertNotIn('ranking row', out)
        self.git('update-ref', 'refs/remotes/origin/master', 'master')
        code, out = self.check('No module.')
        self.assertEqual(code, 0, out)

    def test_a_checkout_with_no_origin_master_asks_for_a_fetch(self):
        self.git('update-ref', '-d', 'refs/remotes/origin/master')
        code, out = self.check('`a/one.py`, `a/two.py`.')
        self.assertEqual(code, 1, out)
        self.assertIn('run `git fetch origin` and check again', out)


def log_at(sha, *lines):
    """A hand-off log at `sha`: its header line, then `lines`."""
    return '\n'.join([f'cwd /x/server HEAD {sha} 0 modified', *lines]) + '\n'


class MarkedTallies(unittest.TestCase):
    """`[before run]` waives a tally's head and not its log: every mutant round
    runs on staged edits, so every tally carries the mark (#825 retro)."""

    TALLY = '12 listed: 11 KILLED, 1 SURVIVED, 0 REFUSED, 0 ERROR'

    def unlogged(self, body, *logs):
        return TOOL.unlogged_results(body, list(logs), CURRENT, lambda head: [])

    def test_a_marked_tally_no_log_prints_is_refused(self):
        for body in (f'x\n\n- Mutants [before run]: {self.TALLY}.\n',
                     f'x\n[before run], staged:\n`{self.TALLY}`\n',
                     f'[before run]:\n```\n{self.TALLY}\n```\n'):
            with self.subTest(body=body):
                found = self.unlogged(body, log_at(CURRENT, self.TALLY.replace('11', '12')))
                self.assertEqual(found, [f'line 3: `{self.TALLY}`: no log at any commit printed '
                                         "it; [before run] waives a tally's head, not its log: "
                                         'quote the tally line a mutate.py log ends in'])

    def test_a_marked_tally_a_log_prints_at_any_commit_or_none_passes(self):
        for log in (log_at(OLDER, self.TALLY), f'{self.TALLY}\n',
                    f'cwd /x/server HEAD {CURRENT} 6 modified\n{self.TALLY}\n'):
            for quote in (self.TALLY, '12 listed: 11 KILLED, 1 SURVIVED'):
                with self.subTest(log=log, quote=quote):
                    self.assertEqual(self.unlogged(f'[before run] {quote}\n', log), [])

    def test_a_marked_pytest_summary_still_needs_no_log(self):
        self.assertEqual(self.unlogged('- At the base [before run]: `3 failed, 5 passed`\n'), [])

    def test_a_tally_in_a_claims_block_is_not_read(self):
        self.assertEqual(self.unlogged('<details><summary>Claims</summary>\n\n'
                                       f'- `test_a` [before run]: "{self.TALLY}"\n</details>\n'), [])

    def test_a_round_with_should_pass_mutants_is_one_tally(self):
        tally = '3 listed: 1 KILLED, 0 SURVIVED, 0 REFUSED, 0 ERROR, 1 PASSED, 1 BROKE'
        self.assertEqual([r.text for r in TOOL.results(f'`{tally}`')], [tally])
        self.assertEqual(self.unlogged(f'{tally}\n', log_at(CURRENT, tally)), [])
        off = tally.replace('1 PASSED, 1 BROKE', '2 PASSED, 0 BROKE')
        self.assertEqual(len(self.unlogged(f'{off}\n', log_at(CURRENT, tally))), 1)


class QuotedResults(IssueStandIn, unittest.TestCase):
    """With `--logs DIR`, a pytest summary or a mutate.py tally the body
    quotes must be one a log under DIR at the PR's head printed, or carry
    `[before run]` (#719). The cases call `TOOL.unlogged_results` and
    `TOOL.results` in process (plan/AGENT-BRIEF.md); the command line runs in
    `test_the_command_line_reads_the_logs_folder`."""

    def unlogged(self, body, logs, head=CURRENT, chain=lambda head: []):
        return TOOL.unlogged_results(body, logs, head, chain)

    def test_717s_count_from_an_earlier_head_is_refused_and_the_head_logs_own_passes(self):
        """PR 717's draft quoted `9 failed, 7 passed`, where the run at its
        head printed `9 failed, 3 passed` (#719)."""
        logs = [log_at(CURRENT, '========== 9 failed, 3 passed in 4.21s ==========')]
        body = 'Notes.\n\n- On master\'s scripts the new tests give `9 failed, 7 passed`.\n'
        found = self.unlogged(body, logs)
        self.assertEqual(len(found), 1, found)
        self.assertTrue(found[0].startswith('line 3: `9 failed, 7 passed`: '), found)
        self.assertIn('a log at the head', found[0])
        self.assertIn('start the log with the hand-off header', found[0])
        self.assertIn('[before run]', found[0])
        self.assertIn('never in parentheses', found[0])
        self.assertEqual(self.unlogged(body.replace('7 passed', '3 passed'), logs), [])

    def test_a_result_printed_only_at_an_earlier_head_is_refused(self):
        body = 'Mutants: `12 listed: 12 KILLED, 0 SURVIVED, 0 REFUSED, 0 ERROR`.\n'
        tally = '12 listed: 12 KILLED, 0 SURVIVED, 0 REFUSED, 0 ERROR'
        self.assertEqual(len(self.unlogged(body, [log_at(OLDER, tally)])), 1)
        self.assertEqual(self.unlogged(body, [log_at(OLDER, tally), log_at(CURRENT, tally)]), [])
        self.assertEqual(self.unlogged(body.replace('Mutants:', 'Mutants [before run]:'),
                                       [log_at(OLDER, tally)]), [])

    def test_a_result_no_log_printed_is_refused(self):
        self.assertEqual(len(self.unlogged('It gave `5 passed`.\n', [])), 1)
        self.assertEqual(len(self.unlogged('It gave `5 passed`.\n', [log_at(CURRENT, '4 passed')])), 1)

    def test_each_shape_of_result_is_found(self):
        """Box 1: pytest's words in any order, with or without `in Ns`, and
        mutate.py's tally, whole or cut, with its skipped count."""
        for text in ('5 passed', '9 failed, 7 passed', '7 passed, 9 failed', '2 skipped',
                     '1 error', '3 errors', '5 passed in 0.75s', '2361 passed in 241.71s',
                     '2 failed, 1423 passed, 425 skipped, 1 error in 1730.02s',
                     '5 passed, 2 warnings in 3.10s', '2 passed, 1 deselected',
                     '74 passed, 63 subtests passed in 29.42s',
                     '71 listed: 71 KILLED, 0 SURVIVED, 0 REFUSED, 0 ERROR',
                     '71 listed: 68 KILLED, 3 SURVIVED', '14 listed: 14 KILLED',
                     '1 listed: 1 KILLED, 0 SURVIVED, 0 REFUSED, 0 ERROR; 2 skipped, not run'):
            for line in (text, f'`{text}`', f'(SQLite {text}).', f'=== {text} (0:28:50) ==='):
                with self.subTest(line=line):
                    self.assertEqual([r.text for r in TOOL.results(line)], [text])

    def test_figures_in_other_words_are_no_result(self):
        """Out of scope: a figure a sentence means in other words. And a
        mutate.py row's count of the tests a mutant passed, which PR 714's
        body quotes in a KILLED row, is no summary."""
        for line in ('all 25 pass', '25 counts under load', 'about 1 in 1,850 items',
                     '1,850 passed', 'Ran 137 tests', 'FAILED (failures=21)', '4 runners',
                     'a rate of 4%', '2 warnings in 3.10s', 'test_5 passed', '2/5 passed',
                     '0 listed: none for the diff, so the round is hand mutants',
                     'passed 25 times', '1.5 passed', '63 subtests passed',
                     "KILLED  x.py: 'a' -> 'b'  (by t.py::test_c; 3 passed with the mutant in: t.py::d)"):
            with self.subTest(line=line):
                self.assertEqual(TOOL.results(line), [])

    def test_a_quote_is_printed_when_one_log_line_gives_each_count_and_time_it_gives(self):
        log = log_at(CURRENT, '9 failed, 3 passed, 2 warnings in 4.10s',
                     '1 listed: 1 KILLED, 0 SURVIVED, 0 REFUSED, 0 ERROR; 2 skipped, not run')
        for quote in ('9 failed, 3 passed', '3 passed, 9 failed', '9 failed, 3 passed in 4.10s',
                      '3 passed', '1 listed: 1 KILLED', '1 listed: 1 KILLED; 2 skipped, not run'):
            with self.subTest(quote=quote):
                self.assertEqual(self.unlogged(f'`{quote}`\n', [log]), [])
        for quote in ('9 failed, 3 passed in 4.11s', '9 failed, 3 passed, 1 error', '2 skipped',
                      '1 listed: 1 KILLED, 1 SURVIVED', '2 listed: 1 KILLED'):
            with self.subTest(quote=quote):
                self.assertEqual(len(self.unlogged(f'`{quote}`\n', [log])),
                                 len(TOOL.results(quote)), quote)
        split = log_at(CURRENT, '9 failed', '3 passed')
        self.assertEqual(len(self.unlogged('`9 failed, 3 passed`\n', [split])), 1)

    def test_a_log_is_at_the_commit_its_first_header_names(self):
        """A header at the first column in each shape HEADER reads, the push
        hook's line, detach.sh's, pytest's own and pytest-under-load.sh's; the
        first one counts."""
        for first in (f'cwd /x/server HEAD {CURRENT} 0 modified', f'head {CURRENT}',
                      f'head: {CURRENT}', f'HEAD: {CURRENT[:8]}', f'# HEAD {CURRENT}',
                      f'head: {CURRENT}, 0 modified',
                      f'pre-push: the checks run in /home/x/.cache/derbynet-pre-push-7, at {CURRENT[:8]}'):
            with self.subTest(first=first):
                log = f'dev.sh: building t-dev\n{first}\n5 passed in 1.00s\n'
                self.assertEqual(TOOL.log_head(log)[:8], CURRENT[:8])
                self.assertEqual(self.unlogged('`5 passed`\n', [log]), [])
        self.assertEqual(len(self.unlogged('`5 passed`\n', [log_at(OLDER, f'head: {CURRENT}',
                                                                         '5 passed')])), 1)

    def test_a_run_whose_tree_changed_is_vouched_for_by_no_other_run_s_header(self):
        """pytest-under-load.sh names no commit for it, and the next run in
        the same log does; a mutant's indented copy of the line is no run."""
        script = (Path(__file__).resolve().parents[2] / 'server/tools/pytest-under-load.sh').read_text()
        said = 'pytest-under-load.sh: the working tree changed during the run'
        self.assertIn(f'echo "{said},"', script)
        for header in (f'head: {CURRENT}, 0 modified',
                       f'pre-push: the checks run in /x, at {CURRENT[:8]}'):
            for log in (f'5 passed\n{said}, so its result\n6 passed\n{header}\n',
                        f'{header}\n6 passed\n5 passed\n{said}, so its result\n'):
                with self.subTest(log=log):
                    self.assertIsNone(TOOL.log_head(log))
                    self.assertEqual(len(self.unlogged('`5 passed`\n', [log])), 1)
            quoted = f'{header}\n    {said}, so its result\n5 passed\n'
            self.assertEqual(self.unlogged('`5 passed`\n', [quoted]), [])

    def test_a_log_with_no_header_edits_or_only_an_indented_header_is_at_no_commit(self):
        """The load lock's waiter indents its holder's head, and mutate.py its
        mutants' pytest output; a mutant's own pytest says the run read edits."""
        for log in ('bringing up nodes...\n5 passed in 1.00s\n',
                    f'head: {CURRENT} with uncommitted changes\n5 passed\n',
                    f'cwd /x HEAD {CURRENT} + staged edits\n5 passed\n',
                    f'cwd /x HEAD {CURRENT} 3 modified\n5 passed\n',
                    f'head: {CURRENT}, 2 modified\n5 passed\n',
                    f'Waiting for the load lock, held by:\n  head {CURRENT}\n5 passed\n',
                    f'KILLED  x.py\n    head: {CURRENT}\n5 passed\n',
                    f'[before run] cwd /x HEAD {CURRENT}\n5 passed\n',
                    f'pre-push: the checks run in /x, at {CURRENT[:7]}\n5 passed\n'):
            with self.subTest(log=log):
                self.assertIsNone(TOOL.log_head(log))
                self.assertEqual(len(self.unlogged('`5 passed`\n', [log])), 1)
        tally = log_at(CURRENT, f'head: {CURRENT} with uncommitted changes',
                       '1 failed, 3 passed in 0.33s', '4 listed: 4 KILLED')
        self.assertEqual(self.unlogged('`4 listed: 4 KILLED`\n', [tally]), [])
        clean = f'cwd /x HEAD {CURRENT} 0 modified\n5 passed\n'
        self.assertEqual(TOOL.log_head(clean), CURRENT)
        self.assertEqual(self.unlogged('`5 passed`\n', [clean]), [])

    def test_a_log_that_starts_with_an_indented_header_is_named_by_that_line(self):
        """#774's hand-off script printed an empty label and a space before
        its header, and the refusal named no log (#774 retro). A header that
        is not the log's first line, or at another head, or one whose run
        read edits, a log that prints another count, or one whose indented
        first line is the summary, gets the usual refusal."""
        header = f' cwd /x HEAD {CURRENT[:8]} 0 modified'
        found = self.unlogged('`5 passed`\n', [f'\n{header}\n5 passed in 1.00s\n'])
        self.assertEqual(len(found), 1, found)
        self.assertIn(f'starts with `{header.strip()}`, a header indented', found[0])
        self.assertNotIn('[before run]', found[0])
        for log in (f'dev.sh: building\n{header}\n5 passed\n', f' head {OLDER}\n5 passed\n',
                    f' cwd /x HEAD {CURRENT} 3 modified\n5 passed\n', f'{header}\n4 passed\n',
                    f' 5 passed\n{header.strip()}\n'):
            with self.subTest(log=log):
                found = self.unlogged('`5 passed`\n', [log])
                self.assertEqual(len(found), 1, found)
                self.assertIn('[before run]', found[0])

    def test_only_a_log_line_that_is_a_whole_summary_at_the_first_column_counts(self):
        """pytest's summary, in its banner or not, with its `(h:mm:ss)` or
        not, and mutate.py's tally, alone or after a hand-off script's label
        (the drafts folders' handoff.log and chain.log lines). A count a line
        only echoes is no run's result: mutate.py's indented pytest output
        and its KILLED row, pytest's `E ` line, a refusal that quotes the
        body, a source line, or a summary with words after it."""
        for line in ('5 passed', '5 passed in 1.00s', '========== 5 passed in 1.00s ==========',
                     '= 1 failed, 5 passed, 2 warnings in 132.36s (0:02:12) =',
                     '5 passed in 132.36s (0:02:12)', '5 passed  \r',
                     'sqlite exit 0: ===== 5 passed in 1.00s =====', 'pytest exit=0 5 passed',
                     'end a-webkit 18:09:32 exit 1 load 29.74 40.00 42.61: ===== 5 passed =====',
                     'pg: 5 passed in 1.00s', f'new 1 exit 0 head {CURRENT[:8]} wall 29.5 | 5 passed',
                     '5 passed, 1 deselected, 63 subtests passed in 29.42s'):
            with self.subTest(line=line):
                self.assertEqual(self.unlogged('`5 passed`\n', [log_at(CURRENT, line)]), [])
        for line in ('    5 passed in 1.00s',
                     'KILLED    x.py:7  operand  a  ->  True  (5 passed with the mutant in: t.py::T)',
                     'line 3: `5 passed`: no log at the head 19fea1fb printed it',
                     "        log = log_at(CURRENT, '5 passed')", 'RESULT = "5 passed"',
                     "it = '5 passed'", 'E         ===== 5 passed in 1.00s =====',
                     'drive: ok, 5 passed', '5 passed (on master)',
                     '========== 5 passed in 1.00s ========== x',
                     '[7] exit 0 : tools/source-checks.sh (5 passed in 1.00s (0:00:01) )'):
            with self.subTest(line=line):
                self.assertEqual(len(self.unlogged('`5 passed`\n', [log_at(CURRENT, line)])), 1)
        tally = '4 listed: 4 KILLED, 0 SURVIVED, 0 REFUSED, 0 ERROR'
        self.assertEqual(self.unlogged(f'`{tally}`\n', [log_at(CURRENT, tally)]), [])
        self.assertEqual(self.unlogged(f'`{tally}`\n', [log_at(CURRENT, f'mutate x exit 0 {tally}')]),
                         [])
        for line in (f'  {tally}', f'mutate.py {tally}'):
            with self.subTest(line=line):
                self.assertEqual(len(self.unlogged(f'`{tally}`\n', [log_at(CURRENT, line)])), 1)

    def test_a_label_that_holds_a_sha_puts_its_line_at_that_commit(self):
        """A pair runner labels each run with its commit (the drafts folder's
        pairs.log): its base run's summary, under a header at the head,
        vouches only at the base. The label's first sha counts, so the
        runner's container names after it do not; a label's sha before a
        merge at the head counts, and so does a labelled line in a log with
        no header."""
        base = f'head {CURRENT}\nold 1 exit 0 head {OLDER} wall 32.3 | 196 passed in 22.75s\n'
        self.assertEqual(len(self.unlogged('`196 passed in 22.75s`\n', [base])), 1)
        self.assertEqual(self.unlogged('`196 passed in 22.75s`\n', [base], head=OLDER), [])
        named = base.replace(f'old 1 exit 0 head {OLDER}', f'new 1 exit 0 head {CURRENT}')
        self.assertEqual(self.unlogged('`196 passed in 22.75s`\n', [named]), [])
        for line in (f'new 1 exit 0 head {CURRENT[:8]} others t1-dev-4047285 | 5 passed',
                     f'new 1 exit 0 head {OLDER[:8]} | 5 passed'):
            with self.subTest(line=line):
                self.assertEqual(self.unlogged('`5 passed`\n', [log_at(OLDER, line)],
                                               chain=lambda head: [OLDER]), [])
                self.assertEqual(self.unlogged('`5 passed`\n', [f'bringing up nodes...\n{line}\n'],
                                               chain=lambda head: [OLDER]), [])
        self.assertEqual(len(self.unlogged('`5 passed`\n', [log_at(
            CURRENT, f'new 1 exit 0 head {OLDER[:8]} others t1-dev-{CURRENT[:7]} | 5 passed')])), 1)

    def test_a_logs_colour_codes_are_taken_out(self):
        """pytest's summary as `--color=yes` writes it."""
        log = log_at(CURRENT, '\x1b[32m========== \x1b[32m\x1b[1m5 passed\x1b[0m\x1b[32m in 1.00s'
                              '\x1b[0m\x1b[32m ==========\x1b[0m')
        self.assertEqual(self.unlogged('`5 passed in 1.00s`\n', [log]), [])

    def test_a_log_at_the_commit_before_a_merge_at_the_head_counts(self):
        asked = []

        def chain(head):
            asked.append(head)
            return [OLDER]

        self.assertEqual(self.unlogged('`5 passed`\n', [log_at(OLDER[:10], '5 passed'),
                                                         log_at('aaaaaaa1', '4 passed')],
                                       chain=chain), [])
        self.assertEqual(asked, [CURRENT])
        asked.clear()
        self.assertEqual(self.unlogged('`5 passed`\n', [log_at(CURRENT, '5 passed')], chain=chain), [])
        self.assertEqual(asked, [])
        self.assertEqual(len(self.unlogged('`5 passed`\n', [log_at('aaaaaaa1', '5 passed')],
                                           chain=chain)), 1)

    def test_an_abbreviated_head_counts_a_full_header_and_a_short_one(self):
        for head in (CURRENT[:8], CURRENT.upper()):
            with self.subTest(head=head):
                self.assertEqual(self.unlogged('`5 passed`\n', [log_at(CURRENT, '5 passed')],
                                               head=head), [])
                self.assertEqual(self.unlogged('`5 passed`\n', [log_at(CURRENT[:9], '5 passed')],
                                               head=head), [])

    def test_no_head_refuses_each_quoted_result(self):
        found = self.unlogged('x\n`5 passed`\n', [log_at(CURRENT, '5 passed')], head=None)
        self.assertEqual(found, ['line 2: `5 passed`: no --head or --pr to check it at'])
        self.assertEqual(self.unlogged('No result here.\n', [], head=None), [])

    def test_the_marker_on_the_line_its_caption_or_its_fences_header_passes_it(self):
        logs = [log_at(OLDER, '3 failed, 5 passed')]
        for body in (
                'At the base `3 failed, 5 passed` [before run].\n',
                'At the base [Before Run]: `3 failed, 5 passed`.\n',
                fenced(f'cwd /x HEAD {OLDER}', caption='[before run] on master:').replace(
                    '3 passed', '3 failed, 5 passed'),
                f'Red first:\n\n```\ncwd /x HEAD {OLDER} [before run]\n...\n3 failed, 5 passed\n```\n',
                f'[before run] on master:\n\n~~~\nHEAD {OLDER}\n3 failed, 5 passed\n~~~\n',
                '**Reproduction** [before run]:\n3 failed, 5 passed\n',
                '- Red first [before run]:\n  `3 failed, 5 passed`\n',
                f'- Red first [before run]:\n\n  ```\n  HEAD {OLDER}\n  3 failed, 5 passed\n  ```\n',
                'A diff [before run]:\n\n```diff\n- 3 failed, 5 passed\n```\n',
                '- A diff [before run]:\n\n  ```diff\n  - 3 failed, 5 passed\n  ```\n',
                'Red first, on master [before run]:\n- `9 failed, 7 passed`\n',
                '### Reproduction on the base [before run]\n- `3 failed, 5 passed`\n',
        ):
            with self.subTest(body=body):
                self.assertEqual(self.unlogged(body, logs), [])

    def test_a_marker_elsewhere_does_not_pass_it(self):
        """Below the line, two captions up, above a blank line outside a
        fence, on a table row above the line's row, on a caption that holds a
        result or a header of its own, on the list item before the line's own (PR
        708's "Red first `[before run]`" item), on a header of another fence
        or above another header in the fence, below the line in its fence, or
        the words alone."""
        logs = [log_at(OLDER, '3 failed, 5 passed')]
        for body in (
                '`3 failed, 5 passed`\n[before run]\n',
                '[before run]\nAt the head:\n`3 failed, 5 passed`\n',
                '- At the base `[before run]`: `1 failed`\n- At the head: `3 failed, 5 passed`\n',
                '- Red first `[before run]`: on master.\n- At the head: `3 failed, 5 passed`\n',
                'At the base `1 failed` [before run].\nAt the head `3 failed, 5 passed`.\n',
                f'```\n3 failed, 5 passed\nHEAD {OLDER} [before run]\n```\n',
                f'HEAD {OLDER} [before run]\n`3 failed, 5 passed`\n',
                f'```\nHEAD {OLDER} [before run]\n```\n```\n3 failed, 5 passed\n```\n',
                f'```\nHEAD {OLDER} [before run]\nHEAD {CURRENT}\n3 failed, 5 passed\n```\n',
                'At the base, a before run: `3 failed, 5 passed`\n',
                '[before run] at the base:\n\nAt the head `3 failed, 5 passed`.\n',
                '[before run] at the base:\n\n| head | `3 failed, 5 passed` |\n',
                '| a | b |\n|---|---|\n| base [before run] | on master |\n| head | `3 failed, 5 passed` |\n',
        ):
            with self.subTest(body=body):
                line = next(n for n, text in enumerate(body.splitlines(), 1)
                            if '3 failed, 5 passed' in text)
                found = self.unlogged(body, logs)
                self.assertIn(f'line {line}: `3 failed, 5 passed`',
                              [f.split(': ', 2)[0] + ': ' + f.split(': ', 2)[1] for f in found])

    def test_the_claims_block_is_not_read_and_other_details_are(self):
        """A claims row quotes a test's expected string (PR 701's "asserts `6
        listed: 6 KILLED`"), not a run's result. Only a block that closes,
        whose summary ends in claims or goes on from it only after a
        parenthesis or a colon, as PR 683's merged block does, is left out."""
        claims = ('<details><summary>Docstring claims</summary>\n\n'
                  '- `test_listed` asserts `6 listed: 6 KILLED`\n</details>\n')
        self.assertEqual(self.unlogged(claims + 'After.\n', []), [])
        self.assertEqual(len(self.unlogged(claims + 'After: `5 passed`.\n', [])), 1)
        apart = ('<details>\n<summary>Docstring and comment claims</summary>\n'
                 '| x | `2 failed` |\n</details>\n')
        self.assertEqual(self.unlogged(apart, []), [])
        output = '<details><summary>Hand-off output</summary>\n\n```\n5 passed\n```\n</details>\n'
        self.assertEqual(len(self.unlogged(output, [])), 1)
        unclosed = '<details><summary>Docstring claims</summary>\n\n- `2 failed`\n\nAfter: `5 passed`.\n'
        self.assertEqual(len(self.unlogged(unclosed, [])), 2)
        merged = ('<details><summary>Docstring claims (D123): every claim of the file, since the'
                  ' fixture covers each test</summary>\n\n- `t` asserts `2 failed`\n</details>\n')
        self.assertEqual(self.unlogged(merged, []), [])
        self.assertEqual(self.unlogged(merged.replace(' (D123)', ''), []), [])
        for summary in ('The claims each run makes', 'Probe results; the claims are below',
                        "Claims in the changed tests' docstrings"):
            with self.subTest(summary=summary):
                block = f'<details><summary>{summary}</summary>\n\n```\n5 passed\n```\n</details>\n'
                self.assertEqual(len(self.unlogged(block, [])), 1)

    def test_the_command_line_reads_the_logs_folder(self):
        """Each .log, .out, .txt and .err file under --logs, in subfolders
        too; no .md, so a body draft vouches for nothing, no other file, and
        no folder named like a log."""
        logs = self.tmp / 'drafts'
        (logs / 'round2').mkdir(parents=True)
        (logs / 'round2' / 'handoff.log').write_text(log_at(CURRENT, '5 passed in 1.00s'))
        (logs / 'push1.out').write_text(log_at(CURRENT, '6 passed'))
        (logs / 'a.txt').write_text(log_at(CURRENT, '7 passed'))
        (logs / 'b.err').write_text(log_at(CURRENT, '8 passed'))
        (logs / 'pr-body.md').write_text(log_at(CURRENT, '9 passed'))
        (logs / 'run.json').write_text(log_at(CURRENT, '10 passed'))
        (logs / 'old.log').mkdir()
        body = evidence(KEYS) + ''.join(f'- run {n}: `{n} passed`\n' for n in range(5, 11))
        done = self.check(body, '--head', CURRENT, '--logs', str(logs))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        refused = [line for line in done.stdout.splitlines()
                   if line.startswith('a result no log at the head printed, ')]
        self.assertEqual([line.split('`')[1] for line in refused], ['9 passed', '10 passed'],
                         done.stdout)
        self.assertIn(f'line {body.splitlines().index("- run 9: `9 passed`") + 1}: `9 passed`',
                      refused[0])
        done = self.check(body.replace('`9 passed`', '`9 passed` [before run]')
                          .replace('`10 passed`', 'ten'), '--head', CURRENT, '--logs', str(logs))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        done = self.check(body)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_the_command_line_refuses_a_missing_folder_and_logs_without_check(self):
        done = self.check('x\n', '--head', CURRENT, '--logs', str(self.tmp / 'nowhere'))
        self.assertEqual((done.returncode, done.stdout), (1, ''))
        self.assertEqual(done.stderr,
                         f"pr-evidence: no folder at {self.tmp / 'nowhere'}: the tool runs in"
                         " server/tools/dev.sh, which mounts the checkout and"
                         " ~/.cache/derbynet-drafts/ only; give the drafts folder\n")
        done = self.run_tool('--logs', str(self.tmp))
        self.assertEqual(done.returncode, 1)
        self.assertIn('--head, --pr, --flake-ticket, --closes, --logs and --comment go '
                      'with --check', done.stderr)


class NamedLogs(IssueStandIn, unittest.TestCase):
    """With `--logs DIR`, a log the body names by its file name is at the
    head, or the line names its commit or is marked `[before run]`. #805's
    round-2 body named guide-run-round-2.log, whose header read `2 modified`
    (#805 retro)."""

    def setUp(self):
        super().setUp()
        self.logs = self.tmp / 'drafts'
        (self.logs / 'round2').mkdir(parents=True)

    def write(self, name, text):
        (self.logs / name).write_text(text)

    def named(self, body, head=CURRENT, chain=lambda head: []):
        return TOOL.named_logs(body, str(self.logs), head, chain)

    def test_805s_guide_run_with_edits_is_refused(self):
        self.write('guide-run-round-2.log', f'cwd /x/server HEAD {OLDER} 2 modified\n$ chmod\n')
        for body in ('- The guide step ran: guide-run-round-2.log prints the line.\n',
                     f'- At {OLDER[:8]}, `guide-run-round-2.log` prints the line.\n',
                     '- It ran (~/.cache/derbynet-drafts/805/guide-run-round-2.log).\n'):
            with self.subTest(body=body):
                self.assertEqual(self.named(body), [
                    'line 1: guide-run-round-2.log: its header, at 0badc0de, says the run read '
                    'edits no commit holds; commit them and run it again, or mark the line '
                    '[before run] if it is at another head on purpose'])
        self.assertEqual(self.named('- [before run] guide-run-round-2.log: the line.\n'), [])

    def test_a_log_at_another_commit_is_refused_unless_the_line_names_it(self):
        self.write('probe-base.log', log_at(OLDER, 'exit 1'))
        self.assertEqual(self.named('The probe (probe-base.log) stops.\n'), [
            'line 1: probe-base.log: it is at 0badc0de, not the head 19fea1fb; run it again at '
            'the head, or name its commit on the line, or mark the line [before run] if it is '
            'at another head on purpose'])
        for body in (f'At {OLDER[:8]} the probe (probe-base.log) stops.\n',
                     f'At {OLDER} the probe (probe-base.log) stops.\n',
                     'The probe (probe-base.log) stops [before run].\n',
                     'Before the fix [before run]:\nThe probe (probe-base.log) stops.\n'):
            with self.subTest(body=body):
                self.assertEqual(self.named(body), [])

    def test_a_log_at_the_head_or_before_a_merge_at_it_passes(self):
        self.write('handoff.log', log_at(CURRENT[:8], '5 passed'))
        self.write('old.log', log_at(OLDER, '5 passed'))
        self.assertEqual(self.named('handoff.log at the head.\n'), [])
        self.assertEqual(self.named('old.log passes.\n', chain=lambda head: [OLDER]), [])
        self.assertEqual(len(self.named('old.log passes.\n')), 1)
        asked = []

        def chain(head):
            asked.append(head)
            return []

        self.assertEqual(len(self.named('old.log\nold.log again\n', chain=chain)), 2)
        self.assertEqual(asked, [CURRENT])
        self.assertEqual(len(self.named('old.log passes.\n', head=None)), 0)

    def test_what_it_cannot_judge_or_code_passes(self):
        self.write('push.log', 'pre-push: ok\n5 passed\n')
        self.write('old.log', log_at(OLDER, '5 passed'))
        (self.logs / 'round2' / 'old.log').write_text(log_at(CURRENT, '5 passed'))
        body = ('push.log has no header; gone.log is no file here.\n'
                'old.log is in two folders, one at the head.\n'
                '```\nold-copy: see old.log\n```\n')
        self.assertEqual(self.named(body), [])
        (self.logs / 'round2' / 'old.log').unlink()
        self.assertEqual(self.named('```\nsee old.log\n```\n<!-- old.log -->\n'), [])
        claims = ('<details><summary>Docstring claims</summary>\n\n| old.log | 1 | x |\n\n'
                  '</details>\n')
        self.assertEqual(self.named(claims), [])

    def test_a_mark_in_the_log_s_own_header_clears_nothing(self):
        """#799's PR body named its red run's log beside its commit; that
        log's header carries the mark, and the body's line must carry it."""
        self.write('red.log', f'cwd /x/server HEAD {OLDER} 3 modified [before run: tests only, '
                              'no fix]\n9 failed\n')
        self.assertEqual(len(self.named(f'The base fails (red.log, at {OLDER[:8]}).\n')), 1)
        self.assertEqual(self.named(f'[before run] The base fails (red.log, at {OLDER[:8]}).\n'),
                         [])

    def test_a_log_of_the_same_name_with_no_header_clears_the_name(self):
        self.write('old.log', log_at(OLDER, '5 passed'))
        (self.logs / 'round2' / 'old.log').write_text('5 passed\n')
        self.assertEqual(self.named('old.log passes.\n'), [])

    def test_each_log_suffix_is_read(self):
        for name in ('a.log', 'b.out', 'c.txt', 'd.err'):
            with self.subTest(name=name):
                self.write(name, log_at(OLDER, '5 passed'))
                self.assertEqual([f.split(':')[1] for f in self.named(f'See {name} here.\n')],
                                 [f' {name}'])

    def test_the_command_line_and_the_comment_read_it(self):
        self.write('probe-base.log', log_at(OLDER, 'exit 1'))
        body = evidence(KEYS) + '- The probe stops (probe-base.log).\n'
        done = self.check(body, '--head', CURRENT, '--logs', str(self.logs))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual([line for line in done.stdout.splitlines() if 'probe-base' in line], [
            'a log named that is not at the head, line 9: probe-base.log: it is at 0badc0de, not '
            'the head 19fea1fb; run it again at the head, or name its commit on the line, or '
            'mark the line [before run] if it is at another head on purpose'])
        comment = self.tmp / 'comment.md'
        comment.write_text('The probe stops (probe-base.log).\n')
        self.assertEqual(
            TOOL.comment_findings(str(comment), None, CURRENT, lambda head: [], str(self.logs)),
            ['in the comment, a log named that is not at the head, line 1: probe-base.log: it is '
             'at 0badc0de, not the head 19fea1fb; run it again at the head, or name its commit on '
             'the line, or mark the line [before run] if it is at another head on purpose'])


class CountAfterAColon(unittest.TestCase):
    def test_a_count_right_after_a_colon_is_no_result(self):
        """Docker's bind error, as #739's body quoted it (#739 retro)."""
        for line in ('Bind for 0.0.0.0:61789 failed: port is already allocated',
                     'x:3 listed: 3 KILLED'):
            with self.subTest(line=line):
                self.assertEqual(TOOL.results(line), [])


if __name__ == '__main__':
    unittest.main()
