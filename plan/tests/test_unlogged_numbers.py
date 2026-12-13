"""plan/bin/unlogged-numbers on #756's report to the lead, whose load
averages for probe2 no output held (#756 retro), and on the command line.

Run: python3 -I -m unittest discover -s plan/tests
"""
import importlib.machinery
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

UNLOGGED = Path(__file__).resolve().parent.parent / 'bin' / 'unlogged-numbers'


def load_tool():
    loader = importlib.machinery.SourceFileLoader('unlogged_numbers_tool', str(UNLOGGED))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


TOOL = load_tool()

# probe2.log's lines, as tools/pytest-under-load.sh printed them.
PROBE2_LOG = (
    'Load average (1, 5, 15 min): 4.91 9.36 22.28 at the start, 116.03 82.69 51.01 at the end\n'
    '================== 27 failed, 165 passed in 333.75s (0:05:33) ==================\n')
# The implementer's SendMessage of 05:02:24Z, its result line.
SENT = ('- Result: `27 failed, 165 passed in 333.75s`, load average 109.34 / 53.17 / 28.68 '
        'at the start and 99.39 / 83.11 / 51.18 at the end.\n')
# Its correction, 5 s later.
CORRECTED = ('From the script\'s own line, probe2 was 4.91 / 9.36 / 22.28 at the start and '
             '116.03 / 82.69 / 51.01 at the end.\n')


class Report(unittest.TestCase):
    def test_it_names_the_load_averages_no_log_printed(self):
        self.assertEqual(TOOL.unlogged(SENT, [PROBE2_LOG]),
                         [(1, n) for n in ('109.34', '53.17', '28.68', '99.39', '83.11', '51.18')])

    def test_the_correction_copied_from_the_log_passes(self):
        self.assertEqual(TOOL.unlogged(CORRECTED, [PROBE2_LOG]), [])

    def test_each_line_is_numbered(self):
        self.assertEqual(TOOL.unlogged(CORRECTED + SENT, [PROBE2_LOG])[0], (2, '109.34'))

    def test_a_log_number_with_more_decimals_backs_its_rounding(self):
        """The jsonl's 1-minute loads back the report's window-load range
        `57.5 to 126.0`, half up and half even; a log with fewer decimals
        backs no more."""
        log = '{"load": [57.4521484375, 23.3]}\n{"load": [125.98, 1.0]}\n{"load": [0.125]}\n'
        self.assertEqual(TOOL.unlogged('57.5 to 126.0, 0.13 and 0.12', [log]), [])
        self.assertEqual(TOOL.unlogged('57.45 and 57.46, 23.31', [log]), [(1, '57.46'), (1, '23.31')])

    def test_thousands_commas_are_dropped_on_both_sides(self):
        self.assertEqual(TOOL.unlogged('12,441,600.5 B', ['12441600.5']), [])
        self.assertEqual(TOOL.unlogged('12441600.5 B', ['12,441,600.5']), [])

    def test_a_unit_after_the_number_is_read(self):
        self.assertEqual(TOOL.report_numbers('`in 399.48s`, 0.6 %, (84.98s)'),
                         [(1, '399.48'), (1, '0.6'), (1, '84.98')])

    def test_integers_shas_urls_and_versions_are_left_out(self):
        """Only the last is read: an integer, a sha, a URL's, a dotted version,
        a word's, one after `-`, a path's and one after a colon are left out."""
        text = ('27 of 192 windows at 9669a3dd, https://example.com/runs/1.5 '
                'Caddy 2.11.9, v1.5, ubuntu-26.04, ubuntu:26.04, var/1.5/x, '
                'at 05:02:24.640Z, and 4.5 s\n')
        self.assertEqual(TOOL.report_numbers(text), [(1, '4.5')])

    def test_a_worked_number_after_an_equals_sign_is_left_out(self):
        """The working is in the report (`988 × 60 / 1000 = 59.3`); a number
        after `=` farther back on the line is still read."""
        self.assertEqual(TOOL.report_numbers('988 × 60 / 1000 = 59.3, ≈ 712.5 MiB'), [])
        self.assertEqual(TOOL.report_numbers('x = 1, then 4.25 s'), [(1, '4.25')])


class CommandLine(unittest.TestCase):
    def run_tool(self, files: dict[str, str], report='report.md', *extra):
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in files.items():
                Path(tmp, name).parent.mkdir(parents=True, exist_ok=True)
                Path(tmp, name).write_text(text)
            return subprocess.run([sys.executable, '-I', str(UNLOGGED), str(Path(tmp, report)),
                                   '--logs', tmp, *extra],
                                  capture_output=True, text=True), tmp

    def test_it_prints_each_unlogged_number_and_exits_1(self):
        result, tmp = self.run_tool({'report.md': SENT, 'probe/probe2.log': PROBE2_LOG})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines()[0], f'line 1: 109.34: in no log under {tmp}')
        self.assertEqual(len(result.stdout.splitlines()), 6)

    def test_it_exits_0_when_every_number_is_backed(self):
        """A folder with a log's suffix is read through, not as a log."""
        result, _ = self.run_tool({'report.md': CORRECTED, 'probe-756.log/probe2.log': PROBE2_LOG})
        self.assertEqual((result.returncode, result.stdout), (0, ''), result.stderr)

    def test_a_draft_a_retro_file_and_the_report_back_nothing(self):
        """A `.md` draft, a `retro-*` file, a log in a `retro-*` folder and
        the report itself, here with a log's suffix, hold the numbers and back
        none."""
        result, _ = self.run_tool({'report.txt': SENT, 'probe2.log': PROBE2_LOG,
                                   'pr-body.md': SENT, 'retro-list.log': SENT,
                                   'retro-handoff/tool-run.log': SENT}, 'report.txt')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 6)

    def test_a_saved_run_of_the_tool_backs_nothing(self):
        """Its output saved beside the logs, a second run lists the same
        numbers: in #756's retro the first run's log passed the second."""
        first, tmp1 = self.run_tool({'report.md': SENT, 'probe2.log': PROBE2_LOG})
        result, tmp2 = self.run_tool({'report.md': SENT, 'probe2.log': PROBE2_LOG,
                                      'unlogged.log': first.stdout})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.replace(tmp2, 'D'), first.stdout.replace(tmp1, 'D'))

    def test_a_jsonl_backs_a_number(self):
        result, _ = self.run_tool({'report.md': 'loads 57.5 to 126.0\n',
                                   'probe2.jsonl': '{"load": [57.4521484375]}\n{"load": [126.0]}\n'})
        self.assertEqual((result.returncode, result.stdout), (0, ''), result.stderr)

    def test_a_folder_with_no_log_exits_2(self):
        result, tmp = self.run_tool({'report.md': SENT, 'pr-body.md': PROBE2_LOG})
        self.assertEqual(result.returncode, 2)
        self.assertIn(f'no log (.log, .out, .txt, .err, .jsonl) under {tmp}', result.stderr)


if __name__ == '__main__':
    unittest.main()
