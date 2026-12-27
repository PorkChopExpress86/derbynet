"""Tests for server/tools/compare_screenshots.py (#888)."""

from pathlib import Path

import pytest
from PIL import Image

from tools.compare_screenshots import compare_folders, format_report, main


def _write_png(path: Path, size: tuple[int, int], color: tuple[int, int, int]) -> None:
    Image.new("RGB", size, color).save(path, "PNG")


def test_compare_folders_covers_identical_slight_diff_sizes_and_missing(tmp_path):
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()

    # Identical
    _write_png(dir_a / "same.png", (10, 10), (100, 100, 100))
    _write_png(dir_b / "same.png", (10, 10), (100, 100, 100))

    # Exact threshold boundary: diff = 8 <= 8 is ignored; diff = 9 > 8 is reported
    _write_png(dir_a / "at-threshold.png", (10, 10), (100, 100, 100))
    _write_png(dir_b / "at-threshold.png", (10, 10), (108, 100, 92))
    _write_png(dir_a / "past-threshold.png", (10, 10), (100, 100, 100))
    _write_png(dir_b / "past-threshold.png", (10, 10), (109, 100, 100))

    # Small diff (20% of pixels) vs large diff (100% of pixels)
    _write_png(dir_a / "small.png", (10, 10), (0, 0, 0))
    img_small_b = Image.new("RGB", (10, 10), (0, 0, 0))
    for x in range(10):
        for y in range(2):
            img_small_b.putpixel((x, y), (50, 50, 50))
    img_small_b.save(dir_b / "small.png", "PNG")

    _write_png(dir_a / "large.png", (10, 10), (0, 0, 0))
    _write_png(dir_b / "large.png", (10, 10), (200, 200, 200))

    # Different sizes
    _write_png(dir_a / "resized.png", (10, 10), (0, 0, 0))
    _write_png(dir_b / "resized.png", (20, 10), (0, 0, 0))

    # Only in one folder
    _write_png(dir_a / "only-a.png", (10, 10), (0, 0, 0))
    _write_png(dir_b / "only-b.png", (10, 10), (0, 0, 0))

    result = compare_folders(dir_a, dir_b, threshold=8)
    assert result.diffs == [
        ("large.png", 1.0),
        ("past-threshold.png", 1.0),
        ("small.png", 0.2),
    ]
    assert result.size_mismatches == [("resized.png", (10, 10), (20, 10))]
    assert result.only_in_a == ["only-a.png"]
    assert result.only_in_b == ["only-b.png"]

    report = format_report(result, "A", "B")
    lines = report.splitlines()
    assert lines[0].startswith("100.00%  large.png")
    assert lines[1].startswith("100.00%  past-threshold.png")
    assert lines[2].startswith(" 20.00%  small.png")
    assert "size mismatch  resized.png: 10x10 vs 20x10" in lines
    assert "only in A: only-a.png" in lines
    assert "only in B: only-b.png" in lines


def test_cli_threshold_and_empty_output(tmp_path, capsys):
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    _write_png(dir_a / "one.png", (4, 4), (0, 0, 0))
    _write_png(dir_b / "one.png", (4, 4), (10, 0, 0))
    assert main([str(dir_a), str(dir_b), "--threshold", "10"]) == 0
    assert capsys.readouterr().out == ""
    assert main([str(dir_a), str(dir_b), "--threshold", "9"]) == 0
    assert "100.00%  one.png" in capsys.readouterr().out


def test_cli_rejects_missing_dir_and_negative_threshold(tmp_path):
    dir_a = tmp_path / "a"
    dir_a.mkdir()
    with pytest.raises(SystemExit) as missing:
        main([str(dir_a), str(tmp_path / "missing")])
    assert missing.value.code == 2
    with pytest.raises(SystemExit) as negative:
        main([str(dir_a), str(dir_a), "--threshold", "-1"])
    assert negative.value.code == 2
