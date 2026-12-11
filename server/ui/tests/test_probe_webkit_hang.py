"""#702's probes (ui/tests/browser/probe_webkit_hang.py) take their arms in
turn on every worker, and count a log as their command prints it."""

import math

import pytest

from ui.tests.browser import probe_webkit_hang as probe

LOG = """\
10:00:00 gw0 base LAUNCH
10:00:01 gw0 base HANG at '[beat] 3' 4.0 s; killed [12]
10:00:02 gw1 head OK 60 changes in 90.0 s
10:00:03 gw0 head OK 58 changes in 90.1 s
10:00:04 gw1 base ERR TargetClosedError: Page.wait_for_timeout: Page crashed
10:00:05 gw1 head CLOSE-ERR TimeoutError
10:00:06 gw10 base OK 61 changes in 90.0 s
10:00:07 gw10 head OK 57 changes in 90.2 s
10:00:08 gw0 base OK 63 changes in 90.0 s
"""


def test_a_workers_cases_take_the_arms_in_turn_and_workers_start_apart(monkeypatch):
    monkeypatch.delenv("PROBE_ARMS", raising=False)
    monkeypatch.setattr(probe, "CASES", {})
    taken = {}
    for worker in ["gw0", "gw1"]:
        monkeypatch.setenv("PYTEST_XDIST_WORKER", worker)
        taken[worker] = [probe.next_arm(worker, "base,head") for _ in range(3)]

    assert taken["gw0"] == ["base", "head", "base"]
    assert taken["gw1"] == ["head", "base", "head"]


def test_probe_arms_names_the_arms(monkeypatch):
    monkeypatch.setenv("PROBE_ARMS", "head")
    monkeypatch.setattr(probe, "CASES", {})

    assert probe.next_arm("replay", "base,head") == "head"


def test_each_probe_counts_its_own_cases(monkeypatch):
    monkeypatch.delenv("PROBE_ARMS", raising=False)
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    monkeypatch.setattr(probe, "CASES", {})
    probe.next_arm("detach", "detach-first,stop-first")

    assert probe.next_arm("replay", "base,head") == "base"


def test_fishers_p_for_the_lady_tasting_tea():
    """Fisher's own table, 3 of 4 cups right: 34 of the 70 tables are as
    likely or less so, and 17 have as many right or more."""
    two, one = probe.fisher(3, 4, 1, 4)

    assert two == pytest.approx(34 / 70)
    assert one == pytest.approx(17 / 70)


def test_fishers_p_with_every_bad_case_in_one_arm():
    """With all 8 bad cases in the first arm, of 240 each, the chance is
    C(240, 8) / C(480, 8), and that again for the other side."""
    one_arm = math.comb(240, 8) / math.comb(480, 8)

    assert probe.fisher(8, 240, 0, 240) == pytest.approx((2 * one_arm, one_arm))
    assert probe.fisher(0, 240, 8, 240) == pytest.approx((2 * one_arm, 1))


def test_a_log_is_counted_by_arm_and_by_worker():
    assert probe.summarize(LOG).splitlines() == [
        "base: 4 cases, {'ERR': 1, 'HANG': 1, 'OK': 2}",
        "  not OK by worker: gw0 1/2, gw1 1/1, gw10 0/1",
        "head: 3 cases, {'OK': 3}",
        "  not OK by worker: gw0 0/1, gw1 0/1, gw10 0/1",
        "Fisher's exact test, base 2/4 against head 0/3 not OK: "
        "p = 0.4286 two-sided, 0.2857 one-sided (base more)",
    ]


def test_723s_clone_is_tested_against_the_live_give_up_on_its_side():
    """#723's run reads on one side for detach-first, its first arm by name:
    the clone hangs less than the video that gives up live tracks."""
    log = (
        "10:00:00 gw0 detach-first HANG at ['[step] close'] 3.0 s; killed []\n"
        "10:00:01 gw1 own-clone OK 140 cycles in 90.0 s\n"
    )

    assert probe.summarize(log).splitlines()[-1] == (
        "Fisher's exact test, detach-first 1/1 against own-clone 0/1 not OK: "
        "p = 1 two-sided, 0.5 one-sided (detach-first more)"
    )


def test_a_log_of_one_arm_gets_no_test():
    one_arm = "".join(line + "\n" for line in LOG.splitlines() if " head " in line)

    assert probe.summarize(one_arm).splitlines() == [
        "head: 3 cases, {'OK': 3}",
        "  not OK by worker: gw0 0/1, gw1 0/1, gw10 0/1",
    ]


def test_a_log_reads_the_same_whichever_arm_ran_first():
    lines = LOG.splitlines()
    head_first = [line for line in lines if " head " in line]
    head_first += [line for line in lines if " base " in line]

    assert probe.summarize("\n".join(head_first)) == probe.summarize(LOG)


def test_workers_are_listed_by_number():
    log = "".join(
        f"10:00:00 {worker} head OK 60 changes in 90.0 s\n"
        for worker in ["gw10", "gw2", "gw0"]
    )

    assert probe.summarize(log).splitlines()[1] == (
        "  not OK by worker: gw0 0/1, gw2 0/1, gw10 0/1"
    )


def test_a_cost_log_gives_each_arms_mean_lowest_and_highest():
    log = (
        "10:00:00 gw0 base OK ring 30.0 fps, preview 29.0 fps, renderers 300 kB\n"
        "10:00:01 gw1 head OK ring 28.0 fps, preview 30.0 fps, renderers 500 kB\n"
        "10:00:02 gw0 head OK ring 26.0 fps, preview 28.0 fps, renderers 700 kB\n"
        "10:00:03 gw1 base ERR TimeoutError: Page.wait_for_function\n"
    )

    assert probe.costs(log).splitlines() == [
        "base: 1 OK, 1 not OK; ring fps 30.0 (30.0 to 30.0), "
        "preview fps 29.0 (29.0 to 29.0), renderers kB 300.0 (300.0 to 300.0)",
        "head: 2 OK, 0 not OK; ring fps 27.0 (26.0 to 28.0), "
        "preview fps 29.0 (28.0 to 30.0), renderers kB 600.0 (500.0 to 700.0)",
    ]


def test_a_cost_log_with_no_ok_case_in_an_arm_counts_it():
    log = "10:00:03 gw1 base ERR TimeoutError: Page.wait_for_function\n"

    assert probe.costs(log) == "base: 0 OK, 1 not OK"


def test_the_command_reads_a_hang_log_or_after_cost_a_cost_log(tmp_path):
    hangs = tmp_path / "hangs.log"
    hangs.write_text(LOG)
    cost = tmp_path / "cost.log"
    cost.write_text("10:00:00 gw0 base ERR TimeoutError\n")

    assert probe.main([str(hangs)]) == probe.summarize(LOG)
    assert probe.main(["--cost", str(cost)]) == "base: 0 OK, 1 not OK"
