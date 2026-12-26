# Walking a guide

How to try a change to a guide in `docs/`, a README step, or a step that an error or stop line tells the user to take. The implementer does this before review, and the reviewer checks each part against its log. A command a guide gives is a claim like any other (`plan/AGENT-BRIEF.md`, Evidence).

## The walk

Run the page as its reader does:

- **As written.** Run each command from the page's own text, in each shell the text says runs it, with each value the page allows, not only the defaults. #58's CI held an nginx block written by hand, not the README's, and tried only the default Postgres password; one holding `@` broke the database URL.
- **As the reader.** Use the image, the user and the browser the page is for, and give a `docker run` the variables the page shows. #872's command needed a `sqlite3` shell that the server image lacks, which the dev image hid. Take a browser step in a browser started without automation: Playwright takes a download itself, so it never shows "Insecure download blocked" (#877).
- **In the page's order.** From `server/`, `tools/dev.sh uv run python -m tools.guide_commands next GUIDE LINE COMMAND` prints the command's line when it is the next one below the reader's place, and fails when it is not; `go GUIDE LINE TEXT` moves the place where the page sends the reader past a part, and names each command it passes over: the log gives the reason for each. End OK only when every command of the page was run or passed over with a reason. The tool reads the guides in `docs/`; walk a README by hand, in its own order. #826's walk looked commands up in its own order, and hid that following the page lost a racer.
- **With a stop line's own inputs.** Take the step it prints with the inputs of the case that prints it. #600's told the owner of a folder past id 2147483647 to set `DERBYNET_UID` to those same ids, which are refused too.

## Each command again

Every command also gets these runs, each with its output:

- **A second time**, and the second time one commit later for a block that builds. #822's checklist built the old source and ended `BUILD SUCCESSFUL`.
- **From the wrong folder**, and in a new terminal where no variable is set. A command that deletes names its compose project itself (#828).
- **Stopped halfway**, for one that changes something, such as by a full disk or a refused `sudo`. #855's first fix ran `chmod` after `tar`, and left a backup open to every user when `tar` stopped.
- **With its check made to fail.** See a clean-up check fail with something left (#828), and a command whose output is piped fail when its left side does: #827's printed the hash of nothing in a wrong folder.
- **Pasted as a block.** No line follows a `sudo` line, since Debian 12's `sudo` swallows the rest of a paste: join them with `&&` (#826).

## Where the reader starts from

A step that stops, moves, copies or deletes the reader's data gets a list, in the posted PR comment, of each situation the reader could start from: how the old server was started, a kept or a deleted container, a bind folder or a volume, several of them, a new server that already has events, a change made since the backup, the uid that reads the copy. Beside each goes where a backup exists before the step. Write the list before the first push, run the step once per situation against a scratch server (`testing/docker/php-scratch.sh` for PHP), and put the output in that comment. #789's seven fix rounds each found one more situation.

## What the page says

- A sentence that says what PHP did, or how the port differs, is read from the PHP handler or page and from the default config that applies to it (the roles `write_config_roles_file()` writes, `website/inc/write-config-files.inc:48`, for who may open a page), not from a decision row or a ticket's table. The PR body or its posted comment gives the `file:line` of each such claim. #790's three fix rounds each sent back PHP claims written from rows.
- A sentence that quotes or describes what the Django server prints, its exit code, or where a run stops is copied from a run through the reader's own entry point (`manage.py` in a subprocess, or the page's `docker compose exec` line), and the PR body names that run's log beside the sentence. A test that calls `call_command` sees the raised `CommandError`, where `manage.py` prints `CommandError: ` before the message and exits 1.
- A step such a sentence sends the reader to is taken in each branch of the page that reaches it (a copy under /tmp, the server's volume). Read the paragraph around a rewritten sentence again for advice that rested on the old behaviour: #796's kept a `chown` check under an outcome the fix had removed.

## What the PR holds

- The body pastes each run's output. Output pasted as before or after evidence is a verbatim run of the committed file, whose log names its head; after an edit to the file, run it again rather than note the difference (#345).
- Each new or changed command in a fenced shell block of `docs/*.md` has its row in `server/docs/guide-commands.tsv`: a stage of `server/docker/ci/guide-commands.sh` that runs it as written, a live workflow step that holds it, or the reason no check can run it. `server/tests/test_guide_commands.py` fails a command with none, and CI runs the stages (#414). The docs build refuses a fence line it does not take as a fence (`server/ui/docs/build.py`). A README step gets a check that runs it from the README's own text, with each value the README allows.
- `plan/bin/pr-evidence` checks neither the PHP claims nor the situations, so the Standards reviewer checks each claim's `file:line` and each situation's run.
