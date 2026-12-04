"""Times what #550's report (plan/notes/ticket-time-profile.md, section 4)
says about the dev image's interpreter, for each PYTHON given, from
plan/notes/ticket-time-probes.sh's `interpreter` probe:

    python3 -I ../plan/notes/interpreter_probe.py [--rounds N] PYTHON ...

N times (3 by default), interleaved across the interpreters, each in a new
process and in wall-clock seconds: a 5 million step loop, importing nine
standard library modules, and 16 interpreters importing the test run's
packages at once. Then, once each, its standard library's .py and .pyc
files, with and without site-packages, and whether the user can write
there. A run that fails exits non-zero and names it.
"""

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

LOOP = ('import time\nt = time.perf_counter()\nfor _ in range(5_000_000):\n    pass\n'
        'print(time.perf_counter() - t)')
STDLIB = ('json', 'email.parser', 'http.client', 'decimal', 'asyncio', 'sqlite3', 'logging',
          'argparse', 'subprocess')
IMPORT = 'import time\nt = time.perf_counter()\nimport {}\nprint(time.perf_counter() - t)'
PACKAGES = 'pytest, xdist, pytest_django, pytest_playwright, playwright.sync_api, django'


def output(command):
    run = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if run.returncode:
        sys.exit(f'{command} exited {run.returncode}: {run.stderr.strip()}')
    return run.stdout.strip()


def together(python, n=16):
    """Seconds for n interpreters to import PACKAGES at once."""
    start = time.perf_counter()
    runs = [subprocess.Popen([python, '-I', '-c', f'import {PACKAGES}'], stdin=subprocess.DEVNULL)
            for _ in range(n)]
    codes = [run.wait() for run in runs]
    if any(codes):
        sys.exit(f'{python}: importing {PACKAGES} exited {codes}')
    return time.perf_counter() - start


def count(stdlib):
    """The .py and .pyc files under stdlib, each with and without
    site-packages."""
    found = {}
    for suffix in ('py', 'pyc'):
        files = list(Path(stdlib).rglob(f'*.{suffix}'))
        found[suffix] = (len(files), sum('site-packages' not in f.parts for f in files))
    return found


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('pythons', nargs='+')
    args = parser.parse_args()
    times = {python: {'loop': [], 'stdlib': [], 'together': []} for python in args.pythons}
    for _ in range(args.rounds):
        for python in args.pythons:
            times[python]['loop'].append(float(output([python, '-I', '-c', LOOP])))
            times[python]['stdlib'].append(
                float(output([python, '-I', '-c', IMPORT.format(', '.join(STDLIB))])))
            times[python]['together'].append(together(python))
    for python in args.pythons:
        stdlib = output([python, '-I', '-c', 'import sysconfig; print(sysconfig.get_path("stdlib"))'])
        print(f'{python} -> {os.path.realpath(python)}')
        for name, label in (('loop', 'a 5 million step loop'),
                            ('stdlib', f'importing {len(STDLIB)} standard library modules'),
                            ('together', '16 interpreters importing the test packages')):
            print(f'  {label}: ' + ' '.join(f'{t:.3f}' for t in times[python][name]))
        found = count(stdlib)
        print(f'  {stdlib}: {found["py"][0]} .py ({found["py"][1]} outside site-packages), '
              f'{found["pyc"][0]} .pyc ({found["pyc"][1]} outside site-packages), '
              f'writable {"yes" if os.access(stdlib, os.W_OK) else "no"}')


if __name__ == '__main__':
    main()
