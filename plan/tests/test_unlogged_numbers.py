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
# The implementer's SendMessage of 05:02:24Z, its paragraph, the log named.
SENT = ('**Fix-head probe**\n'
        '- Same command as probe1, logged to `probe2.log`.\n'
        '- Result: `27 failed, 165 passed in 333.75s`, load average 109.34 / 53.17 / 28.68 '
        'at the start and 99.39 / 83.11 / 51.18 at the end.\n')
# Its correction, 5 s later, the log named on the line.
CORRECTED = ('From the script\'s own line in probe2.log, probe2 was 4.91 / 9.36 / 22.28 at '
             'the start and 116.03 / 82.69 / 51.01 at the end.\n')
INVENTED = ('109.34', '53.17', '28.68', '99.39', '83.11', '51.18')


class Report(unittest.TestCase):
    def test_it_names_the_load_averages_the_cited_log_does_not_print(self):
        self.assertEqual(TOOL.unlogged(SENT, {'probe2.log': PROBE2_LOG}),
                         [(3, n, 'in none of probe2.log') for n in INVENTED])

    def test_the_correction_copied_from_the_log_passes(self):
        self.assertEqual(TOOL.unlogged(CORRECTED, {'probe2.log': PROBE2_LOG}), [])

    def test_a_number_whose_line_and_paragraph_name_no_log_is_its_own_class(self):
        """Not searched in every log: a paragraph that names none, after a
        blank line, gives `names no log`, though probe2.log prints 4.91."""
        report = CORRECTED + '\nThe start was 4.91.\n'
        self.assertEqual(TOOL.unlogged(report, {'probe2.log': PROBE2_LOG}),
                         [(3, '4.91', 'names no log')])

    def test_a_line_that_names_a_log_reads_only_that_one(self):
        """The paragraph names probe2.log; the line's own `other.log` wins."""
        report = 'From probe2.log:\n- 4.91 at the start, in `other.log`\n- 9.36 then\n'
        logs = {'probe2.log': PROBE2_LOG, 'other.log': 'nothing\n'}
        self.assertEqual(TOOL.unlogged(report, logs), [(2, '4.91', 'in none of other.log')])

    def test_a_cited_name_that_is_no_log_says_so(self):
        """Alone, and beside a log that exists, which still backs 4.91."""
        logs = {'probe2.log': PROBE2_LOG}
        self.assertEqual(TOOL.unlogged('4.91 in probe9.log\n', logs),
                         [(1, '4.91', 'cites probe9.log, which is no log under the folders')])
        self.assertEqual(TOOL.unlogged('probe2.log and probe9.log: 4.91, 109.34\n', logs),
                         [(1, '109.34', 'in none of probe2.log; '
                           'cites probe9.log, which is no log under the folders')])

    def test_a_cite_takes_the_log_whose_folders_match_it_most(self):
        """`var/probe-756/probe2.jsonl` is var-archive's copy, not probe-data's."""
        logs = {'probe-data/probe2.jsonl': '{"load": [4.91]}\n',
                'var-archive/probe-756/probe2.jsonl': '{"load": [57.4521484375]}\n'}
        self.assertEqual(TOOL.unlogged('`var/probe-756/probe2.jsonl`: 57.5 and 4.91\n', logs),
                         [(1, '4.91', 'in none of var-archive/probe-756/probe2.jsonl')])

    def test_a_log_whose_folders_differ_from_the_cites_matches_on_its_file_name(self):
        """`x/y/p.log` matches `q/p.log` and `z/w/p.log` alike, by `p.log`
        alone, so 4.91 in either backs it."""
        logs = {'q/p.log': '4.91\n', 'z/w/p.log': 'nothing\n'}
        self.assertEqual(TOOL.unlogged('x/y/p.log: 4.91\n', logs), [])

    def test_a_log_number_backs_its_rounding_to_the_reports_precision_only(self):
        """57.4521484375 backs 57.5 and 57.45; 0.125 backs 0.13 (half up)
        and 0.12 (half even); 23.3 backs no 23.30, nor 23.31."""
        log = {'a.jsonl': '{"load": [57.4521484375, 23.3]}\n{"load": [125.98, 1.0]}\n{"load": [0.125]}\n'}
        self.assertEqual(TOOL.unlogged('a.jsonl: 57.5 to 126.0, 57.45, 1.0, 0.13 and 0.12', log), [])
        self.assertEqual([n for _, n, _ in TOOL.unlogged('a.jsonl: 57.46, 23.30, 23.31', log)],
                         ['57.46', '23.30', '23.31'])

    def test_a_backing_holds_each_number_at_its_own_precision(self):
        """1.25 backs 1.25 and 1.3 (and 1.2, half even), never 1.250 or 1.25000."""
        self.assertEqual(TOOL.backing('1.25'), {'1.25', '1.3', '1.2'})

    def test_thousands_commas_are_dropped_on_both_sides(self):
        self.assertEqual(TOOL.unlogged('a.log: 12,441,600.5 B', {'a.log': '12441600.5'}), [])
        self.assertEqual(TOOL.unlogged('a.log: 12441600.5 B', {'a.log': '12,441,600.5'}), [])

    def test_a_unit_after_the_number_is_read(self):
        self.assertEqual(TOOL.report_numbers('`in 399.48s`, 0.6 %, (84.98s)'),
                         [(1, '399.48'), (1, '0.6'), (1, '84.98')])

    def test_lists_ranges_signs_and_key_values_are_read(self):
        """Each number of a list glued by `/` or `,`, a range glued by `-`, a
        minus sign and a `key:value` (#756 retro's review)."""
        for text, numbers in (('loads 109.34/53.17/28.68', ['109.34', '53.17', '28.68']),
                              ('109.34,53.17', ['109.34', '53.17']),
                              ('-109.34', ['109.34']),
                              ('loads 104.6-125.1', ['104.6', '125.1']),
                              ('load average:109.34', ['109.34']),
                              ('12,441,600.5 B', ['12441600.5'])):
            with self.subTest(text=text):
                self.assertEqual([n for _, n in TOOL.report_numbers(text)], numbers)

    def test_versions_paths_times_shas_urls_and_integers_are_left_out(self):
        """Each is left out, one form a case."""
        for text in ('27 of 192 windows', 'at 9669a3dd', 'https://example.com/runs/1.5',
                     'Caddy 2.11.9', 'v1.5', 'python3.14', 'ubuntu-26.04', 'mediamtx-1.22',
                     'var/1.5/x', 'at 05:02:24.640Z', '1.5/probe'):
            with self.subTest(text=text):
                self.assertEqual(TOOL.report_numbers(text), [])

    def test_a_worked_number_after_its_working_is_left_out(self):
        for text in ('988 × 60 / 1000 = 59.3', '12,441,600 B × 60 ≈ 712.5 MiB', '(3 + 4) / 2 = 3.5'):
            with self.subTest(text=text):
                self.assertEqual(TOOL.report_numbers(text), [])

    def test_an_equals_sign_with_no_working_before_it_is_read(self):
        for text in ('load=109.34', 'load ≈ 109.34', 'load >= 109.34', 'x = 1, then 109.34',
                     '60 = 109.34'):
            with self.subTest(text=text):
                self.assertEqual(TOOL.report_numbers(text), [(1, '109.34')])


class CommandLine(unittest.TestCase):
    def run_tool(self, files: dict[str, str | bytes], report='report.md', *extra):
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in files.items():
                Path(tmp, name).parent.mkdir(parents=True, exist_ok=True)
                if isinstance(text, bytes):
                    Path(tmp, name).write_bytes(text)
                else:
                    Path(tmp, name).write_text(text)
            return subprocess.run([sys.executable, '-I', str(UNLOGGED), str(Path(tmp, report)),
                                   '--logs', tmp, *extra],
                                  capture_output=True, text=True), tmp

    def test_it_prints_each_unlogged_number_and_exits_1(self):
        result, tmp = self.run_tool({'report.md': SENT, 'probe/probe2.log': PROBE2_LOG})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [f'line 3: {n}: in none of probe/probe2.log' for n in INVENTED])

    def test_it_exits_0_when_every_number_is_backed(self):
        """A folder with a log's suffix is read through, not as a log."""
        result, _ = self.run_tool({'report.md': CORRECTED, 'probe-756.log/probe2.log': PROBE2_LOG})
        self.assertEqual((result.returncode, result.stdout), (0, ''), result.stderr)

    def test_a_draft_a_retro_log_and_the_report_back_nothing(self):
        """A `.md` draft, a log in a `retro-*` folder and the report itself,
        each named probe2 and holding the numbers, are no candidates for the
        cite."""
        result, _ = self.run_tool({'notes/probe2.log': SENT, 'probe2.log': PROBE2_LOG,
                                   'probe2.md': SENT, 'retro-handoff/probe2.log': SENT},
                                  'notes/probe2.log')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [f'line 3: {n}: in none of probe2.log' for n in INVENTED])

    def test_a_saved_run_of_the_tool_backs_nothing(self):
        """Its output saved in the cited log, a second run lists the same
        numbers: in #756's retro the first run's log passed the second."""
        first, _ = self.run_tool({'report.md': SENT, 'probe2.log': PROBE2_LOG})
        result, _ = self.run_tool({'report.md': SENT, 'probe2.log': PROBE2_LOG + first.stdout})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, first.stdout)

    def test_a_jsonl_backs_a_number(self):
        result, _ = self.run_tool({'report.md': 'probe2.jsonl: loads 57.5 to 126.0\n',
                                   'probe2.jsonl': '{"load": [57.4521484375]}\n{"load": [126.0]}\n'})
        self.assertEqual((result.returncode, result.stdout), (0, ''), result.stderr)

    def test_two_folders_with_one_name_both_count(self):
        """The second `probe2.log` is kept by its whole path, not over the
        first, which backs the correction."""
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            Path(one, 'probe2.log').write_text(PROBE2_LOG)
            Path(two, 'probe2.log').write_text('nothing\n')
            Path(two, 'report.md').write_text(CORRECTED)
            result = subprocess.run([sys.executable, '-I', str(UNLOGGED), str(Path(two, 'report.md')),
                                     '--logs', one, '--logs', two], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout), (0, ''), result.stderr)

    def test_a_dash_reads_the_report_from_standard_input(self):
        """#774's implementer could not write report-K.md: the subagent
        harness refuses report files (#774 retro)."""
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'probe2.log').write_text(PROBE2_LOG)
            for report, code in ((SENT, 1), (CORRECTED, 0)):
                with self.subTest(code=code):
                    result = subprocess.run([sys.executable, '-I', str(UNLOGGED), '-', '--logs', tmp],
                                            input=report, capture_output=True, text=True)
                    self.assertEqual(result.returncode, code, result.stderr)
        self.assertEqual(result.stdout, '')

    def test_a_folder_with_no_log_exits_2(self):
        result, tmp = self.run_tool({'report.md': SENT, 'pr-body.md': PROBE2_LOG})
        self.assertEqual(result.returncode, 2)
        self.assertIn(f'no log (.log, .out, .txt, .err, .jsonl) under {tmp}', result.stderr)

    def test_a_report_it_cannot_read_exits_2_with_one_line(self):
        """Exit 1 means numbers in no log, so a missing or non-UTF-8 report
        exits 2, with one line and no traceback."""
        for files, why in (({'probe2.log': PROBE2_LOG}, 'no such file'),
                           ({'probe2.log': PROBE2_LOG, 'report.md': b'\xff 4.91\n'}, 'not UTF-8')):
            with self.subTest(why=why):
                result, tmp = self.run_tool(files)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stderr, f'unlogged-numbers: {tmp}/report.md: {why}\n')


if __name__ == '__main__':
    unittest.main()
