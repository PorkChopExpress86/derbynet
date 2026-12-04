"""A command the docs give runs with only docker, bash, git and gh on the
host (D146): one that needs uv or python3, or a script that runs them, goes
through server/tools/dev.sh, or is an exception below that names why (PR
#559 review, M2).

A command is a line of a code block, or a span in prose that the text says
to run: after `run`, `through`, `by`, `as` (not `such as`) or `with`, and,
but for after `run`, holding a space (`through \\`uv\\`` names a tool). A
module docstring of server/tools/ is read the same way, for its usage lines
(#580). The decisions and the retros record what ran then, and are not
read."""

import ast
import functools
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import k_patterns  # noqa: F401  a -k that matches no test is refused

ROOT = Path(__file__).resolve().parents[2]
HOST_WORDS = re.compile(r'(uvx?|python3?(\.\d+)?|pip3?|pytest)')
# Scripts that run uv or python3 on the host, by name, with why each is not
# run through dev.sh.
HOST_SCRIPTS = {
    'install.sh': 'runs on the Raspberry Pi it sets up (extras/RaspiWiFi)',
    'guide-commands.sh': "runs in CI's runner, as image.yml and server.yml run it",
}
# Scripts that run uv or python3 only where DERBYNET_DEV_TOOLS says the dev
# image (server/docker/dev/Dockerfile) or a CI job gives it, and through
# dev.sh elsewhere, by name (#580's review).
IMAGE_SCRIPTS = {
    'with-server.sh': 'runs itself through dev.sh where the variable is unset',
    'parity-django.sh': 'serves through dev.sh --network host where it is unset',
    'pytest-postgres.sh': 'runs itself through dev.sh --pg where it is unset',
    'check-paths.sh': "runs the docs build's anchors through dev.sh where it is unset",
}
# Commands, by file and start, that need the host, and why.
HOST_COMMANDS = {
    ('server/README.md', 'server/tools/load-run.sh'):
        'measures the desktop server that serves the race (D63), not a container',
    ('plan/notes/ticket-time-profile.md', 'env -u PYTHONDONTWRITEBYTECODE'):
        "times the harness on the host's own venv, the side the container is measured against (#550)",
    ('plan/notes/ticket-time-profile.md', '../plan/notes/ticket-time-harness.sh'):
        "its host sides time the host's own venv against the dev image's runs (#550)",
}
UNREAD = ('plan/owner-decisions.md', 'plan/retros/', 'website/')
# In prose, a span after one of these words.
TOLD = re.compile(r'\b([Rr]un|through|by|(?<!such )as|with)\s+`([^`]+)`')
HOST_RUN = re.compile(r'(^|[\s;&|(])(uv (run|sync)|python3(\.\d+)? )')
# Text that says the host's python3 or uv runs a file (#561's review), its
# words wrapped across lines, a comment's `#` among them: HOST_RUNS_BY just
# before HOST_RUNS. HOST_RUNS is searched first, since a search led by
# HOST_RUNS_BY's first word tries each position of docs/*.fodt's images.
HOST_RUNS = re.compile(r"host('s)?\s+(#\s*)?(python3?(\.\d+)?|uv)\b")
HOST_RUNS_BY = re.compile(r"\b(with|under|by)\s+(#\s*)?the\s+(#\s*)?$")


def tracked(pattern):
    out = subprocess.run(['git', 'ls-files', '-z', '--', pattern], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    return [name for name in out.split('\0') if name and not name.startswith(UNREAD)]


def substitutions(text):
    """The commands of each `$(...)` and backtick span in text, which the
    shell runs before the command that holds them."""
    found = re.findall(r'`([^`]*)`', text)
    for m in re.finditer(r'\$\(', text):
        depth, i = 1, m.end()
        while i < len(text) and depth:
            depth += {'(': 1, ')': -1}.get(text[i], 0)
            i += 1
        found.append(text[m.end():i - 1 if depth == 0 else i])
    return found


def code(text):
    """The script's lines without their comments, a line continued with a
    backslash joined to the next, and with a `docker run` call's own
    arguments, up to the next `;`, `&` or `|`, cut to the substitutions
    among them: what the call runs runs in a container (#561), and a
    substitution on the host (#580)."""
    lines = [line.split('#', 1)[0] for line in text.splitlines()]
    joined = re.sub(r'\\\n', ' ', '\n'.join(lines))
    return re.sub(r'\bdocker\s+run\b[^;&|\n]*',
                  lambda m: ' ' + '; '.join(substitutions(m.group())), joined)


def needs_host(text):
    """A line of the script runs uv or python3, not through dev.sh (#580)."""
    return any('dev.sh' not in line and HOST_RUN.search(line)
               for line in code(text).splitlines())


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


# env's options that take the next word, as `env -u VAR` does.
ENV_ARGUMENT_OPTIONS = ('-u', '--unset', '-C', '--chdir')


def programs(command):
    """The program each part of a command line runs: env's options are
    skipped (#550's review read `env -u VAR uv run` as the program `-u`)."""
    for part in re.split(r'&&|\|\||[;|&]|\$\(|\(', command):
        words = part.split()
        while words and (re.match(r'\w+=', words[0])
                         or words[0] in ('exec', 'sudo', 'env', 'bash', 'sh', 'time')):
            word = words.pop(0)
            if word == 'env':
                while words and words[0].startswith('-'):
                    option = words.pop(0)
                    if option in ENV_ARGUMENT_OPTIONS and words:
                        words.pop(0)
        if words:
            yield words[0].strip('\'"')


def docstring_commands(source):
    """Each command in a module's docstring, read as commands() reads a
    Markdown file, with its line number in the module."""
    tree = ast.parse(source)
    doc = ast.get_docstring(tree, clean=False)
    if doc is None:
        return
    for n, command in commands(doc):
        yield tree.body[0].lineno + n - 1, command


def command_needs_host(command, scripts):
    """The command runs uv or python3, or a script of scripts, on the host:
    dev.sh and gh run none, and of a docker call, its substitutions do."""
    if 'dev.sh' in command or command.startswith('gh '):
        return False
    if command.startswith('docker '):
        return any(command_needs_host(part, scripts) for part in substitutions(command))
    return any(HOST_WORDS.fullmatch(p) or (Path(p).name in scripts
                                           and Path(p).name not in HOST_SCRIPTS
                                           and Path(p).name not in IMAGE_SCRIPTS)
               for p in programs(command))


def says_host_runs(text):
    """(line, words) for each place the text says the host's python3 or uv
    runs a file."""
    found = []
    for m in HOST_RUNS.finditer(text):
        by = HOST_RUNS_BY.search(text, m.start() - 40, m.start())
        if by:
            found.append((text.count('\n', 0, by.start()) + 1,
                          ' '.join((by.group() + m.group()).split())))
    return found


@functools.cache
def host_commands(root=ROOT):
    """(file, line, command) for each doc command that needs the host."""
    scripts = {Path(name).name for name in tracked('*.sh')
               if needs_host((root / name).read_text(errors='replace'))}
    read = [(name, commands) for name in tracked('*.md')]
    read += [(name, docstring_commands) for name in tracked('server/tools/*.py')]
    return [(name, n, command) for name, reader in read
            for n, command in reader((root / name).read_text(errors='replace'))
            if command_needs_host(command, scripts)]


def host_phrases(root=ROOT):
    """(file, line, words) for each place a tracked text file but this test
    says the host's python3 or uv runs a file. git grep picks the files with
    a line that HOST_RUNS matches, or that ends where it could go on."""
    run = subprocess.run(['git', 'grep', '-lIiP', r"host('s)?(\s+(#\s*)?(python|uv)|\s*$)",
                          '--', '.', *(f':!{path}' for path in UNREAD),
                          f':!{Path(__file__).resolve().relative_to(ROOT)}'],
                         cwd=root, capture_output=True, text=True)
    if run.returncode not in (0, 1):
        raise RuntimeError(run.stderr)
    return [(name, n, words) for name in run.stdout.splitlines()
            for n, words in says_host_runs((root / name).read_text(errors='replace'))]


def excepted(name, command):
    return any(name == file and command.startswith(start) for file, start in HOST_COMMANDS)


class DocCommands(unittest.TestCase):

    def test_no_doc_command_needs_host_uv_or_python(self):
        left = [f'{name}:{n}: {command}' for name, n, command in host_commands()
                if not excepted(name, command)]
        self.assertEqual(left, [], 'run each through server/tools/dev.sh, or name why not')

    def test_no_text_says_the_host_s_python_runs_a_file(self):
        self.assertEqual(host_phrases(), [], 'say what runs it now, as plan/bin/dev-python')

    def test_a_git_grep_that_fails_is_no_clean_pass(self):
        """Outside a checkout git grep fails, and the scan raises."""
        with self.assertRaises(RuntimeError):
            host_phrases(Path('/'))

    def test_a_git_grep_with_no_match_is_a_clean_pass(self):
        """git grep exits 1 when no file matches (#580's review)."""
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(['git', 'init', '-q', tmp], check=True)
            self.assertEqual(host_phrases(Path(tmp)), [])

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

    def test_env_s_options_and_assignments_are_not_the_program(self):
        """ticket-time-profile.md's `env -u PYTHONDONTWRITEBYTECODE ... uv
        run` read as the program `-u` (#550's review)."""
        self.assertEqual(list(programs('env -u X Y=1 uv run pytest')), ['uv'])
        self.assertEqual(list(programs('env -i --unset=X -C /tmp python3 -I x')), ['python3'])
        self.assertEqual(list(programs('env -i python3 -I x')), ['python3'])
        self.assertEqual(list(programs('env -i')), [])
        self.assertEqual(list(programs('env -u')), [])
        self.assertTrue(command_needs_host('env -u PYTHONDONTWRITEBYTECODE V=x uv run --locked pytest',
                                           set()))

    def test_python_a_docker_call_runs_is_not_the_host_s(self):
        """As checks.sh's legacy_folder and build.sh's dump run it (#561)."""
        self.assertFalse(needs_host('docker run --rm python:3.14-slim-trixie python3 -I -c x\n'))
        self.assertFalse(needs_host('docker run --rm \\\n    python:3.14 python3 -I -c x\n'))
        self.assertTrue(needs_host('docker ps\npython3 -I -c x\n'))
        self.assertTrue(needs_host('python3 -I -c x; docker ps\n'))
        self.assertTrue(needs_host('docker ps; python3 -I -c x\n'))
        self.assertTrue(needs_host('docker ps && uv run pytest\n'))
        self.assertTrue(needs_host('cd server/docker && python3 x\n'))
        self.assertTrue(needs_host('docker run --rm img true; python3 x\n'))

    def test_each_line_of_a_script_counts_alone(self):
        """guide-commands.sh named dev.sh, and ran uv and python3 on other
        lines (#580)."""
        self.assertTrue(needs_host('tools/dev.sh uv run pytest\nuv run --locked python -m x\n'))
        self.assertFalse(needs_host('tools/dev.sh uv run pytest\ntools/dev.sh python3 -I x\n'))

    def test_naming_derbynet_dev_tools_exempts_no_line(self):
        """#580's review: a script that names the variable still counts for
        a host line; each script that gates its uv on it is listed instead."""
        self.assertTrue(needs_host('echo "$DERBYNET_DEV_TOOLS"\nuv run --locked python -m x\n'))
        self.assertTrue(needs_host('[ -n "$DERBYNET_DEV_TOOLS" ] || exec tools/dev.sh "$0"\n'
                                   'uv run python manage.py migrate\n'))

    def test_each_image_script_still_gates_its_uv(self):
        names = {Path(name).name: name for name in tracked('*.sh')}
        for script in IMAGE_SCRIPTS:
            with self.subTest(script):
                text = (ROOT / names[script]).read_text()
                self.assertTrue(needs_host(text))
                self.assertIn('DERBYNET_DEV_TOOLS', text)

    def test_a_script_listed_as_the_image_s_is_no_host_command(self):
        self.assertFalse(command_needs_host('server/tools/with-server.sh x', {'with-server.sh'}))
        self.assertTrue(command_needs_host('server/tools/with-server2.sh x', {'with-server2.sh'}))

    def test_python_a_docker_run_argument_runs_is_the_host_s(self):
        """`$(...)` and backticks in a docker call's arguments run on the
        host before docker starts (#561 re-review)."""
        self.assertTrue(needs_host('docker run -e N="$(python3 -c 1)" img true\n'))
        self.assertTrue(needs_host('docker run -e N=`uv run x` img true\n'))
        self.assertFalse(needs_host('docker run -e N="$(id -u)" img python3 -c 1\n'))
        # The call's arguments end at the `|`, inside the substitution.
        self.assertTrue(needs_host('docker run -e N=$(uv run| tr a b) img\n'))
        self.assertTrue(needs_host('docker run -e N="$(python3 -c 1 | tr a b)" img\n'))
        self.assertTrue(command_needs_host('docker run -u "$(python3 -c 1)" img', set()))
        self.assertTrue(command_needs_host('docker run -u `python3 -c 1` img', set()))
        self.assertTrue(command_needs_host('docker run -e V=$(python3) img', set()))
        self.assertFalse(command_needs_host('docker run -u "$(id -u)" img python3 -c 1', set()))
        self.assertFalse(command_needs_host('docker exec srv sh -c "cd /a && python3 x"', set()))

    def test_a_command_runs_on_the_host_but_through_dev_sh_or_gh(self):
        self.assertTrue(command_needs_host("sh -c 'cd x && uv run y'", set()))
        self.assertFalse(command_needs_host("tools/dev.sh sh -c 'cd x && uv run y'", set()))
        self.assertFalse(command_needs_host('gh api repos/o/r --jq ".x | python3"', set()))
        self.assertTrue(command_needs_host('tools/x.sh a', {'x.sh'}))
        self.assertFalse(command_needs_host('tools/y.sh a', {'x.sh'}))
        self.assertFalse(command_needs_host('extras/install.sh', {'install.sh'}))

    def test_a_tool_s_docstring_usage_lines_are_commands(self):
        """load_test.py's said `uv run python -m tools.load_test` (#580)."""
        source = ('"""Do x.\n\n    uv run python -m tools.x --y\n'
                  '    tools/dev.sh uv run python -m tools.x\n"""\n\n'
                  'def f():\n    """Run it.\n\n    uv run python -m tools.z\n    """\n')
        self.assertEqual(list(docstring_commands(source)),
                         [(3, 'uv run python -m tools.x --y'),
                          (4, 'tools/dev.sh uv run python -m tools.x')])
        self.assertEqual([c for _, c in docstring_commands(source)
                          if command_needs_host(c, set())],
                         ['uv run python -m tools.x --y'])
        self.assertEqual(list(docstring_commands('import os\nX = """\n    uv run x\n"""\n')), [])

    def test_a_text_that_says_the_host_s_python_runs_it_counts(self):
        """golden_inputs.py and file_kinds.py said so until #561's review."""
        self.assertEqual(says_host_runs('x\nloads this file by its path with the\nhost\'s python3.'),
                         [(2, "with the host's python3")])
        self.assertEqual(says_host_runs('so `capture.sh` can run it with the host\'s python3.'),
                         [(1, "with the host's python3")])
        self.assertEqual(says_host_runs('# it runs under the\n# host python3.12'),
                         [(1, 'under the # host python3.12')])
        self.assertEqual(says_host_runs('under the python3 that plan/bin/dev-python gives it'), [])
        self.assertEqual(says_host_runs('# A host\'s python3, python3.14 and uv: each exits 127.'),
                         [])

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
        command = 'server/tools/load-run.sh 30'
        self.assertTrue(excepted('server/README.md', command))
        self.assertFalse(excepted('docs/other.md', command))
        self.assertFalse(excepted('server/README.md', 'uv run pytest'))

