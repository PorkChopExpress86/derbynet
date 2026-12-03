"""Records and sums where a pytest run's wall-clock goes, for #550's report
(plan/notes/ticket-time-profile.md).

As a pytest plugin (`-p ticket_timeline`, with this folder on PYTHONPATH)
it writes, when DERBYNET_TIMELINE_DIR names a folder, one JSON line per
test to a file per process: the test's start and end (epoch seconds), its
xdist worker, and its setup, call and teardown times. Every process also
writes its session's start, the end of its collection and its finish. An
xdist controller writes no test lines, since its hooks see the workers'
reports late.

As a script it sums such a folder:

    server/tools/dev.sh python3 -I plan/notes/ticket_timeline.py DIR

and prints the span from the first session start to the last finish, the
time before the first test and after the last, each worker's busy and idle
seconds, the tail (from the first worker's last test to the last worker's),
the share of worker time spent in tests, and the longest tests.
"""

import json
import os
import statistics
import sys
import time
from pathlib import Path

DIR_VARIABLE = 'DERBYNET_TIMELINE_DIR'


class Recorder:
    def __init__(self, folder, worker, tests):
        self.worker = worker
        self.tests = tests
        self.file = open(Path(folder) / f'{worker}-{os.getpid()}.jsonl', 'a', buffering=1)
        self.current = {}

    def write(self, record):
        self.file.write(json.dumps(record) + '\n')

    def event(self, name, **extra):
        self.write({'event': name, 'worker': self.worker, 't': time.time(), **extra})


# The recorder of this process, or None when DERBYNET_TIMELINE_DIR is unset.
# A module global, since the logstart and logfinish hooks get no config.
_REC = None


def pytest_configure(config):
    global _REC
    folder = os.environ.get(DIR_VARIABLE)
    if not folder:
        return
    worker = os.environ.get('PYTEST_XDIST_WORKER', 'main')
    controller = worker == 'main' and getattr(config.option, 'dist', 'no') != 'no'
    _REC = Recorder(folder, worker, tests=not controller)
    _REC.event('configure')


def pytest_sessionstart(session):
    if _REC:
        _REC.event('start')


def pytest_collection_finish(session):
    if _REC:
        _REC.event('collected', items=len(session.items))


def pytest_sessionfinish(session):
    if _REC:
        _REC.event('finish')


def pytest_runtest_logstart(nodeid, location):
    if _REC and _REC.tests:
        _REC.current = {'node': nodeid, 'worker': _REC.worker, 'start': time.time()}


def pytest_runtest_logreport(report):
    if _REC and _REC.tests and _REC.current.get('node') == report.nodeid:
        _REC.current[report.when] = round(report.duration, 4)
        if report.failed or report.when == 'call':
            _REC.current['outcome'] = report.outcome


def pytest_runtest_logfinish(nodeid, location):
    if _REC and _REC.tests and _REC.current.get('node') == nodeid:
        _REC.current['end'] = time.time()
        _REC.write(_REC.current)
        _REC.current = {}


def load(folder):
    """The tests and the events of a timeline folder."""
    tests, events = [], []
    for path in sorted(Path(folder).glob('*.jsonl')):
        for line in path.read_text().splitlines():
            record = json.loads(line)
            (events if 'event' in record else tests).append(record)
    return tests, events


def summary(tests, events, longest=15):
    """The lines that say where the run's time went."""
    starts = [e['t'] for e in events if e['event'] == 'configure']
    finishes = [e['t'] for e in events if e['event'] == 'finish']
    begin, finish = min(starts), max(finishes)
    first = min(t['start'] for t in tests)
    last = max(t['end'] for t in tests)
    workers = {}
    for test in tests:
        workers.setdefault(test['worker'], []).append(test)
    lines = [
        f'tests {len(tests)}, workers {len(workers)}',
        f'span {finish - begin:.1f} s: before the first test {first - begin:.1f} s, '
        f'tests {last - first:.1f} s, after the last {finish - last:.1f} s',
    ]
    collected = {e['worker']: e['t'] for e in events if e['event'] == 'collected'}
    ends = {}
    busy_total = 0.0
    for worker, mine in sorted(workers.items()):
        busy = sum(t['end'] - t['start'] for t in mine)
        busy_total += busy
        ends[worker] = max(t['end'] for t in mine)
        setup = sum(t.get('setup', 0) for t in mine)
        lines.append(
            f'  {worker}: collected at {collected[worker] - begin:.1f} s, '
            f'{len(mine)} tests, busy {busy:.1f} s (setup {setup:.1f} s), '
            f'first {min(t["start"] for t in mine) - first:.1f} s, '
            f'last end {ends[worker] - first:.1f} s'
        )
    early = min(ends.values())
    lines.append(
        f'tail {last - early:.1f} s: the first worker ran out at {early - first:.1f} s, '
        f'the last at {last - first:.1f} s; median worker end '
        f'{statistics.median(ends.values()) - first:.1f} s'
    )
    lines.append(
        f'worker time in tests {busy_total / (len(workers) * (last - first)):.0%} '
        f'of {len(workers)} x {last - first:.1f} s'
    )
    in_tail = [t for t in tests if t['end'] > early]
    lines.append(f'tests still running after {early - first:.1f} s: {len(in_tail)}')
    lines.append(f'longest {longest} (start, seconds, worker, setup/call/teardown):')
    for test in sorted(tests, key=lambda t: t['start'] - t['end'])[:longest]:
        lines.append(
            f'  {test["start"] - first:7.1f} {test["end"] - test["start"]:6.1f} '
            f'{test["worker"]:>5} {test.get("setup", 0):.1f}/{test.get("call", 0):.1f}/'
            f'{test.get("teardown", 0):.1f} {test["node"]}'
        )
    return lines


if __name__ == '__main__':
    print('\n'.join(summary(*load(sys.argv[1]))))
