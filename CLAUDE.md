# DerbyNet: PHP to Django migration

This is the owner's fork, PorkChopExpress86/derbynet. Work, issues, and PRs stay on this fork: pass `--repo PorkChopExpress86/derbynet` to every `gh` call. Contacting the upstream jeffpiazza/derbynet needs the owner's explicit approval.

The PHP server under `website/` is frozen: fix every defect in the Django port (#64 lists them), never in PHP.

## Where things are

- Plan: GitHub issues labeled `django-migration`, roadmap #2. Owner decisions and plan tooling: `plan/README.md`.
- Where to find the plan's state, how the work is run, and new-machine setup: `plan/HANDOFF.md`.
- Architecture decisions: `server/docs/adr/README.md`.
- PHP test suite, and how to run it in Docker: `testing/README.md`.
- Golden fixtures captured from PHP: `server/tests/golden/README.md`.
- Django code: `server/`, one app per folder. `ui/` holds the pages, `legacy_api/` answers PHP's `/action.php` for timers and other old clients, and `transfer/` imports and exports events.
- Race-day terms, and the words to avoid: `GLOSSARY.md`.

## Running things

- The host needs only docker, bash, git and gh (D146): Django checks (pytest, ruff, migrations, xdist rules) and plan/tests run through `server/tools/dev.sh`, as `server/README.md`, "In the dev image", shows.
- From `server/`: `tools/dev.sh uv run pytest PATH` and `tools/dev.sh uv run ruff check`. `plan/bin/affected-tests` prints the tests a branch's diff needs before a push.
- The PHP server's builds and tests run in containers through `testing/docker/run-suite.sh`; the host has no PHP, Java, or Ant. Run it from a regular clone, not a git worktree.
- To see what PHP does with one script, from a worktree too: `testing/docker/php-scratch.sh` (usage in `testing/README.md`).
- Tests that pass on SQLite can fail on Postgres, which CI also runs. Check with `server/tools/pytest-postgres.sh`.
- Give each concurrent run its own `DERBYNET_TEST_PREFIX`, and remove that prefix's containers, images, and volumes afterwards. Every `docker run` names its volumes with the prefix, or passes `--rm` (D115). `server/tools/remove-prefix.sh P` removes what `server/tools/dev.sh` made under P, and only that.
- When other sessions are working on this computer, run image builds, whole suites and load runs through `plan/bin/heavy KIND COMMAND`; its header lists the kinds.
- Export `DERBYNET_TEST_PREFIX` before `git commit` and `git push` too: the hooks build an image under it, so run `server/tools/remove-prefix.sh P` afterwards.
- Write plan issue bodies with `plan/bin/issue-draft N PATH`, an edit of PATH, and `server/tools/dev.sh --gh python3 -I plan/lint-issues.py --file N=PATH --write` (`--file 0=PATH --write --title TITLE --labels L,...` for a new one); steps in `plan/README.md`.
- In a PR body write "Refs #N", never "does not close #N": GitHub closes the issue on any closing keyword beside its number, negated or not.
- Wait for and merge PRs with `plan/bin/pr-wait` and `plan/bin/pr-merge`, which pin the merge to the head SHA that passed.

## Delegating

Briefing an agent on a ticket: `plan/AGENT-BRIEF.md`.

Working every ready ticket in a loop: `plan/implement-all-tickets.md`.

Preparing filed tickets for that loop, before any `/triage`: `plan/triage.md`.

The Skill tool refuses the mattpocock skills the plugin marks `disable-model-invocation` (implement, retro, ask-matt, triage, to-spec, to-tickets, …), and the owner keeps them so (2026-12-20). To use one, read its `SKILL.md` under `~/.claude/plugins/cache/mattpocock/mattpocock-skills/*/skills/` and follow it.

## Reviews

Standards sources for a review: `CONTRIBUTING.md`, `plan/AGENT-BRIEF.md`, `plan/ui-pages.md` for the page and browser-test diffs the brief names, and `plan/guide-walks.md` for a guide, a README step or a step an error line prints. A review finding counts as confirmed only after it is reproduced: run the test script, the suite, or the `verify` skill (`.claude/skills/verify/`; `bin/phone` serves a real phone) against a real server. Report any finding checked only by reading code as unverified.
