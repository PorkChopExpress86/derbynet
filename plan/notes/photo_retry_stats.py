"""Summarizes the timings plan/notes/photo-retry-probe.patch writes (#565).

Usage: python3 -I plan/notes/photo_retry_stats.py server/var/shrink-565

Each JSON file is one run's upload timeline: [ms, file name, "state/status"]
rows. A downscale lasts from the item's "Shrinking" row to its "Uploading"
row. The retry is photo-01.jpg's second "Shrinking". It prints, for the
first batch and for the retry, the count, the median, the maximum and every
downscale over a second, in ms.
"""

import collections
import json
import sys
from pathlib import Path

RETRIED = "photo-01.jpg"


def downscales(rows):
    shrinks = collections.Counter()
    started = {}
    for ms, name, state in rows:
        if state == "uploading/Shrinking":
            started[name] = ms
            shrinks[name] += 1
        elif state == "uploading/Uploading" and name in started:
            yield name == RETRIED and shrinks[name] == 2, ms - started.pop(name)


def main(folder):
    kinds = {False: [], True: []}
    for path in sorted(Path(folder).glob("*.json")):
        for retry, ms in downscales(json.loads(path.read_text())["states"]):
            kinds[retry].append(ms)
    for label, retry in (("first batch", False), ("retry", True)):
        times = sorted(kinds[retry])
        print(
            f"{label}: {len(times)} downscales, median {times[len(times) // 2]} ms,"
            f" max {times[-1]} ms, over 1000 ms: {[t for t in times if t > 1000]}"
        )


if __name__ == "__main__":
    main(sys.argv[1])
