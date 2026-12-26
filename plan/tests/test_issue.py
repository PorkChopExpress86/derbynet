"""plan/bin/issue against a fake gh that runs the tool's own --jq filter.

Run: python3 -I -m unittest discover -s plan/tests
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

ISSUE = Path(__file__).resolve().parent.parent / 'bin' / 'issue'
ANSWER = {'number': 7, 'title': 'A title', 'state': 'OPEN', 'body': 'The body.',
          'comments': [{'author': {'login': 'someone'}, 'body': 'A comment.'}]}
# As gh does: the fields --json names, through the filter --jq gives.
FAKE_GH = '''#!/bin/bash
while [ $# -gt 0 ]; do
  case $1 in --json) fields=$2 ;; --jq) filter=$2 ;; esac
  shift
done
jq --arg fields "$fields" 'with_entries(select(.key | IN($fields | split(",")[])))' \\
  "${0%/*}/answer" | jq -r "$filter"
'''


class Issue(unittest.TestCase):
    def test_it_prints_the_number_state_title_body_and_comments(self):
        """The number read `#null`: jq was asked for a shell variable that
        was not exported (triage retro, 2026-12-26)."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / 'answer').write_text(json.dumps(ANSWER))
        gh = tmp / 'gh'
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        env = {k: v for k, v in os.environ.items() if k != 'N'}
        done = subprocess.run([ISSUE, '7'], env={**env, 'GH': str(gh)},
                              capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, ''))
        self.assertEqual(done.stdout, '#7 [OPEN] A title\n\nThe body.\n\n=== COMMENTS ===\n'
                                      '--- someone:\nA comment.\n')


if __name__ == '__main__':
    unittest.main()
