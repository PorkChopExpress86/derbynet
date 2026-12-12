""".claude/hooks/refuse-duplicate-waiter.py refuses a foreground `until` or
`while` loop that sleeps, the waiter #409, #463 and the #494 and #499
retros typed on a run's log, as #500 did (#500 retro), and a foreground
`timeout` over 170 s on a followed log, which #556 module 13 typed twice
(#556 module 13 retro), or over the call's own timeout less 10 s, as #702's
`timeout 170` waits in calls of the default 120 s were (#702 retro).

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


def decision(command, background=False, tool='Bash', timeout=None):
    """The hook's decision for a call: 'deny', or None to let it run.
    `timeout` is the call's, in ms; None sends none, as the default 120 s."""
    call = {'tool_name': tool,
            'tool_input': {'command': command, 'run_in_background': background}}
    if timeout is not None:
        call['tool_input']['timeout'] = timeout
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
        """Each in a call with a 180 s timeout."""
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
                self.assertIsNone(decision(command, timeout=180000))
        for command in self.TYPED:
            with self.subTest(command=command):
                self.assertIsNone(decision(command, background=True))


class WaitPastTheCall(unittest.TestCase):
    """A wait on a log longer than the call's own timeout less 10 s: the
    Bash tool's default is 120 s, and #702's implementers sent `timeout 170`
    waits in calls that set none, each one leaving a stray waiter (#702
    retro)."""

    # A wait of the shape #702's implementers sent.
    TYPED = ('timeout 170 grep -m1 -E "^chain exit|STOP" '
             '<(tail -n +1 -f ~/.cache/derbynet-drafts/702/pr3/chain.out)')

    def test_a_wait_past_the_default_call_timeout_is_refused(self):
        for command in (self.TYPED,
                        'timeout 111 tail -F log | grep -m1 x',
                        'server/tools/detach.sh --wait ~/.cache/derbynet-drafts/702/pr4/chain.out',
                        'cd server && tools/detach.sh --wait "$LOG" 150'):
            with self.subTest(command=command):
                self.assertEqual(decision(command), 'deny')
        self.assertEqual(decision(self.TYPED, timeout=120000), 'deny')
        self.assertEqual(decision('tools/detach.sh --wait LOG', timeout=165000), 'deny')

    def test_a_redirect_s_number_is_no_seconds(self):
        """PR 725's review: the 2 of `2>&1` read as SECONDS, so detach.sh's
        160 s default passed in a call of the default 120 s."""
        for command in ('tools/detach.sh --wait LOG 2>&1 | tail -n 5',
                        'tools/detach.sh --wait LOG 1>&2',
                        'tools/detach.sh --wait LOG 2>/dev/null'):
            with self.subTest(command=command):
                self.assertEqual(decision(command), 'deny')

    def test_a_long_call_timeout_still_caps_the_wait_at_170_s(self):
        """The Bash tool moves the call to the background at 180 s whatever
        its timeout (#556 module 13 retro)."""
        for command in ('timeout 590 grep -m1 x <(tail -n +1 -F LOG)',
                        'tools/detach.sh --wait LOG 590'):
            with self.subTest(command=command):
                self.assertEqual(decision(command, timeout=600000), 'deny')

    def test_a_wait_inside_the_call_runs(self):
        for command, timeout in (('timeout 110 tail -F log | grep -m1 x', None),
                                 ('tools/detach.sh --wait LOG 100', None),
                                 ('tools/detach.sh --wait LOG 100 2>&1 | tail -n 5', None),
                                 ('tools/detach.sh --wait LOG 100|tail -n 5', None),
                                 ('(tools/detach.sh --wait LOG 100)', None),
                                 ('tools/detach.sh --wait LOG 100&>/dev/null', None),
                                 (self.TYPED, 180000),
                                 ('tools/detach.sh --wait LOG', 170000),
                                 ('tools/detach.sh LOG uv run pytest', None),
                                 ('timeout 300 make', None)):
            with self.subTest(command=command, timeout=timeout):
                self.assertIsNone(decision(command, timeout=timeout))
        self.assertIsNone(decision('tools/detach.sh --wait LOG', background=True))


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


class Detach(unittest.TestCase):
    """A run that `disown`, `nohup` or `setsid` detaches has no task id to
    stop and sends no notification: #743's last mutation chain ran with `&`
    and `disown`, and its log was polled (#743 retro)."""

    # #743's chain as its retro list tells it, and the other two words.
    DETACHED = (
        'bash ~/.cache/derbynet-drafts/743/chain3.sh > ~/.cache/derbynet-drafts/743/chain3.log '
        '2>&1 & disown',
        'nohup bash chain.sh > chain.log 2>&1 &',
        'cd server && /usr/bin/setsid bash chain.sh > chain.log 2>&1 < /dev/null &',
        'bash chain.sh &\ndisown %1',
        # Each place a command starts, and each wrapper the hook reads past.
        'timeout 600 nohup bash chain.sh > chain.log 2>&1 &',
        'timeout -k 5 --signal=INT 10m setsid bash chain.sh &',
        'sudo -A -u root setsid bash chain.sh &',
        'LOG=chain.log nohup bash chain.sh &',
        'env -u DISPLAY LOG=chain.log nohup bash chain.sh &',
        'exec nohup bash chain.sh',
        'command nohup bash chain.sh &',
        'nice -n 10 nohup bash chain.sh &',
        'time nohup bash chain.sh',
        '(nohup bash chain.sh &)',
        '{ nohup bash chain.sh & }',
        'pid=$(setsid bash chain.sh & echo $!)',
        'if true; then disown; fi',
        'for x in 1; do nohup bash chain.sh & done',
        'false || nohup bash chain.sh &',
        'echo start | setsid bash chain.sh',
        'case $x in a) nohup bash chain.sh & ;; esac',
        '/usr/bin/sudo -A /usr/bin/nohup bash chain.sh &',
        'cd server\nnohup bash chain.sh > chain.log 2>&1',
        '! nohup bash chain.sh',
        'if nohup bash chain.sh; then :; fi',
        'if false; then :; elif nohup bash chain.sh; then :; fi',
        'if false; then :; else nohup bash chain.sh & fi',
        'while nohup bash chain.sh; do :; done',
        'until nohup bash chain.sh; do :; done',
    )

    def test_each_detach_is_refused_in_the_foreground_and_the_background(self):
        for command in self.DETACHED:
            for background in (False, True):
                with self.subTest(command=command, background=background):
                    self.assertEqual(decision(command, background=background), 'deny')

    def test_the_words_in_a_string_a_heredoc_a_comment_or_a_name_run(self):
        for command in (
            'git commit -m "start it with run_in_background, not disown"',
            "grep -n 'nohup' chain.sh",
            "cat > note <<'EOF'\nsetsid bash chain.sh &\nEOF",
            'bash chain.sh  # no nohup here',
            'cat nohup.out test_setsid.py my-disown',
            'server/tools/detach.sh ~/.cache/derbynet-drafts/743/chain.log bash chain.sh',
            # A word that is an argument, not the command (PR 749's review).
            'grep -n disown plan/AGENT-BRIEF.md | cut -c1-300',
            'grep -rn setsid server/tools/detach.sh',
            'git log -S nohup --oneline',
            'git log --grep=disown --oneline',
            'rm /tmp/nohup',
            'timeout 5 grep -c nohup chain.sh',
            'sudo -A ls /usr/bin/setsid',
            'echo ${disown}',
            # A wrapper with nothing after it runs nothing.
            'sudo -A',
            'env -u',
            'timeout',
        ):
            with self.subTest(command=command):
                self.assertIsNone(decision(command))


if __name__ == '__main__':
    unittest.main()
