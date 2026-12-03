"""plan/notes/ticket_timeline.py records each test's start, end, worker and
phases as a pytest plugin, and its summary says where a run's time went
(#550). The hooks are called in process, as pytest calls them, since the
plan tests run with no pytest.

Run: python3 -I -m unittest discover -s plan/tests
"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import k_patterns  # noqa: F401  a -k that matches no test is refused

SCRIPT = Path(__file__).resolve().parents[1] / 'notes' / 'ticket_timeline.py'
DRIVER = SCRIPT.with_name('ticket-time.sh')
spec = importlib.util.spec_from_file_location('ticket_timeline', SCRIPT)
timeline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timeline)


def report(nodeid, when, duration, outcome='passed'):
    return SimpleNamespace(nodeid=nodeid, when=when, duration=duration, outcome=outcome,
                           failed=outcome == 'failed')


class Plugin(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        timeline._REC = None

    def run_session(self, worker, dist, reports, folder=True):
        env = {'PYTEST_XDIST_WORKER': worker} if worker else {}
        if folder:
            env['DERBYNET_TIMELINE_DIR'] = self.folder
        with mock.patch.dict(os.environ, env, clear=True):
            timeline.pytest_configure(SimpleNamespace(option=SimpleNamespace(dist=dist)))
        session = SimpleNamespace(items=['a', 'b'])
        timeline.pytest_sessionstart(session)
        timeline.pytest_collection_finish(session)
        for nodeid, phases in reports:
            timeline.pytest_runtest_logstart(nodeid, None)
            for phase in phases:
                timeline.pytest_runtest_logreport(phase)
            timeline.pytest_runtest_logfinish(nodeid, None)
        timeline.pytest_sessionfinish(session)
        return timeline.load(self.folder)

    def test_a_worker_writes_each_test_with_its_phases(self):
        tests, events = self.run_session('gw3', 'load', [
            ('t.py::a', [report('t.py::a', 'setup', 0.5), report('t.py::a', 'call', 1.0),
                         report('t.py::a', 'teardown', 0.1)]),
        ])
        self.assertEqual(len(tests), 1)
        test = tests[0]
        self.assertEqual((test['node'], test['worker'], test['outcome']), ('t.py::a', 'gw3', 'passed'))
        self.assertEqual((test['setup'], test['call'], test['teardown']), (0.5, 1.0, 0.1))
        self.assertLessEqual(test['start'], test['end'])
        self.assertEqual([e['event'] for e in events], ['configure', 'start', 'collected', 'finish'])
        self.assertEqual(events[2]['items'], 2)
        self.assertEqual({e['worker'] for e in events}, {'gw3'})

    def test_an_xdist_controller_writes_its_events_and_no_test(self):
        tests, events = self.run_session(None, 'load', [('t.py::a', [report('t.py::a', 'call', 1.0)])])
        self.assertEqual(tests, [])
        self.assertEqual([e['worker'] for e in events], ['main'] * 4)

    def test_a_run_without_xdist_writes_its_tests(self):
        tests, _ = self.run_session(None, 'no', [('t.py::a', [report('t.py::a', 'call', 1.0)])])
        self.assertEqual([(t['node'], t['worker']) for t in tests], [('t.py::a', 'main')])

    def test_with_no_folder_it_records_nothing(self):
        tests, events = self.run_session('gw0', 'load', [('t.py::a', [report('t.py::a', 'call', 1.0)])],
                                         folder=False)
        self.assertEqual((tests, events), ([], []))
        self.assertEqual(os.listdir(self.folder), [])

    def test_a_failed_setup_is_the_test_s_outcome(self):
        tests, _ = self.run_session('gw0', 'load', [
            ('t.py::a', [report('t.py::a', 'setup', 0.2, 'failed'),
                         report('t.py::a', 'teardown', 0.1)]),
        ])
        self.assertEqual(tests[0]['outcome'], 'failed')
        self.assertNotIn('call', tests[0])

    def test_a_report_of_another_test_is_not_this_test_s(self):
        tests, _ = self.run_session('gw0', 'load', [
            ('t.py::a', [report('t.py::a', 'call', 1.0), report('t.py::b', 'call', 9.0)]),
        ])
        self.assertEqual(tests[0]['call'], 1.0)


class Summary(unittest.TestCase):
    def test_it_splits_the_span_and_names_the_tail(self):
        def test(node, worker, start, end):
            return {'node': node, 'worker': worker, 'start': start, 'end': end,
                    'setup': 1.0, 'call': end - start - 1.0, 'teardown': 0.0}

        tests = [test('a', 'gw0', 100, 110), test('b', 'gw0', 110, 120), test('c', 'gw1', 100, 106)]
        events = [{'event': 'configure', 'worker': 'main', 't': 97},
                  {'event': 'configure', 'worker': 'gw0', 't': 98},
                  {'event': 'collected', 'worker': 'gw0', 't': 99},
                  {'event': 'collected', 'worker': 'gw1', 't': 99.5},
                  {'event': 'finish', 'worker': 'gw0', 't': 121},
                  {'event': 'finish', 'worker': 'main', 't': 123}]
        lines = timeline.summary(tests, events, longest=2)
        self.assertEqual(lines[:2], [
            'tests 3, workers 2',
            'span 26.0 s: before the first test 3.0 s, tests 20.0 s, after the last 3.0 s',
        ])
        self.assertEqual(lines[2], '  gw0: collected at 2.0 s, 2 tests, busy 20.0 s (setup 2.0 s), '
                                   'first 0.0 s, last end 20.0 s')
        self.assertEqual(lines[3], '  gw1: collected at 2.5 s, 1 tests, busy 6.0 s (setup 1.0 s), '
                                   'first 0.0 s, last end 6.0 s')
        self.assertEqual(lines[4], 'tail 14.0 s: the first worker ran out at 6.0 s, the last at '
                                   '20.0 s; median worker end 13.0 s')
        self.assertEqual(lines[5], 'worker time in tests 65% of 2 x 20.0 s')
        self.assertEqual(lines[6], 'tests still running after 6.0 s: 2')
        self.assertEqual([line.split()[-1] for line in lines[8:]], ['a', 'b'])

    def test_the_script_prints_the_summary_of_a_folder(self):
        folder = Path(tempfile.mkdtemp())
        (folder / 'gw0-1.jsonl').write_text(
            '{"event": "configure", "worker": "gw0", "t": 0}\n'
            '{"event": "collected", "worker": "gw0", "t": 1}\n'
            '{"node": "t.py::a", "worker": "gw0", "start": 2, "end": 5}\n'
            '{"event": "finish", "worker": "gw0", "t": 6}\n')
        run = subprocess.run([sys.executable, '-I', str(SCRIPT), str(folder)],
                             capture_output=True, text=True, timeout=60,
                             stdin=subprocess.DEVNULL)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.splitlines()[:2], [
            'tests 1, workers 1',
            'span 6.0 s: before the first test 2.0 s, tests 3.0 s, after the last 1.0 s'])


class Driver(unittest.TestCase):
    def test_it_keeps_the_status_the_stamped_output_and_the_load(self):
        out = Path(tempfile.mkdtemp()) / 'run'
        run = subprocess.run(
            ['bash', str(DRIVER), str(out), 'bash', '-c',
             'echo "$DERBYNET_TIMELINE_DIR"; echo late >&2; exit 3'],
            cwd=DRIVER.parent, capture_output=True, text=True, timeout=60,
            stdin=subprocess.DEVNULL)
        self.assertEqual(run.returncode, 3, run.stderr)
        log = (out / 'run.log').read_text().splitlines()
        self.assertEqual([line.split(None, 1)[1] for line in log],
                         [str(out / 'timeline'), 'late'])
        self.assertTrue(all(float(line.split()[0]) >= 0 for line in log))
        result = dict(line.split(' ', 1) for line in (out / 'result').read_text().splitlines())
        self.assertEqual(result['status'], '3')
        self.assertEqual(len(result['head']), 40)
        loads = (out / 'load.log').read_text().splitlines()
        self.assertEqual(result['load'].split(), [loads[0].split()[1]] * 3)


if __name__ == '__main__':
    unittest.main()
