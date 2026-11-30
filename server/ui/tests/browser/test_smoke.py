"""Every page in the navigation registry opens cleanly for every default role
at both sizes (#40). It replaces testing/puppeteer/all-pages-test.js.

A later M4 ticket adds its page to the registry, and this test covers it with
no change here.
"""

import pytest
from django.urls import reverse

from ui.navigation import ENTRIES
from ui.tests.roles import ROLES

# Pages whose poll never leaves the network idle for 500 ms: the replay page
# polls replay.message every 250 ms, as replay.php does (replay.php:54-87,
# #53), and the timer test page polls its test heat every 500 ms
# (`TEST_POLL_MS`), which met Chromium's idle only in the gap before its
# first poll, a gap WebKit's later load closed (#553), so in both engines
# its idle was a race. They are checked once loaded.
NEVER_IDLE = {"replay", "timer-test"}


@pytest.mark.parametrize("role", ROLES)
def test_every_registry_page_opens_without_errors(login, role):
    page = login(role)

    for entry in ENTRIES:
        response = page.goto(reverse(entry.key))
        assert response is not None and response.ok, (entry.key, response.status)
        page.wait_for_load_state("load" if entry.key in NEVER_IDLE else "networkidle")
