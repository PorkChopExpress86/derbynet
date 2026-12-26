"""Lint the Django migration plan's issue bodies, read live from GitHub.

Usage: python3 -I plan/lint-issues.py [--repo OWNER/NAME] [--labels L,...] [--file N=PATH ...]
                                     [--write [--title TITLE]]

Reads every issue labeled django-migration, then checks each body for:
- style: no em or en dashes, curly quotes, mid-sentence colons, or filler words
- section order for kind:spec and kind:ticket issues
- an open kind:ticket whose Goal asserts a cause ("can land", "because",
  "caused by") while Current PHP behavior or Scope marks an observation or
  a cause unverified ("not yet verified", "observed once", "not reproduced",
  "suspect")
- in an open kind:ticket or kind:spec, a sentence that says what a PHP file
  does ("`fake-timer.php` links ...") with no `file:line` cite in it
  (plan/php_cites.py, #346)
- in an open kind:ticket that names a CI Postgres job (`pytest (postgres)`),
  an open box asking for a run under load that names no database (#412)
- cited repository paths that exist in this checkout, and for a --file
  draft on origin/master too (LINT_BASE); one the checkout lacks passes when
  plan/deleted-php-files.tsv lists it or a file under it (D171)
- #N references that name an existing issue
- forward-only ## Dependencies, with no cycles across the plan
- open kind:ticket and kind:spec issues that a merged PR closes, unless a
  "## Still open" section names what is left
- ready-for-agent on an open ticket that a merged PR is "Part of", unless a
  "## Still open" section names what is left
- in a --file draft, a `~/.cache/derbynet-drafts/` path this machine lacks,
  or a conflict mark that plan/bin/issue-draft left
- ready-for-agent on an open ticket with an open dependency that has no
  "## Still open" section
- blocked on an open ticket whose dependencies are all closed or have a
  "## Still open" section, unless a "## Waiting on" section names what it
  waits on

--file N=PATH lints a local draft in place of issue N's live body, so an edit can be
checked before `gh issue edit N --body-file PATH`. A draft for an issue not
created yet takes `--file 0=PATH`: it is linted as a new open issue with the
labels `--labels` names (default kind:ticket). Exits 1 on any finding.
A draft the tool cannot open is refused with the folders dev.sh mounts:
#640's lead gave one in the session scratchpad and got a traceback.

A `gh issue list` or `gh pr list` that returns its --limit exits 1 naming
the limit, since gh drops the oldest past it with no warning (#613).

--write then puts each draft with no finding of its own on GitHub, from the
bytes the lint read: `gh issue edit N` for issue N, and for `--file 0=` a new
issue, `gh issue create --title TITLE` with the django-migration label and
those `--labels` name. A draft whose file changed after the lint read it is
not written, nor a new one whose title an open issue has, so a rerun never
makes the issue twice, nor any draft when GitHub, asked about each draft's
number (`gh api repos/OWNER/NAME/issues/N`), names one a pull request or no
issue. An edit needs PATH.was, the live body the draft holds already, which
`plan/bin/issue-draft N PATH` saves: a draft with none is not written, nor one
whose issue GitHub now holds with another body, and the difference is printed.
Another session edited #854 and #855 while triage's drafts of them waited, and
only a hand comparison kept those edits (triage retro, 2026-12-26). It exits 0 when every draft was written; other issues' findings are
printed, not counted. #550's lead linted six follow-up drafts, a fix round
edited two, and the lead filed them 25 min later: #607 and #609 went up with
three mid-sentence colons and a path only #550's branch had, and plan-checks
failed on every PR until the lead edited them (#550 retro).
"""
import difflib, glob, json, os, re, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# -I leaves this script's folder off sys.path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import php_cites  # noqa: E402
GH = os.environ.get('GH', 'gh')
args = sys.argv[1:]
repo = 'PorkChopExpress86/derbynet'
drafts = {}
paths = {}
new_labels = ['kind:ticket']
write = False
title = None
labels_given = False
while args:
    a = args.pop(0)
    if a == '--repo':
        repo = args.pop(0)
    elif a == '--labels':
        new_labels = [l for l in args.pop(0).split(',') if l]
        labels_given = True
    elif a == '--file':
        n, path = args.pop(0).split('=', 1)
        if not os.path.isfile(path):
            sys.exit(f"lint-issues: no draft at {path}: the tool runs in server/tools/dev.sh,"
                     " which mounts the checkout and ~/.cache/derbynet-drafts/ only; draft it"
                     " there")
        paths[int(n)] = path
        drafts[int(n)] = open(path, encoding='utf-8').read()
    elif a == '--write':
        write = True
    elif a == '--title':
        title = args.pop(0)
    else:
        sys.exit(__doc__)
if write and not drafts:
    sys.exit('--write takes a --file N=PATH to write')
if write and 0 in drafts and not title:
    sys.exit('--write of --file 0= makes a new issue, which takes --title TITLE')
if title is not None and not (write and 0 in drafts):
    sys.exit('--title names the new issue --write makes from --file 0=')
if labels_given and 0 not in drafts:
    sys.exit('--labels names the labels of the new issue --file 0= stands for; '
             'an edit keeps its issue\'s labels')

def gh(*argv):
    """The output of a gh call. A failed call (rate limit, no network, not
    logged in) exits with gh's own message, since the lint cannot run without
    the live issues; running it again is the usual fix."""
    done = subprocess.run([GH, *argv], capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"gh {' '.join(argv[:2])} failed, so the lint did not run:\n{done.stderr.strip()}")
    return done.stdout


def gh_list(kind, limit, *argv):
    """`gh KIND list` with --limit LIMIT, as a list. gh lists the newest first
    and drops the oldest past the limit with no warning, so a list that
    reaches it exits rather than pass a cut list for the whole repo (#613)."""
    items = json.loads(gh(kind, 'list', '--repo', repo, '--state', 'all',
                          '--limit', str(limit), *argv))
    if len(items) >= limit:
        sys.exit(f'gh {kind} list returned {len(items)} items, its --limit {limit}, so it may '
                 f'leave out the oldest; the lint did not run. Raise that limit in '
                 f'plan/lint-issues.py')
    return items


issues = {i['number']: i for i in gh_list('issue', 500, '--label', 'django-migration',
                                          '--json', 'number,state,body,labels')}
for n, body in drafts.items():
    # A number GitHub has not given out yet (0 for a draft) is a new issue.
    issues.setdefault(n, {'number': n, 'state': 'OPEN', 'labels': [
        {'name': name} for name in ['django-migration', *new_labels]]})['body'] = body


listed_issues = gh_list('issue', 1000, '--json', 'number,state,title')
all_numbers = {i['number'] for i in listed_issues}
prs = {i['number'] for i in gh_list('pr', 1000, '--json', 'number,state,title')}


def not_an_issue(n):
    """Why `gh issue edit n` must not run, or None when n is an issue. It asks
    GitHub about n itself, since a list leaves out what it cuts (#613), and
    `gh issue edit` takes a PR's number too and would overwrite its body (#612's
    review)."""
    done = subprocess.run([GH, 'api', f'repos/{repo}/issues/{n}'], capture_output=True, text=True)
    if done.returncode:
        if '(HTTP 404)' in done.stderr:
            return f'#{n} is no issue'
        sys.exit(f'gh api repos/{repo}/issues/{n} failed, so nothing was written:\n'
                 f'{done.stderr.strip()}')
    if 'pull_request' in json.loads(done.stdout):
        return f'#{n} is a pull request'
    return None


def text_of(body):
    """`body` with the line ends and the last newline GitHub and `gh --jq`
    change left out."""
    return (body or '').replace('\r\n', '\n').rstrip('\n')


def edited_since(n, path, body):
    """Why draft `body` of issue n must not replace what GitHub holds now, or
    None. A live body equal to the draft is an earlier run's own write."""
    draft = f'`plan/bin/issue-draft {n} {path}`'
    try:
        # newline='' keeps a lone CR, which the live body has too.
        with open(path + '.was', encoding='utf-8', newline='') as f:
            was = text_of(f.read())
    except FileNotFoundError:
        return (f'no {path}.was, so nothing says which body the draft started from. Move the '
                f'draft away, run {draft}, and put its changes into the new one')
    except (OSError, UnicodeError) as error:
        return f'{path}.was cannot be read: {error}'
    done = subprocess.run([GH, 'api', f'repos/{repo}/issues/{n}'], capture_output=True, text=True)
    if done.returncode:
        return f'gh api repos/{repo}/issues/{n} failed: {done.stderr.strip()}'
    live = text_of(json.loads(done.stdout)['body'])
    if live in (was, text_of(body)):
        return None
    diff = difflib.unified_diff(was.split('\n'), live.split('\n'), f'{path}.was',
                                f'#{n} on GitHub', lineterm='')
    return (f'its body on GitHub is no longer {path}.was, which the draft started from. '
            f'{draft} merges this change into the draft:\n' + '\n'.join(diff))


if write:
    refused = [why for why in map(not_an_issue, sorted(n for n in drafts if n)) if why]
    if refused:
        sys.exit('--write edits issues; ' + ', '.join(refused))

TICKET = ['Goal', 'Current PHP behavior', 'Scope', 'Out of scope', 'Acceptance criteria',
          'Risks and notes', 'Dependencies', 'References']
SPEC = ['Summary', 'Context', 'Proposal', 'Alternatives considered', 'Open questions for the owner',
        'Acceptance criteria', 'Dependencies', 'References']
# What keeps an issue open after a merged PR closes it, and what a blocked ticket
# waits on besides its dependencies. Each is a section with text under it.
STILL_OPEN = 'Still open'
WAITING_ON = 'Waiting on'
# Sections a body may add without breaking the order check.
EXTRA = {'PHP defects to fix', 'Owner decisions', STILL_OPEN, WAITING_ON}
# server/ is left out: the plan cites many server/ files that M1 to M6 create.
REPO_ROOTS = ('website/', 'testing/', 'timer/', 'extras/', 'installer/', 'docs/', 'templates/', '.github/', 'plan/')
WEBSITE_ROOTS = ('js/', 'css/', 'inc/', 'kiosks/', 'img/', 'ajax/', 'print/', 'sql/')
# Cited paths that do not exist on purpose: build outputs (gitignored) and files a ticket creates.
ALLOWED_MISSING = {
    'website/inc/banner.inc': 'Ant output, gitignored copy of templates/banner.inc',
    'website/timer.php': 'Ant output, gitignored',
    'website/local': 'runtime config folder, gitignored',
    'website/js/timer/': 'Ant output, gitignored',
    'website/js/timer/profiles.js': 'Ant output, gitignored',
    'js/timer/clock-worker.js': 'Ant output, gitignored',
    'website/js/adapter.js': 'fetched by the webrtc-adapter Ant target, gitignored',
    'js/adapter.js': 'fetched by the webrtc-adapter Ant target, gitignored',
    'js/please-check-in.js': 'referenced by please-check-in.kiosk but missing from the repo (a PHP defect)',
    'testing/output.curl': 'suite run artifact, gitignored',
    'testing/debug.curl': 'suite run artifact, gitignored',
    'docs/dist/Quick Reference.pdf': 'Ant output',
    'docs/dist/': 'created by docs',
    'website/quickref.pdf': 'Ant output',
    '.github/workflows/server.yml': 'created by scaffold',
    'installer/debian/server-django/': 'created by pkg-debian',
    'installer/desktop/': 'created by pkg-desktop',
    'docs/tools/fodt-to-md.sh': 'created by docs',
    'docs/developer-guide.md': 'created by docs',
    'docs/upgrading-from-php.md': 'created by cutover',
    'sql/odbc/schema.inc': 'named as missing by php-defects C39',
    'testing/query.sh': 'named as missing by php-defects C45',
    'docs/pi-setup.md': 'deleted by D139',
    'docs/photo-stand.md': 'deleted by D139',
    '.github/workflows/pi-images.yml': 'deleted by D139',
    'extras/docker/ci/checks.sh': 'deleted by D139',
    'extras/docker/ci/checks.sh timer': 'deleted by D139',
}
REVERSE = re.compile(r'depends? on this|depend on this|^- (Related to|Works best|Feeds|Uses|Consumed by)'
                     r'|run-time needs|not build blockers', re.I)
FOOTER = re.compile(r'\n---\n_Part of the Django migration plan\..*\Z', re.S)

findings, notes, deps = [], [], {}


def strip_code(line):
    line = re.sub(r'`[^`]*`', '``', line)
    line = re.sub(r'"[^"]*"', '""', line)  # quoted UI text keeps its own punctuation
    return re.sub(r'https?://\S+', 'URL', line)


def section(text, name):
    m = re.search(r'^## ' + re.escape(name) + r'\n(.*?)(?=^## |\Z)', text, re.S | re.M)
    return m.group(1) if m else None


# The files #62 deletes, which a body may still name (D171): a row each, its
# line count, a tab and its path. plan/bin/deleted-php-files writes it.
DELETED = 'plan/deleted-php-files.tsv'


def with_folders(names):
    """Each path in `names`, and each folder of one."""
    paths = set()
    for name in names:
        parts = name.split('/')
        paths.update('/'.join(parts[:i]) for i in range(1, len(parts) + 1))
    return paths - {''}


def listed(text):
    """Each file, and each folder of one, in the list of deleted files."""
    return with_folders(php_cites.listed_files(text))


def base_paths(ref):
    """Every file and folder in `ref`'s tree and on its list of deleted files,
    or None when `ref` is not fetched."""
    done = subprocess.run(['git', '-C', ROOT, 'ls-tree', '-r', '--name-only', '-z', ref],
                          capture_output=True, text=True)
    if done.returncode:
        return None
    # Nothing on stdout where `ref` holds no list.
    shown = subprocess.run(['git', '-C', ROOT, 'show', f'{ref}:{DELETED}'],
                           capture_output=True, text=True)
    return with_folders(done.stdout.split('\0')) | listed(shown.stdout)


# Every cited path must exist in this checkout or be on its list of deleted
# files, so a PR that deletes or renames another fails its own plan-checks. A
# --file draft's paths must also be on origin/master, the tree a reader of the
# new body and the issue-event lint on master see: #307's draft, linted in
# #61's worktree, passed on docs/dev-timer-protocol.md, which only that branch
# had (#61 retro). Live bodies are left to the checkout, since a PR that adds a
# path a live issue already cites passes then. LINT_BASE names another tree,
# for plan/tests.
BASE = os.environ.get('LINT_BASE', 'origin/master')
on_base = base_paths(BASE) if drafts else None
# A scratch repository of plan/tests may hold no list.
deleted = set()
if os.path.exists(os.path.join(ROOT, DELETED)):
    deleted = listed(open(os.path.join(ROOT, DELETED), encoding='utf-8').read())


# A --file draft's path under the drafts folder must exist on this machine,
# the lead's, which runs the lint before `gh issue edit`: #400's body cited
# #383's probe logs, which no folder held, and its implementer found none
# (#400 retro). A live body is left alone, since CI has no drafts folder.
DRAFTS = '~/.cache/derbynet-drafts/'


def check_draft_path(n, p):
    if n in drafts and not glob.glob(os.path.expanduser(p.split(' ')[0])):
        findings.append(f'#{n}: drafts path `{p}` is on no disk here; commit what the '
                        f'ticket needs, or cite where it is')


def check_path(n, tok):
    p = re.sub(r':\d+(-\d+)?$', '', tok.strip())
    if p.startswith(DRAFTS):
        if not any(c in p for c in '<>{}$'):  # a placeholder: <N>, ${N}
            check_draft_path(n, p)
        return
    if any(c in p for c in '<>*{}?=&%$'):
        return
    if p.startswith(REPO_ROOTS) or p in ('build.xml', 'README.md'):
        cands = [p]
    elif p.startswith(WEBSITE_ROOTS):
        cands = [p, 'website/' + p]
    else:
        return
    if ' ' in p:
        cands.append(p.split(' ')[0])
    here = [c for c in cands if os.path.exists(os.path.join(ROOT, c.rstrip('/')))]
    if here and not (n in drafts and on_base is not None
                     and not any(c.rstrip('/') in on_base for c in here)):
        return
    if p in ALLOWED_MISSING:
        notes.append(p)
        return
    if here:
        findings.append(f'#{n}: path `{p}` is in this checkout but not on {BASE}; '
                        f'cite it once it merges, or the lint on master fails')
        return
    if not any(c.rstrip('/') in deleted for c in cands):
        findings.append(f'#{n}: missing path `{p}`')


# Words that mark an observation or a cause as not yet checked, in the
# sections that state the facts (MARKED_IN), and the words a Goal uses to
# assert a cause as fact. #282's Goal said CI's run "can land it on one
# worker", while its Current PHP behavior said the failure was "observed once
# and has not been reproduced since" and its suspect "not yet verified"; the
# mechanism proved false (#282 retro). A bare "unverified", as in "PHP
# rejects unverified input", is a domain word, not a mark.
UNVERIFIED = re.compile(
    r'\bnot yet (?:been )?(?:verified|confirmed|measured|reproduced)\b|\bobserved once\b'
    r'|\bnot (?:been )?reproduced\b|\bsuspect(?:ed)?\b', re.I)
MARKED_IN = ('Current PHP behavior', 'Scope')
ASSERTS = re.compile(
    r'\bcan(?:not)? (?:land|hit|fail|break|cause|trigger|happen)\b|\bbecause\b'
    r'|\bcaused by\b|\bdue to\b|\bthe cause is\b', re.I)


def unverified_cause(n, text):
    """Each Goal line of an open ticket that asserts a cause while Current
    PHP behavior or Scope marks an observation or a cause unverified. Code spans and quoted text are
    left out, as for the style checks."""
    marks, goal, head, in_fence = [], [], None, False
    for ln, line in enumerate(text.splitlines(), 1):
        if line.startswith('```'):
            in_fence = not in_fence
            continue
        if line.startswith('## ') and not in_fence:
            head = line[3:].strip()
            continue
        if in_fence or head is None:
            continue
        bare = strip_code(line)
        if head == 'Goal':
            goal += [(ln, m.group(0)) for m in ASSERTS.finditer(bare)]
        elif head in MARKED_IN and (m := UNVERIFIED.search(bare)):
            marks.append((ln, head, m.group(0)))
    if not marks:
        return
    mark_ln, mark_head, mark = marks[0]
    for ln, words in goal:
        findings.append(
            f'#{n}:{ln}: the Goal asserts a cause ("{words}") while line {mark_ln} '
            f'of "{mark_head}" says "{mark}"; a Goal states the symptom to make pass and '
            'leaves the mechanism to the first box')


def uncited_php(n, text):
    """Each sentence of an open ticket or spec that says what a PHP file does
    with no `file:line` cite (#346): D98 first said PHP's `fake-timer.php`
    links the dashboard and the timer test, where `fake-timer.php:99-100`
    links `coordinator.php` and `timer.php`."""
    for ln, words, _ in php_cites.uncited(text):
        findings.append(f'#{n}:{ln}: "{words}" says what a PHP file does with no '
                        'file:line cite in its sentence; cite the line (`fake-timer.php:99-100`)')


POSTGRES_JOB = re.compile(r'\b[\w.-]+ \((?:\w+, )?postgres(?:, [^()]+)?\)', re.I)
UNDER_LOAD = re.compile(r'^\s*[-*] \[ \] .*\bunder[ -]load\b', re.I)
DATABASE = re.compile(r'\b(?:postgres|postgresql|sqlite|(?:both|each|every|either) '
                      r'(?:databases?|engines))\b', re.I)


def load_database(n, text):
    """Each open box of an open ticket that asks for a run under load and
    names no database, when the body names a CI Postgres job such as
    `pytest (postgres)`, `pytest (postgres, test endpoints)` or `shell
    (postgres, group 2)`, code spans included. #412 failed in `pytest
    (postgres)`, its box said only "25 counts under load", and its first load
    run queued on SQLite (#412 retro)."""
    job = POSTGRES_JOB.search(text)
    if not job:
        return
    for ln, line in enumerate(text.splitlines(), 1):
        if UNDER_LOAD.match(line) and not DATABASE.search(line):
            findings.append(
                f'#{n}:{ln}: the body names CI\'s "{job.group(0)}" job while this box asks '
                'for a run under load and names no database; write "on Postgres" (or the '
                'database it should run on), since a flake repeats on the database it failed on')


def conflict_marks(n, text):
    """Each mark of a merge by plan/bin/issue-draft left in draft n."""
    for ln, line in enumerate(text.splitlines(), 1):
        if re.match(r'(<{7}|>{7}) |={7}$', line):
            findings.append(f'#{n}:{ln}: conflict mark: {line[:60]}')


for n, body in drafts.items():
    conflict_marks(n, body)


def kind(issue):
    names = {l['name'] for l in issue['labels']}
    return 'spec' if 'kind:spec' in names else 'ticket' if 'kind:ticket' in names else 'epic'


for n, issue in sorted(issues.items()):
    text = FOOTER.sub('', issue['body'].replace('\r\n', '\n'))
    k = kind(issue)
    if k == 'epic' and n != 2:
        continue  # milestone epics are generated checklists; the roadmap (#2) is prose
    heads = [h for h in re.findall(r'^## (.+)$', text, re.M) if h not in EXTRA]
    if k in ('spec', 'ticket') and issue['state'] == 'OPEN':
        want = SPEC if k == 'spec' else TICKET
        if heads != want:
            findings.append(f'#{n}: sections {heads} != {want}')
        uncited_php(n, text)
        if k == 'ticket':
            unverified_cause(n, text)
            load_database(n, text)
    in_fence = False
    for ln, line in enumerate(text.splitlines(), 1):
        if line.startswith('```'):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for ch, name in (('—', 'em dash'), ('–', 'en dash'), ('“', 'curly quote'),
                         ('”', 'curly quote'), ('‘', 'curly apostrophe'), ('’', 'curly apostrophe')):
            if ch in line:
                findings.append(f'#{n}:{ln}: {name}')
        bare = strip_code(line)
        if line.startswith('#') or re.match(r'^\|[-| :]+\|$', bare):
            continue
        for m in re.finditer(r'(\S):(\s+)(\S)', bare):
            findings.append(f'#{n}:{ln}: mid-sentence colon: ...{bare[max(0, m.start() - 30):m.end() + 20]}')
        for m in re.finditer(r'\b(e\.g\.|i\.e\.|etc\.|simply|easily|leverage|utilize|robust|seamless|Additionally)',
                             bare, re.I):
            findings.append(f'#{n}:{ln}: word {m.group(1)}')
        for ref in re.findall(r'(?<![\w/&])#(\d+)\b', bare):
            if int(ref) not in all_numbers and int(ref) not in prs:
                findings.append(f'#{n}:{ln}: reference #{ref} names no issue or PR')
    for tok in set(re.findall(r'`([^`]+)`', text)):
        check_path(n, tok)
    dep_text = section(text, 'Dependencies')
    if dep_text is not None:
        for line in dep_text.splitlines():
            if '#' in line and REVERSE.search(line):
                findings.append(f'#{n}: Dependencies line is not a forward dependency: {line.strip()[:100]}')
        found = sorted({int(d) for d in re.findall(r'(?<![\w/&])#(\d+)\b', strip_code(dep_text))} & issues.keys())
        if n in found:
            findings.append(f'#{n}: depends on itself')
        deps[n] = [d for d in found if d != n and kind(issues[d]) != 'epic']

state, stack = {}, []


def visit(s):
    state[s] = 1
    stack.append(s)
    for d in deps.get(s, []):
        if state.get(d) == 1:
            findings.append('dependency cycle: ' + ' -> '.join(f'#{x}' for x in stack[stack.index(d):] + [d]))
        elif d not in state:
            visit(d)
    stack.pop()
    state[s] = 2


for s in sorted(deps):
    if s not in state:
        visit(s)

# "Part of #N" outside code, as pr-evidence reads it in a PR body.
PART_OF = re.compile(r'\bPart of #(\d+)\b', re.I)
parts = {}  # {issue: [merged PRs that say "Part of #issue"]}, from merged_closers()


def strip_fences(body):
    body = re.sub(r'^(`{3,}|~{3,}).*?^\1', '', body, flags=re.S | re.M)
    return re.sub(r'`[^`\n]*`', '', body)


CLOSING = re.compile(r'\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+#(\d+)\b', re.I)


def git(*argv):
    return subprocess.run(['git', '-C', ROOT, *argv], capture_output=True, text=True).returncode == 0


def merged_closers():
    """{issue: [merged PRs that close it]}, from each PR's closingIssuesReferences
    and the Closes/Fixes/Resolves #N lines of its body. Only PRs into master count.
    A PR GitHub shows as closed
    counts as merged when its head commit is on origin/master, as when the lead
    merges it by hand."""
    pulls = gh_list('pr', 1000, '--json',
                    'number,state,baseRefName,headRefOid,closingIssuesReferences,body')
    have_master = git('rev-parse', '--verify', '--quiet', 'origin/master^{commit}')
    if not have_master:
        notes_out.append('origin/master is not fetched, so a PR GitHub shows as closed '
                         'never counts as merged')
    owner, name = repo.split('/')
    closers = {}
    for pr in pulls:
        if pr['baseRefName'] != 'master':
            continue
        merged = pr['state'] == 'MERGED' or (
            pr['state'] == 'CLOSED' and have_master
            and git('merge-base', '--is-ancestor', pr['headRefOid'], 'origin/master'))
        if not merged:
            continue
        closed = {int(n) for n in CLOSING.findall(pr['body'] or '')}
        closed |= {r['number'] for r in pr['closingIssuesReferences']
                   if r['repository']['name'] == name and r['repository']['owner']['login'] == owner}
        for n in closed:
            closers.setdefault(n, []).append(pr['number'])
        for n in {int(n) for n in PART_OF.findall(strip_fences(pr['body'] or ''))} - closed:
            parts.setdefault(n, []).append(pr['number'])
    return closers


def has_section(issue, name):
    text = section(FOOTER.sub('', issue['body'].replace('\r\n', '\n')), name)
    return bool(text and text.strip())


notes_out = []
if drafts and on_base is None:
    notes_out.append(f'{BASE} is not fetched, so the drafts\' cited paths were checked in '
                     'this checkout only')
closers = merged_closers()
for n, issue in sorted(issues.items()):
    k, labels = kind(issue), {l['name'] for l in issue['labels']}
    if issue['state'] != 'OPEN' or k == 'epic':
        continue
    if n in closers and not has_section(issue, STILL_OPEN):
        prs_text = ', '.join(f'#{p}' for p in sorted(closers[n]))
        findings.append(f'#{n}: open, but merged PR {prs_text} closes it; close it, or add a '
                        f'"## {STILL_OPEN}" section that names what is left')
    if k != 'ticket':
        continue
    # A merged PR that is part of a ready ticket did some of its work, so the
    # body names what is left, or the next pick builds it again: PR 438 was
    # "Part of #430", whose body kept its boxes unticked and no "Still open",
    # and #430 was dispatched with its work done (#470 retro).
    if 'ready-for-agent' in labels and n in parts and not has_section(issue, STILL_OPEN):
        prs_text = ', '.join(f'#{p}' for p in sorted(parts[n]))
        findings.append(f'#{n}: ready-for-agent, but merged PR {prs_text} is part of it; add a '
                        f'"## {STILL_OPEN}" section that names what is left, or close it')
    # A dependency whose work has merged and that stays open only for the boxes its
    # "Still open" section names no longer holds back the tickets after it.
    open_deps = [d for d in deps.get(n, [])
                 if issues[d]['state'] == 'OPEN' and not has_section(issues[d], STILL_OPEN)]
    if 'ready-for-agent' in labels and open_deps:
        findings.append(f'#{n}: ready-for-agent, but depends on open '
                        + ', '.join(f'#{d}' for d in open_deps))
    if ('blocked' in labels and not open_deps
            and not has_section(issue, WAITING_ON) and not has_section(issue, STILL_OPEN)):
        findings.append(f'#{n}: blocked, but every dependency is closed or has a '
                        f'"## {STILL_OPEN}" section; drop the label, or add a '
                        f'"## {WAITING_ON}" section that names what it waits on')

for note in notes_out:
    print(f'note: {note}')
for f in findings:
    print(f)
print(f'{len(findings)} findings, {len(set(notes))} allowed missing paths, {len(issues)} issues, '
      f'{sum(len(v) for v in deps.values())} dependency edges')
if not write:
    sys.exit(1 if findings else 0)


def own(n, finding):
    """Whether `finding` holds draft n back: it starts `#n:`, or is a cycle,
    which a draft's Dependencies may have made."""
    return bool(re.match(rf'#{n}:', finding)) or finding.startswith('dependency cycle')


unwritten = 0
same_title = [i['number'] for i in listed_issues if i['state'] == 'OPEN' and i['title'] == title]
for n, body in sorted(drafts.items()):
    if any(own(n, f) for f in findings):
        print(f'not written, #{n}: its findings are above')
        unwritten += 1
        continue
    with open(paths[n], encoding='utf-8') as f:
        if f.read() != body:
            print(f'not written, #{n}: {paths[n]} changed after the lint read it; lint it again')
            unwritten += 1
            continue
    if n == 0 and same_title:
        print(f'not written, #0: open issue #{same_title[0]} has the title {title!r}; '
              f'edit it with --file {same_title[0]}=PATH, or give another title')
        unwritten += 1
        continue
    if n and (why := edited_since(n, paths[n], body)):
        print(f'not written, #{n}: {why}')
        unwritten += 1
        continue
    if n == 0:
        argv = ['issue', 'create', '--repo', repo, '--title', title, '--body-file', '-']
        for name in ['django-migration', *new_labels]:
            argv += ['--label', name]
    else:
        argv = ['issue', 'edit', str(n), '--repo', repo, '--body-file', '-']
    done = subprocess.run([GH, *argv], input=body, capture_output=True, text=True)
    if done.returncode:
        # GitHub may have made the change before gh failed.
        if n == 0:
            sys.exit(f'gh issue create failed, and the issue titled {title!r} may have been '
                     f'made; a rerun refuses it if it was:\n{done.stderr.strip()}')
        sys.exit(f'gh issue edit failed, and #{n} may or may not have its new body; '
                 f'a rerun is safe:\n{done.stderr.strip()}')
    url = done.stdout.strip()
    if n == 0:
        print(f'created #{url.rsplit("/", 1)[-1]} from {paths[0]}: {url}', flush=True)
    else:
        # Its .was is from before this write, so a merge from it would bring back
        # what another session takes out of the new body.
        print(f'wrote #{n}: {url}; before its next edit, remove {paths[n]} and {paths[n]}.was',
              flush=True)
sys.exit(1 if unwritten else 0)
