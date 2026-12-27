"""Compare two screenshot folders and report differences (#888).

Usage:
    tools/dev.sh uv run python tools/compare_screenshots.py <a> <b> [--threshold 8]

For each PNG present in both folders, pixels whose RGB channels differ by
more than `--threshold` (default 8) are counted and printed largest-share-first.
Size mismatches and files present in only one folder are also listed.
"""

import argparse
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image


@dataclass(frozen=True)
class ComparisonResult:
    """Comparison summary between two screenshot directories."""

    diffs: list[tuple[str, float]]  # (filename, fraction in [0, 1]) sorted desc
    size_mismatches: list[tuple[str, tuple[int, int], tuple[int, int]]]
    only_in_a: list[str]
    only_in_b: list[str]


def compare_folders(dir_a: Path, dir_b: Path, threshold: int = 8) -> ComparisonResult:
    """Compare PNG files in `dir_a` and `dir_b`."""
    if threshold < 0:
        raise ValueError(f"--threshold must be non-negative, not {threshold}")
    for path in (dir_a, dir_b):
        if not path.is_dir():
            raise ValueError(f"not a directory: {path}")
    files_a = {p.name: p for p in sorted(dir_a.glob("*.png"))}
    files_b = {p.name: p for p in sorted(dir_b.glob("*.png"))}

    only_in_a = sorted(set(files_a) - set(files_b))
    only_in_b = sorted(set(files_b) - set(files_a))
    diffs: list[tuple[str, float]] = []
    size_mismatches: list[tuple[str, tuple[int, int], tuple[int, int]]] = []

    for name in sorted(set(files_a) & set(files_b)):
        with Image.open(files_a[name]) as im_a, Image.open(files_b[name]) as im_b:
            rgb_a = im_a.convert("RGB")
            rgb_b = im_b.convert("RGB")
            if rgb_a.size != rgb_b.size:
                size_mismatches.append((name, rgb_a.size, rgb_b.size))
                continue
            arr_a = np.asarray(rgb_a, dtype=np.int16)
            arr_b = np.asarray(rgb_b, dtype=np.int16)
        max_diff = np.max(np.abs(arr_a - arr_b), axis=2)
        share = float(np.mean(max_diff > threshold))
        if share > 0.0:
            diffs.append((name, share))

    diffs.sort(key=lambda item: (-item[1], item[0]))
    return ComparisonResult(
        diffs=diffs,
        size_mismatches=size_mismatches,
        only_in_a=only_in_a,
        only_in_b=only_in_b,
    )


def format_report(
    result: ComparisonResult, label_a: str = "A", label_b: str = "B"
) -> str:
    """Format a ComparisonResult as human-readable lines."""
    lines: list[str] = []
    for name, share in result.diffs:
        lines.append(f"{share * 100:6.2f}%  {name}")
    for name, size_a, size_b in result.size_mismatches:
        lines.append(
            f"size mismatch  {name}: {size_a[0]}x{size_a[1]} vs {size_b[0]}x{size_b[1]}"
        )
    for name in result.only_in_a:
        lines.append(f"only in {label_a}: {name}")
    for name in result.only_in_b:
        lines.append(f"only in {label_b}: {name}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dir_a", type=Path, help="First screenshot directory")
    parser.add_argument("dir_b", type=Path, help="Second screenshot directory")
    parser.add_argument(
        "--threshold",
        type=int,
        default=8,
        help="Max per-channel RGB difference treated as slight shade (default: 8)",
    )
    args = parser.parse_args(argv)
    try:
        result = compare_folders(args.dir_a, args.dir_b, threshold=args.threshold)
    except ValueError as error:
        parser.error(str(error))
    report = format_report(result, str(args.dir_a), str(args.dir_b))
    if report:
        print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
