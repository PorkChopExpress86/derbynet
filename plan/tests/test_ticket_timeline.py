"""plan/notes/ticket_timeline.py records each test's start, end, worker and
phases as a pytest plugin, and its summary says where a run's time went
(#550). The hooks are called in process, as pytest calls them, since the
plan tests run with no pytest.

Run: python3 -I -m unittest discover -s plan/tests
"""
import gc
import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import k_patterns  # noqa: F401  a -k that matches no test is refused

SCRIPT = Path(__file__).resolve().parents[1] / 'notes' / 'ticket_timeline.py'
DRIVER = SCRIPT.with_name('ticket-time.sh')


def module(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


timeline = module(SCRIPT)
probe = module(SCRIPT.with_name('interpreter_probe.py'))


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

    def test_a_session_leaves_no_file_open(self):
        """#550's review: each process's file raised a ResourceWarning."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            self.run_session('gw0', 'load', [('t.py::a', [report('t.py::a', 'call', 1.0)])])
            timeline._REC = None
            gc.collect()
        self.assertEqual([w for w in caught if issubclass(w.category, ResourceWarning)], [])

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
        # OUT's parents are made, as var/ticket-time/ in a fresh clone (#550's review).
        out = Path(tempfile.mkdtemp()) / 'var' / 'ticket-time' / 'run'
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

    def others(self, docker, command=('true',)):
        """result's `others` line and load.log's line count for one run of
        `command`, with `docker` as the docker on PATH and t608a as this
        run's prefix."""
        bin_dir = Path(tempfile.mkdtemp())
        (bin_dir / 'docker').write_text('#!/bin/sh\n' + docker)
        (bin_dir / 'docker').chmod(0o755)
        out = Path(tempfile.mkdtemp()) / 'run'
        run = subprocess.run(
            ['bash', str(DRIVER), str(out), *command], cwd=DRIVER.parent,
            capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
            env={**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}',
                 'DERBYNET_TEST_PREFIX': 't608a'})
        self.assertEqual(run.returncode, 0, run.stderr)
        result = dict(line.split(' ', 1) for line in (out / 'result').read_text().splitlines())
        return result['others'], len((out / 'load.log').read_text().splitlines())

    def test_it_names_the_dev_containers_of_other_prefixes(self):
        """#550 retro: two of #608's timed runs overlapped #550's t550c
        dev.sh runs, found only by a `docker ps` run by hand."""
        self.assertEqual(self.others(
            'printf "%s\\n" t550c-dev-41 plex t608a-dev-7 t608a-dev-pg-7 t550c-dev-pg-41 '
            't550c-dev:abc t608-dev-9\n')[0],
            't550c-dev-41,t550c-dev-pg-41,t608-dev-9')

    def test_with_no_other_prefix_running_it_says_none_and_samples_on(self):
        """A sample that matches no container left the sampler running: a
        grep with no match, under set -e, ended it after one sample."""
        self.assertEqual(self.others('printf "%s\\n" t608a-dev-7 plex\n', ('sleep', '11')),
                         ('none', 2))

    def test_a_docker_it_cannot_read_is_said_unread(self):
        self.assertEqual(self.others('exit 1\n')[0], 'unread')

    def test_a_command_that_ends_before_the_first_sample_still_reads_docker(self):
        """#612's review: `true` ended before the sampler's first `others`
        sample, and result said `none` beside another prefix's run. The
        docker here lists no container at its first call, and the command
        reads a fifo that call holds open until it has removed it, so the
        command ends only after the sampler's call, and only the read after
        the command's end names t550c-dev-41. #633: a first call told by a
        marker file let the sampler's call and that read both find it
        missing under load, and both listed nothing."""
        gate = Path(tempfile.mkdtemp()) / 'gate'
        os.mkfifo(gate)
        self.assertEqual(self.others(
            f'[ ! -p {gate} ] || {{ exec 3>{gate}; rm {gate}; exit 0; }}\n'
            'printf "%s\\n" t550c-dev-41\n', ('timeout', '20', 'cat', str(gate)))[0],
            't550c-dev-41')

    def test_a_docker_that_hangs_is_said_unread_within_its_timeout(self):
        """#612's review: a hung `docker ps` stalled the sampler."""
        started = time.monotonic()
        self.assertEqual(self.others('exec sleep 300\n')[0], 'unread')
        self.assertLess(time.monotonic() - started, 30)

    def start(self, out, command):
        """The driver running bash COMMAND, in a session of its own, once
        COMMAND has printed `started`. Its docker lists no container, so
        others.log holds no sample."""
        bin_dir = Path(tempfile.mkdtemp())
        (bin_dir / 'docker').write_text('#!/bin/sh\n')
        (bin_dir / 'docker').chmod(0o755)
        driver = subprocess.Popen(
            ['bash', str(DRIVER), str(out), 'bash', '-c', command],
            cwd=DRIVER.parent, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, start_new_session=True,
            env={**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}'})
        self.addCleanup(lambda: os.killpg(driver.pid, signal.SIGKILL)
                        if session_pids(driver.pid) else None)
        wait_for(lambda: 'started' in read(out / 'run.log'), 30)
        self.assertIn('started', read(out / 'run.log'))
        self.assertIn(driver.pid, session_pids(driver.pid))
        return driver

    def assert_none_left(self, sid, grace):
        wait_for(lambda: not session_pids(sid), grace)
        self.assertEqual(session_pids(sid), [])

    def test_a_sigterm_leaves_no_child_running(self):
        """#550's review: a SIGTERM skipped the EXIT trap, and the load
        sampler and the timed command ran on."""
        out = Path(tempfile.mkdtemp()) / 'run'
        driver = self.start(out, 'echo started; sleep 300 & sleep 300')
        driver.send_signal(signal.SIGTERM)
        self.assertEqual(driver.wait(timeout=30), 143)
        self.assert_none_left(driver.pid, 5)

    def test_a_second_sigterm_does_not_cut_the_stop_short(self):
        """#550's re-review: a second SIGTERM while COMMAND stopped ended
        the script at once; COMMAND ran on and the fifo stayed in OUT.
        COMMAND here takes 4 s to stop, and 1 s after the script exits is
        far less."""
        out = Path(tempfile.mkdtemp()) / 'run'
        driver = self.start(out, 'trap "echo stopping; sleep 4; exit 1" TERM\n'
                                 'echo started; sleep 300 & wait')
        driver.send_signal(signal.SIGTERM)
        wait_for(lambda: 'stopping' in read(out / 'run.log'), 30)
        self.assertIn('stopping', read(out / 'run.log'))
        driver.send_signal(signal.SIGTERM)
        self.assertEqual(driver.wait(timeout=30), 143)
        self.assert_none_left(driver.pid, 1)
        self.assertEqual(sorted(os.listdir(out)),
                         ['load.log', 'others.log', 'run.log', 'timeline'])

    def test_a_sigkill_to_its_group_leaves_nothing_and_the_next_run_works(self):
        """#550's re-review: COMMAND and the sampler ran in groups of their
        own, outlived a SIGKILL to the caller's group, and the sampler
        looped on."""
        out = Path(tempfile.mkdtemp()) / 'run'
        driver = self.start(out, 'echo started; sleep 300 & sleep 300')
        os.killpg(driver.pid, signal.SIGKILL)
        driver.wait(timeout=30)
        self.assert_none_left(driver.pid, 5)
        again = out.with_name('again')
        run = subprocess.run(['bash', str(DRIVER), str(again), 'echo', 'done'],
                             cwd=DRIVER.parent, capture_output=True, text=True, timeout=60,
                             stdin=subprocess.DEVNULL)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual([line.split(None, 1)[1] for line in read(again / 'run.log').splitlines()],
                         ['done'])


class InterpreterProbe(unittest.TestCase):
    def test_it_counts_the_standard_library_with_and_without_site_packages(self):
        """#550's review: the report's .py count held site-packages, and
        the standard library alone was fewer."""
        stdlib = Path(tempfile.mkdtemp())
        for name in ('json/__init__.py', 'json/__pycache__/__init__.cpython-314.pyc', 'os.py',
                     'site-packages/pip/__init__.py', 'site-packages/pip/__pycache__/x.pyc'):
            (stdlib / name).parent.mkdir(parents=True, exist_ok=True)
            (stdlib / name).write_text('')
        self.assertEqual(probe.count(stdlib), {'py': (3, 2), 'pyc': (2, 1)})

    def test_a_python_that_fails_stops_the_probe_and_is_named(self):
        self.assertEqual(probe.output([sys.executable, '-I', '-c', 'print(5)']), '5')
        with self.assertRaises(SystemExit) as stop:
            probe.output([sys.executable, '-I', '-c', 'raise SystemExit(4)'])
        self.assertIn('exited 4', str(stop.exception))
        self.assertIsInstance(probe.together('/bin/true', n=2), float)
        with self.assertRaises(SystemExit) as stop:
            probe.together('/bin/false', n=2)
        self.assertIn('exited [1, 1]', str(stop.exception))

    def test_the_script_prints_each_interpreter_s_times_and_files(self):
        folder = Path(tempfile.mkdtemp())
        pythons = []
        for name in ('open', 'shut'):
            stdlib = folder / name
            (stdlib / 'site-packages').mkdir(parents=True)
            (stdlib / 'os.py').write_text('')
            (stdlib / 'site-packages' / 'x.py').write_text('')
            # A stand-in interpreter: its standard library's folder, nothing
            # for the packages' import, and 0.5 s for each timing.
            python = folder / f'{name}-python'
            python.write_text(f'#! /bin/bash\ncase $3 in\n  *sysconfig*) echo {stdlib} ;;\n'
                              '  "import pytest"*) ;;\n  *) echo 0.5 ;;\nesac\n')
            python.chmod(0o755)
            pythons.append(str(python))
        (folder / 'shut').chmod(0o555)
        self.addCleanup((folder / 'shut').chmod, 0o755)
        run = subprocess.run([sys.executable, '-I', str(probe.__file__), '--rounds', '2', *pythons],
                             capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(run.returncode, 0, run.stderr)
        lines = run.stdout.splitlines()
        self.assertEqual(len(lines), 10)
        for python, block in zip(pythons, (lines[:5], lines[5:])):
            name = Path(python).name.split('-')[0]
            self.assertEqual(block[0], f'{python} -> {python}')
            self.assertEqual(block[1:3], ['  a 5 million step loop: 0.500 0.500',
                                          '  importing 9 standard library modules: 0.500 0.500'])
            self.assertTrue(block[3].startswith('  16 interpreters importing the test packages: '))
            self.assertEqual(len(block[3].split(': ')[1].split()), 2)
            self.assertEqual(block[4], f'  {folder / name}: 2 .py (1 outside site-packages), '
                                       '0 .pyc (0 outside site-packages), writable '
                                       + ('yes' if name == 'open' else 'no'))


def read(path):
    try:
        return path.read_text()
    except FileNotFoundError:
        return ''


def wait_for(ready, seconds):
    deadline = time.monotonic() + seconds
    while not ready() and time.monotonic() < deadline:
        time.sleep(0.1)


def session_pids(sid):
    """The processes of session sid, from /proc."""
    pids = []
    for stat in Path('/proc').glob('[0-9]*/stat'):
        try:
            fields = stat.read_text().rsplit(')', 1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if int(fields[3]) == sid and fields[0] != 'Z':
            pids.append(int(stat.parent.name))
    return pids


if __name__ == '__main__':
    unittest.main()
