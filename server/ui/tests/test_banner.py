"""The back button that PHP's `make_banner()` draws (`templates/banner.inc`)."""

import json
import re
from pathlib import Path

import pytest
from django.urls import reverse

from ui.responses import BANNER_PAGES

BANNER_INC = Path(__file__).resolve().parents[3] / "templates" / "banner.inc"
# The pages of its `in_array` list, in its order (#824).
PHP_PAGES = json.loads(
    (Path(__file__).parent / "data" / "banner_pages.json").read_text()
)["pages"]


def test_the_recorded_banner_pages_are_make_banners_list():
    if not BANNER_INC.exists():
        pytest.skip("banner.inc is gone (#62); data/banner_pages.json is the record")
    listed = re.search(
        r"in_array\(\$back_button,\s*\[([^\]]*)\]", BANNER_INC.read_text()
    )
    assert listed, "make_banner() no longer whitelists its back pages"
    assert re.findall(r"'([^']+)'", listed.group(1)) == PHP_PAGES


def test_banner_pages_are_make_banners_list():
    """`make_banner()` draws a back button only for the pages of its
    `in_array` list. A page ported with a back button follows the same list
    through `banner_back()`, so a page left out of it can never be shown."""
    assert set(BANNER_PAGES) == set(PHP_PAGES)
    for name in BANNER_PAGES.values():
        reverse(name)
