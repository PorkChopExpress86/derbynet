"""`@pytest.mark.chromium_only(reason=...)` skips a browser test under any
other `--browser`, such as `--browser webkit`, with its reason (#553)."""

from types import SimpleNamespace

import pytest

CDP = pytest.mark.chromium_only(reason="a CDP session")


def case(browser, *marks, size="phone"):
    """A test collected under `browser` (None: one that takes no browser)."""
    own = [m.mark for m in marks]
    params = {"size": size}
    if browser is not None:
        params["browser_name"] = browser
    return SimpleNamespace(
        nodeid=f"test_a.py::t[{size}-{browser}]",
        add_marker=lambda mark: own.append(mark.mark),
        callspec=SimpleNamespace(params=params),
        get_closest_marker=lambda n: next((m for m in own if m.name == n), None),
        own=own,
    )


def skips(item) -> list[str]:
    from ui.tests.browser.conftest import skip_off_chromium

    skip_off_chromium([item])
    return [m.kwargs["reason"] for m in item.own if m.name == "skip"]


def test_a_marked_test_skips_off_chromium_with_its_reason():
    assert skips(case("chromium", CDP)) == []
    assert skips(case("webkit", CDP)) == ["webkit: a CDP session"]
    assert skips(case("firefox", CDP)) == ["firefox: a CDP session"]
    assert skips(case("webkit")) == []


def test_a_mark_with_sizes_skips_off_chromium_at_those_sizes_only():
    phone = pytest.mark.chromium_only("phone", reason="Mouse.wheel")
    assert skips(case("webkit", phone, size="phone")) == ["webkit: Mouse.wheel"]
    assert skips(case("webkit", phone, size="desktop")) == []
    assert skips(case("chromium", phone, size="phone")) == []
    both = pytest.mark.chromium_only("phone", "desktop", reason="x")
    assert skips(case("webkit", both, size="desktop")) == ["webkit: x"]


@pytest.mark.parametrize(
    ("item", "message"),
    [
        (case("webkit", pytest.mark.chromium_only()), r"needs a reason="),
        (case("chromium", pytest.mark.chromium_only(reason="")), r"needs a reason="),
        (
            case(None, CDP),
            r"t\[phone-None\]: chromium_only\(\) on a test with no browser",
        ),
        (
            case("webkit", pytest.mark.chromium_only("tablet", reason="x")),
            r"chromium_only\(\) takes sizes from \('phone', 'desktop'\), "
            r"not \('tablet',\)",
        ),
    ],
    ids=["no reason", "empty reason", "no browser", "unknown size"],
)
def test_a_mark_the_harness_cannot_follow_stops_the_collection(item, message):
    from ui.tests.browser.conftest import skip_off_chromium

    with pytest.raises(pytest.UsageError, match=message):
        skip_off_chromium([item])


def test_a_test_with_no_callspec_stops_the_collection():
    from ui.tests.browser.conftest import skip_off_chromium

    item = case("webkit", CDP)
    del item.callspec
    with pytest.raises(pytest.UsageError, match="on a test with no browser"):
        skip_off_chromium([item])
