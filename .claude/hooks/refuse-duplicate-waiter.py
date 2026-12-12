#!/usr/bin/env python3
"""PreToolUse hook: refuse a background Bash command while the same command
already runs in the background, a foreground `until` or `while` loop that
sleeps, and a foreground wait on a log longer than the call can block: a
`timeout` on a followed log, or `detach.sh --wait`, over 170 s or over the
call's own timeout less 10 s.

#446, #400, #470 and #48 each started a second background waiter on a run
already being waited on (their retro lists), and each copy later woke the
agent with the same notification. Claude Code runs a background command as
`bash -c '... eval '<command>' < /dev/null ...'`, so a live copy shows up
in /proc/*/cmdline with the command quoted that way. When the eval form
changes, the hook finds nothing and lets every call through.

A foreground loop that sleeps until a file says a run ended is a waiter
too: the Bash tool moves it to the background after about 3 min, where it
is one more waiter (plan/AGENT-BRIEF.md, Evidence). #409, #463, the #499
retro and #500 each typed one on a run's log; #500's was TaskStopped
(#500 retro). A loop inside a quoted string, a heredoc body or a comment
is left alone, as a script being written, and so is a `for` loop. A
`sleep` counts only inside the loop's own `do ... done`, so a sleep after
a `while read` loop is no waiter. A counter loop, whose condition is one
comparison with a literal of at most 60 (`while [ $i -lt 5 ]`), runs as a
`for _ in $(seq 5)` loop does; one joined with `||` or `&&` to a check,
`until grep ... || [ $i -ge 30 ]`, is a waiter (PR #517's review).

A foreground `timeout N` over 170 s on a followed log (`tail -f`, `-F`,
`--follow`) in one simple command or pipeline is a waiter for the same
reason: the Bash tool moves it to the
background at 180 s whatever the call's own timeout, so it no longer blocks
and a second copy follows. #556 module 13's implementer typed
`timeout 590 grep -m1 ... <(tail -n +1 -F LOG)` with a 600 s call timeout
twice, both moved at 180 s, then duplicated (#556 module 13 retro), as
module 11's had. `timeout 170` in a call with a 180 s timeout returns in
the foreground, exit 124 meaning not yet, and so does
`server/tools/detach.sh --wait LOG` (160 s). A
`timeout` and a follow in two commands joined by `;`, `&&`, `||`, `&` or a
newline are left alone (PR 708's review). So are a follow the hook cannot
see: inside `bash -c '...'`, a duration in a variable (`timeout $T`), and
`docker logs -f` or `journalctl -f`.

The call's own timeout bounds a wait too: the Bash tool's default is 120 s,
so a call that sets none ends before `timeout 170` or `detach.sh --wait
LOG`'s 160 s do. #702's implementers sent four `timeout 170` waits and a
first wait with no call timeout, and each left a stray waiter whose
notification read as the run's end (#702 retro). A wait passes when it is
at most the call's timeout (default DEFAULT_CALL_S) less MARGIN_S, and at
most 170 s; `detach.sh --wait LOG SECONDS` waits SECONDS, 160 without.

A hook matched on `Bash` alone also gets each Monitor command, named
`Bash` and with only its command and description, so the loop rule
refused the Monitor watch its own message names (#501 and #514 retro).
The matcher names Monitor too, and Claude Code then sends a Monitor call
under its own name, which this hook lets through.

A command that detaches a run with `disown`, `nohup` or `setsid`, in the
foreground or the background, is refused too: no task id stops that run,
and no notification says it ended. #743's implementer started its last
mutation chain with `&` and `disown` and polled its log (#743 retro).
`run_in_background` gives a run a task id, and `server/tools/detach.sh`
starts one that must outlive the agent (plan/AGENT-BRIEF.md, Evidence).
The word counts only as the command a simple command runs, after the
keywords, variable assignments and wrappers (`timeout N`, `sudo`, `env`,
`exec`, `command`, `nice`) before it, and outside quotes, heredoc bodies
and comments: `grep -n disown FILE` and `rm /tmp/nohup` name it as an
argument and run (PR 749's review). A detach inside `bash -c '...'` or
`ssh host "..."` passes, as the loops above do.
"""

import json
import os
import re
import sys

# A loop's header, its `do` after a `;` or a newline as in
# plan/tests/test_stub_loops.py's HEAD.
HEADER = re.compile(r"(?<![\w-])(?:until|while)\b(?P<condition>[^\n;]*)(?:;|\n)\s*do\b")
COUNTER = re.compile(r"\[\s*\S+\s+-(?:lt|le|ge|gt)\s+(\d+)\s*\]")
DO_DONE = re.compile(r"\b(do|done)\b")
MAX_COUNT = 60
# A follow of a log, a `timeout` with its options and duration (`timeout -k 5
# 590`, `timeout --signal=INT 10m`), what ends a simple command or pipeline,
# when the Bash tool moves a foreground call to the background, and the
# longest wait this hook leaves in the foreground.
FOLLOW = re.compile(r"(?<![\w-])tail\b[^\n|;&]*?\s(?:-[a-zA-Z]*[fF][a-zA-Z]*|--follow)\b")
TIMEOUT = re.compile(
    r"(?<![\w-])timeout(?:\s+(?:-[ks]\s*\S+|--(?:kill-after|signal)=\S+|-[-\w]+))*"
    r"\s+(\d+(?:\.\d+)?)([smhd]?)(?=\s)"
)
UNIT = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
LIST_SEPARATOR = re.compile(r"\|\||&&|;|\n|(?<![>&|])&(?![>&])")
MOVED_AT = 180
MAX_WAIT = 170
# The Bash tool's timeout when a call gives none, and the room a wait leaves
# under the call's timeout for the commands around it.
DEFAULT_CALL_S = 120
MARGIN_S = 10
# `detach.sh --wait LOG [SECONDS]`, and its default (server/tools/detach.sh).
# SECONDS is a whole word, so the 2 of `2>&1` is a redirect (PR 725's review).
DETACH_WAIT = re.compile(
    r"(?<![\w-])(?:\S*/)?detach\.sh\s+--wait\s+\S+(?:\s+(\d+)(?=[\s|&)]|$))?"
)
DETACH_DEFAULT = 160
# The commands that detach what they start from the shell; what starts a
# simple command; the words before a simple command's own command: shell
# keywords, a variable assignment, and wrappers, with the options of theirs
# that take a value.
DETACHERS = {"disown", "nohup", "setsid"}
# `||` and `&&` split as `|` and `&` do, and a case arm starts after `)`.
# A parameter's `${name}` splits to `name}`, which runs nothing.
COMMAND_START = re.compile(r"[;&|(){\n]")
KEYWORDS = {"!", "if", "then", "elif", "else", "while", "until", "do", "time"}
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
WRAPPERS = {"command": (), "env": ("-u",), "exec": (), "nice": ("-n",),
            "sudo": ("-u", "-g"), "timeout": ("-k", "-s")}


def waits(code):
    """Whether `code` holds an `until` or `while` loop whose own body sleeps,
    other than a counter loop."""
    for header in HEADER.finditer(code):
        counter = COUNTER.fullmatch(header["condition"].strip())
        if counter and int(counter[1]) <= MAX_COUNT:
            continue
        depth = 1
        for word in DO_DONE.finditer(code, header.end()):
            depth += 1 if word[1] == "do" else -1
            if depth == 0:
                if re.search(r"\bsleep\b", code[header.end() : word.start()]):
                    return True
                break
    return False


def detacher(code):
    """The first of DETACHERS that a simple command of `code` runs, or None."""
    for part in COMMAND_START.split(code):
        words = part.split()
        while words and (words[0] in KEYWORDS or ASSIGNMENT.match(words[0])):
            words.pop(0)
        while words and words[0].rsplit("/", 1)[-1] in WRAPPERS:
            wrapper = words.pop(0).rsplit("/", 1)[-1]
            while words and (words[0].startswith("-") or ASSIGNMENT.match(words[0])):
                option = words.pop(0)
                if option in WRAPPERS[wrapper] and words:
                    words.pop(0)
            if wrapper == "timeout" and words:
                words.pop(0)
        if words and words[0].rsplit("/", 1)[-1] in DETACHERS:
            return words[0].rsplit("/", 1)[-1]
    return None


def bound(tool_input):
    """The longest foreground wait the call allows, in seconds."""
    try:
        call_s = float(tool_input.get("timeout")) / 1000
    except (TypeError, ValueError):
        call_s = DEFAULT_CALL_S
    return min(MAX_WAIT, call_s - MARGIN_S)


def follows_too_long(code, limit=MAX_WAIT):
    """Whether a simple command or pipeline of `code` follows a log under a
    `timeout` longer than `limit`, or runs `detach.sh --wait` for longer."""
    return any(
        FOLLOW.search(part)
        and any(float(match[1]) * UNIT[match[2]] > limit for match in TIMEOUT.finditer(part))
        or any(int(match[1] or DETACH_DEFAULT) > limit for match in DETACH_WAIT.finditer(part))
        for part in LIST_SEPARATOR.split(code))


def code_of(command):
    """`command` less its heredoc bodies, quoted strings and comments, as
    .githooks/pre-push reads a shell's script."""
    heredoc = r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n.*?\n\s*\2(?=\n|$)"
    command = re.sub(heredoc, r"\3", command, flags=re.S)
    command = re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", "''", command)
    return re.sub(r"(^|\s)#[^\n]*", r"\1", command)


def deny(reason):
    json.dump(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        },
        sys.stdout,
    )


def quoted(command):
    return "eval '" + command.replace("'", "'\"'\"'") + "' < /dev/null"


def running(needle):
    me = os.getuid()
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            if os.stat(f"/proc/{pid}").st_uid != me:
                continue
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                args = f.read().split(b"\0")
        except OSError:
            continue
        if args[:2] == [b"/bin/bash", b"-c"] and needle in args[2]:
            return pid
    return None


def main():
    call = json.load(sys.stdin)
    if call.get("tool_name") != "Bash":
        return
    tool_input = call.get("tool_input") or {}
    command = tool_input.get("command") or ""
    detaches = detacher(code_of(command))
    if detaches:
        deny(
            f"`{detaches}` detaches a run that no task id stops and no "
            "notification ends (#743 retro). Start it with run_in_background, "
            "or with `server/tools/detach.sh LOG COMMAND` when it must outlive "
            "the agent (plan/AGENT-BRIEF.md, Evidence)."
        )
        return
    if tool_input.get("run_in_background") is not True:
        limit = bound(tool_input)
        if follows_too_long(code_of(command), limit):
            deny(
                f"This call blocks for at most {limit:g} s: its timeout (the Bash tool's "
                f"default is {DEFAULT_CALL_S} s) less {MARGIN_S} s, and never past {MAX_WAIT} s, "
                f"since the tool moves a foreground call to the background at {MOVED_AT} s. "
                "A longer wait on a log ends up in the background as one more waiter "
                "(#556 module 13 and #702 retros). Wait with `timeout N ...` or "
                "`server/tools/detach.sh --wait LOG N`, N at most that bound, or give the "
                "call a timeout of N + 10 s and up to 180 s, and call it again on exit 124 "
                "or `running`."
            )
            return
        if waits(code_of(command)):
            deny(
                "A foreground until or while loop that sleeps is a waiter, which "
                "the Bash tool moves to the background after about 3 min "
                "(plan/AGENT-BRIEF.md, Evidence; #500 retro). Start the run itself "
                "with run_in_background and wait for its notification, or watch "
                "for the condition with the Monitor tool."
            )
        return
    pid = running(quoted(command).encode())
    if pid is None:
        return
    deny(
        f"The same background command already runs as pid {pid}. "
        "Wait for its notification instead of starting a second "
        "copy; stop that one first if you need to restart it."
    )


if __name__ == "__main__":
    main()
