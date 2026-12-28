"""Compare polling against push on the DerbyNet Docker image (#830).

Subcommands (invoked inside the dev image by `server/tools/push-report.sh`):
- `run`: runs `tools.load_test` beside 3 Playwright kiosks (`Main`, `Aux1`,
  `Aux2`), toggles scenes with `scene.apply`, assigns any external kiosk
  laptops, and writes a JSON summary.
- `render`: parses nginx access logs (`$msec`) from both runs, merges them
  with the JSON summaries, writes the combined polling-vs-push markdown
  report, and exits non-zero if any push scene switch exceeded 1.0 s or
  did not arrive, if `database is locked` occurred, or if any timer
  `FINISHED` was dropped.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import sync_playwright

from tools import load_test as lt

SCENE_A = (
    "PushTestA",
    {
        "Main": "kiosks/standings.kiosk",
        "Aux1": "kiosks/ondeck.kiosk",
        "Aux2": "kiosks/please-check-in.kiosk",
    },
)
SCENE_B = (
    "PushTestB",
    {
        "Main": "kiosks/now-racing.kiosk",
        "Aux1": "kiosks/flag.kiosk",
        "Aux2": "kiosks/welcome.kiosk",
    },
)
KIOSK_NAMES = ("Main", "Aux1", "Aux2")
PW_KIOSKS = (
    ("pw-main", "Main"),
    ("pw-aux1", "Aux1"),
    ("pw-aux2", "Aux2"),
)
PUSH_SWITCH_LIMIT_S = 1.0
PUSH_MEMORY_LIMIT_MB = 200.0

_NGINX_LINE_RE = re.compile(
    r'^(\S+)\s+\S+\s+\S+\s+\[[^\]]+\]\s+"([A-Z]+)\s+(\S+)\s+[^"]+"\s+'
    r"(\d+)\s+\d+\s+\"[^\"]*\"\s+\"[^\"]*\"\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s*$"
)


@dataclass(frozen=True)
class NginxLogStats:
    total_requests: int
    first_msec: float | None
    last_msec: float | None
    kiosk_requests: dict[str, list[float]]

    @property
    def requests_per_sec(self) -> float | None:
        if (
            self.total_requests <= 0
            or self.first_msec is None
            or self.last_msec is None
            or self.last_msec <= self.first_msec
        ):
            return None
        return self.total_requests / (self.last_msec - self.first_msec)


def parse_nginx_logs(text: str) -> NginxLogStats:
    """Parse nginx `derbynet` access log lines ending in `$request_time $msec`."""
    total = 0
    first_msec: float | None = None
    last_msec: float | None = None
    kiosk_requests: dict[str, list[float]] = {}

    for line in text.splitlines():
        match = _NGINX_LINE_RE.match(line.strip())
        if not match:
            continue
        method, raw_path, _status, _req_time, msec_str = (
            match.group(2),
            match.group(3),
            match.group(4),
            match.group(5),
            match.group(6),
        )
        msec = float(msec_str)
        total += 1
        if first_msec is None or msec < first_msec:
            first_msec = msec
        if last_msec is None or msec > last_msec:
            last_msec = msec

        if method == "GET":
            parsed = urllib.parse.urlsplit(raw_path)
            if parsed.path.endswith("/kiosk.php"):
                params = urllib.parse.parse_qs(parsed.query)
                addrs = params.get("address")
                if addrs and addrs[0]:
                    kiosk_requests.setdefault(addrs[0], []).append(msec)

    for times in kiosk_requests.values():
        times.sort()
    return NginxLogStats(total, first_msec, last_msec, kiosk_requests)


def match_switch_delays(
    switches: list[dict],
    kiosk_requests: dict[str, list[float]],
    addresses: list[str],
    laptop_addresses: set[str] | None = None,
) -> dict[str, list[float | None]]:
    """For each switch and each kiosk address, find the time from `sent_epoch`
    to that address's next `kiosk.php` request before the next switch."""
    laptops = laptop_addresses or set()
    delays: dict[str, list[float | None]] = {addr: [] for addr in addresses}
    for idx, sw in enumerate(switches):
        sent = float(sw["sent_epoch"])
        next_sent = (
            float(switches[idx + 1]["sent_epoch"])
            if idx + 1 < len(switches)
            else float("inf")
        )
        for addr in addresses:
            known = sw.get("known_since", {})
            if addr in laptops and addr not in known:
                # Laptop had not registered yet when this switch was sent.
                continue
            first_seen = known.get(addr)
            if first_seen is not None and float(first_seen) > sent:
                continue
            times = kiosk_requests.get(addr, [])
            matched: float | None = None
            for t in times:
                if t >= sent and t < next_sent:
                    matched = max(0.0, t - sent)
                    break
            delays[addr].append(matched)
    return delays


def _setup_scenes(session: lt.HttpSession) -> dict[str, int]:
    """Ensure `SCENE_A` and `SCENE_B` exist and set distinct pages for
    `Main`, `Aux1`, and `Aux2`."""
    status, text = session.request("scene.list", "GET", {"query": "scene.list"})
    if status != 200:
        raise RuntimeError(f"scene.list failed: {status} {text[:200]}")
    existing = {
        s["name"]: int(s["sceneid"])
        for s in json.loads(text).get("scenes", [])
        if "name" in s and "sceneid" in s
    }
    scene_ids: dict[str, int] = {}
    for name, mapping in (SCENE_A, SCENE_B):
        sid = existing.get(name)
        if sid is None:
            st, body = session.request(
                "scene.add", "POST", {"action": "scene.add", "name": name}
            )
            if st != 200:
                raise RuntimeError(f"scene.add {name} failed: {st} {body[:200]}")
            sid = int(json.loads(body)["scene-id"])
        for kiosk_name, page in mapping.items():
            st, body = session.request(
                "scene.setkiosk",
                "POST",
                {
                    "action": "scene.setkiosk",
                    "sceneid": sid,
                    "kiosk_name": kiosk_name,
                    "page": page,
                },
            )
            if st != 200:
                raise RuntimeError(
                    f"scene.setkiosk {name}/{kiosk_name} failed: {st} {body[:200]}"
                )
        scene_ids[name] = sid
    return scene_ids


def _discover_and_assign_laptops(
    session: lt.HttpSession,
    assigned_laptops: dict[str, str],
    known_since: dict[str, float],
    record_laptops: bool,
) -> None:
    """Assign any newly seen external kiosk address (not `load-kiosk-*`, not
    `pw-*`) one of `Main`, `Aux1`, `Aux2` via `kiosk.assign`."""
    if not record_laptops:
        return
    status, text = session.request(
        "driver poll.kiosk.all", "GET", {"query": "poll.kiosk.all"}
    )
    if status != 200:
        return
    try:
        kiosks = json.loads(text).get("kiosks", [])
    except ValueError:
        return
    now = time.time()
    for item in kiosks:
        addr = item.get("address") or ""
        if (
            not addr
            or addr.startswith("load-kiosk-")
            or addr.startswith("pw-")
            or addr in assigned_laptops
        ):
            continue
        kiosk_name = KIOSK_NAMES[len(assigned_laptops) % len(KIOSK_NAMES)]
        st, _ = session.request(
            "driver kiosk.assign",
            "POST",
            {"action": "kiosk.assign", "address": addr, "name": kiosk_name},
        )
        if st == 200:
            assigned_laptops[addr] = kiosk_name
            known_since[addr] = now


def cmd_run(args: argparse.Namespace) -> int:
    ready_file = args.out.with_suffix(".ready")
    load_json = args.out.with_suffix(".load.json")
    for p in (ready_file, load_json):
        p.unlink(missing_ok=True)

    lt_cmd = [
        sys.executable,
        "-m",
        "tools.load_test",
        "--url",
        args.url,
        "--duration",
        str(args.duration),
        "--setup",
        "--pid",
        str(args.pid),
        "--json",
        str(load_json),
        "--ready-file",
        str(ready_file),
        "--note",
        "The clients ran on the same machine as the server.",
    ]
    if args.push:
        lt_cmd.append("--push")

    lt_proc = subprocess.Popen(lt_cmd)
    try:
        wait_deadline = time.monotonic() + 120.0
        while not ready_file.exists():
            if lt_proc.poll() is not None:
                return lt_proc.returncode or 2
            if time.monotonic() > wait_deadline:
                lt_proc.terminate()
                raise RuntimeError("timed out waiting for load_test --setup")
            time.sleep(0.25)

        stats = lt.Stats()
        session = lt.HttpSession(args.url, stats)
        lt.login(session, "RaceCoordinator", "doyourbest")
        scene_ids = _setup_scenes(session)

        block_events = (not args.push) or args.block_push_stream
        switches: list[dict] = []
        assigned_laptops: dict[str, str] = {}
        known_since: dict[str, float] = {}
        pw_streams_open = 0

        with sync_playwright() as p:
            browser = p.chromium.launch()
            context = browser.new_context(viewport={"width": 1280, "height": 800})
            load_events: dict[str, threading.Event] = {}

            for addr, _kiosk_name in PW_KIOSKS:
                page = context.new_page()
                if block_events:
                    page.route("**/events*", lambda route: route.abort())
                ev = threading.Event()
                page.on("load", lambda _p, e=ev: e.set())
                page.goto(
                    f"{args.url.rstrip('/')}/kiosk.php?address={addr}",
                    wait_until="domcontentloaded",
                )
                load_events[addr] = ev

            # Wait briefly for initial kiosk registrations, then assign names.
            time.sleep(1.5)
            for addr, kiosk_name in PW_KIOSKS:
                session.request(
                    "driver kiosk.assign",
                    "POST",
                    {"action": "kiosk.assign", "address": addr, "name": kiosk_name},
                )
            if not block_events:
                pw_streams_open = len(PW_KIOSKS)

            # Give external laptops a short window to open their URLs before the
            # first scene switch, and keep at least 10 s before load_test ends.
            run_start = time.monotonic()
            lead_in = min(15.0, max(5.0, args.duration * 0.2))
            while time.monotonic() - run_start < lead_in and lt_proc.poll() is None:
                _discover_and_assign_laptops(
                    session, assigned_laptops, known_since, args.push
                )
                time.sleep(1.0)

            scene_cycle = [SCENE_A[0], SCENE_B[0]]
            num_switches = max(2, min(6, int(args.duration // 20)))
            tail_reserve = 10.0
            usable = max(6.0, args.duration - lead_in - tail_reserve)
            interval = usable / num_switches

            for i in range(num_switches):
                if lt_proc.poll() is not None:
                    break
                _discover_and_assign_laptops(
                    session, assigned_laptops, known_since, args.push
                )
                scene_name = scene_cycle[i % 2]
                for ev in load_events.values():
                    ev.clear()
                sent_epoch = time.time()
                st, body = session.request(
                    "driver scene.apply",
                    "POST",
                    {"action": "scene.apply", "sceneid": scene_ids[scene_name]},
                )
                if st != 200:
                    raise RuntimeError(f"scene.apply failed: {st} {body[:200]}")

                pw_delays: dict[str, float | None] = {}
                wait_limit = 3.0 if args.push else 7.0
                end_wait = time.monotonic() + wait_limit
                for addr, ev in load_events.items():
                    rem = max(0.05, end_wait - time.monotonic())
                    if ev.wait(rem):
                        pw_delays[addr] = round(time.time() - sent_epoch, 3)
                    else:
                        pw_delays[addr] = None

                switches.append(
                    {
                        "index": i + 1,
                        "scene": scene_name,
                        "sent_epoch": sent_epoch,
                        "pw_delays": pw_delays,
                        "known_since": dict(known_since),
                    }
                )
                # Poll for laptops while waiting for the next switch.
                next_at = time.monotonic() + max(1.0, interval - wait_limit)
                while time.monotonic() < next_at and lt_proc.poll() is None:
                    _discover_and_assign_laptops(
                        session, assigned_laptops, known_since, args.push
                    )
                    time.sleep(1.0)

            browser.close()

        rc = lt_proc.wait()
        if not load_json.exists():
            return rc or 2
        load_data = json.loads(load_json.read_text())
        out_data = {
            "mode": "push" if args.push else "polling",
            "block_push_stream": bool(args.block_push_stream),
            "load_report": load_data,
            "switches": switches,
            "pw_addresses": [addr for addr, _ in PW_KIOSKS],
            "laptop_addresses": sorted(assigned_laptops.keys()),
            "pw_streams_open": pw_streams_open,
        }
        args.out.write_text(json.dumps(out_data, indent=2) + "\n")
        return 0 if rc in (0, 1) else rc
    finally:
        ready_file.unlink(missing_ok=True)
        load_json.unlink(missing_ok=True)
        if lt_proc.poll() is None:
            lt_proc.terminate()
            lt_proc.wait(timeout=10)


def _endpoint_stat(report: dict, name: str, key: str) -> str:
    row = (report.get("endpoints") or {}).get(name)
    if not row or row.get(key) is None:
        return "-"
    return f"{row[key]:.1f}"


def _fmt_delay(vals: list[float | None]) -> str:
    if not vals:
        return "-"
    missing = sum(1 for v in vals if v is None)
    present = [v for v in vals if v is not None]
    if missing and not present:
        return f"missed ({missing}/{len(vals)})"
    max_v = max(present)
    mean_v = sum(present) / len(present)
    suffix = f" ({missing} missed)" if missing else ""
    return f"max {max_v:.3f} s, mean {mean_v:.3f} s{suffix}"


def render_comparison(
    poll_run: dict,
    push_run: dict,
    poll_log: NginxLogStats,
    push_log: NginxLogStats,
    *,
    image: str,
    dev_machine: bool,
) -> tuple[str, list[str]]:
    """Build the polling-vs-push markdown report and return `(markdown, failures)`."""
    poll_rep = poll_run["load_report"]
    push_rep = push_run["load_report"]
    poll_env = poll_rep.get("environment") or {}
    push_env = push_rep.get("environment") or {}
    poll_srv = poll_rep.get("server") or {}
    push_srv = push_rep.get("server") or {}
    poll_tot = poll_rep.get("totals") or {}
    push_tot = push_rep.get("totals") or {}
    poll_tmr = poll_rep.get("timer") or {}
    push_tmr = push_rep.get("timer") or {}

    machine = push_env.get("Machine") or poll_env.get("Machine") or "-"
    if dev_machine:
        machine = f"dev machine ({machine})"

    poll_rps = poll_log.requests_per_sec
    push_rps = push_log.requests_per_sec

    poll_mem_wo_events = poll_srv.get("without_events_rss_max_mb")
    push_mem_total = push_srv.get("rss_max_mb")
    poll_events_mem = poll_srv.get("events_rss_max_mb")
    push_events_mem = push_srv.get("events_rss_max_mb")
    mem_diff = (
        round(push_mem_total - poll_mem_wo_events, 1)
        if isinstance(push_mem_total, (int, float))
        and isinstance(poll_mem_wo_events, (int, float))
        else None
    )

    poll_streams = (poll_rep.get("streams") or {}).get("open_peak", 0) + poll_run.get(
        "pw_streams_open", 0
    )
    push_laptops = push_run.get("laptop_addresses") or []
    push_streams = (
        (push_rep.get("streams") or {}).get("open_peak", 0)
        + push_run.get("pw_streams_open", 0)
        + len(push_laptops)
    )

    pw_addrs = list(push_run.get("pw_addresses") or [a for a, _ in PW_KIOSKS])
    poll_delays = match_switch_delays(
        poll_run.get("switches") or [], poll_log.kiosk_requests, pw_addrs
    )
    push_addrs = pw_addrs + list(push_laptops)
    push_delays = match_switch_delays(
        push_run.get("switches") or [],
        push_log.kiosk_requests,
        push_addrs,
        laptop_addresses=set(push_laptops),
    )

    failures: list[str] = []
    for mode_name, tot, tmr in (
        ("polling", poll_tot, poll_tmr),
        ("push", push_tot, push_tmr),
    ):
        if (tot.get("locked") or 0) > 0:
            failures.append(f"{mode_name}: {tot['locked']} `database is locked` errors")
        sent = tmr.get("finished_sent") or 0
        rec = tmr.get("finished_recorded")
        if rec is None or rec != sent:
            failures.append(f"{mode_name}: timer FINISHED sent={sent} recorded={rec}")

    for addr in push_addrs:
        vals = push_delays.get(addr, [])
        if not vals:
            failures.append(f"push: kiosk {addr} recorded no scene switches")
            continue
        for idx, val in enumerate(vals, 1):
            if val is None:
                failures.append(f"push: kiosk {addr} did not reload on switch {idx}")
            elif val > PUSH_SWITCH_LIMIT_S:
                failures.append(
                    f"push: kiosk {addr} switch {idx} took {val:.3f} s"
                    f" (> {PUSH_SWITCH_LIMIT_S:.1f} s)"
                )

    p95_notes: list[str] = []
    for ep in ("poll.coordinator", "poll.kiosk", "poll", "replay.message"):
        p_val = (poll_rep.get("endpoints") or {}).get(ep, {}).get("p95_ms")
        s_val = (push_rep.get("endpoints") or {}).get(ep, {}).get("p95_ms")
        if p_val is not None and s_val is not None:
            cmp = "<=" if s_val <= p_val else ">"
            p95_notes.append(
                f"`{ep}` p95: push {s_val:.1f} ms {cmp} polling {p_val:.1f} ms"
            )

    def _p50_p95(rep: dict, ep: str) -> str:
        p50 = _endpoint_stat(rep, ep, "p50_ms")
        p95 = _endpoint_stat(rep, ep, "p95_ms")
        return f"{p50} / {p95}"

    def _timer_summary(tmr: dict) -> str:
        return (
            f"{tmr.get('finished_sent', '-')}"
            f" / {tmr.get('finished_ok', '-')}"
            f" / {tmr.get('finished_recorded', '-')}"
        )

    def _cpu_summary(srv: dict) -> str:
        return f"{srv.get('cpu_mean_pct', '-')} / {srv.get('cpu_max_pct', '-')}"

    def _opt(val: object) -> object:
        return val if val is not None else "-"

    lines = [
        "# DerbyNet polling vs push report",
        "",
        "| | |",
        "|---|---|",
        f"| Date | {push_env.get('Date') or poll_env.get('Date') or '-'} |",
        f"| Machine | {machine} |",
        f"| OS | {push_env.get('OS') or '-'} |",
        f"| Kernel | {push_env.get('Kernel') or '-'} |",
        f"| Python | {push_env.get('Python') or '-'} |",
        f"| Django | {push_env.get('Django') or '-'} |",
        f"| Docker image | `{image}` |",
        f"| Polling run length | {poll_rep.get('elapsed_s', '-')} s |",
        f"| Push run length | {push_rep.get('elapsed_s', '-')} s |",
        "",
        "Notes:",
        "- Clients shared the server's machine.",
        "- The Docker image was published directly without a reverse proxy.",
        (
            "- Replay delay and remote camera were left out"
            " (same polling in both modes, ADR-15)."
        ),
        "- Polling total memory leaves out the events gunicorn process and its worker.",
        (
            "- Kiosk laptops are reported for the push run only"
            " (a laptop page opens `/events` in polling too)."
        ),
        "",
        "## Verdict",
        "",
        "**PASS**" if not failures else "**FAIL**",
        "",
    ]
    if failures:
        lines += [f"- {f}" for f in failures]
        lines.append("")
    all_push_vals = [v for vals in push_delays.values() for v in vals if v is not None]
    has_switch_fail = any("switch" in f or "reload" in f for f in failures)
    if all_push_vals and not has_switch_fail:
        switch_verdict = (
            f"Push scene switches: all {len(all_push_vals)} switches"
            f" under {PUSH_SWITCH_LIMIT_S:.1f} s (max {max(all_push_vals):.3f} s)"
        )
    else:
        switch_verdict = (
            "Push scene switches: did not keep every switch"
            f" under {PUSH_SWITCH_LIMIT_S:.1f} s"
        )
    if mem_diff is not None:
        mem_status = "within" if mem_diff <= PUSH_MEMORY_LIMIT_MB else "exceeds"
        mem_text = f"{mem_diff:+.1f} MB ({mem_status} {PUSH_MEMORY_LIMIT_MB:.0f} MB)"
    else:
        mem_text = "-"
    poll_rps_s = f"{poll_rps:.2f}" if poll_rps is not None else "-"
    push_rps_s = f"{push_rps:.2f}" if push_rps is not None else "-"
    lines += [
        f"- {switch_verdict}",
        (
            "- Push memory delta (with events gunicorn minus polling without it):"
            f" {mem_text}"
        ),
        *(f"- {note}" for note in p95_notes),
        "",
        "## Comparison",
        "",
        "| Metric | Polling | Push |",
        "|---|---:|---:|",
        f"| Requests/s (nginx log) | {poll_rps_s} | {push_rps_s} |",
        (
            "| `poll.coordinator` p50 / p95 (ms)"
            f" | {_p50_p95(poll_rep, 'poll.coordinator')}"
            f" | {_p50_p95(push_rep, 'poll.coordinator')} |"
        ),
        (
            "| `poll.kiosk` p50 / p95 (ms)"
            f" | {_p50_p95(poll_rep, 'poll.kiosk')}"
            f" | {_p50_p95(push_rep, 'poll.kiosk')} |"
        ),
        (
            f"| `poll` p50 / p95 (ms) | {_p50_p95(poll_rep, 'poll')}"
            f" | {_p50_p95(push_rep, 'poll')} |"
        ),
        (
            "| `replay.message` p50 / p95 (ms)"
            f" | {_p50_p95(poll_rep, 'replay.message')}"
            f" | {_p50_p95(push_rep, 'replay.message')} |"
        ),
        (
            "| Server CPU mean / peak 1 s (% of 1 core)"
            f" | {_cpu_summary(poll_srv)} | {_cpu_summary(push_srv)} |"
        ),
        (
            "| Events gunicorn RSS peak (MB)"
            f" | {_opt(poll_events_mem)} | {_opt(push_events_mem)} |"
        ),
        (
            "| Server RSS peak (MB; polling excludes events gunicorn)"
            f" | {_opt(poll_mem_wo_events)} | {_opt(push_mem_total)} |"
        ),
        f"| Open `/events` streams (peak) | {poll_streams} | {push_streams} |",
        (
            f"| `database is locked` | {poll_tot.get('locked', '-')}"
            f" | {push_tot.get('locked', '-')} |"
        ),
        (
            "| Timer `FINISHED` sent / accepted / recorded"
            f" | {_timer_summary(poll_tmr)} | {_timer_summary(push_tmr)} |"
        ),
        "",
        "## Scene switch delay (from `scene.apply` to `kiosk.php` request)",
        "",
        "| Kiosk | Polling | Push |",
        "|---|---|---|",
    ]
    for addr in push_addrs:
        is_laptop = addr in push_laptops
        poll_cell = (
            "not reported (push only)"
            if is_laptop
            else _fmt_delay(poll_delays.get(addr, []))
        )
        push_cell = _fmt_delay(push_delays.get(addr, []))
        lines.append(f"| `{addr}` | {poll_cell} | {push_cell} |")

    return "\n".join(lines) + "\n", failures


def cmd_render(args: argparse.Namespace) -> int:
    poll_run = json.loads(args.poll_json.read_text())
    push_run = json.loads(args.push_json.read_text())
    poll_log = parse_nginx_logs(args.poll_log.read_text(errors="replace"))
    push_log = parse_nginx_logs(args.push_log.read_text(errors="replace"))
    markdown, failures = render_comparison(
        poll_run,
        push_run,
        poll_log,
        push_log,
        image=args.image,
        dev_machine=args.dev,
    )
    print(markdown)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(markdown)
    return 1 if failures else 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m tools.push_report")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run_p = sub.add_parser("run")
    run_p.add_argument("--url", required=True)
    run_p.add_argument("--duration", type=float, required=True)
    run_p.add_argument("--pid", type=int, default=1)
    run_p.add_argument("--push", action="store_true")
    run_p.add_argument("--block-push-stream", action="store_true")
    run_p.add_argument("--out", type=Path, required=True)

    ren_p = sub.add_parser("render")
    ren_p.add_argument("--poll-json", type=Path, required=True)
    ren_p.add_argument("--push-json", type=Path, required=True)
    ren_p.add_argument("--poll-log", type=Path, required=True)
    ren_p.add_argument("--push-log", type=Path, required=True)
    ren_p.add_argument("--image", required=True)
    ren_p.add_argument("--dev", action="store_true")
    ren_p.add_argument("--out", type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.cmd == "run":
        return cmd_run(args)
    return cmd_render(args)


if __name__ == "__main__":
    sys.exit(main())
