""".claude/hooks/refuse-duplicate-waiter.py refuses a foreground `until` or
`while` loop that sleeps, the waiter #409, #463 and the #494 and #499
retros typed on a run's log, as #500 did (#500 retro), and a foreground
`timeout` over 170 s on a followed log, which #556 module 13 typed twice
(#556 module 13 retro).

Run: python3 -I -m unittest discover -s plan/tests
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / '.claude' / 'hooks' / 'refuse-duplicate-waiter.py'

# The waiters, as the agents typed them, but the last.
WAITERS = (
    'until grep -q "arm B" ~/.cache/derbynet-drafts/409/repro/summary.txt; do sleep 10; done; '
    'cat ~/.cache/derbynet-drafts/409/repro/summary.txt',
    'until grep -q "^cpu8 exit" ~/.cache/derbynet-drafts/463/logs/s1-cpu8.log; do sleep 10; done',
    "until grep -q '^push exit' ~/.cache/derbynet-drafts/retro-499/push1.log; do sleep 5; done; "
    "grep -E '^push exit|FAILED' ~/.cache/derbynet-drafts/retro-499/push1.log | tail -5",
    'until grep -q "^exit " ~/.cache/derbynet-drafts/retro-494/push.log 2>/dev/null; '
    'do sleep 15; done; tail -4 ~/.cache/derbynet-drafts/retro-494/push.log',
    # #500's own was an `until grep ...; do sleep 10; done` on its push log;
    # this is its `while` form, with `do` on a line of its own.
    'while ! grep -q "^exit" push.log\ndo\n  sleep 10\ndone',
)


def decision(command, background=False, tool='Bash'):
    """The hook's decision for a call: 'deny', or None to let it run."""
    call = {'tool_name': tool,
            'tool_input': {'command': command, 'run_in_background': background}}
    done = subprocess.run([sys.executable, '-I', str(HOOK)], input=json.dumps(call),
                          capture_output=True, text=True, check=True)
    if not done.stdout:
        return None
    return json.loads(done.stdout)['hookSpecificOutput']['permissionDecision']


class ForegroundWaiter(unittest.TestCase):
    def test_each_waiter_typed_in_the_foreground_is_refused(self):
        for command in WAITERS:
            with self.subTest(command=command):
                self.assertEqual(decision(command), 'deny')

    def test_a_waiter_on_a_heredoc_s_first_line_is_refused(self):
        """The rest of the line that opens a heredoc runs, as its body does not."""
        command = "cat > note <<'EOF'; until grep -q x log; do sleep 5; done\nbody\nEOF"
        self.assertEqual(decision(command), 'deny')

    def test_a_sleep_in_the_loop_s_own_body_is_a_waiter(self):
        """A loop nested in the body ends first, and the outer body goes on."""
        for command in (
            'while read -r l; do for i in 1 2; do echo $i; done; sleep 1; done <f',
            'echo start; until [ -s f ]; do sleep 1; done; echo done',
            # A counter joined to a check is a waiter, and so is a counter
            # past the hook's MAX_COUNT.
            'i=0; until grep -q x f || [ $i -ge 30 ]; do i=$((i + 1)); sleep 10; done',
            'i=0; while [ $i -lt 61 ]; do i=$((i + 1)); sleep 1; done',
        ):
            with self.subTest(command=command):
                self.assertEqual(decision(command), 'deny')

    def test_a_sleep_after_the_loop_or_a_counter_loop_runs(self):
        """PR #517's review: a sleep after a `while read` loop was denied."""
        for command in (
            'while read l; do echo $l; done <f; sleep 3; echo done',
            'while read -r l; do echo $l; done <f\nsleep 1',
            'i=0; while [ $i -lt 5 ]; do sleep 1; i=$((i + 1)); done',
            'i=0; until [ "$i" -ge 60 ]; do sleep 1; i=$((i + 1)); done',
        ):
            with self.subTest(command=command):
                self.assertIsNone(decision(command))

    def test_the_same_loop_in_the_background_runs(self):
        for command in WAITERS:
            with self.subTest(command=command):
                self.assertIsNone(decision(command, background=True))

    def test_a_loop_that_does_not_sleep_a_for_loop_and_a_loop_in_a_string_run(self):
        for command in (
            'while read -r line; do echo "$line"; done < list.txt',
            'for _ in $(seq 30); do curl -sf localhost && break; sleep 1; done',
            "python3 -c 'while True:\n    time.sleep(1)'",
            "cat > w.sh <<'EOF'\nuntil grep -q done log; do sleep 5; done\nEOF\nchmod +x w.sh",
            'git commit -m "until the run is done, sleep"',
            'sleep 1',
            # A word, an option or a comment is no loop header.
            'git log --until=yesterday; for i in 1 2; do sleep 1; done',
            '# wait until the server is up\nfor _ in $(seq 3); do curl -sf x && break; sleep 1; done',
            None,
        ):
            with self.subTest(command=command):
                self.assertIsNone(decision(command))


class LongFollow(unittest.TestCase):
    """A foreground `timeout` over 170 s on a followed log, which the Bash
    tool moves to the background at 180 s (#556 module 13 retro)."""

    # #556 module 13's two, each sent with a call timeout of 520 s or more.
    TYPED = (
        "timeout 590 grep -m1 -E '^exit [0-9]+' <(tail -n +1 -F "
        "~/.cache/derbynet-drafts/556/issue-556-playlist/rank-base.log 2>/dev/null); grep '^==' "
        "~/.cache/derbynet-drafts/556/issue-556-playlist/rank-base.log",
        "D=~/.cache/derbynet-drafts/556/issue-556-playlist; timeout 500 grep -m1 '^exit' "
        "<(tail -n +1 -F $D/hand-mutants-browser.log); grep -v '^$' "
        "$D/hand-mutants-browser.log | cut -c1-350",
    )

    def test_each_long_follow_typed_in_the_foreground_is_refused(self):
        for command in (*self.TYPED,
                        'timeout 590 tail -n +1 -F push.log | grep -m1 "^exit"',
                        'timeout 3m tail -f log | grep -m1 done',
                        'timeout -k 5 171 tail --follow=name log | grep -m1 x'):
            with self.subTest(command=command):
                self.assertEqual(decision(command), 'deny')

    def test_a_follow_of_170_s_or_less_a_long_run_and_the_background_run(self):
        for command in ('timeout 170 grep -m1 -E "x|exit" <(tail -n +1 -f LOG)',
                        'timeout 2m tail -F log | grep -m1 x',
                        'timeout 600 uv run pytest -n auto',
                        'tail -n 5 log; timeout 300 make',
                        # PR 708's review: a timeout and a follow in two commands.
                        'timeout 590 make test; tail -f log',
                        'timeout 590 tail -n 5 log | head; timeout 5 tail -f log',
                        'timeout 590 make && tail -F log | grep -m1 x',
                        'timeout 590 make & tail -f log',
                        "echo 'timeout 590 tail -F log'"):
            with self.subTest(command=command):
                self.assertIsNone(decision(command))
        for command in self.TYPED:
            with self.subTest(command=command):
                self.assertIsNone(decision(command, background=True))


class MonitorWatch(unittest.TestCase):
    """A Monitor command is a watch, the tool the refusal names. Matched on
    `Bash` alone, Claude Code sent this hook each Monitor call named `Bash`
    (https://code.claude.com/docs/en/hooks), and the #501 and #514 retro's
    Monitor watch on its push log was refused."""

    WATCH = "until grep -q '^push exit' push.log; do sleep 5; done; grep '^push exit' push.log"

    def test_a_monitor_watch_runs_and_the_same_loop_under_bash_is_refused(self):
        self.assertIsNone(decision(self.WATCH, tool='Monitor'))
        self.assertEqual(decision(self.WATCH), 'deny')

    def test_the_hook_is_matched_on_monitor_by_name(self):
        """So Claude Code sends a Monitor call under its own name."""
        hooks = json.loads((ROOT / '.claude' / 'settings.json').read_text())['hooks']
        matchers = [entry['matcher'].split('|') for entry in hooks['PreToolUse']
                    if any(HOOK.name in hook['command'] for hook in entry['hooks'])]
        self.assertEqual(matchers, [['Bash', 'Monitor']])


if __name__ == '__main__':
    unittest.main()
