"""plan/notes/deslop_rank.py --self-check passes, so an edit to the ranking
script (#556 reruns it) meets its fixture. #555's review found blind spots
in the script whose output its PR body called a reproduction of the
hand-built list, among them a property left out at the decorator line
vulture names and import lines counted as a wrapper's callers, which the
self-check now catches; until this test nothing ran it (#555 retro).

Run: python3 -I -m unittest discover -s plan/tests
"""
import subprocess
import sys
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

SCRIPT = Path(__file__).resolve().parents[1] / 'notes' / 'deslop_rank.py'


class SelfCheck(unittest.TestCase):
    def test_the_ranking_script_passes_its_self_check(self):
        result = subprocess.run([sys.executable, '-I', str(SCRIPT), '--self-check'],
                                capture_output=True, text=True, timeout=60,
                                stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('WRONG', result.stdout)


if __name__ == '__main__':
    unittest.main()
