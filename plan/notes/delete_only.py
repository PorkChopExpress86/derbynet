"""Say whether a #556 module PR only deletes code under server/ (D154).

Run from anywhere in the checkout:

    python3 -I ../plan/notes/delete_only.py [BASE]

BASE defaults to origin/master. The diff BASE...HEAD is delete-only when
`git diff --numstat --no-renames` gives no added line under server/ and at
least one deleted line. A binary file's numstat gives no line counts, so it
is never delete-only. Prints each file with its deleted lines, as
deslop-ranking.tsv names modules, then `delete-only: yes` and exits 0;
otherwise names the files that add lines, or says nothing was deleted, and
exits 1. A delete-only PR skips the note's coverage runs (D154).
"""

import subprocess
import sys

base = sys.argv[1] if len(sys.argv) > 1 else "origin/master"
out = subprocess.run(["git", "diff", "--numstat", "--no-renames", f"{base}...HEAD",
                      "--", ":(top)server/"], capture_output=True, text=True, check=True).stdout
adds, deleted = [], 0
for line in out.splitlines():
    added, removed, path = line.split("\t", 2)
    module = path.removeprefix("server/")
    if added != "0":
        adds.append(f"adds {added} lines: {module}")
    else:
        deleted += int(removed)
        print(f"deletes {removed} lines: {module}")
if adds or not deleted:
    print("\n".join(adds) or "deletes nothing under server/")
    sys.exit("delete-only: no")
print("delete-only: yes")
