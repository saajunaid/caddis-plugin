#!/usr/bin/env python3
"""caddis_spend - the agy usage log and the `run` wrapper for every agy launch caddis makes.

History: on 7 Oct 2026 two unattended overnight agy runs cost EUR 793 in one billing day. caddis then
had a spend cap here (EUR per rolling 24 h). The owner removed the cap on 1 Nov 2026. The usage log stays,
so agy spend stays visible, and the owner's rule "cost-heavy runs need approval first" stays as text.
Nothing in this file refuses an agy launch because of money. Instead, at or above an advise level (EUR 300
committed in 24 h, or CADDIS_SPEND_ADVISE_EUR), `run` prints one `caddis_spend: ADVISORY:` line to stderr before
the launch and after the settle, and `status` / `check` add ` - ADVISORY (>= EUR <level>)`. Exit codes do not
change. The committed EUR comes from the prices below, so with no prices it stays 0 and no advisory shows.

Every agy launch that caddis makes through a lane (`caddis_lanes.run_lane`, which ci-watch also uses), a
plan Lane line (`caddis_spend.py run -- agy ...`) or the roadmap/plan runner (`caddis_roadmap_run.py
--engine agy`) calls `reserve()` before it starts and `settle()` after it ends.

Log `~/.caddis/spend/agy.jsonl`, append-only. A `pending` line is written under a file lock before the
launch and a `settled` line with the same id after it. A settled line holds the token counts and an EUR
estimate. Both lines hold `model` when the agy command names one (`--model <id>`). A pending line with no settled line (a crash) counts its `reserve_eur` (now 0) for 24 h.

Prices (optional): when `~/.caddis/spend-cap.toml` has an `[agy]` table with
`eur_per_million_input_tokens` and `eur_per_million_output_tokens` (finite numbers above 0), a settled
line records EUR from the token counts. A model can have its own prices in an `[agy.models."<id>"]` table with the
same two keys. `<id>` is the model id (`gemini-4-carbon-high`) or the id without its effort ending
(`gemini-4-carbon`; `-xhigh` is an effort ending too, so `gemini-4-neon-xhigh` uses `gemini-4-neon`); the exact id wins. A model with no table, or a run with no model, uses the `[agy]` prices.
Every other key in that file (an old `eur_per_24h`, a reserve) is ignored, and with no valid prices EUR is recorded
as 0 with `estimated: true`. caddis never writes the file.

Limits:
- The log is per machine. agy started by hand, or by a script outside caddis, is not logged.
- EUR is an estimate from token counts and the owner's prices, not the real bill.

CLI:
    python caddis_spend.py check                 always exit 0; prints the status line
    python caddis_spend.py status [--json]       prints the logged spend of the last 24 h
    python caddis_spend.py status --orca [--json]
        read-only scan of Orca agy bot conversations and agy CLI conversations (24 h and 7 d token totals per bot,
        compaction counts, 80% weekly pool warning from CADDIS_AGY_WEEKLY_POOL_TOKENS, METER_PARSE_WARN on unknown DB layout)
    python caddis_spend.py run --caller X [--task-type T --risk R --escalations N --review-findings N] -- agy ...
        log, run, settle. The optional telemetry flags are written to both log lines when given. Returns agy's own exit code, or 75 when the headless depth is at its limit or the
        log could not be locked or written, or 124 when the command ran past its time limit (--timeout-s,
        else CADDIS_SPEND_RUN_TIMEOUT_S, else 3600 s) and its process tree was killed; the settled line and a stderr
        note then give `timeout_kind` (`no_output_stall` at 0 bytes, else `long_run_partial_output`). Each refusal also
        prints a `caddis_spend:` line.
        On Windows the command runs on a hidden desktop (caddis_hidden_desktop.py), so the console windows agy opens
        for its tools never show; CADDIS_AGY_VISIBLE=1 runs it on the normal desktop.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import url2pathname

EXIT_OK = 0
EXIT_LOG_ERROR = 1         # `status` only: the log could not be read
RUN_REFUSED = 75           # `run`: headless depth at its limit, or the log could not be locked or written (EX_TEMPFAIL)
RUN_TIMEOUT = 124          # `run`: the child ran past its time limit and its process tree was killed (as timeout(1))
DEFAULT_RUN_TIMEOUT_S = 3600.0   # one hour: a run over about 1 hour needs the owner's approval anyway
# No console window for the child on Windows (robustness #19; see no_window.py: never DETACHED_PROCESS).
_NO_WINDOW_KW = {"creationflags": 0x08000000} if os.name == "nt" else {}
LOCK_TIMEOUT_S = 10.0
# Advisory, never a refusal: at or above this committed EUR in 24 h, `run` and `status` say so. The owner may change it
# with CADDIS_SPEND_ADVISE_EUR (a finite number above 0; anything else means this default).
ADVISE_EUR_PER_24H = 300.0
ADVISE_VAR = "CADDIS_SPEND_ADVISE_EUR"
ORCA_SESSIONS_VAR = "CADDIS_ORCA_AGY_SESSIONS_DIR"
AGY_CLI_CONVERSATIONS_VAR = "CADDIS_AGY_CLI_CONVERSATIONS_DIR"
AGY_APP_CONVERSATIONS_VAR = "CADDIS_AGY_APP_CONVERSATIONS_DIRS"
WEEKLY_POOL_VAR = "CADDIS_AGY_WEEKLY_POOL_TOKENS"
COMPACTION_STEP_TYPE = 23


def _utcnow() -> datetime:
    """The current UTC time. One seam, so tests can pin the clock that `main` uses."""
    return datetime.now(timezone.utc)


def advise_eur(env=None) -> float:
    """The advisory level in EUR per 24 h: CADDIS_SPEND_ADVISE_EUR when it is a finite number above 0, else 300."""
    env = os.environ if env is None else env
    try:
        value = float(str(env.get(ADVISE_VAR, "")).strip())
    except ValueError:
        return ADVISE_EUR_PER_24H
    return value if math.isfinite(value) and value > 0 else ADVISE_EUR_PER_24H


def advisory_line(committed: float, level: float) -> str:
    return (f"caddis_spend: ADVISORY: EUR {committed:.2f} committed in the last 24 h on this machine "
            f"(advise level EUR {level:g}). No cap applies. Tell the owner.")


# Recursion guard on headless starts (robustness #19). Every launcher of a headless caddis session passes
# CADDIS_HEADLESS_DEPTH one higher than it got, and refuses to launch once the depth is at the limit, so a
# headless session that starts a headless session that starts one... ends after MAX_HEADLESS_DEPTH levels.
# The owner may change the limit with CADDIS_HEADLESS_MAX_DEPTH. This stops accidents and loops; a hostile
# process can reset the variable.
HEADLESS_DEPTH_VAR = "CADDIS_HEADLESS_DEPTH"
MAX_HEADLESS_DEPTH = 3


class HeadlessDepthExceeded(RuntimeError):
    """A headless start was refused because headless sessions are already nested too deep."""


def headless_depth(env) -> int:
    """How many headless launches lie above this process: CADDIS_HEADLESS_DEPTH, or 0 when unset or not a count."""
    raw = str(env.get(HEADLESS_DEPTH_VAR, "")).strip()
    return int(raw) if raw.isdigit() else 0


def bump_headless_depth(env) -> dict:
    """A copy of `env` for a child headless session: CADDIS_HEADLESS=1 and the depth one higher.
    Raises HeadlessDepthExceeded when the depth is already at the limit."""
    limit_raw = str(env.get("CADDIS_HEADLESS_MAX_DEPTH", "")).strip()
    limit = int(limit_raw) if limit_raw.isdigit() and int(limit_raw) > 0 else MAX_HEADLESS_DEPTH
    depth = headless_depth(env)
    if depth >= limit:
        raise HeadlessDepthExceeded(
            f"caddis: headless depth {depth} is at the limit ({limit}); not starting another headless session "
            f"({HEADLESS_DEPTH_VAR}; the owner can raise CADDIS_HEADLESS_MAX_DEPTH)")
    out = dict(env)
    out[HEADLESS_DEPTH_VAR] = str(depth + 1)
    out["CADDIS_HEADLESS"] = "1"
    return out


def _prices_path(home: Path) -> Path:
    """The optional price file. Only its two token prices are read; any cap value in it is ignored."""
    return home / ".caddis" / "spend-cap.toml"


def _log_path(home: Path) -> Path:
    return home / ".caddis" / "spend" / "agy.jsonl"


EFFORT_ENDINGS = ("-low", "-medium", "-high", "-xhigh")
RISKS = ("low", "medium", "high", "critical")
# Optional outcome telemetry on a `run` (routing v3). Each key is written to the pending and the settled line only when
# it is given, so old readers (`status`, the hub spend view) see the same lines as before.
TELEMETRY_KEYS = ("task_type", "risk", "escalations", "review_findings")


def model_family(model: str | None) -> str | None:
    """The model id without its effort ending (`gemini-4-neon-xhigh` -> `gemini-4-neon`), or None when it has none.
    The longest ending wins. Before `-xhigh` was an ending, `gemini-4-neon-xhigh` had no family and fell back to the
    `[agy]` prices instead of the `gemini-4-neon` table."""
    if not model:
        return None
    ending = max((e for e in EFFORT_ENDINGS if model.endswith(e) and len(model) > len(e)), key=len, default=None)
    return model[: -len(ending)] if ending else None


def telemetry(task_type: str | None = None, risk: str | None = None, escalations: int | None = None,
              review_findings: int | None = None) -> dict:
    """The outcome telemetry fields that were given, typed and checked. Raises ValueError on a bad value."""
    out: dict = {}
    if task_type is not None:
        if not isinstance(task_type, str) or not task_type.strip():
            raise ValueError("task_type must be a non-empty string")
        out["task_type"] = task_type.strip()
    if risk is not None:
        if risk not in RISKS:
            raise ValueError(f"risk must be one of {', '.join(RISKS)}")
        out["risk"] = risk
    for key, value in (("escalations", escalations), ("review_findings", review_findings)):
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{key} must be an integer of 0 or more")
        out[key] = value
    return out


def timeout_kind(out: str, err: str) -> tuple[str, int]:
    """(`no_output_stall` | `long_run_partial_output`, bytes printed) for a run that timed out: zero bytes on stdout
    and stderr is a hang; any output is long work that was cut off."""
    size = len((out or "").encode("utf-8", errors="replace")) + len((err or "").encode("utf-8", errors="replace"))
    return ("no_output_stall" if size == 0 else "long_run_partial_output"), size


def model_from_argv(argv: list[str]) -> str | None:
    """The value of the first `--model <id>` or `--model=<id>` in an agy command, or None."""
    for i, arg in enumerate(argv):
        if arg == "--model" and i + 1 < len(argv):
            return argv[i + 1] or None
        if arg.startswith("--model="):
            return arg.split("=", 1)[1] or None
    return None


def _price_pair(table) -> tuple[float, float] | None:
    try:
        prices = (table["eur_per_million_input_tokens"], table["eur_per_million_output_tokens"])
    except (KeyError, TypeError):
        return None
    numbers = []
    for value in prices:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if not math.isfinite(value) or value <= 0:
            return None
        numbers.append(float(value))
    return numbers[0], numbers[1]


def _price_table(home: Path, model: str | None = None):
    """The price table for `model`: its `[agy.models."<id>"]` table (the exact id, then the id without its effort
    ending), else the `[agy]` table. None when the file is missing or unreadable."""
    import tomllib

    try:
        data = tomllib.loads(_prices_path(home).read_text(encoding="utf-8")).get("agy", {})
    except (OSError, ValueError, tomllib.TOMLDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    models = data.get("models")
    if model and isinstance(models, dict):
        for key in (model, model_family(model)):
            if key and key in models:
                return models[key]
    return data


def load_prices(home: Path, model: str | None = None) -> tuple[float, float] | None:
    """(EUR per million input tokens, EUR per million output tokens) for `model` from the optional price file: its
    `[agy.models."<id>"]` table (the exact id, then the id without its effort ending), else the `[agy]` table. None
    when the file is missing or unreadable, or the chosen prices are not finite numbers above 0. A model table with
    bad prices is not skipped for the `[agy]` ones: it gives None, so a typo shows as EUR 0 estimated."""
    table = _price_table(home, model)
    return None if table is None else _price_pair(table)


def load_cached_price(home: Path, model: str | None = None) -> float | None:
    """EUR per million cached input tokens: the optional `eur_per_million_cached_tokens` key of the same table
    `load_prices` uses (never the `[agy]` one for a model that has its own table). None when it is not set or
    not a finite number above 0. Cached tokens are never priced at the input price."""
    table = _price_table(home, model)
    try:
        value = table["eur_per_million_cached_tokens"]
    except (KeyError, TypeError):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    return float(value)


@contextmanager
def _locked(home: Path):
    with file_lock(_log_path(home).with_name("agy.lock"), LOCK_TIMEOUT_S):
        yield


@contextmanager
def file_lock(lock: Path, timeout_s: float):
    """Hold an exclusive lock on the file `lock` across processes (created when missing). Raises TimeoutError when
    another process holds it for `timeout_s`."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock, "a+b")
    deadline = time.monotonic() + timeout_s
    try:
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"caddis_spend: could not lock {lock} within {timeout_s:g} s")
                time.sleep(0.05)
        yield
    finally:
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()


def json_mode(argv: list[str]) -> bool:
    """True only when the command has exactly ONE output-format flag and its value is `json` or `stream-json`
    (`--output-format json`, `--output-format=stream-json`, ...). A second flag could switch agy to text, where
    the model's own lines could pose as a usage document."""
    values = []
    for i, arg in enumerate(argv):
        if arg == "--output-format":
            values.append(argv[i + 1] if i + 1 < len(argv) else "")
        elif arg.startswith("--output-format="):
            values.append(arg.split("=", 1)[1])
    return values in (["json"], ["stream-json"])


def _read(home: Path) -> list[dict]:
    try:
        text = _log_path(home).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    out = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue  # a torn line never hides the rest of the log
        if isinstance(record, dict) and isinstance(record.get("id", ""), str):
            out.append(record)  # a non-string id (hand edit) is skipped, never a crash
    return out


def _append(home: Path, record: dict) -> None:
    path = _log_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


def _when(record: dict) -> datetime | None:
    try:
        when = datetime.fromisoformat(record["ts"])
    except (KeyError, TypeError, ValueError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _amount(value) -> float | None:
    """A finite EUR amount of 0 or more, else None (NaN, inf, negative, text and null are not money)."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def committed_last_24h(home: Path, now: datetime) -> float:
    """Valid settled EUR, plus the reserve of every pending call with no valid settled line, newer than 24 h.
    This is a report only; nothing refuses a launch on it.

    A settled line with a bad `eur` does not count as settled, so its pending reserve keeps counting (reserve()
    now writes 0; older lines may hold a reserve). A pending line with a bad reserve (a hand edit) counts as 0."""
    since = now - timedelta(hours=24)
    records = _read(home)
    settled: dict[str, float] = {}
    for r in records:
        if r.get("kind") == "settled":
            amount = _amount(r.get("eur"))
            when = _when(r)
            if amount is not None and when is not None and isinstance(r.get("id"), str):
                settled[r["id"]] = settled.get(r["id"], 0.0) + (amount if when > since else 0.0)
    total = sum(settled.values())
    for r in records:
        if r.get("kind") != "pending" or r.get("id") in settled:
            continue
        when = _when(r)
        if when is None or when <= since:
            continue
        total += _amount(r.get("reserve_eur")) or 0.0
    return total


def reserve(home: Path, caller: str, now: datetime, model: str | None = None, extra: dict | None = None) -> str:
    """Write a `pending` line for a call about to start and return its id. Never refuses for money. The line holds
    `model` when one is given, and the telemetry fields in `extra` (TELEMETRY_KEYS only). Raises TimeoutError when the
    log cannot be locked, OSError when it cannot be written."""
    with _locked(home):
        rid = uuid.uuid4().hex
        record = {"kind": "pending", "id": rid, "ts": now.isoformat(), "caller": caller,
                  "pid": os.getpid(), "reserve_eur": 0}
        if model:
            record["model"] = model
        record.update({k: v for k, v in (extra or {}).items() if k in TELEMETRY_KEYS and v is not None})
        _append(home, record)
        return rid


def settle(home: Path, rid: str, tokens: tuple[int, int] | None, now: datetime,
           duration_s: float | None = None, timeout: tuple[str, int] | None = None, cached: int = 0) -> float:
    """Write the `settled` line of a call. With token counts and valid prices: the EUR from the counts. With counts
    but no prices: the counts and EUR 0, estimated. With no counts: the pending line's reserve (0 for new lines),
    estimated. The duration is recorded when given. The prices are the ones of the pending line's model. The pending
    line's telemetry fields are copied; `timeout` (kind, bytes) adds `timeout_kind` and `output_bytes`. `cached` (cached
    input tokens, not part of `tokens`) is recorded as `tokens_cached` and priced when the model has a cached price."""
    pending = next((r for r in _read(home) if r.get("kind") == "pending" and r.get("id") == rid), {})
    model = pending.get("model") if isinstance(pending.get("model"), str) else None
    prices = load_prices(home, model)
    record: dict = {"kind": "settled", "id": rid, "ts": now.isoformat()}
    if model:
        record["model"] = model
    record.update({k: pending[k] for k in TELEMETRY_KEYS if k in pending})
    if tokens is None:
        eur = _amount(pending.get("reserve_eur")) or 0.0
        record.update({"tokens_in": 0, "tokens_out": 0, "eur": round(eur, 4), "estimated": True})
    else:
        t_in, t_out = tokens
        eur, _unpriced, _cached_unpriced = _event_eur(prices, load_cached_price(home, model), t_in, cached, t_out)
        # Zero tokens cost exactly 0 (nothing ran); other counts with no prices are an estimate.
        estimated = prices is None and (t_in, t_out) != (0, 0)
        record.update({"tokens_in": t_in, "tokens_cached": cached, "tokens_out": t_out, "eur": round(eur, 4),
                       "estimated": estimated})
    if duration_s is not None:
        record["duration_s"] = round(duration_s, 1)
    if timeout is not None:
        record["timeout_kind"], record["output_bytes"] = timeout
    with _locked(home):
        _append(home, record)
    return eur


def _agy_document(stdout: str) -> dict | None:
    """agy's own JSON document from `agy --output-format json` (sample: scripts/tests/fixtures/agy-json-sample.json),
    or the `result` of the last `"event": "result"` line from `--output-format stream-json`
    (sample: scripts/tests/fixtures/agy-stream-json-sample.ndjson).

    The document may follow other lines (on Windows the governor writes `[caddis-governor] scope=...` first,
    and run_lane merges stderr into stdout), and agy pretty-prints it over several lines. So: try every `{`
    that starts a line, decode one JSON value from there, and keep the LAST dict that has agy's top-level
    keys (`status`, `response`, `usage`). The model's reply is inside the `response` string, where a `{`
    never starts a line of the raw output, so text the model prints cannot pose as the usage document."""
    decoder = json.JSONDecoder()
    text = stdout or ""
    found = None
    starts = [0] if text.startswith("{") else []
    starts += [i + 1 for i, ch in enumerate(text) if ch == "\n" and text[i + 1:i + 2] == "{"]
    for start in starts:
        try:
            obj, _end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            continue
        # stream-json (`--output-format stream-json`): one event per line; the `"event": "result"` line holds
        # the same document under `result`. The reply is an escaped string inside a line, as in json mode.
        if isinstance(obj, dict) and obj.get("event") == "result" and isinstance(obj.get("result"), dict):
            obj = obj["result"]
        if isinstance(obj, dict) and {"status", "response", "usage"} <= obj.keys():
            found = obj
    return found


def _count(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def tokens_from_output(stdout: str) -> tuple[int, int] | None:
    """(usage.input_tokens, usage.output_tokens) from agy's JSON document; output_tokens includes thinking
    tokens (sample: 27249 in, 85 out of which 84 thinking, total 27334). None when not readable, or when a
    count is not a non-negative integer (then the call settles as estimated)."""
    doc = _agy_document(stdout)
    usage = doc.get("usage") if doc else None
    if not isinstance(usage, dict):
        return None
    t_in, t_out = _count(usage.get("input_tokens")), _count(usage.get("output_tokens"))
    return (t_in, t_out) if t_in is not None and t_out is not None else None


def cached_from_output(stdout: str) -> int:
    """usage.cache_read_tokens from agy's JSON document (agy does not count them in input_tokens), else 0."""
    usage = (_agy_document(stdout) or {}).get("usage")
    return (_count(usage.get("cache_read_tokens")) or 0) if isinstance(usage, dict) else 0


def killed_run_tokens(home: Path, cwd: Path | str, since: datetime) -> tuple[tuple[int, int] | None, int]:
    """((uncached input, output), cached input) tokens of the agy CLI conversations that started in folder `cwd` since
    `since`, from agy's own databases: the real counter of a run that was killed before it printed its usage.
    (None, 0) when there is nothing to read. Another conversation that started there meanwhile counts too."""
    def folder(uri: str) -> str | None:
        with suppress(OSError, ValueError):  # not a path of this machine
            path = re.sub(r"(?i)^file://(/[a-z])%3a", r"\1:", uri).removeprefix("file://")
            return os.path.normcase(os.path.realpath(url2pathname(path)))
        return None

    here, start = os.path.normcase(os.path.realpath(cwd)), int(since.timestamp())
    found, totals = False, [0, 0, 0]
    for db in _list_db_files(agy_cli_conversations_dir(home), [])[0]:
        rec = _DbRecord(db.name)
        with suppress(OSError, ValueError, sqlite3.Error):  # a database that cannot be read does not count
            rec = _scan_db_file(db) if _recent_enough(db, start) else rec
        if (rec.first_step_ts or 0) >= start and here in {folder(uri) for uri in rec.uris if uri.startswith("file://")}:
            found = found or bool(rec.events)
            for _ts, uncached, cached, out, _compaction, _code in rec.events:
                totals = [totals[0] + uncached, totals[1] + out, totals[2] + cached]
    return ((totals[0], totals[1]), totals[2]) if found else (None, 0)


def result_text(stdout: str) -> str:
    """The `response` text from agy's JSON document; the raw text when there is no such document."""
    doc = _agy_document(stdout)
    if doc and isinstance(doc.get("response"), str):
        return doc["response"]
    return stdout


def run_timeout_s() -> float:
    """The wall-clock limit of one `run` child: CADDIS_SPEND_RUN_TIMEOUT_S, else DEFAULT_RUN_TIMEOUT_S.
    A value that is not a finite number above 0 is ignored."""
    try:
        value = float(os.environ.get("CADDIS_SPEND_RUN_TIMEOUT_S", ""))
    except ValueError:
        return DEFAULT_RUN_TIMEOUT_S
    return value if math.isfinite(value) and value > 0 else DEFAULT_RUN_TIMEOUT_S


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the child and everything it started (taskkill /T on Windows, the process group on POSIX)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=15,
                           **_NO_WINDOW_KW)
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass


HIDDEN_DESKTOP_SCRIPT = Path(__file__).with_name("caddis_hidden_desktop.py")
AGY_VISIBLE_VAR = "CADDIS_AGY_VISIBLE"


def hidden_argv(argv: list[str], env: dict | None = None) -> list[str]:
    """`argv` wrapped to run on the hidden desktop (caddis_hidden_desktop.py), so the console windows agy opens for
    its tools never show on the owner's screen. Unchanged when: not Windows, env CADDIS_AGY_VISIBLE=1, the launcher
    is not beside this file, or the program is not found. In the last case the caller's own start raises
    FileNotFoundError as before; the program is resolved here, so the launcher never has to report it."""
    env = os.environ if env is None else env
    if os.name != "nt" or not argv or env.get(AGY_VISIBLE_VAR) == "1" or not HIDDEN_DESKTOP_SCRIPT.is_file():
        return list(argv)
    program = shutil.which(argv[0], path=env.get("PATH"))
    if program is None:
        return list(argv)
    return [sys.executable, str(HIDDEN_DESKTOP_SCRIPT), "--", program, *argv[1:]]


def _run_child(argv: list[str], env: dict, timeout_s: float) -> tuple[int | None, str, str]:
    """Run `argv` with a time limit, on the hidden desktop on Windows (hidden_argv). Returns (returncode, stdout,
    stderr); returncode is None on a timeout, after the whole process tree was killed. Raises FileNotFoundError when
    the program does not exist."""
    group = {} if os.name == "nt" else {"start_new_session": True}
    proc = subprocess.Popen(hidden_argv(argv, env), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                            errors="replace", env=env, **_NO_WINDOW_KW, **group)
    try:
        out, err = proc.communicate(timeout=timeout_s)
        return proc.returncode, out or "", err or ""
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:  # the pipes close once the tree is dead; do not wait for ever if a stray holder survives
            out, err = proc.communicate(timeout=10)
        except Exception:
            out, err = "", ""
        return None, out or "", err or ""
    except BaseException:
        # Ctrl-C or any other error while waiting: the child (agy, spending) must not outlive us. It runs in its
        # own session/group, so it does not get our SIGINT. Kill the tree, then let the exception go on; run()
        # settles the call in its `finally`.
        _kill_tree(proc)
        raise


def run(argv: list[str], caller: str, home: Path, timeout_s: float | None = None, extra: dict | None = None) -> int:
    """Log, run agy, settle. Returns agy's exit code, or RUN_REFUSED (75: headless depth at its limit, or the log
    could not be locked or written) / RUN_TIMEOUT (124: the child ran past `timeout_s`, default run_timeout_s(); its
    process tree was killed and the call is settled from agy's own database, with its `timeout_kind`). Money never
    refuses a start. `extra` is the outcome telemetry (see telemetry()), written to both log lines."""
    now = lambda: datetime.now(timezone.utc)  # noqa: E731
    try:
        env = bump_headless_depth(os.environ)  # before the pending line: a refused start writes nothing
    except HeadlessDepthExceeded as exc:
        print(str(exc), file=sys.stderr)
        return RUN_REFUSED
    try:
        rid = reserve(home, caller, now(), model=model_from_argv(argv), extra=extra)
    except TimeoutError as exc:
        print(str(exc), file=sys.stderr)
        return RUN_REFUSED
    except Exception as exc:  # a file error on the log: refuse with the refusal code, never exit 1
        print(f"caddis_spend: could not write the spend log: {exc!r}", file=sys.stderr)
        return RUN_REFUSED
    advise(home, now())  # already at the level before the launch: say so, then start anyway
    out = ""
    counts: tuple[int, int] | None = None
    cached = 0
    timed_out: tuple[str, int] | None = None
    started, began = time.monotonic(), now()
    try:
        limit = run_timeout_s() if timeout_s is None else timeout_s
        returncode, out, err = _run_child(argv, env, limit)
        if returncode is None:  # timed out: whatever it printed is passed on, but no token count is trusted
            timed_out = timeout_kind(out, err)  # before the writes: a broken pipe must not lose it from the log
            sys.stdout.write(out)
            sys.stderr.write(err)
            print(f"caddis_spend: {argv[0]} timed out after {limit:g}s; its process tree was killed "
                  f"(its cost is read from agy's own database). Set CADDIS_SPEND_RUN_TIMEOUT_S or --timeout-s to "
                  f"change the limit.",
                  file=sys.stderr)
            print(f"caddis_spend: timeout_kind={timed_out[0]} output_bytes={timed_out[1]}", file=sys.stderr)
            return RUN_TIMEOUT
        # Tokens only from JSON mode: in text mode the model's own lines could pose as a usage document.
        if json_mode(argv):
            counts, cached = tokens_from_output(out), cached_from_output(out)
        sys.stdout.write(out)
        sys.stderr.write(err)
        return returncode
    except FileNotFoundError:
        counts = (0, 0)  # nothing ran, nothing was spent
        print(f"caddis_spend: command not found: {argv[0]}", file=sys.stderr)
        return 127
    finally:
        try:
            if counts is None:  # killed, or no usage in the output: agy's own counter
                counts, cached = killed_run_tokens(home, os.getcwd(), began)
            settle(home, rid, counts, now(), duration_s=time.monotonic() - started, timeout=timed_out, cached=cached)
        except Exception as exc:  # the pending line stays unsettled; never lose agy's own result
            print(f"caddis_spend: could not settle {rid}: {exc}", file=sys.stderr)
        advise(home, now())


def advise(home: Path, now: datetime) -> None:
    """Print the ADVISORY line to stderr when the committed EUR of the last 24 h is at or above the advise level.
    Advice only: it never changes an exit code, and a log it cannot read prints nothing."""
    try:
        committed, level = total_last_24h(home, now)[0], advise_eur()
    except Exception:
        return
    if committed >= level:
        print(advisory_line(committed, level), file=sys.stderr)


def agy_cli_24h(home: Path, now: datetime, env: Mapping[str, str] | None = None) -> dict | None:
    """All agy CLI sessions of the last 24 h, from the conversation databases (read-only, priced per model). Wrapper
    runs are in there too, timed-out ones included.
    None when there is nothing to show or it cannot be read. Only databases written in the last 48 h are opened."""
    try:
        buckets = _collect_orca_buckets(home, now, env, sources=frozenset({"agy-cli"}),
                                        mtime_since=(now - timedelta(hours=48)).timestamp())[0]
    except Exception:
        return None
    bucket = buckets.get("agy-cli")
    if bucket is None:
        return None
    if not bucket.valid:
        return {"valid": False}
    return {"valid": True, "eur": bucket.eur.eur_24h, "tokens": bucket.tokens_24h,
            "unpriced": bucket.eur.unpriced_24h, "cached_unpriced": bucket.eur.cached_unpriced_24h}


def total_last_24h(home: Path, now: datetime) -> tuple[float, float, dict | None]:
    """(total EUR, logged wrapper EUR, agy_cli_24h()). Each wrapper run is a CLI session too, so the two are never
    added: the total is the higher one (the log wins when conversations were deleted or cannot be read)."""
    committed, cli = committed_last_24h(home, now), agy_cli_24h(home, now)
    return max(committed, cli["eur"] if cli and cli["valid"] else 0.0), committed, cli


def status_line(home: Path, now: datetime, with_cli: bool = True) -> str:
    """The status text: the total of the last 24 h. With `with_cli` the total covers all agy CLI sessions, and a
    second line shows the part that caddis logged."""
    level = advise_eur()
    if with_cli:
        total, committed, cli = total_last_24h(home, now)
    else:
        total, cli = committed_last_24h(home, now), None
    line = f"agy: EUR {total:.2f} in the last 24 h on this machine (no cap)"
    line += f" - ADVISORY (>= EUR {level:g})" if total >= level else ""
    if cli is None:
        return line
    if not cli["valid"]:
        return line + "\nagy CLI sessions: unknown (a conversation database could not be read; run status --orca)"
    notes = _eur_notes(cli["unpriced"], cli["cached_unpriced"])
    return (line + f"\nof this, logged caddis runs: EUR {committed:.2f}; all agy CLI sessions: {cli['tokens']:,} tokens"
            + (f" [{notes}]" if notes else ""))


def spend_json(home: Path, now: datetime | None = None) -> dict:
    """The spend status as one JSON-ready dict. It holds no key, no prompt and no caller name.
    There is no cap: `configured` is always False and `cap_eur` and `reserve_eur` are always None (the keys stay for
    the hub schema, scripts/schemas/hub-spend.schema.json). `advise_eur` is the advise level and `advisory` is True at
    or above it."""
    now = now or datetime.now(timezone.utc)
    committed, level = total_last_24h(home, now)[0], advise_eur()
    return {"schema": 1, "configured": False, "cap_eur": None,
            "committed_eur": round(committed, 6), "reserve_eur": None,
            "window_h": 24, "advise_eur": level, "advisory": committed >= level}


# -- Read-only Orca & agy CLI SQLite meter (`status --orca`) --------------------------------------------------------

class _MeterParseError(ValueError):
    """A conversation SQLite file does not match the known agy schema or protobuf layout."""


class _MeterLockError(RuntimeError):
    """A conversation SQLite file remained locked even after falling back to a temporary copy."""


MAX_SQLITE_INT = (1 << 63) - 1
_SQLITE_MAGIC = b"SQLite format 3\x00"


def _load_caddis_config(home: Path) -> dict:
    import tomllib

    try:
        data = tomllib.loads((home / ".caddis" / "config.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError, tomllib.TOMLDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def orca_agy_sessions_dir(home: Path, env: Mapping[str, str] | None = None) -> Path:
    """Base folder holding `<session>/conversations/*.db` for Orca agy bots."""
    env = os.environ if env is None else env
    override = str(env.get(ORCA_SESSIONS_VAR, "")).strip()
    if override:
        return Path(override)
    cfg = _load_caddis_config(home).get("orca")
    if isinstance(cfg, dict) and isinstance(cfg.get("agy_sessions_dir"), str) and cfg["agy_sessions_dir"].strip():
        return Path(cfg["agy_sessions_dir"].strip()).expanduser()
    appdata = str(env.get("APPDATA", "")).strip()
    if appdata:
        base = Path(appdata)
    elif sys.platform == "darwin":
        base = home / "Library" / "Application Support"
    else:
        xdg = str(env.get("XDG_CONFIG_HOME", "")).strip()
        base = Path(xdg) if xdg else home / ".config"
    return base / "orca" / "agy-sessions"


def agy_cli_conversations_dir(home: Path, env: Mapping[str, str] | None = None) -> Path:
    """Base folder holding `*.db` for standalone agy CLI conversations."""
    env = os.environ if env is None else env
    override = str(env.get(AGY_CLI_CONVERSATIONS_VAR, "")).strip()
    if override:
        return Path(override)
    cfg = _load_caddis_config(home).get("agy")
    if isinstance(cfg, dict) and isinstance(cfg.get("cli_conversations_dir"), str) and cfg["cli_conversations_dir"].strip():
        return Path(cfg["cli_conversations_dir"].strip()).expanduser()
    return home / ".gemini" / "antigravity-cli" / "conversations"


def agy_app_conversations_dirs(home: Path, env: Mapping[str, str] | None = None) -> list[Path]:
    """Folders holding `*.db` for the agy desktop/IDE apps (`CADDIS_AGY_APP_CONVERSATIONS_DIRS`, os.pathsep-separated)."""
    env = os.environ if env is None else env
    override = str(env.get(AGY_APP_CONVERSATIONS_VAR, "")).strip()
    if override:
        dirs = [Path(p.strip()) for p in override.split(os.pathsep) if p.strip()]
        if dirs:
            return dirs
    cfg = _load_caddis_config(home).get("agy")
    if isinstance(cfg, dict) and isinstance(cfg.get("app_conversations_dirs"), list):
        dirs = [Path(p.strip()).expanduser() for p in cfg["app_conversations_dirs"] if isinstance(p, str) and p.strip()]
        if dirs:
            return dirs
    return [
        home / ".gemini" / "antigravity" / "conversations",
        home / ".gemini" / "antigravity-ide" / "conversations",
    ]


def weekly_pool_tokens(home: Path | None = None, env: Mapping[str, str] | None = None) -> int | None:
    """Configured weekly token pool from CADDIS_AGY_WEEKLY_POOL_TOKENS or config.toml, else None."""
    env = os.environ if env is None else env
    raw = str(env.get(WEEKLY_POOL_VAR, "")).strip()
    if raw:
        try:
            val = int(raw.replace(",", ""))
        except ValueError:
            return None
        return val if val > 0 else None
    if home is not None:
        cfg = _load_caddis_config(home).get("agy")
        if isinstance(cfg, dict):
            val = cfg.get("weekly_pool_tokens")
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                return val
    return None


def _iter_pb(buf: bytes | bytearray | memoryview) -> Iterator[tuple[int, int, int | memoryview]]:
    """Iterate (field_number, wire_type, value) over a protobuf message without copying slices."""
    mv = memoryview(buf)
    i, n = 0, len(mv)
    while i < n:
        shift = tag = 0
        while True:
            if i >= n:
                raise _MeterParseError("truncated protobuf tag")
            b = mv[i]
            i += 1
            tag |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
            if shift >= 70:
                raise _MeterParseError("overlong protobuf tag varint")
        field_num, wire_type = tag >> 3, tag & 0x7
        if field_num == 0:
            raise _MeterParseError("protobuf field number 0")
        if wire_type == 0:
            val = shift = 0
            while True:
                if i >= n:
                    raise _MeterParseError("truncated protobuf varint")
                b = mv[i]
                i += 1
                val |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
                if shift >= 70:
                    raise _MeterParseError("overlong protobuf varint")
            yield field_num, wire_type, val
        elif wire_type == 1:
            if i + 8 > n:
                raise _MeterParseError("truncated protobuf fixed64")
            yield field_num, wire_type, mv[i : i + 8]
            i += 8
        elif wire_type == 2:
            length = shift = 0
            while True:
                if i >= n:
                    raise _MeterParseError("truncated protobuf length")
                b = mv[i]
                i += 1
                length |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
                if shift >= 70:
                    raise _MeterParseError("overlong protobuf length")
            if i + length > n:
                raise _MeterParseError("truncated protobuf bytes")
            yield field_num, wire_type, mv[i : i + length]
            i += length
        elif wire_type == 5:
            if i + 4 > n:
                raise _MeterParseError("truncated protobuf fixed32")
            yield field_num, wire_type, mv[i : i + 4]
            i += 4
        else:
            raise _MeterParseError(f"unsupported protobuf wire type {wire_type}")


def _parse_packed_varints(buf: bytes | bytearray | memoryview) -> list[int]:
    mv = memoryview(buf)
    i, n = 0, len(mv)
    out: list[int] = []
    while i < n:
        val = shift = 0
        while True:
            if i >= n:
                raise _MeterParseError("truncated packed varint")
            b = mv[i]
            i += 1
            val |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
            if shift >= 70:
                raise _MeterParseError("overlong packed varint")
        if val > MAX_SQLITE_INT:
            raise _MeterParseError(f"packed step index {val} exceeds 2**63-1")
        out.append(val)
    return out


def _decode_token_usage(buf: bytes | bytearray | memoryview) -> tuple[int, int, int]:
    """Decode (uncached_input, cached_input, output) from TokenUsage (`f2`, `f5`, `f3`).
    An empty submessage (`b''`) is valid proto3 wire encoding for an all-zero TokenUsage (e.g. a cancelled app turn)."""
    if len(buf) == 0:
        return 0, 0, 0
    uncached = cached = output = 0
    seen_known = False
    for fn, wt, val in _iter_pb(buf):
        if fn in (1, 2, 3, 5):
            if wt != 0 or not isinstance(val, int):
                raise _MeterParseError(f"token usage field f{fn} has wire type {wt}, expected varint")
            seen_known = True
            if fn == 2:
                uncached = val
            elif fn == 5:
                cached = val
            elif fn == 3:
                output = val
    if not seen_known:
        raise _MeterParseError("token usage message has no known fields (f1/f2/f3/f5)")
    return uncached, cached, output


def _enum_to_model_code(val: int | None) -> str | None:
    """Map an agy protobuf model enum integer (`1467`) to its placeholder code (`MODEL_PLACEHOLDER_M467`)."""
    if isinstance(val, int) and not isinstance(val, bool) and val > 1000:
        return f"MODEL_PLACEHOLDER_M{val - 1000}"
    return None


def _decode_map_model_enum(entry_buf: bytes | bytearray | memoryview) -> str | None:
    """Extract `value` from a `map<string, string>` protobuf entry when `key == 'model_enum'`."""
    key: str | None = None
    val_str: str | None = None
    for fn, wt, val in _iter_pb(entry_buf):
        if fn == 1 and wt == 2 and not isinstance(val, int):
            key = bytes(val).decode("utf-8", errors="replace")
        elif fn == 2 and wt == 2 and not isinstance(val, int):
            val_str = bytes(val).decode("utf-8", errors="replace").strip()
    return val_str if key == "model_enum" and val_str else None


def _decode_blob_model_code(buf: bytes | bytearray | memoryview | None) -> str | None:
    """Extract a conversation- or step-level model code from metadata (`f20['model_enum']` or enum varint)."""
    if not buf or not isinstance(buf, (bytes, bytearray, memoryview)):
        return None
    enum_fallback: str | None = None
    for fn, wt, val in _iter_pb(buf):
        if fn == 20 and wt == 2 and not isinstance(val, int):
            code = _decode_map_model_enum(val)
            if code:
                return code
        elif wt == 2 and not isinstance(val, int) and fn in (10, 17):
            for fn2, wt2, val2 in _iter_pb(val):
                if fn2 == 1 and wt2 == 2 and not isinstance(val2, int):
                    for fn3, wt3, val3 in _iter_pb(val2):
                        if fn3 == 1 and wt3 == 0 and isinstance(val3, int) and enum_fallback is None:
                            enum_fallback = _enum_to_model_code(val3)
        elif fn == 11 and wt == 0 and isinstance(val, int) and enum_fallback is None:
            enum_fallback = _enum_to_model_code(val)
        elif fn == 9 and wt == 2 and not isinstance(val, int) and enum_fallback is None:
            for fn2, wt2, val2 in _iter_pb(val):
                if fn2 == 1 and wt2 == 0 and isinstance(val2, int):
                    enum_fallback = _enum_to_model_code(val2)
                    break
    return enum_fallback


def _decode_step_timestamp(meta_buf: bytes | bytearray | memoryview | None) -> int | None:
    if not meta_buf:
        return None
    if not isinstance(meta_buf, (bytes, bytearray, memoryview)):
        raise _MeterParseError("step metadata is not a blob")
    for fn, wt, val in _iter_pb(meta_buf):
        if fn == 1:
            if wt != 2 or isinstance(val, int):
                raise _MeterParseError("step metadata f1 (timestamp) is not a submessage")
            for fn2, wt2, val2 in _iter_pb(val):
                if fn2 == 1 and wt2 == 0 and isinstance(val2, int):
                    return val2
            return None
    return None


def _is_sqlite_lock_error(exc: BaseException) -> bool:
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int) and (code & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return True
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _is_wal_db(db_path: Path) -> bool:
    """True when `db_path` uses SQLite WAL format (header write/read version 2, or -wal/-shm sibling present)."""
    if db_path.with_name(db_path.name + "-wal").exists() or db_path.with_name(db_path.name + "-shm").exists():
        return True
    with db_path.open("rb") as fh:
        header = fh.read(20)
    return len(header) >= 20 and header[:16] == _SQLITE_MAGIC and (header[18] == 2 or header[19] == 2)


def _read_db_snapshot(
    con: sqlite3.Connection, fallback_mtime: float
) -> tuple[list[str], list[tuple[float, int, int, int, bool, str]], float | None, str | None]:
    """Read all metadata, generation and compaction rows inside one read transaction (consistent snapshot)."""
    uris: list[str] = []
    events: list[tuple[float, int, int, int, bool, str]] = []
    con.execute("BEGIN")
    try:
        gen_cols = {row[1] for row in con.execute("PRAGMA table_info(gen_metadata)")}
        step_cols = {row[1] for row in con.execute("PRAGMA table_info(steps)")}
        if not ({"idx", "data"} <= gen_cols and {"idx", "step_type", "metadata"} <= step_cols):
            raise _MeterParseError("missing required tables or columns (gen_metadata, steps)")

        traj_ts: int | None = None
        conv_code: str | None = None
        tmeta_cols = {row[1] for row in con.execute("PRAGMA table_info(trajectory_metadata_blob)")}
        if "data" in tmeta_cols:
            trow = con.execute("SELECT data FROM trajectory_metadata_blob LIMIT 1").fetchone()
            if trow and trow[0]:
                if not isinstance(trow[0], (bytes, bytearray, memoryview)):
                    raise _MeterParseError("trajectory_metadata_blob.data is not a blob")
                for fn, wt, val in _iter_pb(trow[0]):
                    if fn == 7 and wt == 2 and not isinstance(val, int):
                        uris.append(bytes(val).decode("utf-8", errors="replace"))
                    elif fn == 1 and wt == 2 and not isinstance(val, int):
                        for fn2, wt2, val2 in _iter_pb(val):
                            if fn2 == 1 and wt2 == 2 and not isinstance(val2, int):
                                uris.append(bytes(val2).decode("utf-8", errors="replace"))
                    elif fn == 2 and wt == 2 and not isinstance(val, int):
                        for fn2, wt2, val2 in _iter_pb(val):
                            if fn2 == 1 and wt2 == 0 and isinstance(val2, int):
                                traj_ts = val2
                    elif fn == 20 and wt == 2 and not isinstance(val, int) and conv_code is None:
                        conv_code = _decode_map_model_enum(val)

        if conv_code is None:
            emeta_cols = {row[1] for row in con.execute("PRAGMA table_info(executor_metadata)")}
            if "data" in emeta_cols:
                erow = con.execute("SELECT data FROM executor_metadata ORDER BY idx ASC LIMIT 1").fetchone()
                if erow and erow[0] and isinstance(erow[0], (bytes, bytearray, memoryview)):
                    try:
                        conv_code = _decode_blob_model_code(erow[0])
                    except _MeterParseError:
                        pass

        first_step_ts: float | None = None
        for (first_smeta,) in con.execute(
            "SELECT metadata FROM steps WHERE metadata IS NOT NULL ORDER BY idx ASC LIMIT 5"
        ):
            fts = _decode_step_timestamp(first_smeta)
            if fts is not None:
                first_step_ts = float(fts)
                break

        parsed_gens: list[tuple[tuple[int, ...], int, int, int, str | None]] = []
        needed_steps: set[int] = set()
        for gidx, gblob in con.execute("SELECT idx, data FROM gen_metadata"):
            if not isinstance(gblob, (bytes, bytearray, memoryview)) or len(gblob) == 0:
                raise _MeterParseError(f"gen_metadata[{gidx}] has empty or non-blob data")
            f1_buf: memoryview | None = None
            step_idxs: list[int] = []
            for fn, wt, val in _iter_pb(gblob):
                if fn == 1:
                    if wt != 2 or isinstance(val, int):
                        raise _MeterParseError(f"gen_metadata[{gidx}].f1 is not a submessage")
                    f1_buf = val
                elif fn == 2 and wt == 2 and not isinstance(val, int):
                    step_idxs = _parse_packed_varints(val)
            if f1_buf is None:
                raise _MeterParseError(f"gen_metadata[{gidx}] missing f1")
            f4_buf: memoryview | None = None
            f3_enum: int | None = None
            gen_code_str: str | None = None
            for fn, wt, val in _iter_pb(f1_buf):
                if fn == 3 and wt == 0 and isinstance(val, int):
                    f3_enum = val
                elif fn == 4:
                    if wt != 2 or isinstance(val, int):
                        raise _MeterParseError(f"gen_metadata[{gidx}].f1.f4 is not a submessage")
                    f4_buf = val
                elif fn == 20 and wt == 2 and not isinstance(val, int) and gen_code_str is None:
                    gen_code_str = _decode_map_model_enum(val)
            if f4_buf is None:
                raise _MeterParseError(f"gen_metadata[{gidx}] missing f1.f4")
            u, c, o = _decode_token_usage(f4_buf)
            f4_enum: int | None = None
            if gen_code_str is None and f3_enum is None:
                for fn2, wt2, val2 in _iter_pb(f4_buf):
                    if fn2 == 1 and wt2 == 0 and isinstance(val2, int):
                        f4_enum = val2
                        break
            gen_code = gen_code_str or _enum_to_model_code(f3_enum) or _enum_to_model_code(f4_enum)
            if step_idxs:
                candidates = tuple(step_idxs)
            elif isinstance(gidx, int) and not isinstance(gidx, bool) and -(1 << 63) <= gidx <= MAX_SQLITE_INT:
                candidates = (gidx,)
            else:
                candidates = ()
            needed_steps.update(candidates)
            parsed_gens.append((candidates, u, c, o, gen_code))

        step_ts: dict[int, int] = {}
        step_codes: dict[int, str] = {}
        if needed_steps:
            ordered = sorted(needed_steps)
            for start in range(0, len(ordered), 500):
                chunk = ordered[start : start + 500]
                placeholders = ",".join("?" * len(chunk))
                for sidx, smeta in con.execute(
                    f"SELECT idx, metadata FROM steps WHERE idx IN ({placeholders})", chunk
                ):
                    ts = _decode_step_timestamp(smeta)
                    if ts is not None:
                        step_ts[sidx] = ts
                    scode = _decode_blob_model_code(smeta)
                    if scode is not None:
                        step_codes[sidx] = scode

        if first_step_ts is None:
            if step_ts:
                first_step_ts = float(min(step_ts.values()))
            elif traj_ts is not None:
                first_step_ts = float(traj_ts)

        fallback_ts: float = (
            float(traj_ts)
            if traj_ts is not None
            else (float(max(step_ts.values())) if step_ts else fallback_mtime)
        )

        step_resolved_codes: list[str] = []
        for candidates, _u, _c, _o, gen_code in parsed_gens:
            rc = gen_code or next((step_codes[s] for s in candidates if s in step_codes), None)
            if rc:
                step_resolved_codes.append(rc)
        effective_conv_code = (
            conv_code
            or (Counter(step_resolved_codes).most_common(1)[0][0] if step_resolved_codes else None)
            or "unknown"
        )
        vote_code: str | None = (
            step_resolved_codes[0] if step_resolved_codes else (conv_code if conv_code else None)
        )

        for candidates, u, c, o, gen_code in parsed_gens:
            ts = next((float(step_ts[s]) for s in candidates if s in step_ts), fallback_ts)
            code = gen_code or next((step_codes[s] for s in candidates if s in step_codes), None) or effective_conv_code
            events.append((ts, u, c, o, False, code))

        for (cmeta,) in con.execute("SELECT metadata FROM steps WHERE step_type = ?", (COMPACTION_STEP_TYPE,)):
            cts = _decode_step_timestamp(cmeta)
            u = c = o = 0
            comp_enum: int | None = None
            if cmeta:
                for fn, wt, val in _iter_pb(cmeta):
                    if fn == 9:
                        if wt != 2 or isinstance(val, int):
                            raise _MeterParseError("compaction step metadata f9 is not a submessage")
                        u, c, o = _decode_token_usage(val)
                        for fn2, wt2, val2 in _iter_pb(val):
                            if fn2 == 1 and wt2 == 0 and isinstance(val2, int):
                                comp_enum = val2
                                break
                    elif fn == 11 and wt == 0 and isinstance(val, int) and comp_enum is None:
                        comp_enum = val
            comp_code = _decode_blob_model_code(cmeta) or _enum_to_model_code(comp_enum) or effective_conv_code
            events.append((float(cts) if cts is not None else fallback_ts, u, c, o, True, comp_code))

        return uris, events, first_step_ts, vote_code
    finally:
        if con.in_transaction:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass


def _scan_via_temp_copy(
    db_path: Path, fallback_mtime: float
) -> tuple[list[str], list[tuple[float, int, int, int, bool, str]], float | None, str | None]:
    """Copy `db_path` (plus -wal and -shm when present) to a temp dir and read with `immutable=1`."""
    with tempfile.TemporaryDirectory(prefix="caddis-meter-") as tmp_dir:
        tmp_db = Path(tmp_dir) / db_path.name
        tmp_wal = Path(tmp_dir) / (db_path.name + "-wal")
        try:
            shutil.copyfile(db_path, tmp_db)
            src_wal = db_path.with_name(db_path.name + "-wal")
            if src_wal.is_file():
                shutil.copyfile(src_wal, tmp_wal)
        except PermissionError as exc:
            if getattr(exc, "winerror", None) in (32, 33):
                raise _MeterLockError(str(exc)) from exc
            raise
        src_shm = db_path.with_name(db_path.name + "-shm")
        if src_shm.is_file():
            tmp_shm = Path(tmp_dir) / src_shm.name
            try:
                shutil.copyfile(src_shm, tmp_shm)
            except OSError:
                if tmp_shm.exists():
                    tmp_shm.unlink()

        copy_con: sqlite3.Connection | None = None
        try:
            if tmp_wal.is_file() and tmp_wal.stat().st_size > 0:
                ck = sqlite3.connect(tmp_db, timeout=1.0)
                try:
                    ck.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                finally:
                    ck.close()
            copy_uri = tmp_db.resolve().as_uri() + "?immutable=1"
            copy_con = sqlite3.connect(copy_uri, uri=True, timeout=1.0, isolation_level=None)
            return _read_db_snapshot(copy_con, fallback_mtime)
        except sqlite3.OperationalError as copy_exc:
            if _is_sqlite_lock_error(copy_exc):
                raise _MeterLockError(str(copy_exc)) from copy_exc
            raise _MeterParseError(f"invalid SQLite database: {copy_exc}") from copy_exc
        except sqlite3.DatabaseError as copy_exc:
            raise _MeterParseError(f"invalid SQLite database: {copy_exc}") from copy_exc
        finally:
            if copy_con is not None:
                copy_con.close()


@dataclass
class _DbRecord:
    db_name: str
    db_key: str = ""
    source_kind: str = ""
    uris: list[str] = field(default_factory=list)
    events: list[tuple[float, int, int, int, bool, str]] = field(default_factory=list)
    first_step_ts: float | None = None
    vote_code: str | None = None
    error: str | None = None
    lock_error: bool = False


@dataclass
class _ModelBucket:
    tokens_24h: int = 0
    tokens_7d: int = 0
    convs_24h: set[str] = field(default_factory=set)
    convs_7d: set[str] = field(default_factory=set)
    sources_7d: set[str] = field(default_factory=set)


@dataclass
class _Eur:
    """EUR of a window, priced per model. Cached tokens without a cached price and tokens without any price are
    counted, never priced: `cached_unpriced` and `unpriced` (uncached input + output)."""
    eur_24h: float = 0.0
    eur_7d: float = 0.0
    unpriced_24h: int = 0
    unpriced_7d: int = 0
    cached_unpriced_24h: int = 0
    cached_unpriced_7d: int = 0

    def add(self, eur: float, unpriced: int, cached_unpriced: int, in_24h: bool) -> None:
        self.eur_7d += eur
        self.unpriced_7d += unpriced
        self.cached_unpriced_7d += cached_unpriced
        if in_24h:
            self.eur_24h += eur
            self.unpriced_24h += unpriced
            self.cached_unpriced_24h += cached_unpriced

    def as_keys(self) -> dict:
        return {
            "eur_24h": round(self.eur_24h, 6), "eur_7d": round(self.eur_7d, 6),
            "tokens_unpriced_24h": self.unpriced_24h, "tokens_unpriced_7d": self.unpriced_7d,
            "cached_tokens_unpriced_24h": self.cached_unpriced_24h,
            "cached_tokens_unpriced_7d": self.cached_unpriced_7d,
        }


@dataclass
class _Session:
    conv_id: str
    tokens_24h: int = 0
    tokens_7d: int = 0
    uncached_7d: int = 0
    cached_7d: int = 0
    max_prompt_7d: int = 0
    eur: _Eur = field(default_factory=_Eur)


@dataclass
class _BotBucket:
    databases: int = 0
    eur: _Eur = field(default_factory=_Eur)
    valid: bool = True
    had_lock_error: bool = False
    had_parse_error: bool = False
    uncached_24h: int = 0
    cached_24h: int = 0
    output_24h: int = 0
    compactions_24h: int = 0
    uncached_7d: int = 0
    cached_7d: int = 0
    output_7d: int = 0
    compactions_7d: int = 0

    @property
    def tokens_24h(self) -> int:
        return self.uncached_24h + self.cached_24h + self.output_24h

    @property
    def tokens_7d(self) -> int:
        return self.uncached_7d + self.cached_7d + self.output_7d


def _is_hex32(name: str) -> bool:
    return len(name) == 32 and all(ch in "0123456789abcdef" for ch in name)


def _bot_name_for_orca_session(session_dir_name: str, uris: list[str]) -> str:
    for uri in uris:
        norm = uri.replace("\\", "/")
        if "/.orca/bots/" in norm:
            bot = norm.split("/.orca/bots/", 1)[1].split("/")[0].strip()
            if bot:
                return bot
    if not _is_hex32(session_dir_name):
        return session_dir_name
    for uri in uris:
        if "/acp-tool-free/" in uri.replace("\\", "/"):
            return "orca-acp-tool-free"
    if uris:
        return "orca-workers"
    return session_dir_name[:12]


def _scan_db_file(db_path: Path, source_kind: str = "") -> _DbRecord:
    rec = _DbRecord(db_name=db_path.name, db_key=str(db_path), source_kind=source_kind)
    try:
        fallback_mtime = db_path.stat().st_mtime
        if _is_wal_db(db_path):
            # SQLite mode=ro on a WAL database creates -shm/-wal siblings in the source directory;
            # read from a temp copy with immutable=1 instead so the source folder is never touched.
            rec.uris, rec.events, rec.first_step_ts, rec.vote_code = _scan_via_temp_copy(db_path, fallback_mtime)
            return rec

        uri = db_path.resolve().as_uri() + "?mode=ro"
        con: sqlite3.Connection | None = None
        try:
            con = sqlite3.connect(uri, uri=True, timeout=1.0, isolation_level=None)
            rec.uris, rec.events, rec.first_step_ts, rec.vote_code = _read_db_snapshot(con, fallback_mtime)
            return rec
        except sqlite3.OperationalError as exc:
            if not _is_sqlite_lock_error(exc):
                raise _MeterParseError(f"cannot open SQLite database: {exc}") from exc
        except sqlite3.DatabaseError as exc:
            raise _MeterParseError(f"invalid SQLite database: {exc}") from exc
        finally:
            if con is not None:
                con.close()

        # Any SQLITE_BUSY / lock error on connect or mid-query falls back to the temp-copy path once.
        rec.uris, rec.events, rec.first_step_ts, rec.vote_code = _scan_via_temp_copy(db_path, fallback_mtime)
    except _MeterLockError as exc:
        rec.error = f"METER_PARSE_WARN {db_path.name}: database locked: {exc}"
        rec.lock_error = True
    except _MeterParseError as exc:
        rec.error = f"METER_PARSE_WARN {db_path.name}: {exc}"
    except sqlite3.Error as exc:
        if _is_sqlite_lock_error(exc):
            rec.error = f"METER_PARSE_WARN {db_path.name}: database locked: {exc}"
            rec.lock_error = True
        else:
            rec.error = f"METER_PARSE_WARN {db_path.name}: sqlite error: {exc}"
    except OSError as exc:
        if getattr(exc, "winerror", None) in (32, 33):
            rec.error = f"METER_PARSE_WARN {db_path.name}: database locked: {exc}"
            rec.lock_error = True
        else:
            rec.error = f"METER_PARSE_WARN {db_path.name}: os error: {exc}"
    except Exception as exc:
        rec.error = f"METER_PARSE_WARN {db_path.name}: unexpected error ({type(exc).__name__}): {exc}"
    return rec


def _list_db_files(directory: Path, warnings: list[str]) -> tuple[list[Path], bool]:
    """List `*.db` files in `directory` via `iterdir()` so PermissionError is reported, never swallowed by `glob`."""
    try:
        entries = sorted(directory.iterdir())
    except OSError as exc:
        warnings.append(f"METER_PARSE_WARN {directory}: {exc}")
        return [], True
    dbs: list[Path] = []
    had_err = False
    for entry in entries:
        if entry.suffix != ".db":
            continue
        try:
            if entry.is_file():
                dbs.append(entry)
        except OSError as exc:
            warnings.append(f"METER_PARSE_WARN {entry}: {exc}")
            had_err = True
    return dbs, had_err


def _resolve_model_codes(home: Path, now: datetime, conv_records: list[_DbRecord]) -> dict[str, str]:
    """Map `MODEL_PLACEHOLDER_M*` codes to model names by 30-day voting from `~/.caddis/spend/agy.jsonl`."""
    since_30d = now - timedelta(days=30)
    until_ts = now + timedelta(seconds=60)
    runs: list[tuple[float, float, float, str]] = []
    for r in _read(home):
        if r.get("kind") != "settled":
            continue
        when = _when(r)
        model = r.get("model")
        if when is None or when < since_30d or when > until_ts:
            continue
        if not isinstance(model, str) or not model.strip():
            continue
        raw_dur = r.get("duration_s", 0.0)
        if isinstance(raw_dur, bool) or not isinstance(raw_dur, (int, float)) or not math.isfinite(raw_dur) or raw_dur < 0:
            continue
        end_ts = when.timestamp()
        start_ts = end_ts - float(raw_dur)
        runs.append((start_ts - 60.0, end_ts + 60.0, start_ts, model.strip()))

    candidates = [rec for rec in conv_records if rec.error is None and rec.first_step_ts is not None and rec.vote_code]
    if not runs or not candidates:
        return {}

    votes: dict[str, Counter[str]] = {}
    for win_lo, win_hi, start_ts, model in runs:
        matches = [
            (abs(rec.first_step_ts - start_ts), rec.db_name, rec.vote_code)
            for rec in candidates
            if rec.first_step_ts is not None and rec.vote_code is not None and win_lo <= rec.first_step_ts <= win_hi
        ]
        if not matches:
            continue
        matches.sort(key=lambda item: (item[0], item[1]))
        code = matches[0][2]
        votes.setdefault(code, Counter())[model] += 1

    raw_winners: dict[str, str] = {}
    for code, ctr in sorted(votes.items()):
        raw_winners[code] = max(ctr.items(), key=lambda kv: (kv[1], kv[0]))[0]

    codes_by_family: dict[str, set[str]] = {}
    for code, winner in raw_winners.items():
        fam = model_family(winner)
        if fam:
            codes_by_family.setdefault(fam, set()).add(code)

    resolved: dict[str, str] = {}
    for code, winner in sorted(raw_winners.items()):
        fam = model_family(winner)
        efforts_on_code = {m for m in votes[code] if model_family(m) == fam} if fam else set()
        if fam and len(codes_by_family.get(fam, ())) == 1 and len(efforts_on_code) >= 2:
            resolved[code] = fam
        else:
            resolved[code] = winner
    return resolved


def _event_eur(prices: tuple[float, float] | None, cached_price: float | None,
               u: int, c: int, o: int) -> tuple[float, int, int]:
    """(EUR, unpriced uncached+output tokens, unpriced cached tokens) of one model call."""
    eur = 0.0
    unpriced = 0
    cached_unpriced = 0
    if prices is None:
        unpriced = u + o
    else:
        eur += (u * prices[0] + o * prices[1]) / 1e6
    if cached_price is None:
        cached_unpriced = c
    else:
        eur += c * cached_price / 1e6
    return eur, unpriced, cached_unpriced


def _recent_enough(db: Path, since_ts: float | None) -> bool:
    """False when neither the database nor its WAL file was written since `since_ts` (None keeps every file)."""
    if since_ts is None:
        return True
    newest = 0.0
    for path in (db, db.with_name(db.name + "-wal")):
        try:
            newest = max(newest, path.stat().st_mtime)
        except FileNotFoundError:
            continue
        except OSError:
            return True
    return newest >= since_ts


def _collect_orca_buckets(
    home: Path,
    now: datetime,
    env: Mapping[str, str] | None = None,
    sources: frozenset[str] = frozenset({"orca", "agy-cli", "agy-app"}),
    mtime_since: float | None = None,
) -> tuple[dict[str, _BotBucket], list[str], list[dict], dict[str, str], dict[str, dict], dict[str, tuple[int, int]],
           list[_Session]]:
    """Scan the conversation databases of `sources`. `mtime_since` (a timestamp) skips databases not written since;
    callers that only need the last 24 h or 7 d pass it to avoid reading hundreds of old files."""
    now_ts = now.timestamp()
    since_24h = (now - timedelta(hours=24)).timestamp()
    since_7d = (now - timedelta(days=7)).timestamp()
    buckets: dict[str, _BotBucket] = {}
    warnings: list[str] = []
    listing_failed = False
    all_records: list[_DbRecord] = []
    cli_records: list[_DbRecord] = []
    rec_bot: list[tuple[str, _DbRecord]] = []

    def apply_record(bot: str, rec: _DbRecord) -> None:
        all_records.append(rec)
        rec_bot.append((bot, rec))
        bucket = buckets.setdefault(bot, _BotBucket())
        bucket.databases += 1
        if rec.error is not None:
            bucket.valid = False
            if rec.lock_error:
                bucket.had_lock_error = True
            else:
                bucket.had_parse_error = True
            warnings.append(rec.error)
            return
        for ts, u, c, o, is_comp, _code in rec.events:
            if since_7d <= ts <= now_ts:
                bucket.uncached_7d += u
                bucket.cached_7d += c
                bucket.output_7d += o
                if is_comp:
                    bucket.compactions_7d += 1
            if since_24h <= ts <= now_ts:
                bucket.uncached_24h += u
                bucket.cached_24h += c
                bucket.output_24h += o
                if is_comp:
                    bucket.compactions_24h += 1

    orca_root = orca_agy_sessions_dir(home, env)
    orca_exists = False
    orca_db_count = 0
    try:
        orca_exists = "orca" in sources and orca_root.is_dir()
    except OSError as exc:
        warnings.append(f"METER_PARSE_WARN {orca_root}: {exc}")
        listing_failed = True

    if orca_exists:
        try:
            orca_entries = sorted(orca_root.iterdir())
        except OSError as exc:
            warnings.append(f"METER_PARSE_WARN {orca_root}: {exc}")
            listing_failed = True
            orca_entries = []
        for session_dir in orca_entries:
            try:
                if not session_dir.is_dir():
                    continue
                conv_dir = session_dir / "conversations"
                if not conv_dir.is_dir():
                    continue
            except OSError as exc:
                warnings.append(f"METER_PARSE_WARN {session_dir}: {exc}")
                listing_failed = True
                continue
            dbs, had_err = _list_db_files(conv_dir, warnings)
            dbs = [db for db in dbs if _recent_enough(db, mtime_since)]
            if had_err:
                listing_failed = True
            if not dbs:
                continue
            orca_db_count += len(dbs)
            records = [_scan_db_file(db, source_kind="orca") for db in dbs]
            session_uris = [u for r in records if r.error is None for u in r.uris]
            bot = _bot_name_for_orca_session(session_dir.name, session_uris)
            for rec in records:
                apply_record(bot, rec)

    cli_root = agy_cli_conversations_dir(home, env)
    cli_exists = False
    cli_db_count = 0
    try:
        cli_exists = "agy-cli" in sources and cli_root.is_dir()
    except OSError as exc:
        warnings.append(f"METER_PARSE_WARN {cli_root}: {exc}")
        listing_failed = True

    if cli_exists:
        cli_dbs, had_err = _list_db_files(cli_root, warnings)
        cli_dbs = [db for db in cli_dbs if _recent_enough(db, mtime_since)]
        if had_err:
            listing_failed = True
        cli_db_count = len(cli_dbs)
        for db in cli_dbs:
            rec = _scan_db_file(db, source_kind="agy-cli")
            cli_records.append(rec)
            apply_record("agy-cli", rec)

    app_roots = agy_app_conversations_dirs(home, env) if "agy-app" in sources else []
    app_scanned_entries: list[dict] = []
    app_total_db_count = 0
    for app_root in app_roots:
        app_exists = False
        try:
            app_exists = app_root.is_dir()
        except OSError as exc:
            warnings.append(f"METER_PARSE_WARN {app_root}: {exc}")
            listing_failed = True
        root_db_count = 0
        root_valid = True
        root_t24 = 0
        root_t7d = 0
        if app_exists:
            app_dbs, had_err = _list_db_files(app_root, warnings)
            app_dbs = [db for db in app_dbs if _recent_enough(db, mtime_since)]
            if had_err:
                listing_failed = True
                root_valid = False
            root_db_count = len(app_dbs)
            app_total_db_count += root_db_count
            for db in app_dbs:
                rec = _scan_db_file(db, source_kind="agy-app")
                apply_record("agy-app", rec)
                if rec.error is not None:
                    root_valid = False
                else:
                    for ts, u, c, o, _ic, _cd in rec.events:
                        if since_7d <= ts <= now_ts:
                            root_t7d += u + c + o
                        if since_24h <= ts <= now_ts:
                            root_t24 += u + c + o
        app_scanned_entries.append({
            "kind": "agy-app",
            "path": str(app_root),
            "exists": app_exists,
            "databases": root_db_count,
            "tokens_24h": root_t24 if root_valid else None,
            "tokens_7d": root_t7d if root_valid else None,
        })

    scanned_roots = [
        {"kind": "orca", "path": str(orca_root), "exists": orca_exists, "databases": orca_db_count},
        {"kind": "agy-cli", "path": str(cli_root), "exists": cli_exists, "databases": cli_db_count},
        *app_scanned_entries,
    ]
    if orca_db_count + cli_db_count + app_total_db_count == 0 and not listing_failed:
        orca_state = "exists, no databases" if orca_exists else "missing"
        cli_state = "exists, no databases" if cli_exists else "missing"
        warnings.append(
            f"METER_PARSE_WARN no conversation databases found in scanned roots: "
            f"orca={orca_root} ({orca_state}), agy-cli={cli_root} ({cli_state})"
        )

    vote_pool = cli_records if any(r.error is None for r in cli_records) else all_records
    model_codes = _resolve_model_codes(home, now, vote_pool)

    model_buckets: dict[str, _ModelBucket] = {}
    cli_model_totals: dict[str, list[int]] = {}
    for rec in all_records:
        if rec.error is not None:
            continue
        for ts, u, c, o, _is_comp, raw_code in rec.events:
            in_7d = since_7d <= ts <= now_ts
            in_24h = since_24h <= ts <= now_ts
            if not in_7d:
                continue
            disp = model_codes.get(raw_code, raw_code)
            tot = u + c + o
            mb = model_buckets.setdefault(disp, _ModelBucket())
            mb.tokens_7d += tot
            mb.convs_7d.add(rec.db_key)
            if rec.source_kind:
                mb.sources_7d.add(rec.source_kind)
            if in_24h:
                mb.tokens_24h += tot
                mb.convs_24h.add(rec.db_key)
            if rec.source_kind == "agy-cli":
                pair = cli_model_totals.setdefault(disp, [0, 0])
                pair[1] += tot
                if in_24h:
                    pair[0] += tot

    by_model_out: dict[str, dict] = {}
    for disp in sorted(model_buckets):
        mb = model_buckets[disp]
        if mb.tokens_7d == 0:
            continue
        by_model_out[disp] = {
            "tokens_24h": mb.tokens_24h,
            "tokens_7d": mb.tokens_7d,
            "conversations_24h": len(mb.convs_24h),
            "conversations_7d": len(mb.convs_7d),
            "source": "+".join(sorted(mb.sources_7d)) if mb.sources_7d else "agy-cli",
        }
    cli_by_model_out = {disp: (vals[0], vals[1]) for disp, vals in sorted(cli_model_totals.items()) if vals[1] > 0}

    # EUR per model call: uncached input and output at the model's prices, cached input at its cached price only.
    price_cache: dict[str, tuple[tuple[float, float] | None, float | None]] = {}
    sessions: list[_Session] = []
    for bot, rec in rec_bot:
        if rec.error is not None:
            continue
        session = _Session(conv_id=Path(rec.db_name).stem) if rec.source_kind == "agy-cli" else None
        for ts, u, c, o, _is_comp, raw_code in rec.events:
            if not since_7d <= ts <= now_ts:
                continue
            disp = model_codes.get(raw_code, raw_code)
            if disp not in price_cache:
                price_cache[disp] = (load_prices(home, disp), load_cached_price(home, disp))
            in_24h = ts >= since_24h
            eur, unpriced, cached_unpriced = _event_eur(*price_cache[disp], u, c, o)
            buckets[bot].eur.add(eur, unpriced, cached_unpriced, in_24h)
            if session is not None:
                session.tokens_7d += u + c + o
                session.uncached_7d += u
                session.cached_7d += c
                session.max_prompt_7d = max(session.max_prompt_7d, u + c)
                session.eur.add(eur, unpriced, cached_unpriced, in_24h)
                if in_24h:
                    session.tokens_24h += u + c + o
        if session is not None and session.tokens_7d > 0:
            sessions.append(session)

    return buckets, warnings, scanned_roots, model_codes, by_model_out, cli_by_model_out, sessions


def _build_orca_report(
    home: Path,
    now: datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[dict, set[str], dict[str, tuple[int, int]]]:
    now = now or datetime.now(timezone.utc)
    buckets, warnings, scanned_roots, model_codes, by_model_out, cli_by_model, _sessions = _collect_orca_buckets(
        home, now, env)
    all_valid = len(warnings) == 0
    known_24h = sum(b.tokens_24h for b in buckets.values() if b.valid)
    known_7d = sum(b.tokens_7d for b in buckets.values() if b.valid)
    comp_24h = sum(b.compactions_24h for b in buckets.values() if b.valid)
    comp_7d = sum(b.compactions_7d for b in buckets.values() if b.valid)

    pool = weekly_pool_tokens(home, env)
    pool_warning = bool(pool is not None and known_7d * 5 >= pool * 4)
    pool_pct = round(known_7d / pool * 100.0, 2) if (pool is not None and all_valid) else None

    bots_out: dict[str, dict] = {}
    locked_only_bots: set[str] = set()
    for name in sorted(buckets):
        b = buckets[name]
        if b.valid:
            bots_out[name] = {
                "valid": True,
                "databases": b.databases,
                "tokens_24h": b.tokens_24h,
                "tokens_7d": b.tokens_7d,
                "uncached_input_24h": b.uncached_24h,
                "cached_input_24h": b.cached_24h,
                "output_24h": b.output_24h,
                "uncached_input_7d": b.uncached_7d,
                "cached_input_7d": b.cached_7d,
                "output_7d": b.output_7d,
                "compactions_24h": b.compactions_24h,
                "compactions_7d": b.compactions_7d,
                **b.eur.as_keys(),
            }
        else:
            if b.had_lock_error and not b.had_parse_error:
                locked_only_bots.add(name)
            bots_out[name] = {
                "valid": False,
                "databases": b.databases,
                "tokens_24h": None,
                "tokens_7d": None,
                "uncached_input_24h": None,
                "cached_input_24h": None,
                "output_24h": None,
                "uncached_input_7d": None,
                "cached_input_7d": None,
                "output_7d": None,
                "compactions_24h": None,
                "compactions_7d": None,
                **{key: None for key in _Eur().as_keys()},
            }

    payload = {
        "schema": 1,
        "mode": "orca",
        "valid": all_valid,
        "scanned_roots": scanned_roots,
        "window_24h_tokens": known_24h if all_valid else None,
        "window_7d_tokens": known_7d if all_valid else None,
        "compactions_24h": comp_24h if all_valid else None,
        "compactions_7d": comp_7d if all_valid else None,
        "weekly_pool_tokens": pool,
        "weekly_pool_pct_7d": pool_pct,
        "pool_warning": pool_warning,
        "bots": bots_out,
        "by_model": by_model_out,
        "model_codes": model_codes,
        "parse_warnings": warnings,
    }
    return payload, locked_only_bots, cli_by_model


def orca_spend_json(
    home: Path,
    now: datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Read-only Orca + agy CLI + agy app token usage summary as a JSON-serializable dict."""
    payload, _locked_only, _cli_by_model = _build_orca_report(home, now=now, env=env)
    return payload


def _eur_notes(unpriced: int, cached_unpriced: int) -> str:
    """The text that says which tokens got no EUR. Empty when all tokens are priced."""
    notes = []
    if unpriced:
        notes.append(f"{unpriced:,} tokens not priced (no prices for the model in spend-cap.toml)")
    if cached_unpriced:
        notes.append(f"{cached_unpriced:,} cached tokens not priced (set eur_per_million_cached_tokens)")
    return "; ".join(notes)


def _format_bot_row(name: str, b: dict, locked_only_bots: set[str], indent: str = "") -> str:
    if b["valid"]:
        row = (
            f"{indent}{name}: 24h={b['tokens_24h']:,}  7d={b['tokens_7d']:,} "
            f"(uncached={b['uncached_input_7d']:,}, cached={b['cached_input_7d']:,}, out={b['output_7d']:,})  "
            f"compactions={b['compactions_7d']} (24h={b['compactions_24h']})"
            f"  EUR 24h={b['eur_24h']:.2f} 7d={b['eur_7d']:.2f}"
        )
        notes = _eur_notes(b["tokens_unpriced_7d"], b["cached_tokens_unpriced_7d"])
        return f"{row}  [{notes}]" if notes else row
    if name in locked_only_bots:
        return f"{indent}{name}: unknown (database locked; see METER_PARSE_WARN)"
    return f"{indent}{name}: unknown (parse error; see METER_PARSE_WARN)"


def orca_status_text(
    home: Path,
    now: datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Human-readable multi-line report for `caddis_spend.py status --orca`."""
    data, locked_only_bots, cli_by_model = _build_orca_report(home, now=now, env=env)
    lines: list[str] = list(data["parse_warnings"])
    bots: dict[str, dict] = data["bots"]

    for standalone in ("agy-cli", "agy-app"):
        if standalone in bots:
            lines.append(_format_bot_row(standalone, bots[standalone], locked_only_bots))
            if standalone == "agy-cli" and bots[standalone]["valid"]:
                for m_name, (m_24h, m_7d) in cli_by_model.items():
                    lines.append(f"  {m_name}: 24h={m_24h:,}  7d={m_7d:,}")

    orca_bot_names = [name for name in bots if name not in ("agy-cli", "agy-app")]
    if orca_bot_names:
        lines.append("Orca bots (by bot name):")
        for name in orca_bot_names:
            lines.append(_format_bot_row(name, bots[name], locked_only_bots, indent="  "))

    by_model: dict[str, dict] = data["by_model"]
    if by_model:
        lines.append("By model (all sources):")
        for m_name, mb in by_model.items():
            lines.append(
                f"  {m_name}: 24h={mb['tokens_24h']:,}  7d={mb['tokens_7d']:,}  "
                f"conversations={mb['conversations_7d']} (24h={mb['conversations_24h']})  [{mb['source']}]"
            )

    if data["valid"]:
        lines.append(
            f"total: 24h={data['window_24h_tokens']:,}  7d={data['window_7d_tokens']:,}  "
            f"compactions={data['compactions_7d']} (24h={data['compactions_24h']})"
        )
    else:
        valid_bots = [b for b in bots.values() if b["valid"]]
        known_7d = sum(b["tokens_7d"] for b in valid_bots)
        known_24h = sum(b["tokens_24h"] for b in valid_bots)
        n_warn = len(data["parse_warnings"])
        noun = "database" if n_warn == 1 else "databases"
        total_dbs = sum(r["databases"] for r in data["scanned_roots"])
        all_locks = bool(data["parse_warnings"]) and all(": database locked:" in w for w in data["parse_warnings"])
        failure_detail = f"{n_warn} {noun} locked" if all_locks else f"{n_warn} {noun} failed to parse"
        if valid_bots and (known_7d > 0 or known_24h > 0):
            lines.append(
                f"total: incomplete (known 24h={known_24h:,}, known 7d={known_7d:,}; "
                f"{failure_detail})"
            )
        elif total_dbs == 0:
            lines.append("total: unknown (no conversation databases found)")
        else:
            lines.append(f"total: unknown ({failure_detail})")

    pool = data["weekly_pool_tokens"]
    if pool is not None and data["pool_warning"]:
        known_7d_for_pool = (
            data["window_7d_tokens"]
            if data["window_7d_tokens"] is not None
            else sum(b["tokens_7d"] for b in bots.values() if b["valid"])
        )
        pct = known_7d_for_pool / pool * 100.0
        lines.append(
            f"WARNING: 7d total {known_7d_for_pool:,} / {pool:,} tokens "
            f"({pct:.1f}% >= 80% weekly pool threshold)"
        )

    return "\n".join(lines)


def _conversation_titles(cli_root: Path) -> dict[str, tuple[str, str]]:
    """{conversation id: (title, workspace folder name)} from the agy CLI metadata cache next to the conversations
    folder. Empty when the file is missing or not in the known layout: callers fall back to the id."""
    from urllib.parse import unquote, urlparse

    try:
        data = json.loads((cli_root.parent / "cache" / "conversation_metadata.json").read_text(encoding="utf-8"))
        entries = data.get("conversations", data)
    except (OSError, ValueError, AttributeError):
        return {}
    out: dict[str, tuple[str, str]] = {}
    for conv_id, entry in entries.items() if isinstance(entries, dict) else ():
        summary = entry.get("summary") if isinstance(entry, dict) else None
        if not isinstance(summary, dict):
            continue
        title = summary.get("Title")
        uris = summary.get("WorkspaceURIs")
        uri = uris[0] if isinstance(uris, list) and uris and isinstance(uris[0], str) else ""
        workspace = unquote(urlparse(uri).path).rstrip("/").rsplit("/", 1)[-1] if uri else ""
        out[str(conv_id)] = (" ".join(title.split()) if isinstance(title, str) else "", workspace)
    return out


def _by_session_report(home: Path, now: datetime, env: Mapping[str, str] | None, top: int) -> tuple[list[dict], list[str], int]:
    """(rows of the `top` agy CLI conversations by 7 d tokens, parse warnings, count of conversations with 7 d activity)."""
    _b, warnings, _roots, _codes, _bm, _cm, sessions = _collect_orca_buckets(
        home, now, env, sources=frozenset({"agy-cli"}), mtime_since=(now - timedelta(days=8)).timestamp())
    warnings = [w for w in warnings if "no conversation databases found" not in w]
    titles = _conversation_titles(agy_cli_conversations_dir(home, env))
    rows = []
    for s in sorted(sessions, key=lambda s: (-s.tokens_7d, s.conv_id))[:max(top, 0)]:
        title, workspace = titles.get(s.conv_id, ("", ""))
        input_7d = s.uncached_7d + s.cached_7d
        rows.append({
            "id": s.conv_id, "title": title or s.conv_id[:8], "workspace": workspace,
            "tokens_24h": s.tokens_24h, "tokens_7d": s.tokens_7d,
            "cached_share_7d": (s.cached_7d / input_7d) if input_7d else 0.0,
            "max_prompt_7d": s.max_prompt_7d, **s.eur.as_keys(),
        })
    return rows, warnings, len(sessions)


def orca_by_session(home: Path, now: datetime | None = None, env: Mapping[str, str] | None = None,
                    top: int = 10) -> list[dict]:
    """One dict per agy CLI conversation with activity in the last 7 d, biggest 7 d tokens first, at most `top`."""
    return _by_session_report(home, now or datetime.now(timezone.utc), env, top)[0]


def orca_by_session_text(home: Path, now: datetime | None = None, env: Mapping[str, str] | None = None,
                         top: int = 10) -> str:
    rows, warnings, total = _by_session_report(home, now or datetime.now(timezone.utc), env, top)
    lines = list(warnings)
    for r in rows:
        lines.append(
            f"{r['title'][:44]:<44}  {r['workspace'][:22]:<22}  24h={r['tokens_24h']:>12,}  7d={r['tokens_7d']:>13,}  "
            f"cached={r['cached_share_7d'] * 100:>3.0f}%  max-prompt={r['max_prompt_7d']:>9,}  EUR {r['eur_7d']:.2f}")
    if not rows:
        lines.append("no agy CLI conversation with activity in the last 7 d")
    else:
        lines.append(f"top {len(rows)} of {total} agy CLI conversations active in the last 7 d (EUR is 7 d)")
        notes = _eur_notes(sum(r["tokens_unpriced_7d"] for r in rows), sum(r["cached_tokens_unpriced_7d"] for r in rows))
        if notes:
            lines.append(f"EUR is low: {notes}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raw = list(sys.argv[1:] if argv is None else argv)
    tail: list[str] = []
    if "--" in raw:
        i = raw.index("--")
        raw, tail = raw[:i], raw[i + 1:]
    parser = argparse.ArgumentParser(description="agy usage log and run wrapper (EUR per rolling 24 h, this machine)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    p_status = sub.add_parser("status")
    p_status.add_argument("--json", action="store_true", help="print the status as one JSON object")
    p_status.add_argument("--orca", action="store_true",
                          help="read-only scan of Orca agy bot and agy CLI conversation SQLite files")
    p_status.add_argument("--by-session", action="store_true",
                          help="with --orca: one line per agy CLI conversation active in the last 7 d")
    p_status.add_argument("--top", type=int, default=10, help="with --by-session: how many conversations (default 10)")
    p_run = sub.add_parser("run")
    p_run.add_argument("--caller", required=True)
    p_run.add_argument("--timeout-s", type=float, default=None,
                       help="kill the command's process tree after this many seconds "
                            "(default: CADDIS_SPEND_RUN_TIMEOUT_S, else 3600)")
    p_run.add_argument("--task-type", default=None, help="telemetry: the routing task type (caddis_routing.py route)")
    p_run.add_argument("--risk", choices=RISKS, default=None, help="telemetry: the phase risk")
    p_run.add_argument("--escalations", type=int, default=None, help="telemetry: escalations before this run")
    p_run.add_argument("--review-findings", type=int, default=None, help="telemetry: review findings on this work")
    args = parser.parse_args(raw)
    home = Path.home()
    now = _utcnow()
    if args.cmd == "status":
        if args.by_session and not args.orca:
            parser.error("--by-session needs --orca")
        if args.top < 1:
            parser.error("--top must be 1 or more")
        if args.orca and args.by_session:
            try:
                if args.json:
                    rows, warnings, _total = _by_session_report(home, now, None, args.top)
                    for warn in warnings:
                        print(warn, file=sys.stderr)
                    print(json.dumps({"schema": 1, "mode": "orca-by-session", "sessions": rows}))
                else:
                    print(orca_by_session_text(home, now, top=args.top))
            except Exception as exc:
                print(f"caddis_spend: could not read agy CLI sessions: {exc!r}", file=sys.stderr)
                return EXIT_LOG_ERROR
            return EXIT_OK
        if args.orca:
            try:
                if args.json:
                    payload = orca_spend_json(home, now)
                    for warn in payload["parse_warnings"]:
                        print(warn, file=sys.stderr)
                    print(json.dumps(payload))
                else:
                    print(orca_status_text(home, now))
            except Exception as exc:
                print(f"caddis_spend: could not read Orca spend: {exc!r}", file=sys.stderr)
                return EXIT_LOG_ERROR
            return EXIT_OK
        try:
            print(json.dumps(spend_json(home, now)) if args.json else status_line(home, now))
        except Exception as exc:
            print(f"caddis_spend: could not read the spend log: {exc!r}", file=sys.stderr)
            return EXIT_LOG_ERROR
        return EXIT_OK
    if args.cmd == "check":  # there is no cap: always 0, so no caller is blocked by it
        try:
            print(f"ok: {status_line(home, now, with_cli=False)}")
        except Exception as exc:
            print(f"ok: caddis_spend: could not read the spend log: {exc!r}")
        return EXIT_OK
    if not tail:
        parser.error("run needs the agy command after --")
    if args.timeout_s is not None and not (math.isfinite(args.timeout_s) and args.timeout_s > 0):
        parser.error("--timeout-s must be a number above 0")
    try:
        extra = telemetry(args.task_type, args.risk, args.escalations, args.review_findings)
    except ValueError as exc:
        parser.error(str(exc))
    return run(tail, args.caller, home, timeout_s=args.timeout_s, extra=extra)


if __name__ == "__main__":
    sys.exit(main())
