"""A command the docs give runs with only docker, bash, git and gh on the
host (D146): one that needs uv or python3, or a script that runs them, goes
through server/tools/dev.sh, or is an exception below that names why (PR
#559 review, M2).

A command is a line of a code block, or a span in prose that the text says
to run: after `run`, `through`, `by`, `as` (not `such as`) or `with`, and,
but for after `run`, holding a space (`through \\`uv\\`` names a tool). The decisions and
the retros record what ran then, and are not read."""

import re
import subprocess
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

ROOT = Path(__file__).resolve().parents[2]
HOST_WORDS = re.compile(r'(uvx?|python3?(\.\d+)?|pip3?|pytest)')
# Scripts that run uv or python3 on the host, by name, with why each is not
# run through dev.sh.
HOST_SCRIPTS = {
    'capture.sh': 'runs PHP in docker, which the image lacks; its python3 is the host\'s',
    'checks.sh': 'runs docker, which the image lacks; its python3 is the host\'s',
    'build.sh': 'builds the legacy fixtures in docker, which the image lacks',
    'install.sh': 'runs on the Raspberry Pi it sets up (extras/RaspiWiFi)',
}
# Commands, by file and start, that need the host, and why.
HOST_COMMANDS = {
    ('.claude/skills/verify/SKILL.md', 'uv run --directory server python script.py'):
        'drives a server on a host port, and dev.sh publishes none',
    ('docs/developer-guide.md', 'uv run python manage.py'):
        'the shell suite reaches the server on 127.0.0.1, and dev.sh publishes no port',
    ('server/README.md', 'uv run python manage.py'):
        'the shell suite reaches the server on 127.0.0.1, and dev.sh publishes no port',
    ('server/README.md', 'uv run python -m tools.standings_differential'):
        'runs PHP in docker, which the image lacks',
    ('server/README.md', 'uv run python -m tools.load_test'):
        'plays clients against a server on the host, which it reads by pid',
    ('server/README.md', 'python -I ui/css_build.py check'):
        'what the ui CI job runs, in a bare Python container',
    ('server/README.md', 'server/tools/load-run.sh'):
        'measures the desktop server that serves the race (D63), not a container',
    ('server/docs/adr/README.md', 'server/docs/adr/check-paths.sh'):
        'with no --docs it runs no uv',
    ('testing/README.md', 'uv run python -m tools.transcript_diff'):
        'reads two copies of testing/, outside the checkout dev.sh mounts',
    ('testing/README.md', 'DERBYNET_PARITY_DATA_DIR=/var/lib/derbynet'):
        'writes the legs to /var/lib/derbynet, outside the checkout dev.sh mounts',
    ('testing/README.md', 'cd server && uv run python -m tools.parity_gate'):
        'reads the legs from /tmp, outside the checkout dev.sh mounts',
}
UNREAD = ('plan/owner-decisions.md', 'plan/retros/', 'website/')
# In prose, a span after one of these words.
TOLD = re.compile(r'\b([Rr]un|through|by|(?<!such )as|with)\s+`([^`]+)`')


def tracked(pattern):
    out = subprocess.run(['git', 'ls-files', '-z', '--', pattern], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    return [name for name in out.split('\0') if name and not name.startswith(UNREAD)]


def code(text):
    """The script's lines without their comments."""
    return '\n'.join(line.split('#', 1)[0] for line in text.splitlines())


def needs_host(text):
    """The script runs uv or python3, and never dev.sh."""
    body = code(text)
    return ('dev.sh' not in body
            and re.search(r'(^|[\s;&|(])(uv (run|sync)|python3(\.\d+)? )', body, re.M))


def commands(text):
    """Each command in a Markdown file, with its line number: a code block's
    line, its continuations joined, or a span prose says to run."""
    lines, fence, i = text.splitlines(), False, 0
    while i < len(lines):
        line = lines[i]
        if line.lstrip().startswith('```'):
            fence = not fence
        elif fence or line.startswith('    '):
            command = line
            while command.endswith('\\') and i + 1 < len(lines):
                i += 1
                command = command[:-1] + ' ' + lines[i]
            yield i + 1, command.strip()
        else:
            for m in TOLD.finditer(line):
                if m.group(1) in ('run', 'Run') or ' ' in m.group(2):
                    yield i + 1, m.group(2)
        i += 1


def programs(command):
    """The program each part of a command line runs."""
    for part in re.split(r'&&|\|\||[;|&]|\$\(|\(', command):
        words = part.split()
        while words and (re.match(r'\w+=', words[0])
                         or words[0] in ('exec', 'sudo', 'env', 'bash', 'sh', 'time')):
            words.pop(0)
        if words:
            yield words[0].strip('\'"')


def host_commands(root=ROOT):
    """(file, line, command) for each doc command that needs the host."""
    scripts = {Path(name).name for name in tracked('*.sh')
               if needs_host((root / name).read_text(errors='replace'))}
    found = []
    for name in tracked('*.md'):
        for n, command in commands((root / name).read_text(errors='replace')):
            # dev.sh runs it, or a container or gh does.
            if 'dev.sh' in command or command.startswith(('docker ', 'gh ')):
                continue
            if any(HOST_WORDS.fullmatch(p) or (Path(p).name in scripts
                                               and Path(p).name not in HOST_SCRIPTS)
                   for p in programs(command)):
                found.append((name, n, command))
    return found


def excepted(name, command):
    return any(name == file and command.startswith(start) for file, start in HOST_COMMANDS)


class DocCommands(unittest.TestCase):

    def test_no_doc_command_needs_host_uv_or_python(self):
        left = [f'{name}:{n}: {command}' for name, n, command in host_commands()
                if not excepted(name, command)]
        self.assertEqual(left, [], 'run each through server/tools/dev.sh, or name why not')

    def test_each_exception_still_names_a_command(self):
        found = host_commands()
        for file, start in HOST_COMMANDS:
            with self.subTest(file=file, start=start):
                self.assertTrue(any(name == file and command.startswith(start)
                                    for name, _, command in found))

    def test_each_host_script_still_runs_python_or_uv(self):
        names = {Path(name).name: name for name in tracked('*.sh')}
        for script in HOST_SCRIPTS:
            with self.subTest(script):
                self.assertTrue(needs_host((ROOT / names[script]).read_text()))

    def test_a_script_that_runs_uv_inside_counts(self):
        """As tools/source-checks.sh does: AGENT-BRIEF ran it bare (M2)."""
        self.assertTrue(needs_host('set -e\nenv -u X uv run --locked pytest -q\n'))
        self.assertFalse(needs_host('exec tools/dev.sh uv run pytest\n'))
        self.assertFalse(needs_host('# uv run pytest\n'))

    def test_prose_says_which_spans_are_commands(self):
        text = ('Run `tools/x.sh --quick`, and its lines through `uv run pytest`;\n'
                '`tools/x.sh` names it, it runs through `uv`, such as `pytest (pg)`.\n'
                'Run `tools/r.sh`, or run `tools/s.sh`.\n'
                '```sh\ncd server && uv run python \\\n  -m tools.y\n```\n'
                '    python3 -I z.py \\')
        self.assertEqual(list(commands(text)),
                         [(1, 'tools/x.sh --quick'), (1, 'uv run pytest'), (3, 'tools/r.sh'),
                          (3, 'tools/s.sh'), (6, 'cd server && uv run python    -m tools.y'),
                          (8, 'python3 -I z.py \\')])

    def test_each_part_of_a_command_line_counts(self):
        self.assertEqual(list(programs('cd server && X=1 uv run a | sudo python3 b')),
                         ['cd', 'uv', 'python3'])
        self.assertEqual(list(programs('exec a; env b; bash c; sh d; time e')),
                         ['a', 'b', 'c', 'd', 'e'])

    def test_an_exception_names_its_file_and_its_command(self):
        command = 'uv run python manage.py migrate'
        self.assertTrue(excepted('docs/developer-guide.md', command))
        self.assertFalse(excepted('docs/other.md', command))
        self.assertFalse(excepted('docs/developer-guide.md', 'uv run pytest'))

