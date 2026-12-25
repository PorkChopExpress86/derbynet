"""plan/bin/heavy: which turns run beside each other, which wait, and what it
refuses.

Run: python3 -I -m unittest discover -s plan/tests -p test_heavy.py
"""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

HEAVY = Path(__file__).resolve().parent.parent / 'bin' / 'heavy'
BOUND = 30  # s; each wait here ends within 0.1 s, the poll below


class Heavy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.env = os.environ | {'DERBYNET_HEAVY_DIR': str(self.tmp / 'locks'),
                                 'DERBYNET_HEAVY_POLL': '0.05'}
        self.env.pop('DERBYNET_HEAVY', None)

    def run_heavy(self, *args, **env):
        return subprocess.run([HEAVY, *args], cwd=self.tmp, env=self.env | env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=BOUND)

    def holder(self, kind):
        """A turn of `kind` that runs until its stdin closes, once it runs."""
        turn = subprocess.Popen([HEAVY, kind, 'sh', '-c', 'echo on; read _'], env=self.env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(self.end, turn)
        self.assertEqual(turn.stdout.readline(), 'on\n')
        return turn

    def waiter(self, kind):
        """A turn of `kind` that writes the file `kind` when it runs."""
        turn = subprocess.Popen([HEAVY, kind, 'touch', self.tmp / kind], env=self.env,
                                stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self.end, turn)
        return turn

    def end(self, turn):
        """Closes its stdin, which ends a holder()'s turn, and waits."""
        turn.communicate(timeout=BOUND)

    def still_waits(self, turn, kind):
        """Ten of the script's looks at the locks, and it has not run."""
        with self.assertRaises(subprocess.TimeoutExpired):
            turn.wait(timeout=0.5)
        self.assertFalse((self.tmp / kind).exists())

    def test_each_kind_beside_the_turns_that_hold_the_others(self):
        """Two `any` turns fill both slots: a third waits and a `load` waits,
        where a short step and a push have lanes of their own."""
        first, second = self.holder('any'), self.holder('any')
        self.assertEqual(self.run_heavy('short', 'true').returncode, 0)
        self.assertEqual(self.run_heavy('push', 'true').returncode, 0)
        third, load = self.waiter('any'), self.waiter('load')
        self.still_waits(third, 'any')
        self.still_waits(load, 'load')
        self.end(first)
        self.end(second)
        self.assertEqual(third.wait(timeout=BOUND), 0)
        self.assertEqual(load.wait(timeout=BOUND), 0)

    def test_a_second_short_step_waits_for_the_first(self):
        first, second = self.holder('short'), self.waiter('short')
        self.still_waits(second, 'short')
        self.end(first)
        self.assertEqual(second.wait(timeout=BOUND), 0)

    def test_a_push_takes_a_free_slot_when_its_lane_is_taken(self):
        self.holder('push')
        self.assertEqual(self.run_heavy('push', 'true').returncode, 0)

    def test_both_runs_alone_and_nothing_starts_while_it_waits(self):
        for kind, other in (('short', 'any'), ('any', 'short'), ('push', 'short'),
                            ('load', 'short')):
            with self.subTest(kind=kind):
                held = self.holder(kind)
                both = self.waiter('both')
                self.still_waits(both, 'both')
                late = self.waiter(other)
                self.still_waits(late, other)
                self.end(held)
                self.assertEqual(both.wait(timeout=BOUND), 0)
                self.assertEqual(late.wait(timeout=BOUND), 0)
                (self.tmp / 'both').unlink()
                (self.tmp / other).unlink()

    def test_the_exit_is_the_commands(self):
        run = self.run_heavy('any', 'sh', '-c', 'exit 7')
        self.assertEqual(run.returncode, 7)
        self.assertIn('heavy: any after ', run.stderr)

    def test_what_the_command_leaves_running_holds_no_lock(self):
        left = self.run_heavy('short', 'sh', '-c', 'sleep 20 >/dev/null 2>&1 & echo $!')
        self.addCleanup(subprocess.run, ['kill', left.stdout.strip()])
        began = time.monotonic()
        self.assertEqual(self.run_heavy('short', 'true').returncode, 0)
        self.assertLess(time.monotonic() - began, 10)

    def test_lines_run_in_one_turn_past_a_failure(self):
        """The second line would eat the third from stdin, as dev.sh does."""
        lines = self.tmp / 'lines'
        lines.write_text('echo one\n\n# a note\ncat; exit 3\necho two; exit 4\necho "$DERBYNET_HEAVY"\n')
        run = self.run_heavy('any', '--lines', str(lines))
        self.assertEqual(run.stdout, 'one\ntwo\nany\n')
        self.assertEqual(run.returncode, 3)
        self.assertEqual(run.stderr.count('heavy: any after '), 1)
        self.assertRegex(run.stderr, r'heavy: exit 0 after \d+s: echo one\n')
        self.assertRegex(run.stderr, r'heavy: exit 3 after \d+s: cat; exit 3\n')
        self.assertRegex(run.stderr, r'heavy: exit 4 after \d+s: echo two; exit 4\n')

    def test_a_long_short_step_is_named(self):
        self.assertNotIn('past a short', self.run_heavy('short', 'true').stderr)
        long = self.run_heavy('short', 'sleep', '1.2', DERBYNET_HEAVY_SHORT='0')
        self.assertIn("past a short step's 0s: run it under any next time", long.stderr)
        other = self.run_heavy('any', 'sleep', '1.2', DERBYNET_HEAVY_SHORT='0')
        self.assertNotIn('past a short', other.stderr)

    def test_what_it_refuses_runs_nothing(self):
        (self.tmp / 'empty').write_text('# only a note\n')
        (self.tmp / 'load').write_text('touch ran\ntools/dev.sh --lock tools/x.sh\n')
        for args, env, why in (
                ((), {}, "the kind comes first, not ''"),
                (('heavy', 'touch', 'ran'), {}, "the kind comes first, not 'heavy'"),
                (('any',), {}, 'no command'),
                (('any', 'touch', 'ran'), {'DERBYNET_HEAVY': 'load'}, 'already in a turn of kind load'),
                (('short', 'touch', 'ran'), {'DERBYNET_HEAVY_SHORT': '3m'},
                 "DERBYNET_HEAVY_SHORT takes whole seconds, not '3m'"),
                (('any', '--lines'), {}, '--lines takes one FILE'),
                (('any', '--lines', 'empty', 'more'), {}, '--lines takes one FILE'),
                (('any', '--lines', 'absent'), {}, '--lines: cannot read absent'),
                (('any', '--lines', 'empty'), {}, '--lines: empty holds no command'),
                (('any', '--lines', 'load'), {}, 'this takes the load lock, so its kind is load (or both): tools/dev.sh')):
            with self.subTest(args=args):
                run = self.run_heavy(*args, **env)
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertIn(f'heavy: refused: {why}', run.stderr)
                self.assertFalse((self.tmp / 'ran').exists())

    def test_a_command_that_takes_the_load_lock_is_refused_but_by_load_and_both(self):
        """#815's step held a slot for 938 s while it waited for that lock."""
        for command in (('tools/dev.sh', '--lock', 'x'), ('tools/dev.sh', '--pg', '--lock', 'x'),
                        ('tools/pytest-under-load.sh', 'x'), ('tools/hold-load-lock.sh', 'x')):
            for kind in ('short', 'any', 'push'):
                with self.subTest(command=command, kind=kind):
                    run = self.run_heavy(kind, *command)
                    self.assertEqual(run.returncode, 2, run.stderr)
                    self.assertIn('takes the load lock', run.stderr)
        for kind in ('load', 'both'):
            run = self.run_heavy(kind, 'echo', 'tools/dev.sh', '--lock', 'x')
            self.assertEqual(run.stdout, 'tools/dev.sh --lock x\n')
        run = self.run_heavy('any', 'echo', 'tools/dev.sh', '--git-write', 'uv', 'run', '--locked')
        self.assertEqual(run.returncode, 0, run.stderr)


if __name__ == '__main__':
    unittest.main()
