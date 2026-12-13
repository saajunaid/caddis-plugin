#!/usr/bin/env python3
"""Build and check pytest-split duration files for the Windows CI pytest suite.

Refresh `.test_durations` from the latest green `main` CI run:
    gh run download -p "test-results-windows-*"
    python .github/tools/ci_test_split.py durations --junit <dir>
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

# The repo's own pre-send secret scan (it ships beside this file). Test ids that name fake tokens must not
# reach .test_durations, or the cross-review scan refuses the PR. One pattern list: this one, not a copy.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import secret_filter  # noqa: E402

DEFAULT_PATHS = [
    "scripts/tests",
    "claude-harness/hooks/tests",
    "evals/tests",
    ".github/tools/pool-sync/tests",
]


def collect_ids(
    paths: Sequence[str],
    extra_args: Sequence[str] = (),
    python: str = sys.executable,
) -> list[str]:
    """Collect pytest node IDs in order without writing `.pytest_cache`."""
    cmd = [
        str(python),
        "-m",
        "pytest",
        *(str(p) for p in paths),
        "--collect-only",
        "-q",
        "-p",
        "no:cacheprovider",
        *(str(a) for a in extra_args),
    ]
    # UTF-8 on both ends of the pipe: a non-ASCII test id must survive the Windows code page.
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    stdout = proc.stdout or ""
    if proc.returncode != 0:
        stderr = getattr(proc, "stderr", None) or ""
        combined = stdout
        if stderr:
            combined = f"{combined.rstrip()}\n{stderr}" if combined.strip() else stderr
        tail = "\n".join(combined.splitlines()[-30:])
        raise RuntimeError(f"pytest collection failed (exit {proc.returncode}):\n{tail}")

    ids: list[str] = []
    for raw_line in stdout.splitlines():
        if raw_line.startswith("==="):
            break  # the warnings or summary banner: no node ids come after it
        if not raw_line or raw_line[0].isspace():
            continue
        line = raw_line.rstrip()
        if "::" in line:
            ids.append(line)
    return ids


def flagged_by_secret_scan(nodeid: str, seconds: float, path: str = ".test_durations") -> bool:
    """True when the durations-file line for this test would trip the secret scan (a fake token in a test id)."""
    line = f"  {json.dumps(nodeid)}: {json.dumps(seconds)},"
    return bool(secret_filter._line_matches(line, secret_filter._is_env_like(path)))


def junit_key(nodeid: str) -> tuple[str, str]:
    """Return the `(classname, name)` JUnit XML key for a pytest node ID."""
    path_part, bracket, params = nodeid.partition("[")
    parts = path_part.split("::")
    parts[0] = parts[0].replace("/", ".").removesuffix(".py")
    classname = ".".join(parts[:-1])
    name = parts[-1] + bracket + params
    return classname, name


def read_junit_times(files: Iterable[str | Path]) -> dict[tuple[str, str], float]:
    """Sum `<testcase>` times across JUnit XML `files`, keyed by `(classname, name)`."""
    times: dict[tuple[str, str], float] = {}
    for file_path in files:
        root = ET.parse(file_path).getroot()
        for testcase in root.iter("testcase"):
            raw_time = testcase.get("time")
            if raw_time is None:
                continue
            key = (testcase.get("classname", ""), testcase.get("name", ""))
            times[key] = times.get(key, 0.0) + float(raw_time)
    return times


def _resolve_junit_files(inputs: Sequence[str | Path]) -> list[Path]:
    """The JUnit files named by `inputs` (a file, or a folder searched for *.xml), each one once.

    Raises FileNotFoundError for an input that does not exist. A folder plus a file inside it must not count
    the file twice: that would double its test times.
    """
    xml_files: dict[Path, None] = {}
    for raw in inputs:
        path = Path(raw)
        if path.is_dir():
            found = sorted(p for p in path.rglob("*.xml") if p.is_file())
        elif path.is_file():
            found = [path]
        else:
            raise FileNotFoundError(f"--junit input does not exist: {raw}")
        for p in found:
            xml_files[p.resolve()] = None
    return list(xml_files)


def verify_split(
    total: Sequence[str],
    groups: Mapping[int, Sequence[str]] | Sequence[Sequence[str]],
) -> list[str]:
    """Check that `groups` partition `total` as non-empty shards with no loss or duplication."""
    if isinstance(groups, Mapping):
        indexed: list[tuple[int, Sequence[str]]] = [
            (int(k), v) for k, v in sorted(groups.items(), key=lambda kv: int(kv[0]))
        ]
    else:
        indexed = list(enumerate(groups, start=1))

    problems: list[str] = []
    total_counts = Counter(total)
    shard_counts: Counter[str] = Counter()
    shard_order: list[str] = []
    seen_in_shards: set[str] = set()
    for _, items in indexed:
        for nodeid in items:
            shard_counts[nodeid] += 1
            if nodeid not in seen_in_shards:
                seen_in_shards.add(nodeid)
                shard_order.append(nodeid)

    missing_counts = total_counts - shard_counts
    if missing_counts:
        missing_total = sum(missing_counts.values())
        examples = list(dict.fromkeys(nid for nid in total if nid in missing_counts))[:10]
        problems.append(f"missing {missing_total} test(s): {', '.join(examples)}")

    extra_ids = [nid for nid in shard_order if nid not in total_counts]
    if extra_ids:
        extra_total = sum(shard_counts[nid] for nid in extra_ids)
        problems.append(f"extra {extra_total} test(s): {', '.join(extra_ids[:10])}")

    duplicate_ids = [nid for nid in shard_order if shard_counts[nid] > 1]
    if duplicate_ids:
        problems.append(f"duplicate {len(duplicate_ids)} test(s): {', '.join(duplicate_ids[:10])}")

    for group_num, items in indexed:
        if len(items) == 0:
            problems.append(f"empty group {group_num}: 0 tests collected")

    return problems


def _cmd_durations(args: argparse.Namespace) -> int:
    try:
        xml_files = _resolve_junit_files(args.junit)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not xml_files:
        print("error: no JUnit XML files found", file=sys.stderr)
        return 2

    junit_times = read_junit_times(xml_files)
    try:
        collected = collect_ids(args.paths)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    durations: dict[str, float] = {}
    matched_keys: set[tuple[str, str]] = set()
    for nodeid in collected:
        key = junit_key(nodeid)
        if key in junit_times:
            durations[nodeid] = round(junit_times[key], 3)
            matched_keys.add(key)

    if not durations:
        print("error: no collected test matched any JUnit testcase", file=sys.stderr)
        return 2

    # A dropped test gets the average duration from pytest-split, so it still runs.
    dropped = [nid for nid, secs in durations.items() if flagged_by_secret_scan(nid, secs, args.out)]
    for nid in dropped:
        del durations[nid]

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(durations, fh, sort_keys=True, indent=2)
        fh.write("\n")

    with_time = len(durations)
    without_time = len(collected) - with_time - len(dropped)
    stale = len(junit_times.keys() - matched_keys)
    total_minutes = sum(durations.values()) / 60.0
    print(
        f"collected {len(collected)} tests: {with_time} with time, "
        f"{without_time} without time, {len(dropped)} dropped by the secret scan, {stale} stale JUnit entries; "
        f"{total_minutes:.1f} test-minutes"
    )
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    if args.splits < 1:
        print("error: --splits must be >= 1", file=sys.stderr)
        return 2

    try:
        total = collect_ids(args.paths)
        groups: dict[int, list[str]] = {}
        for group_num in range(1, args.splits + 1):
            groups[group_num] = collect_ids(
                args.paths,
                [
                    "--splits",
                    str(args.splits),
                    "--group",
                    str(group_num),
                    "--splitting-algorithm",
                    args.splitting_algorithm,
                    "--durations-path",
                    args.durations_path,
                ],
            )
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    total_count = len(total)
    sizes = " ".join(str(len(groups[g])) for g in range(1, args.splits + 1))
    print(f"total {total_count}; shard sizes: {sizes}")

    dur_path = Path(args.durations_path)
    if dur_path.is_file():
        try:
            dur_data = json.loads(dur_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            dur_data = None
        if isinstance(dur_data, dict):
            covered = sum(1 for nid in total if nid in dur_data)
            uncovered = total_count - covered
            print(f"durations cover {covered} of {total_count} tests ({uncovered} without duration)")

    problems = verify_split(total, groups)
    if problems:
        for problem in problems:
            print(problem)
        return 1

    print(f"OK: the {args.splits} shards together collect all {total_count} tests")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build and check pytest-split test durations for Windows CI.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_dur = subparsers.add_parser(
        "durations",
        help="Build a pytest-split .test_durations file from JUnit XML results.",
    )
    p_dur.add_argument(
        "--junit",
        nargs="+",
        required=True,
        help="One or more JUnit XML files or directories (searched recursively for *.xml).",
    )
    p_dur.add_argument(
        "--out",
        default=".test_durations",
        help="Output durations JSON file (default: .test_durations).",
    )
    p_dur.add_argument(
        "--paths",
        nargs="+",
        default=list(DEFAULT_PATHS),
        help="Test paths to collect (default: Windows CI suite paths).",
    )
    p_dur.set_defaults(func=_cmd_durations)

    p_chk = subparsers.add_parser(
        "check",
        help="Verify that pytest-split shards collect every test once.",
    )
    p_chk.add_argument(
        "--splits",
        type=int,
        required=True,
        help="Number of shards.",
    )
    p_chk.add_argument(
        "--paths",
        nargs="+",
        default=list(DEFAULT_PATHS),
        help="Test paths to collect (default: Windows CI suite paths).",
    )
    p_chk.add_argument(
        "--durations-path",
        default=".test_durations",
        help="Path to pytest-split durations JSON (default: .test_durations).",
    )
    p_chk.add_argument(
        "--splitting-algorithm",
        default="least_duration",
        help="pytest-split splitting algorithm (default: least_duration).",
    )
    p_chk.set_defaults(func=_cmd_check)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
