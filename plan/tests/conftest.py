"""Repeats plan/tests' unittest methods under pytest-repeat's --count.

pytest-repeat parametrizes test functions, and a unittest.TestCase method
is none, so `--count 25` ran each test here once and passed: #633's
hand-off ran 21 tests once with exit 0 (#640).  This hook gives each such
item --count copies in a row, each a fresh item with a fresh TestCase
instance, so a flake ticket's repeats through tools/pytest-under-load.sh
run every time.  The copies share the method's node id: pytest builds a
`[1-N]` id only from a parametrize call, which a unittest method takes
none of.
"""

import unittest


def pytest_collection_modifyitems(config, items):
    count = config.getoption("count", 1)
    repeated = []
    for item in items:
        cls = getattr(item, "cls", None)
        if cls is None or not issubclass(cls, unittest.TestCase):
            repeated.append(item)
            continue
        for _ in range(count):
            repeated.append(type(item).from_parent(item.parent, name=item.name))
    items[:] = repeated
