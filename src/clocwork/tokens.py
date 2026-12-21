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
import reprlib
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
# holds the four COUNTERS, may hold its "turns" (a bucket converted from an
# older version has none) and, where known, the WRITES; a record whose usage
# is tied to commits also holds "commits": {hash: {"at", "models": {model:
# {effort: bucket}}}}, whose buckets have no "turns";
# malformed: lines that did not parse;
# skipped: files that could not be read at all; held: sessions a source
# chose not to archive this run, so that the archive keeps what it has.
ScanResult = namedtuple("ScanResult", "days malformed skipped held", defaults=(0, 0))

DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

VERSION = 3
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
    every reader's dates are UTC. A value datetime refuses, including one
    outside the platform's range, is no day, as zero and a negative value
    already are, so one record cannot stop a scan."""
    ms = count(stamp)
    if ms <= 0:
        return ""
    try:
        return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d")
    except (ValueError, OverflowError, OSError):
        return ""


def epoch(stamp):
    """Seconds since 1970 of an ISO 8601 timestamp, or None when the value is
    not one. A stamp with an offset is moved to UTC; one with no zone is UTC,
    as day() reads it."""
    if not isinstance(stamp, str):
        return None
    try:
        moment = datetime.fromisoformat(stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def split(counts, n):
    """`counts` shared out over n parts: n dicts with the same keys, whose
    values sum exactly to the original's, the remainders going to the first
    parts. The share of one turn's tokens that each of the n commits it led to
    carries, with no token counted twice or lost."""
    return [{key: value // n + (1 if i < value % n else 0) for key, value in counts.items()}
            for i in range(n)]


def split_turn(counts, n):
    """One turn's counts shared out over the n commits it led to, as split()
    shares them, with each part's cache-write lifetimes then held to that
    part's own cache writes (writes()). split() shares every key on its own,
    so a turn of 2 writes, 1 of them five-minute and 1 one-hour, would give
    one part 1 write and 2 lifetimes. The four counters still sum exactly to
    the turn's; a part's lifetimes may sum to less than the turn's."""
    parts = split(counts, n)
    for part in parts:
        if any(k in part for k in WRITES):
            part.update(writes(part["cache_write"], part.get("write_5m"), part.get("write_1h")))
    return parts


# No log writes a count this large: past it, a value is a sentinel or damage.
COUNT_LIMIT = 2 ** 64
# The largest count the archive loads: far past any sum of counts below
# COUNT_LIMIT that a log could make, and far enough below what a float holds
# (about 10**308) that no total over an archive, nor any cost or energy
# reckoned from one in floats, can pass it.
ARCHIVE_LIMIT = 10 ** 200


def count(value):
    """A token count as written, or 0 for anything that is not an integer
    of magnitude below COUNT_LIMIT. A missing count is ordinary (older Codex
    usage has no cache-write field); no agent writes a fractional, textual
    or vast one, and every reader gives such a value the same meaning."""
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) < COUNT_LIMIT:
        return value
    return 0


def additive(input=0, output=0, cache_read=0, cache_write=0):
    """The four counters from a provider that reports cache reads and writes
    beside the uncached input (Anthropic, Bedrock). A value that is not a
    count is zero, and nothing goes below it."""
    return {"input": max(0, count(input)), "output": max(0, count(output)),
            "cache_read": max(0, count(cache_read)), "cache_write": max(0, count(cache_write))}


def writes(cache_write, five_minute, one_hour):
    """A turn's cache writes split by how long the cache keeps them, as the
    WRITES a bucket carries. The two parts are counts as `count` reads them,
    floored at zero, and never exceed the cache write they divide: the
    five-minute part is held to the whole, the hour part to what is left, so
    a log that overshoots cannot make a lifetime total exceed `cache_write`.
    A part the log does not give is zero."""
    whole = max(0, count(cache_write))
    short = min(max(0, count(five_minute)), whole)
    return {"write_5m": short, "write_1h": min(max(0, count(one_hour)), whole - short)}


def inclusive(prompt=0, output=0, cached=0, cache_write=0):
    """The four counters from a provider whose prompt count already contains
    its cached and cache-written tokens (OpenAI and most compatible APIs).
    Read as-is, such a prompt would count every cached token twice."""
    uncached = count(prompt) - count(cached) - count(cache_write)
    return additive(uncached, output, cached, cache_write)


def _new_day():
    return {"turns": 0, "models": {}}


def _bucket_of(day, model, effort, turns=True):
    """The bucket of a record (or of one commit within it) for a model at an
    effort, made when it is not there yet; a commit's buckets count no turns.
    A model or effort that is not a name has a bucket of its own ("unknown",
    UNRECORDED) rather than none, so its tokens are kept."""
    efforts = day["models"].setdefault(text(model) or "unknown", {})
    fresh = {"turns": 0, **empty_counts()} if turns else empty_counts()
    return efforts.setdefault(text(effort) or UNRECORDED, fresh)


def _add_counts(bucket, counts, turns=None):
    """Add counters, and their turns where given, to a bucket. A cache-write
    lifetime is added only where `counts` carries it, so a bucket that never
    had one does not claim zero."""
    if turns is not None:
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


def record_commit(days, date, commit, at, model, counts, effort=None):
    """Tie usage to the commit it was spent on: add `counts` to that commit's
    entry in the day's record, under the model and effort, and say when the
    commit was made (`at`).

    The usage is already in the record's own buckets, so this counts no turn
    and no token a second time. The day must already be recorded: a turn is
    recorded before it is tied to a commit.
    """
    tied = days[date].setdefault("commits", {}).setdefault(commit, {"at": at, "models": {}})
    _add_counts(_bucket_of(tied, model, effort, turns=False), counts)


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


def tied_total(entry):
    """Every token one source's record for one day ties to a commit: the four
    counters over every bucket of every entry in its "commits", 0 when it has
    none. Not part of source_total: the record's own buckets hold these tokens
    already."""
    return sum(bucket_total(bucket)
               for tie in entry.get("commits", {}).values()
               for efforts in tie["models"].values()
               for bucket in efforts.values())


def day_total(day):
    """Every token recorded for one day, across sources, models and counters."""
    return sum(source_total(entry) for entry in day.values())


def merge(archive, scanned):
    """Combine an archive with a fresh scan, keeping for each (date, source)
    one of the two records.

    A record's measurable total grows while work continues and shrinks once
    its logs pass out of the agent's retention window, so neither policy is
    safe alone: overwriting would let retention erase archived days, and
    skipping would freeze the current day at whatever it held on the first run
    of the morning. Never keeping the smaller record does both jobs; which of
    two equal ones is kept is settled by the ties they hold, below. It is
    decided per source because agents' logs expire independently: one day can
    hold a shrinking Claude Code record beside a growing Codex one.

    A scan with a larger total always replaces the archived record, and a
    smaller one never does: tokens come first. On an equal total the scan
    replaces it only if it ties at least as many tokens to commits
    (tied_total) as the archived record does, and otherwise the archived
    record stays whole. A tie goes to the scan so that a record converted from
    version 1 or 2, which holds everything as UNRECORDED, can be replaced by a
    scan that says which effort each token was spent at, and so that a
    rebase, which re-keys the same ties under new hashes, leaves the scan's
    live keys. A scan made while git cannot answer,
    or after a branch's commits have left every ref, sees the same turns and
    no ties, and would otherwise erase ties the archive is the only home of.
    The winning record brings its own commits.
    """
    merged = {date: dict(day) for date, day in archive.items()}
    for date, day in scanned.items():
        target = merged.setdefault(date, {})
        for source, entry in day.items():
            if source not in target or _replaces(entry, target[source]):
                target[source] = entry
    return merged


def _replaces(scan, archived):
    """Whether a scan's record takes the place of the archived one: see merge."""
    if source_total(scan) != source_total(archived):
        return source_total(scan) > source_total(archived)
    return tied_total(scan) >= tied_total(archived)


def _damaged(version, detail):
    """Refuse one archive, naming the version and what is wrong with it."""
    raise ArchiveError(f"a damaged version {version} token archive: {detail}") from None


def convert(version, days):
    """The version 3 shape of the `days` of an archive written as `version`.

    Version 1 predates sources and is filed under LEGACY_SOURCE. A version 1 or
    2 model holds four counters and no efforts: they become its UNRECORDED
    bucket, with no turns of their own (the record keeps its turns) and no
    cache-write lifetimes, so no (date, source, model, counter) total moves.
    Version 3 is returned as it is, once `days` and each day are records, each
    source record has `models`, and each commits entry has `at` and `models`.
    Whatever the version, every bucket under `models`, a record's or a
    commit's, must then hold the four COUNTERS as counts (_require_counts).
    Pure: nothing it is given is changed.

    A version is an integer: 2.0 or true is refused like any version this
    clocwork does not read, rather than passing by equality. An older record
    that lacks its turns, its models or a counter, or a version 3 record of
    the wrong shape, is refused by its date and source, so a damaged archive
    stops the run before anything is written.
    """
    if not isinstance(version, int) or isinstance(version, bool) or not 1 <= version <= VERSION:
        raise ArchiveError(f"a version {_name(version)} token archive; this clocwork reads versions 1 to {VERSION}")
    if not isinstance(days, dict):
        _damaged(version, "days is not a record of dates")
    if version == 1:
        days = {date: {LEGACY_SOURCE: day} for date, day in days.items()}
    if version == VERSION:
        _require_version_3(days)
    else:
        days = _convert_older(version, days)
    _require_counts(version, days)
    return days


def _convert_older(version, days):
    """The version 3 shape of a version 1 or 2 `days`. See convert."""
    converted = {}
    for date, sources in days.items():
        if not isinstance(sources, dict):
            _damaged(version, f"the record of {_name(date)} is not a record of agents")
        converted[date] = {}
        for source, entry in sources.items():
            try:
                converted[date][source] = {
                    "turns": entry["turns"],
                    "models": {model: {UNRECORDED: {k: counts[k] for k in COUNTERS}}
                               for model, counts in entry["models"].items()}}
            except KeyError as e:
                _damaged(version, f"the {_name(source)} record of {_name(date)} lacks {e.args[0]!r}")
            except (TypeError, AttributeError):
                _damaged(version, f"the {_name(source)} record of {_name(date)} is not a record of turns and models")
    return converted


def _require_version_3(days):
    """Refuse a version 3 archive the readers cannot trust.

    A record needs `models`. When it ties usage to commits, that value is a
    record and each entry has `at` and `models`. The archive is not rewritten.
    """
    for date, sources in days.items():
        if not isinstance(sources, dict):
            _damaged(VERSION, f"the record of {_name(date)} is not a record of agents")
        for source, entry in sources.items():
            _require_record(date, source, entry)


def _require_record(date, source, entry):
    """Refuse one version 3 source record. See _require_version_3."""
    record = f"the {_name(source)} record of {_name(date)}"
    if not isinstance(entry, dict) or not isinstance(entry.get("models"), dict):
        if isinstance(entry, dict) and "models" not in entry:
            _damaged(VERSION, f"{record} lacks 'models'")
        _damaged(VERSION, f"{record} is not a record of turns and models")
    commits = entry.get("commits", {})
    if not isinstance(commits, dict):
        _damaged(VERSION, f"{record} is not a record of commits")
    for commit, tie in commits.items():
        tie_of = f"the {_name(source)} commit {_name(commit)} of {_name(date)}"
        if not isinstance(tie, dict):
            _damaged(VERSION, f"{tie_of} is not a record of a time and models")
        for key in ("at", "models"):
            if key not in tie:
                _damaged(VERSION, f"{record} lacks {key!r} for commit {_name(commit)}")
        if not isinstance(tie["models"], dict):
            _damaged(VERSION, f"{tie_of} is not a record of a time and models")


def _name(value):
    """A date, source, commit or version as a refusal names it: as written
    when it is a short printable string, and otherwise as a short repr, so
    that a hand-edited key cannot split the one line an error is or run it
    to the length of the file."""
    if isinstance(value, str) and value.isprintable() and len(value) <= 80:
        return value
    return reprlib.repr(value)


def _is_count(value):
    """Whether an archived value is a count: an integer, not a boolean, of
    magnitude below ARCHIVE_LIMIT. The writers keep each count below
    COUNT_LIMIT (count()), so what save wrote loads back."""
    return isinstance(value, int) and not isinstance(value, bool) and abs(value) < ARCHIVE_LIMIT


def _quoted(value):
    """A model or effort as a refusal names it: quoted, and shortened as
    _name shortens a key when it is long or not printable."""
    if isinstance(value, str) and value.isprintable() and len(value) <= 80:
        return repr(value)
    return reprlib.repr(value)


def _require_counts(version, days):
    """Refuse `days`, in the version 3 shape and read from a version
    `version` file, unless every bucket under a record's `models`, and under
    each of its commits' `models`, holds what readers index or add up
    without asking: the four COUNTERS, and they, its turns and its WRITES
    where it has them, as counts. A version 1 or 2 file has no efforts, so
    a refusal of one names none: the UNRECORDED effort is conversion's."""
    efforts = version == VERSION
    for date, sources in days.items():
        for source, entry in sources.items():
            fault = _models_fault(entry["models"], efforts)
            if fault:
                _damaged(version, f"the {_name(source)} record of {_name(date)} {fault}")
            for commit, tie in entry.get("commits", {}).items():
                fault = _models_fault(tie["models"], efforts)
                if fault:
                    _damaged(version, f"the {_name(source)} record of {_name(date)} "
                                      f"for commit {_name(commit)} {fault}")


def _models_fault(models, efforts):
    """What is wrong with the buckets of a `models` record, as the end of a
    sentence about the record that holds it, or None."""
    for model, by_effort in models.items():
        if not isinstance(by_effort, dict):
            return f"holds model {_quoted(model)} with no record of efforts"
        for effort, bucket in by_effort.items():
            where = f"model {_quoted(model)}" + (f" at effort {_quoted(effort)}" if efforts else "")
            if not isinstance(bucket, dict):
                return f"holds {where} with no record of counts"
            for k in COUNTERS:
                if k not in bucket:
                    return f"holds {where} without {k!r}"
            for k in ("turns",) + COUNTERS + WRITES:
                if k in bucket and not _is_count(bucket[k]):
                    return f"holds {where} with {k!r} of {reprlib.repr(bucket[k])}, which is not a count"
    return None


def kept_copy(path, version):
    """Where the archive at `path` is kept, as it was, when a save first
    replaces it with a newer version: token_usage.json written as version 2
    is kept as token_usage.v2.json beside it."""
    root, ext = os.path.splitext(path)
    return f"{root}.v{version}{ext}"


def _read(path):
    """The version a file was written as and its days converted to VERSION;
    (VERSION, {}) when no archive exists yet."""
    if not os.path.exists(path):
        return VERSION, {}
    # Deliberately not try/except: a corrupt archive must raise here, not
    # return {}. archive() calls load() then save()s the merged result, so a
    # swallowed error here would make save() write only the current scan's
    # ~30 days, permanently erasing every archived day older than that. save()
    # reads the file it is about to replace through here for the same reason:
    # a corrupt file taken for an empty one would let any save replace it.
    # It raises ArchiveError, so the run ends on one line, not a traceback.
    try:
        # json.load and the layout guard have different recursion limits across
        # supported Python releases; let readers reach the intentional save guard.
        old_limit = sys.getrecursionlimit()
        sys.setrecursionlimit(10_000)
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        finally:
            sys.setrecursionlimit(old_limit)
    except ValueError as e:   # JSONDecodeError and UnicodeDecodeError both are
        raise ArchiveError(f"{path} is not a token archive: {e}") from None
    except RecursionError:    # arrays or objects nested past the parser's limit
        raise ArchiveError(f"{path} is not a token archive: it is nested too deep to read") from None
    if not isinstance(data, dict):
        raise ArchiveError(f"{path} is not a token archive: it holds no JSON object")
    version = data.get("version")
    try:
        return version, convert(version, data.get("days", {}))
    except ArchiveError as e:
        raise ArchiveError(f"{path} is {e}") from None


def load(path):
    """The archived days, by date and then by source, in the version 3 shape,
    or {} when no archive exists yet. A version 1 or 2 archive is converted in
    memory; the file is not touched until a save replaces it."""
    return _read(path)[1]


def _layout(value, level=0, key=None):
    """`value` as json.dumps(value, indent=1) lays it out, except that each
    entry of a record's "commits" (document, days, date, source, record, then
    "commits": level 4) is one line of compact JSON, so that a commit is the
    unit a diff of the committed archive shows."""
    if not isinstance(value, dict) or not value:
        return json.dumps(value)
    one_line = level == 4 and key == "commits"
    rows = [" " * (level + 1) + json.dumps(k) + ": " +
            (json.dumps(v, separators=(",", ":")) if one_line else _layout(v, level + 1, k))
            for k, v in value.items()]
    return "{\n" + ",\n".join(rows) + "\n" + " " * level + "}"


def _keep(path, version):
    """Copy the archive at `path`, as it is, to its kept_copy for `version`,
    unless one is there already: it is the only copy of the older archive, so
    the first is never overwritten. Returns the copy it made, or None.

    The copy is written to a temporary file beside the archive and then hard
    linked to its name, which fails when the name exists, so the name only
    ever holds a whole copy: a process killed mid-write leaves no truncated
    copy that every later save would take for the kept one. Where the
    filesystem has no hard links, the copy is written in place under an
    exclusive create instead. Whatever goes wrong, the temporary file goes.
    """
    with open(path, "rb") as f:
        original = f.read()
    kept = kept_copy(path, version)
    tmp = tempfile.NamedTemporaryFile(mode="wb", dir=os.path.dirname(path) or ".", delete=False)
    made = None
    try:
        with tmp:
            tmp.write(original)
        os.chmod(tmp.name, 0o644)
        try:
            os.link(tmp.name, kept)
            made = kept
        except FileExistsError:
            pass
        except OSError:
            made = _write_new(kept, original)
        _discard(tmp.name)
    except BaseException:
        _discard(made, tmp.name)
        raise
    return made


def _write_new(name, data):
    """Write `data` to a file `name` that must not exist yet, mode 0644: the
    name, or None when it exists already. A failure removes what it wrote."""
    try:
        out = open(name, "xb")
    except FileExistsError:
        return None
    try:
        with out:
            out.write(data)
        os.chmod(name, 0o644)
    except BaseException:
        _discard(name)
        raise
    return name


def _discard(*files):
    for name in files:
        if name:
            try:
                os.unlink(name)
            except FileNotFoundError:
                pass


def save(path, days):
    """Write `days` as the archive at `path`, version 3, unless that would
    lower any (date, source) total of the archive it replaces: this is the
    last place a bug upstream (a scan that found little, a merge that dropped
    a source) can still be stopped before the logs it lost are gone for good.

    The guard comes first, then the new file is written beside the old, then,
    when the old one was an older version, it is kept once as kept_copy(), and
    only then does os.replace swap them. Whatever stops the save before that
    swap, a refusal or a failure, leaves the directory as it was: no temporary
    file and no kept copy.
    """
    old_version, old = _read(path)
    for date in sorted(old):
        for source in sorted(old[date]):
            was = source_total(old[date][source])
            entry = days.get(date, {}).get(source)
            now = source_total(entry) if entry is not None else 0
            if now < was:
                raise ArchiveError(f"refusing to save {path}: {_name(source)} on {_name(date)} would fall "
                                   f"from {was:,} to {now:,} tokens")
    # Laid out before any file is made. A record keeps keys no reader looks
    # at, and one nested past what a layout can recurse through is refused
    # on one line, as a damaged archive is on load.
    try:
        text = _layout({"version": VERSION, "days": dict(sorted(days.items()))}) + "\n"
    except RecursionError:
        raise ArchiveError(f"refusing to save {path}: a value in it is nested too deep to write") from None
    tmp = tempfile.NamedTemporaryFile(mode="w", dir=os.path.dirname(path) or ".", delete=False)
    keeping = None
    try:
        with tmp:
            tmp.write(text)
        if old_version != VERSION:
            keeping = _keep(path, old_version)
        os.replace(tmp.name, path)
    except BaseException:
        _discard(tmp.name, keeping)
        raise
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
