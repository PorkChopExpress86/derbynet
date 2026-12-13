"""plan/bin/ci-load, in process, on affected-tests' real output.

Run: python3 -I -m unittest discover -s plan/tests
"""
import importlib.machinery
import importlib.util
import json
import re
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import types
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

CI_LOAD = Path(__file__).resolve().parent.parent / 'bin' / 'ci-load'
WORKFLOW = Path(__file__).resolve().parents[2] / '.github' / 'workflows' / 'ci-load.yml'


def load_tool():
    loader = importlib.machinery.SourceFileLoader('ci_load_tool', str(CI_LOAD))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


TOOL = load_tool()

# `echo server/ui/tests/browser/test_kiosks.py | plan/bin/affected-tests
# --stdin` at 19fea1fb, its load section.
MASTER_KIOSKS = textwrap.dedent('''\
    Repeats under load (D85), on the changed test files only: the tests each adds or changes, by node id, and those that read a helper it adds or changes (D101); none for an import-only move (D97). A flake ticket keeps 25 of the whole file, on the database it failed on, whatever this prints (owner, 2026-11-11):
      (--stdin has no BASE to compare with, so no file counts as an import-only move, D97: each keeps its count, of the whole file, D101)
      ui/tests/browser/test_kiosks.py: 25 repeats, involves timing (line 129: expect_response)
          the whole file (D101): --stdin has no BASE to compare with
          tools/pytest-under-load.sh -m browser -n 4 --count 25 ui/tests/browser/test_kiosks.py
          DERBYNET_BROWSER_FONT="DejaVu Sans" tools/pytest-under-load.sh -m browser -n 4 --count 25 ui/tests/browser/test_kiosks.py

    Run from server/ (start a run longer than a minute in the background):
      uv run pytest -n auto -m browser ui/tests/browser/test_kiosks.py
    ''')

# The same at 12ae4041 (D133's branch): DejaVu Sans runs once, with no load.
D133_KIOSKS = textwrap.dedent('''\
      ui/tests/browser/test_kiosks.py: 25 repeats, involves timing (line 129: expect_response)
          the whole file (D101): --stdin has no BASE to compare with
          tools/pytest-under-load.sh -m browser -n 4 --count 25 ui/tests/browser/test_kiosks.py
          D133: a kiosk file repeats under load in the default font only; DejaVu Sans runs it once, with no load and no --count, holding the load lock:
          DERBYNET_BROWSER_FONT="DejaVu Sans" tools/hold-load-lock.sh uv run pytest -n auto -m browser ui/tests/browser/test_kiosks.py
    ''')

# A D101 run by node id on Postgres, as #390's body quotes the form.
NODE_IDS = ('      tools/pytest-under-load.sh --postgres -m browser -n 4 --count 5 '
            'ui/tests/browser/test_a.py::test_one ui/tests/browser/test_a.py::test_two\n')


def junit(tests, failures=0, errors=0, skipped=0):
    """A junit file with the testsuites header pytest writes."""
    return ('<?xml version="1.0" encoding="utf-8"?><testsuites name="pytest tests">'
            f'<testsuite name="pytest" errors="{errors}" failures="{failures}" '
            f'skipped="{skipped}" tests="{tests}" time="1.0"></testsuite></testsuites>')


class Plan(unittest.TestCase):
    def test_a_25_count_splits_into_5_shards_of_5_in_each_font(self):
        plan = TOOL.plan(MASTER_KIOSKS)
        self.assertEqual([(c['font'], c['count']) for c in plan['commands']],
                         [(None, 25), ('DejaVu Sans', 25)])
        self.assertEqual([(s['command'], s['font'], s['count']) for s in plan['shards']],
                         [(0, '', 5)] * 5 + [(1, 'DejaVu Sans', 5)] * 5)
        self.assertEqual(plan['shards'][0]['args'],
                         ['-m', 'browser', '-n', '4', '--count', '5',
                          'ui/tests/browser/test_kiosks.py'])
        self.assertEqual(len({s['name'] for s in plan['shards']}), 10)
        self.assertEqual(plan['skipped'], [])

    def test_the_d133_once_run_is_skipped_with_its_reason(self):
        plan = TOOL.plan(D133_KIOSKS)
        self.assertEqual([c['font'] for c in plan['commands']], [None])
        self.assertEqual(len(plan['shards']), 5)
        [skip] = plan['skipped']
        self.assertIn('tools/hold-load-lock.sh uv run pytest', skip['line'])
        self.assertIn('D133', skip['why'])

    def test_a_hand_off_s_no_load_line_is_skipped_with_its_reason(self):
        """D138's hand-off browser lines start with pytest-under-load.sh, but
        run once with no load: CI's load run shards none of them."""
        text = D133_KIOSKS + textwrap.dedent('''\
            Run from server/ (start a run longer than a minute in the background):
              tools/pytest-under-load.sh --no-load -n auto -m browser ui/tests/browser/test_kiosks.py
              tools/pytest-under-load.sh --no-load --postgres -n auto -m browser ui
              DERBYNET_BROWSER_FONT="DejaVu Sans" tools/pytest-under-load.sh --no-load -n auto -m browser ui
            ''')
        plan = TOOL.plan(text)
        self.assertEqual([c['font'] for c in plan['commands']], [None])
        self.assertEqual(len(plan['shards']), 5)
        no_load = [s for s in plan['skipped'] if '--no-load' in s['line']]
        self.assertEqual(len(no_load), 3)
        for skip in no_load:
            self.assertIn('D138', skip['why'])

    def test_a_webkit_twin_is_skipped_to_run_locally(self):
        """CI load installs Chromium alone, so affected-tests' D150 twin
        plans no shard."""
        webkit = ('      tools/dev.sh --lock --pg tools/pytest-under-load.sh --postgres '
                  '--browser webkit -m browser -n 4 --count 25 ui/tests/browser/test_a.py\n'
                  '      tools/pytest-under-load.sh -m browser --browser=webkit --count 5 '
                  'ui/tests/browser/test_a.py\n')
        plan = TOOL.plan(MASTER_KIOSKS + webkit
                         + '      tools/pytest-under-load.sh --browser chromium -m browser '
                         '--count 5 ui/tests/browser/test_a.py\n')
        self.assertEqual([c['count'] for c in plan['commands']], [25, 25, 5])
        self.assertEqual([s['line'] for s in plan['skipped']],
                         [line.strip() for line in webkit.splitlines()])
        for skip in plan['skipped']:
            self.assertEqual(skip['why'], TOOL.WEBKIT_LOCAL)
            self.assertIn('locally only', skip['why'])
        done = run_tool('plan', stdin=MASTER_KIOSKS + webkit)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(json.loads(done.stdout)['skipped']), 2)
        self.assertEqual(done.stderr, '2 --browser webkit command(s) run locally only: '
                         'CI load installs Chromium alone (D150)\n')
        self.assertEqual(run_tool('plan', stdin=MASTER_KIOSKS).stderr, '')

    def test_a_no_load_after_the_first_pytest_argument_is_pytest_s(self):
        """The script reads --no-load only among its own options, before the
        first pytest argument: after it, the line stays a load command."""
        plan = TOOL.plan('  tools/pytest-under-load.sh --postgres -m browser '
                         '--count 5 x.py --no-load\n'
                         '  tools/pytest-under-load.sh --loops 4 --no-load x.py\n'
                         '  tools/pytest-under-load.sh --flake-ticket --postgres --no-load x.py\n')
        self.assertEqual([c['count'] for c in plan['commands']], [5])
        self.assertEqual([s['line'].split(' x.py')[0] for s in plan['skipped']],
                         ['tools/pytest-under-load.sh --loops 4 --no-load',
                          'tools/pytest-under-load.sh --flake-ticket --postgres --no-load'])

    def test_the_dev_wrapper_before_the_script_is_left_to_the_runner(self):
        """affected-tests prints each load line through the dev wrapper
        (D146, #551), `--pg` with `--postgres`; the runner runs the script
        itself, with the same arguments."""
        plan = TOOL.plan(
            '      tools/dev.sh --lock tools/pytest-under-load.sh -m browser -n 4 '
            '--count 5 ui/tests/browser/test_a.py\n'
            '      DERBYNET_BROWSER_FONT="DejaVu Sans" tools/dev.sh --lock '
            'tools/pytest-under-load.sh -m browser -n 4 --count 5 ui/tests/browser/test_a.py\n'
            '      tools/dev.sh --lock --pg tools/pytest-under-load.sh --postgres -m browser '
            '-n 4 --count 5 ui/tests/browser/test_b.py\n'
            '  tools/dev.sh --lock tools/pytest-under-load.sh --no-load -n auto -m browser ui\n')
        self.assertEqual([(c['font'], c['count']) for c in plan['commands']],
                         [(None, 5), ('DejaVu Sans', 5), (None, 5)])
        self.assertEqual([s['args'][:2] for s in plan['shards']],
                         [['-m', 'browser'], ['-m', 'browser'], ['--postgres', '-m']])
        [skip] = plan['skipped']
        self.assertIn('D138', skip['why'])

    def test_a_wrapper_shape_affected_tests_never_prints_is_no_load_command(self):
        for line in ('tools/dev.sh --lock --pg tools/pytest-under-load.sh --count 5 x.py',
                     'tools/dev.sh --lock tools/pytest-under-load.sh --postgres --count 5 x.py',
                     'tools/dev.sh tools/pytest-under-load.sh --count 5 x.py',
                     'tools/dev.sh --pg --lock tools/pytest-under-load.sh --postgres x.py',
                     'tools/dev.sh --lock --gh tools/pytest-under-load.sh --count 5 x.py'):
            with self.subTest(line=line):
                self.assertIsNone(TOOL.parse_line(line))

    def test_shard_counts_sum_to_the_command_count(self):
        for total, per, counts in ((25, 5, [5] * 5), (5, 5, [5]), (7, 5, [4, 3]),
                                   (2, 1, [1, 1]), (1, 5, [1])):
            with self.subTest(total=total, per=per):
                self.assertEqual(TOOL.split_count(total, per), counts)
                self.assertEqual(sum(counts), total)

    def test_node_ids_postgres_and_the_flake_flag_stay_in_each_shard(self):
        plan = TOOL.plan(NODE_IDS, per_shard=2, flake_ticket=True)
        self.assertEqual([s['count'] for s in plan['shards']], [2, 2, 1])
        self.assertEqual(plan['shards'][2]['args'],
                         ['--flake-ticket', '--postgres', '-m', 'browser', '-n', '4',
                          '--count', '1', 'ui/tests/browser/test_a.py::test_one',
                          'ui/tests/browser/test_a.py::test_two'])

    def test_a_trial_count_replaces_each_commands_count(self):
        plan = TOOL.plan(MASTER_KIOSKS + '  tools/pytest-under-load.sh -m browser x.py\n',
                         per_shard=1, trial_count=2)
        self.assertEqual([c['count'] for c in plan['commands']], [2, 2, 2])
        self.assertEqual([s['count'] for s in plan['shards']], [1] * 6)
        self.assertEqual(plan['shards'][0]['args'],
                         ['-m', 'browser', '-n', '4', '--count', '1',
                          'ui/tests/browser/test_kiosks.py'])
        self.assertEqual(plan['shards'][4]['args'], ['-m', 'browser', 'x.py', '--count', '1'])

    def test_a_command_with_no_count_runs_once_in_one_shard(self):
        plan = TOOL.plan('  tools/pytest-under-load.sh -m browser x.py\n')
        self.assertEqual([c['count'] for c in plan['commands']], [1])
        self.assertEqual([(s['count'], s['args']) for s in plan['shards']],
                         [(1, ['-m', 'browser', 'x.py'])])

    def test_a_prose_mention_or_a_quoted_command_is_no_load_command(self):
        text = ('Run tools/pytest-under-load.sh in the background\n'
                '  echo tools/pytest-under-load.sh --count 25 x.py\n'
                '  uv run pytest -n auto -m browser ui\n')
        with self.assertRaisesRegex(ValueError, r'no load command: .*\(2 skipped\)'):
            TOOL.plan(text)

    def test_a_plan_of_no_shard_is_refused_with_the_local_command(self):
        """#529's flake ticket changed tests/test_mutate.py, no browser test:
        the run planned nothing and its summary job failed on a missing plan.json."""
        text = 'Repeats under load: no browser test file changed.\n'
        local = ('run locally: tools/pytest-under-load.sh{} -n 8 --count N '
                 'FILE, adding --postgres when it failed on Postgres, with the log pasted in the PR')
        with self.assertRaisesRegex(ValueError, r'\(0 skipped\), so CI load has nothing') as caught:
            TOOL.plan(text)
        self.assertIn(local.format(''), str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            TOOL.plan(text, flake_ticket=True)
        self.assertIn(local.format(' --flake-ticket'), str(caught.exception))
        with self.assertRaisesRegex(ValueError, r'\(1 skipped\)'):
            TOOL.plan(D133_KIOSKS.splitlines(keepends=True)[-1])

    def test_workers_replace_the_n_of_each_command(self):
        plan = TOOL.plan(MASTER_KIOSKS + NODE_IDS, workers=8)
        self.assertEqual({tuple(s['args'][:5]) for s in plan['shards']},
                         {('-m', 'browser', '-n', '8', '--count'),
                          ('--postgres', '-m', 'browser', '-n', '8')})

    def test_a_script_from_before_d122_fails_a_flake_ticket_plan(self):
        old = 'case "$1" in\n    --loops) LOOPS=$2; shift 2 ;;\n'
        new = old + '    --flake-ticket) FLAKE_TICKET=--flake-ticket; shift ;;\n'
        with self.assertRaisesRegex(ValueError, r'no --flake-ticket \(D122\).*merge master'):
            TOOL.plan(NODE_IDS, flake_ticket=True, script_text=old)
        for script in (new, None):
            plan = TOOL.plan(NODE_IDS, flake_ticket=True, script_text=script)
            self.assertTrue(all(s['args'][0] == '--flake-ticket' for s in plan['shards']))
        plan = TOOL.plan(NODE_IDS, script_text=old)
        self.assertNotIn('--flake-ticket', plan['shards'][0]['args'])

    def test_more_than_256_shards_are_refused(self):
        line = '  tools/pytest-under-load.sh -m browser --count {} x.py\n'
        self.assertEqual(len(TOOL.plan(line.format(256), per_shard=1)['shards']), 256)
        with self.assertRaisesRegex(ValueError, '257 shards, more than the 256 jobs'):
            TOOL.plan(line.format(257), per_shard=1)


class Inputs(unittest.TestCase):
    SHA = '0123456789abcdef0123456789abcdef01234567'

    def test_good_inputs_print_github_output_lines_with_the_default_loops(self):
        self.assertEqual(TOOL.inputs(self.SHA, '', ''),
                         [f'sha={self.SHA}', 'loops_per_cpu=2', 'workers='])
        self.assertEqual(TOOL.inputs(self.SHA, '1', '99'),
                         [f'sha={self.SHA}', 'loops_per_cpu=1', 'workers=99'])

    def test_each_wrong_input_is_refused(self):
        for sha, loops, workers, why in (
                (self.SHA[:39], '', '', 'sha must be a full 40-character SHA'),
                (self.SHA + '0', '', '', 'sha must be'),
                (self.SHA.upper(), '', '', 'sha must be'),
                ('origin/master', '', '', 'sha must be'),
                (self.SHA, '0', '', 'loops_per_cpu must be a whole number from 1 to 99'),
                (self.SHA, '100', '', 'loops_per_cpu must be'),
                (self.SHA, '1.5', '', 'loops_per_cpu must be'),
                (self.SHA, '', '0', 'workers must be a whole number from 1 to 99'),
                (self.SHA, '', '4 -x', 'workers must be')):
            with self.subTest(sha=sha, loops=loops, workers=workers):
                with self.assertRaisesRegex(ValueError, why):
                    TOOL.inputs(sha, loops, workers)


class Font(unittest.TestCase):
    def test_only_a_default_font_shard_without_noto_sans_is_refused(self):
        self.assertIsNone(TOOL.font_error('', 'Noto Sans'))
        self.assertIsNone(TOOL.font_error('DejaVu Sans', 'DejaVu Sans'))
        self.assertEqual(TOOL.font_error('', 'DejaVu Sans'),
                         "the default font is 'DejaVu Sans', not Noto Sans as on the laptop")


class Sample(unittest.TestCase):
    def test_it_samples_until_a_sigterm_ends_it_with_0_and_starts_no_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'loadavg.log'
            proc = subprocess.Popen([sys.executable, '-I', str(CI_LOAD), 'sample', str(log),
                                     '--every', '0.05'])
            self.addCleanup(proc.kill)
            deadline = time.monotonic() + 10
            while (not log.exists() or len(log.read_text().splitlines()) < 2) \
                    and time.monotonic() < deadline:
                time.sleep(0.05)
            children = Path(f'/proc/{proc.pid}/task/{proc.pid}/children').read_text()
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=10), 0)
            lines = log.read_text().splitlines()
        self.assertEqual(children, '')
        self.assertGreaterEqual(len(lines), 2)
        for line in lines:
            self.assertRegex(line, r'^\d\d:\d\d:\d\d \d+\.\d\d \d+\.\d\d \d+\.\d\d \d+/\d+ \d+$')


class Workflow(unittest.TestCase):
    SHA = 'a' * 40
    DEFAULTS = {'sha': SHA, 'base': 'origin/master', 'files': '', 'flake_ticket': False,
                'per_shard': '5', 'count': '', 'loops_per_cpu': '', 'workers': ''}
    CHANGED = {'base': 'HEAD~1', 'files': 'x.py', 'flake_ticket': True, 'per_shard': '1',
               'count': '1', 'loops_per_cpu': '1', 'workers': '1'}

    @staticmethod
    def names():
        text = WORKFLOW.read_text()
        dispatch = text[text.index('  workflow_dispatch:'):text.index('\npermissions:')]
        return re.findall(r'^      (\w+):$', dispatch, re.M)

    @staticmethod
    def run_name(**changed):
        """The run's name as GitHub's expression gives it for the inputs,
        by Python's own `and`, `or` and `!=`, which pick the same operand
        for the strings and booleans the inputs hold."""
        text = WORKFLOW.read_text()
        expression = ' '.join(text[text.index('run-name: >-') + len('run-name: >-'):
                                   text.index('\non:')].split())
        expression = expression.removeprefix('${{').removesuffix('}}')
        expression = expression.replace('&&', ' and ').replace('||', ' or ')

        def fmt(template, *values):
            return template.format(*(str(v).lower() if isinstance(v, bool) else v
                                     for v in values))
        values = types.SimpleNamespace(**{**Workflow.DEFAULTS, **changed})
        return eval(expression, {'__builtins__': {}}, {'format': fmt, 'inputs': values})

    def test_the_inputs_are_the_ones_the_name_is_checked_for(self):
        self.assertEqual(self.names(), list(self.DEFAULTS))
        self.assertEqual(self.CHANGED.keys(), self.DEFAULTS.keys() - {'sha'})

    def test_the_default_run_is_named_plain_and_at_the_sha(self):
        self.assertEqual(self.run_name(), f'CI load at {self.SHA}')

    def test_the_shard_size_keeps_the_plain_name(self):
        """The shards' counts still sum to each command's."""
        self.assertEqual(self.run_name(per_shard='1'), f'CI load at {self.SHA}')

    def test_a_flake_ticket_run_is_named_for_it_and_is_no_trial(self):
        """A whole-file repeat with --flake-ticket is the evidence D101 asks of
        a flake ticket, so pr-evidence accepts this name."""
        self.assertEqual(self.run_name(flake_ticket=True), f'CI load at {self.SHA} (flake ticket)')

    def test_each_input_that_changes_what_runs_makes_a_trial_even_for_a_flake_ticket(self):
        for name in ('base', 'files', 'count', 'loops_per_cpu', 'workers'):
            for flake_ticket in (False, True):
                with self.subTest(name=name, flake_ticket=flake_ticket):
                    title = self.run_name(**{name: self.CHANGED[name]}, flake_ticket=flake_ticket)
                    self.assertTrue(title.startswith(f'CI load trial at {self.SHA} ('), title)
                    self.assertIn(f'flake ticket {str(flake_ticket).lower()};', title)


# A line that installs a browser test's dependency on a runner: a package,
# a browser, a copied or downloaded binary.
INSTALLS = re.compile(
    r'playwright install|\bapt(?:-get)?\b.*\binstall\b|\bdpkg\s+-i\b|\bsnap\s+install\b'
    r'|\b(?:curl|wget)\b|\btar\s|docker (?:cp|create)')
# A line that runs the script, as a step's `run:` or a line of its block,
# with its arguments; an echo or a comment that names it runs nothing.
RUNS_SCRIPT = re.compile(
    r'^\s*(?:-\s+)?(?:run:\s*)?bash\s+"?(?:\$GITHUB_WORKSPACE/)?(?:tools/)?'
    r'\.github/browser-deps\.sh"?(?P<args>(?:\s+\S+)*)\s*$')


def job_lines(text, job):
    """The lines of `job` under `jobs:` in a workflow's text, its comments
    left out: from its `  <job>:` line to the next line at that indent."""
    lines = text.splitlines()
    start = lines.index(f'  {job}:')
    end = next((i for i in range(start + 1, len(lines))
                if re.match(r'  \S', lines[i])), len(lines))
    return [line for line in lines[start:end] if not line.lstrip().startswith('#')]


def installs_outside_the_script(text, job):
    """The arguments of each line of `job` that runs .github/browser-deps.sh
    (RUNS_SCRIPT), and each line of it that installs a browser test's
    dependency itself (INSTALLS)."""
    lines = job_lines(text, job)
    return ([m['args'].split() for m in map(RUNS_SCRIPT.match, lines) if m],
            [line.strip() for line in lines if INSTALLS.search(line)])


class BrowserDependencies(unittest.TestCase):
    """ci-load's shards run what server.yml's ui job runs, so each installs
    the browser tests' dependencies through .github/browser-deps.sh and
    nothing else. The shards had installed Chromium alone, and every test of
    #750's flake-ticket load run errored for want of mediamtx (#750 retro).
    The ui job passes `--require`, since its head always has the pins; the
    shards skip a pin an older head lacks (PR 754's review)."""

    def test_the_ui_job_and_the_shards_install_through_the_script_alone(self):
        server = WORKFLOW.with_name('server.yml').read_text()
        self.assertEqual(
            {'ui': installs_outside_the_script(server, 'ui'),
             'shard': installs_outside_the_script(WORKFLOW.read_text(), 'shard')},
            {'ui': ([['--require']], []), 'shard': ([['fonts-noto-core']], [])})

    def test_an_install_beside_the_script_or_no_script_is_found(self):
        text = textwrap.dedent('''\
            jobs:
              ui:
                steps:
                  # uv run playwright install chromium, in a comment
                  - run: bash .github/browser-deps.sh --require
                  - run: sudo apt-get install -y ffmpeg
              shard:
                steps:
                  - run: echo bash .github/browser-deps.sh
                  - run: uv run playwright install --with-deps chromium
                  - run: sudo docker cp "$id:/mediamtx" /usr/local/bin/mediamtx
                  - run: |
                      sudo apt -y install xvfb
                      sudo dpkg -i ffmpeg.deb
                      sudo snap install ffmpeg
                      curl -L https://example.org/mediamtx.tar.gz -o m.tgz
                      tar xzf m.tgz
              summary:
                steps:
                  - run: |
                      bash "$GITHUB_WORKSPACE/tools/.github/browser-deps.sh"
                      uv run python manage.py build_timer
            ''')
        self.assertEqual(installs_outside_the_script(text, 'ui'),
                         ([['--require']], ['- run: sudo apt-get install -y ffmpeg']))
        self.assertEqual(installs_outside_the_script(text, 'shard'), ([], [
            '- run: uv run playwright install --with-deps chromium',
            '- run: sudo docker cp "$id:/mediamtx" /usr/local/bin/mediamtx',
            'sudo apt -y install xvfb',
            'sudo dpkg -i ffmpeg.deb',
            'sudo snap install ffmpeg',
            'curl -L https://example.org/mediamtx.tar.gz -o m.tgz',
            'tar xzf m.tgz']))
        self.assertEqual(installs_outside_the_script(text, 'summary'), ([[]], []))


class Summary(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', str(self.dir)]))
        self.plan = TOOL.plan(MASTER_KIOSKS)

    def shard(self, name, status, junit_text):
        folder = self.dir / name
        folder.mkdir()
        (folder / 'status').write_text(f'{status}\n')
        (folder / 'junit.xml').write_text(junit_text)

    def all_pass(self):
        for s in self.plan['shards']:
            self.shard(s['name'], 0, junit(240))

    def test_all_shards_passing_passes_and_names_head_commands_and_totals(self):
        self.all_pass()
        text, failed = TOOL.summary(self.plan, self.dir, 'a' * 40)
        self.assertFalse(failed)
        self.assertIn(f'## CI load at {"a" * 40}', text)
        for command in self.plan['commands']:
            self.assertIn(f'`{command["line"]}`', text)
        self.assertEqual(text.count('| total | 25 | | 1200 | 0 | 0 | 0 |'), 2)
        self.assertIn('Result: passed', text)
        self.assertIn('until the owner amends D85', text)
        self.assertIn('Count 25, font default (Noto Sans, as the laptop).', text)
        self.assertIn('Count 25, font DejaVu Sans.', text)

    def test_one_failing_shard_fails_the_run(self):
        self.all_pass()
        name = self.plan['shards'][3]['name']
        (self.dir / name / 'status').write_text('1\n')
        (self.dir / name / 'junit.xml').write_text(junit(240, failures=1))
        text, failed = TOOL.summary(self.plan, self.dir, 'b' * 40)
        self.assertTrue(failed)
        self.assertIn(f'| {name} | 5 | 1 | 240 | 1 | 0 | 0 |', text)
        self.assertIn('Result: failed', text)

    def test_a_shard_that_left_no_status_fails_the_run(self):
        self.all_pass()
        subprocess.run(['rm', '-rf', str(self.dir / self.plan['shards'][9]['name'])])
        text, failed = TOOL.summary(self.plan, self.dir, 'c' * 40)
        self.assertTrue(failed)
        self.assertIn('| none | no junit |', text)

    def test_the_exit_code_decides_not_junit(self):
        """D122 can exit 0 on a run whose junit holds failures."""
        self.all_pass()
        name = self.plan['shards'][0]['name']
        (self.dir / name / 'junit.xml').write_text(junit(240, failures=2))
        _text, failed = TOOL.summary(self.plan, self.dir, 'd' * 40)
        self.assertFalse(failed)

    def test_skipped_lines_are_named_in_the_summary(self):
        plan = TOOL.plan(D133_KIOSKS)
        for s in plan['shards']:
            self.shard(s['name'], 0, junit(240))
        text, _failed = TOOL.summary(plan, self.dir, 'f' * 40)
        self.assertIn('Skipped `DERBYNET_BROWSER_FONT="DejaVu Sans" tools/hold-load-lock.sh', text)


def run_tool(*argv, stdin=''):
    return subprocess.run([sys.executable, '-I', str(CI_LOAD), *argv],
                          input=stdin, capture_output=True, text=True)


class CommandLine(unittest.TestCase):
    def test_plan_takes_each_option(self):
        done = run_tool('plan', '--per-shard', '2', '--count', '3', '--flake-ticket',
                        stdin=MASTER_KIOSKS)
        self.assertEqual(done.returncode, 0, done.stderr)
        shards = json.loads(done.stdout)['shards']
        self.assertEqual([s['count'] for s in shards], [2, 1, 2, 1])
        self.assertEqual(shards[0]['args'][:1], ['--flake-ticket'])
        self.assertEqual(run_tool('plan', stdin=MASTER_KIOSKS).returncode, 0)

    def test_a_count_or_shard_size_below_1_and_a_wrong_action_are_refused(self):
        for argv in (('plan', '--per-shard', '0'), ('plan', '--count', '0'),
                     ('plan', '--per-shard'), ('summary', 'plan.json', 'dir'), ('sum',),
                     ('plan', '--flake')):
            with self.subTest(argv=argv):
                done = run_tool(*argv, stdin=MASTER_KIOSKS)
                self.assertEqual(done.returncode, 2, done.stdout)
                self.assertIn('usage:', done.stderr)

    def test_inputs_font_and_plan_print_an_error_line_and_exit_1(self):
        sha = '0' * 40
        done = run_tool('inputs', sha, '', '8')
        self.assertEqual((done.returncode, done.stdout),
                         (0, f'sha={sha}\nloops_per_cpu=2\nworkers=8\n'))
        for argv, stdin, why in (
                (('inputs', 'HEAD', '', ''), '', "::error::sha must be a full 40-character SHA, not 'HEAD'"),
                (('font', '', 'DejaVu Sans'), '', '::error::the default font is'),
                (('plan', '--per-shard', '1'),
                 '  tools/pytest-under-load.sh -m browser --count 257 x.py\n',
                 '::error::257 shards'),
                (('plan', '--flake-ticket'), 'Repeats under load: no browser test file changed.\n',
                 '::error::no load command')):
            with self.subTest(argv=argv):
                done = run_tool(*argv, stdin=stdin)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn(why, done.stdout)
        done = run_tool('font', '', 'Noto Sans')
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("fc-match sans-serif: Noto Sans; the command's font: default", done.stdout)
        done = run_tool('font', 'DejaVu Sans', 'DejaVu Sans')
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("fc-match sans-serif: DejaVu Sans; the command's font: DejaVu Sans",
                      done.stdout)

    def test_plan_takes_workers_and_the_heads_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'pytest-under-load.sh'
            script.write_text('case "$1" in\n')
            done = run_tool('plan', '--workers', '2', '--script', str(script), stdin=NODE_IDS)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout)['shards'][0]['args'][:5],
                             ['--postgres', '-m', 'browser', '-n', '2'])
            done = run_tool('plan', '--flake-ticket', '--script', str(script), stdin=NODE_IDS)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn('::error::this head\'s pytest-under-load.sh has no --flake-ticket (D122)',
                      done.stdout)
        self.assertIn('merge master into the branch first', done.stdout)

    def test_summary_exits_0_when_every_shard_passed(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = TOOL.plan(MASTER_KIOSKS)
            (Path(tmp) / 'plan.json').write_text(json.dumps(plan))
            for s in plan['shards']:
                (Path(tmp) / s['name']).mkdir()
                (Path(tmp) / s['name'] / 'status').write_text('0\n')
            done = run_tool('summary', str(Path(tmp) / 'plan.json'), tmp, '0' * 40)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('Result: passed', done.stdout)

    def test_plan_reads_stdin_and_summary_exits_1_on_a_failure(self):
        done = subprocess.run([sys.executable, '-I', str(CI_LOAD), 'plan'],
                              input=MASTER_KIOSKS, capture_output=True, text=True, check=True)
        plan = json.loads(done.stdout)
        self.assertEqual(len(plan['shards']), 10)
        with tempfile.TemporaryDirectory() as tmp:
            plan_file = Path(tmp) / 'plan.json'
            plan_file.write_text(done.stdout)
            summed = subprocess.run([sys.executable, '-I', str(CI_LOAD), 'summary',
                                     str(plan_file), tmp, '0' * 40],
                                    capture_output=True, text=True)
        self.assertEqual(summed.returncode, 1, summed.stderr)
        self.assertIn('Result: failed', summed.stdout)


if __name__ == '__main__':
    unittest.main()
