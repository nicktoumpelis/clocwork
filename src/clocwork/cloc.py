#!/usr/bin/env python3
"""Per-commit line counts with cloc.

For each commit, cloc's git diff mode reports added and removed lines per file,
split into code, comment and blank. This module classifies every file by
language (cloc's own extension table) and by whether it is test code, sums the
result into per-language matrices, and caches them by commit hash so the
expensive first pass is never repeated.

Matrix row layout, used everywhere downstream:

    [codeAdded, codeRemoved, commentAdded, commentRemoved, blankAdded, blankRemoved]
"""

import collections
import concurrent.futures
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import namedtuple

from clocwork import paths, ui
from clocwork.classify import DEFAULT_RULES, UNCOUNTED, extension, language_for, parse_extension_table, path_key

TYPES = ("code", "comment", "blank")

# git's well-known empty tree, used as the parent of the root commit.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

# Before 2.06, `cloc --show-ext` printed "rb -> Ruby", which
# parse_extension_table reads as the language "-> Ruby". That table names every
# extension missing from the analysed ref, so a language whose files were all
# deleted is reported as "-> Ruby", and the run still succeeds.
MIN_VERSION = (2, 6)
INSTALL_HINT = ("clocwork needs cloc 2.06 or later: brew install cloc (macOS), a distribution package "
                "of 2.06 or later, or cloc-<version>.pl from https://github.com/AlDanial/cloc/releases "
                "saved as an executable named cloc on PATH.")


class ClocMissing(RuntimeError):
    pass


class ClocError(RuntimeError):
    pass


def empty_row():
    return [0, 0, 0, 0, 0, 0]


_SKIP_KEYS = ("header", "SUM", "nFiles")


def _add_counts(matrix, lang, offset, counts):
    row = matrix.setdefault(lang, empty_row())
    for t, name in enumerate(TYPES):
        row[2 * t + offset] += int(counts.get(name, 0))


def _prune(matrix):
    # Sorted by language: cloc lists files in Perl hash order, which changes
    # from one run to the next, and the workspace file must not churn with it.
    return {lang: row for lang, row in sorted(matrix.items()) if any(row)}


def _type_counts(counts):
    return {t: int(counts.get(t, 0)) for t in TYPES}


def diff_rows(obj):
    """The added and removed sections of a `cloc --git --diff --by-file --json`
    result as per-file rows, unclassified. "modified" lines are changed in
    place and do not alter totals, so they are not kept."""
    rows = {}
    for section in ("added", "removed"):
        rows[section] = {path: _type_counts(counts)
                         for path, counts in obj.get(section, {}).items()
                         if path not in _SKIP_KEYS and isinstance(counts, dict)}
    return rows


def classify_rows(rows, table, rules):
    """Per-language matrices (lines, test_lines) from per-file rows.

    Classification happens here, at read time, so a changed language table or
    test rule costs a re-read of the cache rather than a re-run of cloc.
    """
    lines, test_lines = {}, {}
    for section, offset in (("added", 0), ("removed", 1)):
        for path, counts in rows.get(section, {}).items():
            lang = language_for(path, table)
            if lang == UNCOUNTED:
                continue
            _add_counts(lines, lang, offset, counts)
            if rules.is_test(path):
                _add_counts(test_lines, lang, offset, counts)
    return _prune(lines), _prune(test_lines)


def _accumulate(target, lang, counts):
    row = target.setdefault(lang, {t: 0 for t in TYPES})
    for t in TYPES:
        row[t] += counts[t]


def parse_snapshot_by_language(report):
    """{language: {code, comment, blank}} from a `by_file_report`, each file
    under the language cloc gave it."""
    by_lang = {}
    for path, counts in report.items():
        if path in _SKIP_KEYS or not isinstance(counts, dict) or not counts.get("language"):
            continue
        _accumulate(by_lang, counts["language"], _type_counts(counts))
    return by_lang


def parse_snapshot_by_file(obj, table, rules=DEFAULT_RULES):
    """Parse `cloc --git --by-file --json <rev>` into (all_files, test_files)."""
    all_files, test_files = {}, {}
    for path, counts in obj.items():
        if path in _SKIP_KEYS or not isinstance(counts, dict):
            continue
        lang = language_for(path, table)
        if lang == UNCOUNTED:
            continue
        tc = _type_counts(counts)
        _accumulate(all_files, lang, tc)
        if rules.is_test(path):
            _accumulate(test_files, lang, tc)
    return all_files, test_files


@functools.cache
def _version(path):
    """(major, minor) from `cloc --version`, or None when it prints no version."""
    result = subprocess.run([path, "--version"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    m = re.match(r"([0-9]+)\.([0-9]+)", result.stdout.strip())
    return (int(m[1]), int(m[2])) if m else None


def require_cloc():
    """Raise ClocMissing unless the cloc on PATH is one clocwork can read.

    A version that cannot be read is let through: a cloc that fails outright
    is reported by its first real run.
    """
    path = shutil.which("cloc")
    if path is None:
        raise ClocMissing("cloc is not installed or not on PATH. " + INSTALL_HINT)
    version = _version(path)
    if version is not None and version < MIN_VERSION:
        raise ClocMissing(f"cloc {version[0]}.{version[1]:02d} ({path}) is too old. " + INSTALL_HINT)


def run_cloc(args, cwd):
    """Run cloc with JSON output and return the parsed object ({} when cloc prints nothing)."""
    env = paths.git_env()
    # cloc feeds git's listed file names back to git archive. The default
    # core.quotePath setting escapes UTF-8 names so the archive cannot find them.
    # Append the setting to keep the caller's existing git config overrides.
    count = env.get("GIT_CONFIG_COUNT") or "0"
    if count.isascii() and count.isdecimal():
        index = int(count)
        env["GIT_CONFIG_COUNT"] = str(index + 1)
        env[f"GIT_CONFIG_KEY_{index}"] = "core.quotePath"
        env[f"GIT_CONFIG_VALUE_{index}"] = "false"
    result = subprocess.run(["cloc", "--quiet", "--json"] + list(args),
                            capture_output=True, text=True, cwd=cwd, env=env)
    if result.returncode != 0:
        raise ClocError(result.stderr.strip() or f"cloc exited with {result.returncode}")
    out = result.stdout.strip()
    if not out:
        return {}
    try:
        return json.loads(out)
    except json.JSONDecodeError as e:
        raise ClocError(f"cloc produced invalid JSON: {e}")


def load_extension_table():
    result = subprocess.run(["cloc", "--show-ext"], capture_output=True, text=True)
    return parse_extension_table(result.stdout)


def parse_by_file_json(obj, base=None):
    """Learn a language table from `cloc --git --by-file --json <rev>`.

    Each extension gets one language: `base`'s (cloc's extension table) when
    some file with that extension has it, otherwise the language most of
    those files have. A file cloc names otherwise (CMakeLists.txt, a script
    by its shebang), and every file with no extension, is learned by path
    (`path_key`), so one odd file relabels neither itself nor the rest. Only
    paths present at the revision are learned; `classify.rename_plan`
    covers their earlier names. The JSON report, not the CSV one: cloc does
    not quote CSV fields, so a comma in a name split it.
    """
    base = base or {}
    files = {}
    for path, counts in obj.items():
        if path in _SKIP_KEYS or not isinstance(counts, dict) or not counts.get("language"):
            continue
        files[path] = counts["language"]
    by_extension = {}
    for path, language in files.items():
        ext = extension(path)
        if ext is not None:
            by_extension.setdefault(ext, collections.Counter())[language] += 1
    learned = {}
    for ext, counts in by_extension.items():
        if base.get(ext) in counts:
            learned[ext] = base[ext]
        else:
            learned[ext] = min(counts, key=lambda language: (-counts[language], language))
    for path, language in files.items():
        ext = extension(path)
        if ext is None or language != learned[ext]:
            learned[path_key(path)] = language
    return learned


def merge_language_tables(base, overlay):
    merged = dict(base)
    merged.update(overlay)
    return merged


def regular_files(repo, rev):
    """The paths of rev's regular files: no symlinks, no submodules."""
    result = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "-z", "--full-tree", rev],
                            capture_output=True, text=True, env=paths.git_env())
    if result.returncode != 0:
        raise ClocError(f"git ls-tree {rev} failed: {result.stderr.strip()}")
    files = set()
    for entry in result.stdout.split("\0"):
        meta, _, path = entry.partition("\t")
        if path and meta.startswith("100"):
            files.add(path)
    return files


def only_files(report, files):
    """The report's entries for `files`, and its header."""
    return {k: v for k, v in report.items() if k == "header" or k in files}


def by_file_report(repo, rev, uncounted=()):
    """cloc's per-file report of the regular files at rev, less `uncounted`.

    --skip-uniqueness: cloc otherwise counts identical files once, while the
    per-commit diffs count every copy. Symlinks are left out: cloc reads one
    as its target, in the snapshot always and in a diff only sometimes.
    """
    report = run_cloc(["--git", "--by-file", "--skip-uniqueness", rev], repo)
    return only_files(report, regular_files(repo, rev) - set(uncounted))


def learn_extensions(repo, rev, base=None, report=None):
    return parse_by_file_json(by_file_report(repo, rev) if report is None else report, base)


def build_language_table(repo, rev):
    """cloc's extension table, corrected by how cloc actually classified the files at rev."""
    base = load_extension_table()
    return merge_language_tables(base, learn_extensions(repo, rev, base))


# How many changed files one `cloc --git --diff` run is given. cloc archives
# each side's changed files 1,000 at a time and joins the archives with
# `tar -A`, which bsdtar (macOS) does not have: there every file past the
# first 1,000 on a side is left out, and cloc says nothing (seen in 2.12).
MAX_DIFF_FILES = 1000

# No limit on a diff pass. cloc gives each of the four passes over a pair of
# files 10 seconds; one that runs out leaves a wrong row, all the code and
# comments of the new file as added when it is the first, and cloc, run with
# --quiet, says nothing (seen in 2.12). Its other limit, on taking the
# comments out of one file (--timeout), is left as it is.
_DIFF = ["--git", "--diff", "--by-file", "--diff-timeout", "0"]


def changed_files(repo, parent, commit):
    """The paths that differ between two trees, as cloc itself lists them:
    by `git diff-tree`, with no rename detection."""
    result = subprocess.run(["git", "-C", repo, "diff-tree", "-r", "--no-commit-id", "--name-only", "-z", parent, commit],
                            capture_output=True, encoding="utf-8", errors="surrogateescape", env=paths.git_env())
    if result.returncode != 0:
        raise ClocError(result.stderr.strip() or f"git diff-tree exited with {result.returncode}")
    return [name for name in result.stdout.split("\0") if name]


def renamed_pairs(repo, parent, commit):
    """[(old name, new name)] of the files git calls renamed between two
    trees, by the command cloc pairs them with: cloc runs it on its
    extracted copies of the changed files, this on the trees themselves."""
    result = subprocess.run(["git", "-C", repo, "--no-pager", "diff", "--name-status", "--diff-filter=ADRM", "-z", parent, commit],
                            capture_output=True, encoding="utf-8", errors="surrogateescape", env=paths.git_env())
    if result.returncode != 0:
        raise ClocError(result.stderr.strip() or f"git diff exited with {result.returncode}")
    fields = result.stdout.split("\0")
    pairs, i = [], 0
    while i < len(fields) and fields[i]:
        if fields[i][0] == "R":                      # a status, then two names
            pairs.append((fields[i + 1], fields[i + 2]))
            i += 3
        else:                                        # a status, then one name
            i += 2
    return pairs


def _listable(repo, name):
    """Whether cloc's `--list-file` can name this file. cloc reads the list a
    line at a time and skips a blank line and one that starts with `#`. It
    holds each name against git's listing of the tree, where git quotes a
    name with a control character, a quote or a backslash, and cloc
    drops trailing space: a name that does not match is left out silently.
    And it takes a name that is a directory where it runs as every changed
    file under it."""
    return (name.isprintable() and '"' not in name and "\\" not in name
            and name == name.rstrip() and name.strip() != "" and not name.lstrip().startswith("#")
            and not os.path.isdir(os.path.join(repo, name)))


def _pieces(files, pairs, size):
    """`files` in runs of at most `size`, in their order, with a renamed
    file's two names in the same run: cloc pairs them and reports the edit
    between them, where apart each is a whole file removed or added. A pair
    alone is a run of its own when `size` is 1."""
    partner = {}
    for old, new in pairs:
        partner.setdefault(old, new)
        partner.setdefault(new, old)
    pieces, placed, listed = [[]], set(), set(files)
    for name in files:
        if name in placed:
            continue
        other = partner.get(name)
        unit = [name] + ([other] if other in listed and other not in placed and other != name else [])
        placed.update(unit)
        if pieces[-1] and len(pieces[-1]) + len(unit) > size:
            pieces.append([])
        pieces[-1].extend(unit)
    return [piece for piece in pieces if piece]


def diff_commit(repo, parent, commit):
    """cloc's per-file rows for one commit against its parent, or against
    the empty tree for a root commit.

    A commit that changes more than MAX_DIFF_FILES files is measured in runs
    of at most that many, each named its files by `--list-file`, and the
    runs' rows are put together: a file is in one run only, and so are the
    two names of a renamed one. When a name cannot go in a list file the
    commit stays in one run, as it was before, and may then lose files on
    macOS.
    """
    parent = parent or EMPTY_TREE
    files = changed_files(repo, parent, commit)
    if len(files) <= MAX_DIFF_FILES or not all(_listable(repo, name) for name in files):
        return diff_rows(run_cloc(_DIFF + [parent, commit], repo))
    rows = {"added": {}, "removed": {}}
    with tempfile.TemporaryDirectory() as tmp:
        listing = os.path.join(tmp, "files")
        for piece in _pieces(files, renamed_pairs(repo, parent, commit), MAX_DIFF_FILES):
            with open(listing, "w", encoding="utf-8", errors="surrogateescape") as f:
                f.writelines(name + "\n" for name in piece)
            part = diff_rows(run_cloc(_DIFF + ["--list-file=" + listing, parent, commit], repo))
            for section in rows:
                rows[section].update(part[section])
    return rows


_UNSAFE = re.compile(r'[\\"\x00-\x1f\x7f]|\s+$')


def _safe_name(name):
    """`name` with each character cloc 2.10 cannot round-trip made `_`. It
    writes a backslash or a control character into its JSON unescaped,
    rewrites a quote, so the key no longer names the file, and leaves out a
    name with trailing space; the file list is one name per line. Everything
    else stays, extensions such as `.🔥` included. A name that ends in space
    has no extension cloc knows either way."""
    return _UNSAFE.sub("_", name)


def count_blobs(repo, blobs):
    """cloc's counts and language for each (blob id, name) in `blobs`:
    [(counts, language)], (None, None) where cloc counts nothing.

    Each blob is written under its own name, in a directory of its own,
    because cloc picks the language by the name, and by the content when the
    name has no extension; one cloc run then counts them all.
    """
    if not blobs:
        return []
    with tempfile.TemporaryDirectory() as tmp:
        ids = os.path.join(tmp, "ids")
        with open(ids, "w") as f:
            f.writelines(sha + "\n" for sha, _ in blobs)
        names = []
        with open(ids) as stdin:
            proc = subprocess.Popen(["git", "-C", repo, "cat-file", "--batch"], stdin=stdin,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=paths.git_env())
            with proc.stdout as out:
                for i, (_, name) in enumerate(blobs):
                    header = out.readline().split()          # "<id> blob <size>", or "<id> missing"
                    if len(header) != 3 or header[1] != b"blob":
                        names.append(None)
                        continue
                    data = out.read(int(header[2]))
                    out.read(1)
                    rel = os.path.join("blobs", str(i), _safe_name(os.path.basename(name)))
                    os.makedirs(os.path.dirname(os.path.join(tmp, rel)))
                    with open(os.path.join(tmp, rel), "wb") as f:
                        f.write(data)
                    names.append(rel)
            if proc.wait() != 0:
                raise ClocError(f"git cat-file failed in {repo}")
        listing = os.path.join(tmp, "list")
        with open(listing, "w") as f:
            f.writelines(rel + "\n" for rel in names if rel)
        report = run_cloc(["--by-file", "--skip-uniqueness", "--list-file=" + listing], tmp) if any(names) else {}
    counted = []
    for rel in names:
        entry = report.get(rel) if rel else None
        if isinstance(entry, dict) and entry.get("language"):
            counted.append((_type_counts(entry), entry["language"]))
        else:
            counted.append((None, None))
    return counted


def _sum_counts(section, path, counts):
    row = section.setdefault(path, {t: 0 for t in TYPES})
    for t in TYPES:
        row[t] += counts[t]


def rename_adjustments(changes):
    """{commit: (paths to drop, added rows, removed rows)} from
    [(commit, old, new, old counts, new counts)]: at each rename that
    changes language, the whole file leaves the old name and arrives at the
    new one. The counts are `count_blobs`'s, None where cloc counts nothing.

    Both names' own rows are dropped: cloc reports a rename under the old
    name, and one it did not pair as a removal and an addition, which the
    whole-file rows restate.
    """
    adjustments = {}
    for commit, old, new, old_counts, new_counts in changes:
        drop, added, removed = adjustments.setdefault(commit, (set(), {}, {}))
        drop.update((old, new))
        if old_counts:
            _sum_counts(removed, old, old_counts)
        if new_counts:
            _sum_counts(added, new, new_counts)
    return adjustments


def adjust_rows(rows, adjustment):
    """A copy of per-file rows with one commit's `rename_adjustments` entry applied."""
    drop, extra_added, extra_removed = adjustment
    adjusted = {}
    for section, extra in (("added", extra_added), ("removed", extra_removed)):
        kept = {path: dict(counts) for path, counts in rows.get(section, {}).items() if path not in drop}
        for path, counts in extra.items():
            _sum_counts(kept, path, counts)
        adjusted[section] = kept
    return adjusted


def snapshot(repo, rev, table, rules=DEFAULT_RULES, report=None):
    """The tree at rev by the language cloc gave each file, and by the
    language `table` gives it (the two differ only where the table is
    wrong), from one `by_file_report`: `report`, if already in hand."""
    if report is None:
        report = by_file_report(repo, rev)
    all_files, tests = parse_snapshot_by_file(report, table, rules)
    return parse_snapshot_by_language(report), all_files, tests


class Cache:
    """Per-commit results keyed by full hash, written atomically."""

    # 2: per-language aggregates that depended on the language table.
    # 3: per-file rows; language and test classification happen on read, so
    #    neither the table nor the test rules can invalidate an entry.
    # 4: the same rows, measured with no limit on a diff pass and at most
    #    MAX_DIFF_FILES files to a cloc run. A version 3 row may be wrong on
    #    either count, so it is held back in `legacy` until the caller has
    #    checked it and adopts it; the rest are measured again.
    VERSION = 4
    LEGACY = 3

    def __init__(self, path):
        self.path = path
        self.entries = {}
        self.legacy = {}
        self.dirty = 0
        if os.path.exists(path):
            try:
                with open(path) as f:
                    data = json.load(f)
            except (json.JSONDecodeError, OSError):
                return
            if data.get("version") == self.VERSION:
                self.entries = data.get("commits", {})
            elif data.get("version") == self.LEGACY:
                self.legacy = data.get("commits", {})

    def get(self, commit_hash):
        return self.entries.get(commit_hash)

    def put(self, commit_hash, rows):
        self.entries[commit_hash] = rows
        self.dirty += 1

    def adopt(self, commit_hash):
        """Take a held-back version 3 row as this version's."""
        self.put(commit_hash, self.legacy.pop(commit_hash))

    def save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"version": self.VERSION, "commits": self.entries}, f, separators=(",", ":"), sort_keys=True)
        os.replace(tmp, self.path)
        self.dirty = 0


def classified(commit_hash, rows, table, rules, adjustments):
    """(lines, test_lines) of one commit's per-file rows, after the commit's
    entry in `adjustments` ({hash: rename_adjustments entry}), if it has one."""
    if commit_hash in adjustments:
        rows = adjust_rows(rows, adjustments[commit_hash])
    return classify_rows(rows, table, rules)


MeasureResult = namedtuple("MeasureResult", "measured failed pending")


def _measure_one(differ, repo, commit):
    """Run the differ for one commit. A cloc failure comes back as a value
    rather than an exception, so it is reported and skipped like any other
    result instead of ending the pass."""
    try:
        return differ(repo, commit["parent"] or EMPTY_TREE, commit["hash"]), None
    except ClocError as e:
        return None, e


def measure_commits(repo, commits, cache, table, rules, max_commits=None, flush_every=50,
                    differ=None, report=None, clock=time.monotonic, jobs=1, adjustments=None):
    """Measure every non-merge commit not already in the cache.

    commits: [{"hash", "parent", "is_merge"}] in history order.
    Returns MeasureResult(measured={hash: (lines, test_lines)}, failed=[hash], pending=[hash]).
    The cache holds per-file rows; every entry, cached or fresh, is classified
    with this run's table and rules on the way out, after this run's
    `adjustments` ({hash: rename_adjustments entry}), which the cache never
    holds. Failures are reported and
    not cached so a later run retries them. When max_commits is set, uncached
    commits beyond the cap are left pending.

    `jobs` cloc processes run at once. Each is a subprocess a worker thread
    only waits on, so threads suffice and nothing needs pickling; the cache,
    the results and the report are touched by this thread alone. However the
    pass ends, the queue is cancelled and every measured commit, including
    those that finish while the queue is being dropped, is flushed.
    """
    differ = differ or diff_commit
    adjustments = adjustments or {}
    report = report or ui.Plain(sys.stdout)
    measured, failed, pending = {}, [], []

    def classify(commit_hash, rows):
        return classified(commit_hash, rows, table, rules, adjustments)

    todo = [c for c in commits if not c["is_merge"] and cache.get(c["hash"]) is None]
    if max_commits is not None:
        todo = todo[:max_commits]
    todo_hashes = {c["hash"] for c in todo}

    for c in commits:
        if c["is_merge"]:
            continue
        cached = cache.get(c["hash"])
        if cached is not None:
            measured[c["hash"]] = classify(c["hash"], cached)
        elif c["hash"] not in todo_hashes:
            pending.append(c["hash"])

    started = clock()
    done = 0

    def record(c, rows, error):
        nonlocal done
        if error is not None:
            failed.append(c["hash"])
            report.warn(f"cloc failed on {c['hash'][:7]}: {error}")
        else:
            cache.put(c["hash"], rows)
            measured[c["hash"]] = classify(c["hash"], rows)
            done += 1
            if done % flush_every == 0:
                cache.save()
        # A failure is processed too, or the bar would never reach its end.
        report.progress(done + len(failed), len(todo), clock() - started)

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=jobs)
    futures, outstanding = {}, set()
    try:
        futures = {pool.submit(_measure_one, differ, repo, c): c for c in todo}
        outstanding = set(futures)
        for future in concurrent.futures.as_completed(futures):
            outstanding.discard(future)
            record(futures[future], *future.result())
    finally:
        # However the pass ended: keep what is recorded before joining the
        # in-flight jobs, because a second Ctrl-C during that join must not
        # lose it; drop the queue; then keep whatever the join finished.
        try:
            if cache.dirty:
                cache.save()
        finally:
            pool.shutdown(cancel_futures=True)
        for future in outstanding:
            if future.done() and not future.cancelled() and future.exception() is None:
                rows, error = future.result()
                if error is None:      # a cloc killed by the same Ctrl-C is noise, and the next run retries it
                    record(futures[future], rows, None)
        if cache.dirty:
            cache.save()
    order = {c["hash"]: i for i, c in enumerate(todo)}
    failed.sort(key=order.__getitem__)       # history order, whatever order they finished in
    return MeasureResult(measured, failed, pending)
