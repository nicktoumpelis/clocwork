#!/usr/bin/env python3
"""The token archive: per-day totals, by source, model and effort, that outlive
the agent logs they were measured from.

Coding agents keep their logs for a limited time (Claude Code for about 30
days), and once a log is gone the tokens it recorded cannot be recovered from
anywhere. Each run scans the sources in clocwork.sources and merges what they
find into token_usage.json, which no code path may shrink.

Every source reduces its provider's usage fields to the same four disjoint
counters. Providers disagree about whether cached tokens are part of the
prompt count; additive() and inclusive() are the two readings, so the archive
never counts a token twice.
"""

import json
import os
import re
import sys
import tempfile
from collections import namedtuple
from datetime import datetime, timezone

from clocwork import ui

COUNTERS = ("input", "output", "cache_read", "cache_write")
# How long a cache write lives. Only some providers say; a bucket carries them
# beside the four counters, never inside them, so no total counts one twice.
WRITES = ("write_5m", "write_1h")
# The effort of a turn whose log does not say.
UNRECORDED = "unrecorded"

# days: {date: {"turns", "models": {model: {effort: bucket}}}}, where a bucket
# holds the four COUNTERS, its "turns" and, where known, the WRITES;
# malformed: lines that did not parse;
# skipped: files that could not be read at all; held: sessions a source
# chose not to archive this run, so that the archive keeps what it has.
ScanResult = namedtuple("ScanResult", "days malformed skipped held", defaults=(0, 0))

DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

VERSION = 2
# Version 1 archives predate sources and hold Claude Code transcripts only.
LEGACY_SOURCE = "claude-code"


class ArchiveError(RuntimeError):
    pass


def empty_counts():
    return {k: 0 for k in COUNTERS}


def text(value):
    """A non-empty string as written, or None. Agents write ids, model names
    and hashes as strings; a value of another type is read as missing."""
    return value if isinstance(value, str) and value else None


def day(stamp):
    """The UTC date ('YYYY-MM-DD') of an ISO 8601 timestamp, or '' when the
    value is not one, which puts its usage on no day.

    Every archived day is a UTC day. The agents read so far write UTC ('Z'),
    which is taken as written, as is a stamp with no zone; one written with
    an offset that datetime.fromisoformat reads is moved to UTC first, so it
    cannot land on its own zone's date. A stamp it cannot read, or cannot
    move without leaving the calendar, keeps the date it starts with.
    """
    if not (isinstance(stamp, str) and DATE.match(stamp)):
        return ""
    if len(stamp) > 10 and not stamp.endswith("Z"):
        try:
            moment = datetime.fromisoformat(stamp)
            if moment.tzinfo is not None:
                return moment.astimezone(timezone.utc).strftime("%Y-%m-%d")
        except (ValueError, OverflowError):
            pass
    return stamp[:10]


def day_ms(stamp):
    """The UTC date of a timestamp in epoch milliseconds, or '' when the value
    is not one. OpenCode records times as milliseconds rather than ISO 8601;
    every reader's dates are UTC."""
    ms = count(stamp)
    if ms <= 0:
        return ""
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d")


def count(value):
    """A token count as written, or 0 for anything that is not an integer.
    A missing count is ordinary (older Codex usage has no cache-write field);
    no agent writes a fractional or textual one, and every reader gives such
    a value the same meaning."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def additive(input=0, output=0, cache_read=0, cache_write=0):
    """The four counters from a provider that reports cache reads and writes
    beside the uncached input (Anthropic, Bedrock). A value that is not a
    count is zero, and nothing goes below it."""
    return {"input": max(0, count(input)), "output": max(0, count(output)),
            "cache_read": max(0, count(cache_read)), "cache_write": max(0, count(cache_write))}


def inclusive(prompt=0, output=0, cached=0, cache_write=0):
    """The four counters from a provider whose prompt count already contains
    its cached and cache-written tokens (OpenAI and most compatible APIs).
    Read as-is, such a prompt would count every cached token twice."""
    uncached = count(prompt) - count(cached) - count(cache_write)
    return additive(uncached, output, cached, cache_write)


def _new_day():
    return {"turns": 0, "models": {}}


def _bucket_of(day, model, effort):
    """The bucket of one day's record for a model at an effort, made when it
    is not there yet. A model or effort that is not a name has a bucket of its
    own ("unknown", UNRECORDED) rather than none, so its tokens are kept."""
    efforts = day["models"].setdefault(text(model) or "unknown", {})
    return efforts.setdefault(text(effort) or UNRECORDED, {"turns": 0, **empty_counts()})


def _add_counts(bucket, counts, turns):
    """Add counters and their turns to a bucket. A cache-write lifetime is
    added only where `counts` carries it, so a bucket that never had one does
    not claim zero."""
    bucket["turns"] += turns
    for k in COUNTERS:
        bucket[k] += counts[k]
    for k in WRITES:
        if k in counts:
            bucket[k] = bucket.get(k, 0) + counts[k]


def record(days, date, model, counts, turns=1, effort=None):
    """Add one model response to a scan's per-day totals, under its model and
    the effort it ran at (UNRECORDED when the log does not say).

    A source whose log records each response counts one turn, which is the
    default. Copilot CLI reports a session's counts in one cumulative
    snapshot instead, and says how many calls they cover, so it passes that
    many; a snapshot recording ten responses is ten turns, not one.
    """
    day = days.setdefault(date, _new_day())
    day["turns"] += turns
    _add_counts(_bucket_of(day, model, effort), counts, turns)


def add_days(days, more):
    """Add one scan's days into another, bucket by bucket, so that sessions
    read apart (Copilot's two stores, Qwen's two layouts) combine into one."""
    for date, day in more.items():
        target = days.setdefault(date, _new_day())
        target["turns"] += day["turns"]
        for model, effort, bucket in buckets(day):
            _add_counts(_bucket_of(target, model, effort), bucket, bucket.get("turns", 0))


def buckets(entry):
    """Every (model, effort, bucket) of one source's record for one day."""
    for model, efforts in entry["models"].items():
        for effort, bucket in efforts.items():
            yield model, effort, bucket


def bucket_total(bucket):
    """The four counters of a bucket, by name: its turns and its cache-write
    lifetimes are not tokens of their own."""
    return sum(bucket[k] for k in COUNTERS)


def model_counts(entry):
    """One record's four counters per model, summed over its efforts."""
    counts = {}
    for model, efforts in entry["models"].items():
        totals = counts[model] = empty_counts()
        for bucket in efforts.values():
            for k in COUNTERS:
                totals[k] += bucket[k]
    return counts


def source_total(entry):
    """Every token in one source's record for one day."""
    return sum(bucket_total(bucket) for _, _, bucket in buckets(entry))


def day_total(day):
    """Every token recorded for one day, across sources, models and counters."""
    return sum(source_total(entry) for entry in day.values())


def merge(archive, scanned):
    """Combine an archive with a fresh scan, keeping the larger record for
    each (date, source).

    A record's measurable total grows while work continues and shrinks once
    its logs pass out of the agent's retention window, so neither policy is
    safe alone: overwriting would let retention erase archived days, and
    skipping would freeze the current day at whatever it held on the first run
    of the morning. Keeping the larger record does both jobs. It is decided
    per source because agents' logs expire independently: one day can hold a
    shrinking Claude Code record beside a growing Codex one.
    """
    merged = {date: dict(day) for date, day in archive.items()}
    for date, day in scanned.items():
        target = merged.setdefault(date, {})
        for source, entry in day.items():
            if source not in target or source_total(entry) > source_total(target[source]):
                target[source] = entry
    return merged


def load(path):
    """The archived days, by date and then by source, or {} when no archive
    exists yet. A version 1 archive is read as Claude Code's."""
    if not os.path.exists(path):
        return {}
    # Deliberately not try/except: a corrupt archive must raise here, not
    # return {}. archive() calls load() then save()s the merged result, so a
    # swallowed error here would make save() write only the current scan's
    # ~30 days, permanently erasing every archived day older than that.
    with open(path) as f:
        data = json.load(f)
    version, days = data.get("version"), data.get("days", {})
    if version == 1:
        return {date: {LEGACY_SOURCE: day} for date, day in days.items()}
    if version == VERSION:
        return days
    raise ArchiveError(f"{path} is a version {version} token archive; "
                       f"this clocwork reads versions 1 and {VERSION}")


def save(path, days):
    directory = os.path.dirname(path) or "."
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as tmp:
        try:
            json.dump({"version": VERSION, "days": dict(sorted(days.items()))}, tmp, indent=1)
            tmp.write("\n")
            tmp_name = tmp.name
        except Exception:
            tmp.close()
            os.unlink(tmp.name)
            raise
    os.replace(tmp_name, path)
    # NamedTemporaryFile creates 0600; the archive is a committed, shared file.
    os.chmod(path, 0o644)


def archive(repo_path, archive_path, sources, homes=None, report=None, session_paths=()):
    """Scan every source's logs for a repository and merge them into its archive.

    `homes` maps a source key to the directories to read in place of the
    source's own defaults; that is how the tests point a source at a fixture.
    `session_paths` are the other directories the repository's sessions may
    have run in (paths.remember_session_paths), passed to a source that sets
    SESSION_PATHS. The archive is written only when some source found usage
    for the repository, so a machine without any never creates or touches one.
    """
    report = report or ui.Plain(sys.stdout)
    days = load(archive_path)
    was_days, was_total = len(days), sum(day_total(d) for d in days.values())

    scanned, missing, found = {}, [], []
    for source in sources:
        # An override is used even when empty: [] means read nothing.
        where = (homes or {}).get(source.KEY)
        if where is None:
            where = source.default_homes(os.environ)
        if getattr(source, "SESSION_PATHS", False):
            result = source.scan(repo_path, where, session_paths)
        else:
            result = source.scan(repo_path, where)
        if result is None:
            missing.append(f"{source.LABEL} ({', '.join(where) or 'no directories'})")
            continue
        for date, day in result.days.items():
            scanned.setdefault(date, {})[source.KEY] = day
        n = len(result.days)
        found.append(f"{source.LABEL} {n:,} {'day' if n == 1 else 'days'}")
        report.detail("scanned", f"{n:,} {'day' if n == 1 else 'days'} of {source.LABEL} logs")
        if result.malformed:
            unit = getattr(source, "MALFORMED_UNIT", "lines")
            report.warn(f"skipped {result.malformed} unparseable {source.LABEL} {unit}")
        if result.skipped:
            reason = getattr(source, "SKIPPED", "")
            report.warn(f"could not read {result.skipped} {source.LABEL} files" + (f": {reason}" if reason else ""))
        if result.held:
            reason = getattr(source, "HELD", "")
            report.warn(f"held back {result.held} {source.LABEL} "
                        f"{'session' if result.held == 1 else 'sessions'}" + (f": {reason}" if reason else ""))
    if missing:
        report.detail("no logs", "; ".join(missing))
    if not scanned:
        report.done(found or "no agent logs for this repository")
        report.detail("archive", f"unchanged: {was_days:,} days, {was_total:,} tokens")
        return days

    days = merge(days, scanned)
    save(archive_path, days)
    total = sum(day_total(d) for d in days.values())
    report.done(found, f"Archive now {len(days)} days, {total:,} tokens "
                       f"(+{len(days) - was_days} days, +{total - was_total:,} tokens)")
    return days
