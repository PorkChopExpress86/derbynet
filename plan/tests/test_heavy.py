"""plan/bin/heavy: which turns run beside each other, which wait, and what it
refuses.

Run: python3 -I -m unittest discover -s plan/tests -p test_heavy.py
"""
import os
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

HEAVY = Path(__file__).resolve().parent.parent / 'bin' / 'heavy'
BOUND = 30  # s; a wait here ends at the next poll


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
                              input='from stdin\n', capture_output=True, text=True,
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
        self.addCleanup(turn.wait, timeout=BOUND)
        self.addCleanup(turn.kill)
        return turn

    def end(self, turn):
        """Closes its stdin, which ends a holder()'s turn, and waits."""
        turn.communicate(timeout=BOUND)

    def still_waits(self, turn, kind):
        """It has not run, for many of the script's looks at the locks."""
        with self.assertRaises(subprocess.TimeoutExpired):
            turn.wait(timeout=0.5)
        self.assertFalse((self.tmp / kind).exists())

    def test_each_kind_beside_the_turns_that_hold_the_others(self):
        """With both slots full another `any` waits, and so does a `load`, where
        a short step and a push have lanes of their own."""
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
                try:
                    both = self.waiter('both')
                    self.still_waits(both, 'both')
                    late = self.waiter(other)
                    self.still_waits(late, other)
                finally:
                    # Or a failure here holds up each kind after it.
                    self.end(held)
                self.assertEqual(both.wait(timeout=BOUND), 0)
                self.assertEqual(late.wait(timeout=BOUND), 0)
                (self.tmp / 'both').unlink()
                (self.tmp / other).unlink()

    def test_the_exit_is_the_commands(self):
        run = self.run_heavy('any', 'sh', '-c', 'exit 7')
        self.assertEqual(run.returncode, 7)
        self.assertEqual(self.run_heavy('any', 'cat').stdout, 'from stdin\n')
        self.assertIn('heavy: any after ', run.stderr)

    def test_what_the_command_leaves_running_holds_no_lock(self):
        left = self.run_heavy('short', 'sh', '-c', 'sleep 20 >/dev/null 2>&1 & echo $!')
        self.addCleanup(subprocess.run, ['kill', left.stdout.strip()])
        began = time.monotonic()
        self.assertEqual(self.run_heavy('short', 'true').returncode, 0)
        self.assertLess(time.monotonic() - began, 10)

    def test_a_stopped_turn_stops_its_command_and_ends_after_it(self):
        """The command's child gets the signal too, and the next turn starts
        once the command has ended, not while it cleans up."""
        for name in ('TERM', 'INT', 'HUP'):
            for args in (('short', 'sh'), ('short', '--lines')):
                with self.subTest(signal=name, args=args):
                    ended, script = self.tmp / 'ended', self.tmp / 'script'
                    ended.unlink(missing_ok=True)
                    script.write_text(f"trap 'sleep 0.5; touch {ended}; exit' TERM\n"
                                      # It writes its pid once no trap of its
                                      # parent's can take the signal.
                                      "sh -c 'echo $$; exec sleep 20' & wait\n")
                    lines = self.tmp / 'lines'
                    lines.write_text(f'sh {script}\ntouch {self.tmp}/second\n')
                    turn = subprocess.Popen(
                        [HEAVY, *args, script if args[1] == 'sh' else lines], env=self.env,
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, text=True)
                    self.addCleanup(turn.stdout.close)
                    child = Path('/proc', turn.stdout.readline().strip())
                    self.assertTrue(child.exists())
                    turn.send_signal(getattr(signal, f'SIG{name}'))
                    after = self.run_heavy('short', 'test', '-e', str(ended))
                    self.assertEqual(after.returncode, 0, 'it started before the first ended')
                    self.assertEqual(turn.wait(timeout=BOUND), 143)
                    # A dead child stays in /proc until init reaps it.
                    for _ in range(100):
                        if not child.exists():
                            break
                        time.sleep(0.05)
                    self.assertFalse(child.exists())
                    self.assertFalse((self.tmp / 'second').exists())

    def test_a_stopped_turn_ends_after_what_its_command_started(self):
        """A stopped `git push` ends at once, and its hook some seconds later."""
        ended, script = self.tmp / 'ended', self.tmp / 'hook'
        script.write_text(f"trap 'sleep 0.5; touch {ended}; exit' TERM\necho on\n"
                          'sleep 20 & wait\n')
        turn = subprocess.Popen([HEAVY, 'short', 'sh', '-c', f'sh {script} & wait'],
                                env=self.env, stdin=subprocess.DEVNULL, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(turn.stdout.close)
        self.assertEqual(turn.stdout.readline(), 'on\n')
        turn.terminate()
        self.assertEqual(turn.wait(timeout=BOUND), 143)
        self.assertTrue(ended.exists())

    def test_a_stop_before_setsid_has_run_starts_no_command(self):
        """The command has no group of its own yet, so its pid is stopped."""
        tools = self.tmp / 'tools'
        tools.mkdir()
        (tools / 'setsid').write_text('#!/bin/sh\necho near\nsleep 1\nexec /usr/bin/setsid "$@"\n')
        (tools / 'setsid').chmod(0o755)
        turn = subprocess.Popen([HEAVY, 'any', 'touch', self.tmp / 'ran'], text=True,
                                env=self.env | {'PATH': f'{tools}:{os.environ["PATH"]}'},
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
        self.addCleanup(turn.stdout.close)
        self.assertEqual(turn.stdout.readline(), 'near\n')
        turn.terminate()
        self.assertEqual(turn.wait(timeout=BOUND), 143)
        self.assertFalse((self.tmp / 'ran').exists())

    def test_a_command_takes_ctrl_c(self):
        """Bash starts a background command with SIGINT ignored."""
        run = self.run_heavy('any', 'sh', '-c', 'kill -INT $$; echo ignored')
        self.assertEqual(run.returncode, 130, run.stdout)

    def test_a_both_killed_while_it_waits_lets_the_others_start(self):
        self.holder('any')
        both = self.waiter('both')
        self.still_waits(both, 'both')
        both.kill()
        both.wait(timeout=BOUND)
        self.assertEqual(self.run_heavy('short', 'true').returncode, 0)

    def test_an_edit_of_the_script_while_it_waits_changes_nothing(self):
        """Bash reads a script as it goes, from its old place in the file."""
        held = self.holder('short')
        script = self.tmp / 'heavy'
        script.write_text(HEAVY.read_text())
        script.chmod(0o755)
        turn = subprocess.Popen([script, 'short', 'echo', 'ran'], env=self.env, text=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
        with self.assertRaises(subprocess.TimeoutExpired):
            turn.wait(timeout=0.5)
        script.write_text('echo edited\n' * 500)
        self.end(held)
        self.assertEqual(turn.communicate(timeout=BOUND)[0], 'ran\n')

    def test_with_no_flock_it_runs_nothing(self):
        for tool, other in (('flock', 'setsid'), ('setsid', 'flock')):
            with self.subTest(tool=tool):
                tools = self.tmp / other
                tools.mkdir()
                (tools / other).symlink_to('/bin/true')
                run = self.run_heavy('short', 'echo', 'ran', PATH=str(tools))
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertIn(f'heavy: refused: it needs {tool}(1)', run.stderr)
                self.assertEqual(run.stdout, '')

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
                (('any', './empty'), {}, 'no command ./empty that can run'),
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
        """#815's step held a slot while it waited for that lock."""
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
